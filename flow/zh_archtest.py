#!/usr/bin/env python3
"""riscv-arch-test on the ZeroHazard SoC model, with Spike as the reference.

  zh_archtest.py [--config full_rb0_fbc1] [--suite I,M,...] [tests ...] [-j N]

For each test in the suites that apply to the config:
  1. select it, and its macros, from its own RVTEST_CASE conditions, evaluated against an
     ISA string built from the config's parameters (as riscof does with the ISA yaml);
  2. build it twice from the same source, with -march from the config's ISA (no libc,
     so no multilib constraint): for Spike with the arch-test Spike environment
     (riscof-plugins/rv32/spike_simple/env) and for the SoC with flow/archtest_env, whose
     halt prints the signature through the IO block;
  3. run Spike (tools/spike) for the reference signature, and the Verilator model
     (2 MiB RAM, fast UART; the CPU is unchanged) for the DUT signature;
  4. compare them word for word.
No riscof: the selection and the two runs are the parts of it this needs.
Results: results/phase0/<config>/archtest.json.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "soc", "configs"))
sys.path.insert(0, os.path.dirname(__file__))
import gen_configs  # noqa: E402
from hazard3 import H3  # noqa: E402
import zh_swtests  # noqa: E402  (config_params, model build)

AT = os.path.join(H3, "test", "sim", "riscv-compliance", "riscv-arch-test")
SUITE = os.path.join(AT, "riscv-test-suite", "rv32i_m")
AT_ENV = os.path.join(AT, "riscv-test-suite", "env")
SPIKE_ENV = os.path.join(AT, "riscof-plugins", "rv32", "spike_simple", "env")
ZH_ENV = os.path.join(ROOT, "flow", "archtest_env")
CROSS = os.path.join(ROOT, "tools", "riscv", "bin", "riscv32-unknown-elf-")
SPIKE = os.path.join(ROOT, "tools", "spike", "bin", "spike")
BIN2HEX = os.path.join(ROOT, "sw", "common", "bin2hex.py")
CLKS_PER_BIT = 8
RAM_AW = 19                    # 2 MiB model: jal-01 alone is ~0.9 MB with C, ~1.75 MB without (it tests the +-1 MiB jump range)
RAM_KIB = 4 << RAM_AW >> 10
MAX_CYCLES = 50000000
SUITES = ["I", "M", "A", "C", "B", "K", "Zifencei", "privilege", "hints"]
# Hazard3 hardwires mtval to 0 (allowed by the privileged spec). arch_test.h's trap handler
# expects a relocatable mtval for these causes unless told otherwise, and on 0 it aborts the
# test. Clearing both masks makes the handler record 0 for mtval on every cause. Both builds
# (DUT and Spike) get the same macros, so everything else the handler records (mcause, the
# relative mepc, the test's own results) is still compared; only mtval isn't.
MTVAL_DEFS = ["-DSET_REL_TVAL_MSK=0", "-DSET_ABS_TVAL_MSK=0"]
# Non-ISA conditions in RVTEST_CASE, for Hazard3.
PLATFORM = {"hw_data_misaligned_support": "False"}


def isa_string(p):
    """riscof-style ISA string from a config's parameters (what the core implements)."""
    e = lambda n: bool(p.get("EXTENSION_" + n, 0))
    s = "RV32" + ("E" if e("E") else "I") + ("M" if e("M") else "") + ("A" if e("A") else "") \
        + ("C" if e("C") else "")
    # No "B" letter: the suite's B-folder tests also accept "B" for Zbc instructions (clmul),
    # which ratified B (Zba+Zbb+Zbs) doesn't include. Each test also has a case naming
    # its own extension, which selects it.
    z = ["Zicsr"] + (["Zifencei"] if e("ZIFENCEI") else [])
    z += [n for n, k in (("Zca", "C"), ("Zcb", "ZCB"), ("Zcmp", "ZCMP"), ("Zba", "ZBA"), ("Zbb", "ZBB"),
                         ("Zbc", "ZBC"), ("Zbkb", "ZBKB"), ("Zbkc", "ZBC"), ("Zbkx", "ZBKX"), ("Zbs", "ZBS"))
          if e(k)]
    return s + "_".join(z)


def spike_isa(p):
    e = lambda n: bool(p.get("EXTENSION_" + n, 0))
    s = "rv32" + ("e" if e("E") else "i") + ("m" if e("M") else "") + ("a" if e("A") else "")
    z = ["zicsr"] + (["zifencei"] if e("ZIFENCEI") else [])
    z += [n for n, k in (("zca", "C"), ("zcb", "ZCB"), ("zcmp", "ZCMP"), ("zba", "ZBA"), ("zbb", "ZBB"),
                         ("zbc", "ZBC"), ("zbkb", "ZBKB"), ("zbkc", "ZBC"), ("zbkx", "ZBKX"), ("zbs", "ZBS"))
          if e(k)]
    return s + "_" + "_".join(z)


def select(path, isa):
    """Macros for the test cases whose conditions hold, or None if none does."""
    src = open(path).read()
    macros = []
    for m in re.finditer(r'RVTEST_CASE\(\s*\d+\s*,\s*"([^"]*)"', src):
        ok, defs = True, []
        for clause in m.group(1).lstrip("/").split(";"):
            clause = clause.strip()
            if not clause:
                continue
            c = re.match(r"check ISA:=regex\((.*)\)$", clause)
            if c:
                ok &= re.match(c.group(1), isa) is not None
                continue
            c = re.match(r"check (\w+):=(\w+)$", clause)
            if c:
                ok &= PLATFORM.get(c.group(1)) == c.group(2)
                continue
            c = re.match(r"def (\w+)=(\S+)$", clause)
            if c:
                defs.append(f"{c.group(1)}={c.group(2)}")
                continue
            ok = False  # unknown clause
        if ok:
            macros += defs
    return sorted(set(macros)) if macros else None


def env_dirs(out, p):
    """Include dirs for arch_test.h. For a core without C, a copy whose three alignment
    paddings don't switch on RVC: upstream pads with c.nop (illegal without C, on Spike too);
    with norvc it pads with 4-byte nops. Nothing else in the tests changes."""
    if p.get("EXTENSION_C"):
        return [AT_ENV]
    d = os.path.join(out, "env_norvc")
    os.makedirs(d, exist_ok=True)
    txt = open(os.path.join(AT_ENV, "arch_test.h")).read()
    n = len(re.findall(r"\.option rvc\b", txt))
    assert n == 3, f"expected 3 '.option rvc' in arch_test.h, found {n}"
    open(os.path.join(d, "arch_test.h"), "w").write(re.sub(r"\.option rvc\b", ".option norvc", txt))
    return [d, AT_ENV]


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def run_one(t, cfg, march, sisa, priv, out, envs):
    suite, path, macros = t
    name = os.path.basename(path)[:-2]
    d = os.path.join(out, suite, name)
    os.makedirs(d, exist_ok=True)
    defs = ["-DXLEN=32"] + MTVAL_DEFS + [f"-D{m}" for m in macros]
    base = [CROSS + "gcc", f"-march={sisa}", "-mabi=ilp32", "-static", "-mcmodel=medany", "-fvisibility=hidden",
            "-nostdlib", "-nostartfiles", "-g"] + [x for e in envs for x in ("-I", e)] + defs
    res = dict(suite=suite, test=name)
    # Reference: Spike
    r = sh(base + ["-T", os.path.join(SPIKE_ENV, "link.ld"), "-I", SPIKE_ENV, path, "-o", f"{d}/ref.elf"])
    if r.returncode:
        return dict(res, result="MK ERR", detail=r.stderr[-1200:])
    try:
        r = sh([SPIKE, f"--isa={sisa}", f"--priv={priv}", f"+signature={d}/ref.sig", "+signature-granularity=4",
                f"{d}/ref.elf"], timeout=120)
    except subprocess.TimeoutExpired:
        return dict(res, result="REF ERR", detail="spike timeout")
    if r.returncode or not os.path.exists(f"{d}/ref.sig"):
        return dict(res, result="REF ERR", detail=(r.stdout + r.stderr)[-800:])
    ref = open(f"{d}/ref.sig").read().split()
    # DUT: ZeroHazard SoC model
    r = sh(base + ["-T", os.path.join(ZH_ENV, "link.ld"), "-I", ZH_ENV, path, "-o", f"{d}/dut.elf"])
    if r.returncode:
        return dict(res, result="MK ERR", detail=r.stderr[-1200:])
    sh([CROSS + "objcopy", "-O", "binary", f"{d}/dut.elf", f"{d}/dut.bin"])
    with open(f"{d}/dut.dis", "w") as f:
        subprocess.run([CROSS + "objdump", "-h", "-d", f"{d}/dut.elf"], stdout=f)
    r = sh([sys.executable, BIN2HEX, f"{d}/dut.bin", f"{d}/dut.hex", str(RAM_KIB)])
    if r.returncode:
        return dict(res, result="TOO BIG", detail=r.stderr)
    exe = os.path.join(ROOT, "soc", "sim", "build", f"{cfg}_b{CLKS_PER_BIT}_ram{RAM_AW}", "Vzh_soc")
    try:
        r = sh([exe, f"+bin={d}/dut.hex", f"+cycles={MAX_CYCLES}"], timeout=600)
    except subprocess.TimeoutExpired:
        return dict(res, result="TIMEOUT", detail="wall clock")
    open(f"{d}/dut.log", "w").write(r.stdout + r.stderr)
    m = re.search(r"\[zh_sim\] exit code (-?\d+) after (\d+) cycles", r.stderr)
    if not m:
        return dict(res, result="TIMEOUT", detail=f"no exit in {MAX_CYCLES} cycles")
    code = int(m.group(1))
    dut = [ln for ln in r.stdout.split() if re.fullmatch(r"[0-9a-f]{8}", ln)]
    open(f"{d}/dut.sig", "w").write("\n".join(dut) + "\n")
    res.update(words=len(ref), cycles=int(m.group(2)))
    if code != 0:
        return dict(res, result="BADRET", detail=f"exit {code} (default trap handler)")
    if dut != ref:
        bad = [i for i in range(max(len(dut), len(ref))) if (dut[i:i + 1] or [None]) != (ref[i:i + 1] or [None])]
        det = f"{len(bad)} words differ (DUT {len(dut)} words, ref {len(ref)}); first at word {bad[0]}: " \
              f"DUT {dut[bad[0]] if bad[0] < len(dut) else '-'} ref {ref[bad[0]] if bad[0] < len(ref) else '-'}"
        return dict(res, result="SIG MISMATCH", detail=det)
    return dict(res, result="PASSED")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tests", nargs="*", help="test names (without .S) to run; default all selected")
    ap.add_argument("--config", default="full_rb0_fbc1")
    ap.add_argument("--suite", default=",".join(SUITES))
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
    a = ap.parse_args()
    p = zh_swtests.config_params(a.config)
    base = a.config.split("_")[0]
    march = zh_swtests.UPSTREAM_MARCH if base == "upstream" else gen_configs.MARCH[base]
    isa, sisa = isa_string(p), spike_isa(p)
    priv = "MU" if p.get("U_MODE") else "M"
    print(f"{a.config}: ISA {isa}, spike --isa={sisa} --priv={priv}, march {march}")
    tests, skipped = [], []
    for suite in a.suite.split(","):
        sd = os.path.join(SUITE, suite, "src")
        for f in sorted(os.listdir(sd)):
            if not f.endswith(".S") or (a.tests and f[:-2] not in a.tests):
                continue
            macros = select(os.path.join(sd, f), isa)
            (tests.append((suite, os.path.join(sd, f), macros)) if macros is not None
             else skipped.append(f"{suite}/{f[:-2]}"))
    print(f"{len(tests)} tests selected, {len(skipped)} not applicable to {isa}")
    subprocess.run(["make", "-s", f"CONFIG={a.config}", f"RAM_AW={RAM_AW}", f"CLKS_PER_BIT={CLKS_PER_BIT}"],
                   cwd=os.path.join(ROOT, "soc", "sim"), check=True)
    out = os.path.join(ROOT, "build", "archtest", a.config)
    envs = env_dirs(out, p)
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        res = list(ex.map(lambda t: run_one(t, a.config, march, sisa, priv, out, envs), tests))
    npass = 0
    for r in res:
        if r["result"] == "PASSED":
            npass += 1
        else:
            print(f"{r['suite'] + '/' + r['test']:<40} {r['result']}")
            print("    " + r.get("detail", "").strip().replace("\n", "\n    "))
    by = {}
    for r in res:
        by.setdefault(r["suite"], [0, 0])[r["result"] == "PASSED"] += 1
    print("  ".join(f"{s}: {v[1]}/{v[0] + v[1]}" for s, v in by.items()))
    print(f"\n{a.config}: {npass}/{len(res)} passed ({len(skipped)} not applicable)")
    if not a.tests:
        os.makedirs(os.path.join(ROOT, "results", "phase0", a.config), exist_ok=True)
        with open(os.path.join(ROOT, "results", "phase0", a.config, "archtest.json"), "w") as f:
            json.dump(dict(config=a.config, isa=isa, spike_isa=sisa, priv=priv, march=march, passed=npass,
                           total=len(res), not_applicable=skipped, results=res), f, indent=1)
    sys.exit(0 if npass == len(res) else 1)


if __name__ == "__main__":
    main()
