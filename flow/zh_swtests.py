#!/usr/bin/env python3
"""Run Hazard3's software testcases (test/sim/sw_testcases) on the ZeroHazard SoC model.

  zh_swtests.py [--config full_rb0_fbc1] [tests ...] [-j N]

Each testcase is one C file. It passes if main() returns 0 and, when the file has an
EXPECTED-OUTPUT block, the printed text matches it: the same rules as Hazard3's
runtests. Tests are built with our GCC and our linker script (64 KiB RAM), and run
on the Verilator model (soc/sim/build/<config>/Vzh_soc), whose IO block follows
Hazard3's testbench register map. The poisoned-address hook those tests use for bus
faults exists in simulation builds only (zh_soc.v, ZH_SIM).

Tests that cannot apply to a config (the extension or PMP mode is absent) are
found by not_applicable() from the config's parameters, run anyway, and reported
separately. upstream_default (Hazard3's own test config) checks the harness itself:
there every test should pass.
Results: results/phase0/<config>/swtests.json.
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
import gen_configs  # noqa: E402

TESTDIR = os.path.join(ROOT, "third_party", "Hazard3", "test", "sim", "sw_testcases")
COMMON = os.path.join(ROOT, "third_party", "Hazard3", "test", "sim", "common")
CROSS = os.path.join(ROOT, "tools", "riscv", "bin", "riscv32-unknown-elf-")
LDSCRIPT = os.path.join(ROOT, "sw", "common", "zh_memmap.ld")
BIN2HEX = os.path.join(ROOT, "sw", "common", "bin2hex.py")
MAX_CYCLES = 20000000         # Hazard3's runtests: 1M, but its testbench prints instantly
# Hazard3's testbench prints instantly; our IO block sends through the real UART. A fast
# divisor (8 clocks per bit, ~80 cycles per character) keeps print-heavy tests in budget.
CLKS_PER_BIT = 8
EXTRA_SRCS = {t: [os.path.join(COMMON, "irq_dispatch.S")]
              for t in ("irq_force", "irq_top_bottom", "irq_preempt_set_in_irq", "irq_set_all_with_pri")}

# PMP testcases written for 4-byte regions and no hardwired regions (PMP_GRAIN=0).
PMP_FINE = ("pmp_amo", "pmp_u_rw", "pmp_u_x", "pmp_write_and_lock", "pmp_x_ordering", "zcmp_popret_pmp_fault")


def not_applicable(test, p, mk_err=None):
    """Why a testcase cannot apply to a config (from its parameters), or None. Such tests
    are still run and their results kept, but they don't count as failures."""
    e = lambda n: bool(p.get("EXTENSION_" + n, 0))
    has_pmp = p.get("PMP_REGIONS", 0) > 0
    rules = [
        (test.startswith(("amo_", "lr_sc_")) or test == "pmp_amo", not e("A"), "no A extension"),
        (test.startswith("zilsd") or test == "pmp_zilsd", not e("ZILSD"), "no Zilsd"),
        (test.startswith("zclsd"), not e("ZCLSD"), "no Zclsd"),
        (test.startswith("zcmp"), not e("ZCMP"), "no Zcmp"),
        (test == "extension_xh3bextm", not e("XH3BEXTM"), "no Xh3bextm"),
        (test.startswith("irq_"), not e("XH3IRQ"), "no Xh3irq interrupt controller"),
        (test == "wfi_loop_deepsleep_powerdown" or test == "unblock_self_latching", not e("XH3POWER"),
         "no Xh3power"),
        (test.startswith("pmp_") or test == "zcmp_popret_pmp_fault", not has_pmp or not p.get("U_MODE"),
         "no PMP / U-mode"),
        (test.endswith("_tor"), not p.get("PMP_MATCH_TOR"), "PMP_MATCH_TOR=0"),
        (test in PMP_FINE, p.get("PMP_GRAIN", 0) > 0 or p.get("PMP_HARDWIRED", 0) != 0,
         "needs PMP_GRAIN=0 and no hardwired regions (see the <config>_pmpref run)"),
        (test.startswith("umode_") or test in ("csr_readable_umode", "mret_mpp_mprv", "pmp_mprv")
         or test.endswith("_u") or test == "trigger_step_m_u", not p.get("U_MODE"), "no U-mode"),
        (test.startswith("trigger_"), not p.get("DEBUG_SUPPORT") or not p.get("BREAKPOINT_TRIGGERS"),
         "no debug triggers"),
        (test in ("csr_readable", "csr_writable"), not (p.get("DEBUG_SUPPORT") and e("XH3IRQ") and has_pmp
                                                        and p.get("U_MODE")),
         "expected output lists upstream's CSR set (debug, Xh3irq, PMP, U-mode)"),
        (test == "amo_timer_irq", not e("A"), "no A extension"),
        (test in ("ebreak", "illegal_instr"), not e("C"), "executes 16-bit instructions; no C extension"),
        (test in ("instr_fault_flush", "instr_fault_partial"), not e("ZIFENCEI"),
         "uses fence.i; no Zifencei (fence.i is illegal on this core)"),
    ]
    if mk_err and "required" in mk_err:
        m = re.search(r"extension (`\w+'(?: or `\w+')*) required", mk_err)
        return f"needs {m.group(1).replace(chr(96), '').replace(chr(39), '') if m else 'an extension'} (not in this config's march)"
    for applies, missing, why in rules:
        if applies and missing:
            return why
    return None


ECO_VERSION = 0x0              # zh_soc ties hazard3's eco_version input to 0 (upstream tb: 0xa)
H3MISA_ORDER = ["A", "B", "C", "I", "M", "Zba", "Zbb", "Zbc", "Zbkb", "Zbkc", "Zbkx", "Zbs", "Zkt",
                "Zca", "Zcb", "Zilsd", "Zclsd", "Zcmp", "Zifencei", "Zmmul"]


def config_params(cfg):
    """Integer localparams of a config header (generated, or the upstream reference)."""
    ref = os.path.join(ROOT, "soc", "configs", "ref", f"cfg_{cfg}.vh")
    if cfg == "upstream_default":
        path = os.path.join(ROOT, "third_party", "Hazard3", "test", "sim", "tb_common", "hdl", "config_default.vh")
    else:
        path = ref if os.path.exists(ref) else os.path.join(ROOT, "soc", "configs", "generated", f"cfg_{cfg}.vh")
    p = {}
    for m in re.finditer(r"localparam\s+(\w+)\s*=\s*(?:\d+'h([0-9a-fA-F_]+)|(\d+))\s*;", open(path).read()):
        p[m.group(1)] = int(m.group(2).replace("_", ""), 16) if m.group(2) else int(m.group(3))
    return p


def config_expected(test, cfg, exp):
    """Expected output for tests whose output is a function of the config: computed with the
    same rules as hazard3_csr.v, so a wrong value still fails."""
    p = config_params(cfg)
    if test == "csr_id":
        mimpid = (1 << 24) | (1 << 16) | (1 << 8) | (ECO_VERSION << 4)  # v1.1.1, prerelease bit masked
        e = lambda n: int(bool(p.get("EXTENSION_" + n, 0)))
        misa = (1 << 30 | 1 << 23 | int(bool(p.get("U_MODE"))) << 20 | e("M") << 12 | (1 - e("E")) << 8
                | e("E") << 4 | e("C") << 2 | (e("ZBA") & e("ZBB") & e("ZBS")) << 1 | e("A"))
        sub = {"mvendorid:": p["MVENDORID_VAL"], "mimpid:": mimpid, "mconfigptr:": p["MCONFIGPTR_VAL"],
               "misa:": misa}
        out = []
        for ln in exp:
            k = ln.split()[0] if ln.split() else ""
            out.append(f"{k:<12}{sub[k]:08x}" if k in sub else ln)
        return out
    if test == "h3misa":
        e = lambda n: bool(p.get("EXTENSION_" + n, 0))
        have = dict(A=e("A"), B=e("ZBA") and e("ZBB") and e("ZBS"), C=e("C"), I=not e("E"), M=e("M"),
                    Zba=e("ZBA"), Zbb=e("ZBB"), Zbc=e("ZBC"), Zbkb=e("ZBKB"), Zbkc=e("ZBC"), Zbkx=e("ZBKX"),
                    Zbs=e("ZBS"), Zkt=not (e("M") and not (p.get("MUL_FAST") and p.get("MULH_FAST"))),
                    Zca=e("C"), Zcb=e("ZCB"), Zilsd=e("ZILSD"), Zclsd=e("ZCLSD"), Zcmp=e("ZCMP"),
                    Zifencei=e("ZIFENCEI"), Zmmul=e("M"))
        return [exp[0]] + [n for n in H3MISA_ORDER if have[n]]
    return exp


def parse_expected(src):
    """Hazard3 runtests' EXPECTED-OUTPUT rules."""
    if "/*EXPECTED-OUTPUT" not in src:
        return None
    a = src.find("/*EXPECTED-OUTPUT")
    b = src.find("*/", a)
    lines = src[a:b + 1].splitlines()[1:-1]
    while lines and not lines[0].strip():
        del lines[0]
    while lines and not lines[-1].strip():
        del lines[-1]
    return [ln.split("//")[0].rstrip() if "//" in ln else ln for ln in lines]


UPSTREAM_MARCH = "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs"
BIG_KIB = 256                 # RAM of the fallback model (RAM_AW=16)


def big_ldscript(out):
    """Our linker script with the stack at the top of a 256 KiB RAM."""
    p = os.path.join(out, "zh_memmap_256k.ld")
    if not os.path.exists(p):
        txt = open(LDSCRIPT).read().replace("__stack_top = 0x80010000", "__stack_top = 0x80040000")
        assert "0x80040000" in txt
        os.makedirs(out, exist_ok=True)
        open(p, "w").write(txt)
    return p


def run_one(test, cfg, march, out, big=False):
    d = os.path.join(out, test)
    os.makedirs(d, exist_ok=True)
    elf, binf, hexf = (os.path.join(d, f"{test}.{x}") for x in ("elf", "bin", "hex"))
    cc = [CROSS + "gcc", f"-march={march}", "-mabi=ilp32", "-Os", "-Wl,--no-warn-rwx-segments",
          os.path.join(COMMON, "init.S"), os.path.join(TESTDIR, f"{test}.c"), *EXTRA_SRCS.get(test, []),
          "-T", big_ldscript(out) if big else LDSCRIPT, "-I", os.path.join(TESTDIR, "include"), "-I", COMMON, "-o", elf]
    r = subprocess.run(cc, capture_output=True, text=True)
    if r.returncode != 0:
        return dict(test=test, result="MK ERR", detail=r.stderr[-1500:])
    subprocess.run([CROSS + "objcopy", "-O", "binary", elf, binf], check=True)
    with open(os.path.join(d, f"{test}.dis"), "w") as f:
        subprocess.run([CROSS + "objdump", "-h", "-d", elf], stdout=f, check=True)
    size = os.path.getsize(binf)
    if not big and size > 48 * 1024:
        # Leave room for the stack and .bss: rebuild for the 256 KiB-RAM model.
        r = run_one(test, cfg, march, out, big=True)
        r["ram_kib"] = BIG_KIB
        return r
    if size > (BIG_KIB - 16) * 1024:
        return dict(test=test, result="TOO BIG", detail=f"{size} bytes")
    subprocess.run([sys.executable, BIN2HEX, binf, hexf, str(BIG_KIB if big else 64)], check=True)
    exe = os.path.join(ROOT, "soc", "sim", "build", f"{cfg}_b{CLKS_PER_BIT}" + ("_ram16" if big else ""), "Vzh_soc")
    try:
        r = subprocess.run([exe, f"+bin={hexf}", f"+cycles={MAX_CYCLES}"], capture_output=True, text=True, errors="replace",
                           timeout=120)
    except subprocess.TimeoutExpired:
        return dict(test=test, result="TIMEOUT", detail="wall clock")
    with open(os.path.join(d, f"{test}.log"), "w") as f:
        f.write(r.stdout + r.stderr)
    if "$readmem file not found" in r.stdout + r.stderr:
        return dict(test=test, result="LOAD ERR", detail="model could not read the image")
    m = re.search(r"\[zh_sim\] exit code (-?\d+) after (\d+) cycles", r.stderr)
    if not m:
        return dict(test=test, result="TIMEOUT", detail=f"no exit within {MAX_CYCLES} cycles")
    code, cycles = int(m.group(1)), int(m.group(2))
    res = dict(test=test, exit=code, cycles=cycles)
    if code != 0:
        return dict(res, result="BADRET", detail=r.stdout[-800:])
    exp = parse_expected(open(os.path.join(TESTDIR, f"{test}.c")).read())
    if exp is not None:
        exp = config_expected(test, cfg, exp)
        got = r.stdout.strip().splitlines()
        while got and not got[0].strip():
            del got[0]
        while got and not got[-1].strip():
            del got[-1]
        if got != exp:
            diff = [f"line {i}: got {g!r} expected {e!r}" for i, (g, e) in
                    enumerate(zip(got + [""] * len(exp), exp + [""] * len(got))) if g != e][:8]
            return dict(res, result="BADOUT", detail="\n".join(diff))
    return dict(res, result="PASSED")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tests", nargs="*")
    ap.add_argument("--config", default="full_rb0_fbc1")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
    a = ap.parse_args()
    base = a.config.split("_")[0]
    # upstream_default: Hazard3's test config and march (test/sim/test.yml), a harness check.
    march = UPSTREAM_MARCH if base == "upstream" else gen_configs.MARCH[base]
    tests = a.tests or sorted(f[:-2] for f in os.listdir(TESTDIR) if f.endswith(".c"))
    out = os.path.join(ROOT, "build", "swtests", a.config)
    params = config_params(a.config)
    for aw in (14, 16):
        subprocess.run(["make", "-s", f"CONFIG={a.config}", f"RAM_AW={aw}", f"CLKS_PER_BIT={CLKS_PER_BIT}"], cwd=os.path.join(ROOT, "soc", "sim"),
                       check=True)
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        res = list(ex.map(lambda t: run_one(t, a.config, march, out), tests))
    npass = nfail = 0
    for r in res:
        tag = r["result"]
        why = not_applicable(r["test"], params, r.get("detail") if r["result"] == "MK ERR" else None)
        if why:
            r["not_applicable"] = why
        line = f"{r['test']:<32} {tag:<8}" + (" [256 KiB model]" if r.get("ram_kib") else "")
        if r.get("not_applicable"):
            line += f" (n/a: {r['not_applicable']})"
        elif tag == "PASSED":
            npass += 1
        else:
            nfail += 1
        print(line)
        if tag != "PASSED" and not r.get("not_applicable") and r.get("detail"):
            print("    " + r["detail"].strip().replace("\n", "\n    "))
    napp = sum(1 for r in res if r.get("not_applicable"))
    print(f"\n{a.config}: {npass} passed, {nfail} failed, {napp} not applicable, of {len(res)}")
    if not a.tests:
        os.makedirs(os.path.join(ROOT, "results", "phase0", a.config), exist_ok=True)
        with open(os.path.join(ROOT, "results", "phase0", a.config, "swtests.json"), "w") as f:
            json.dump(dict(config=a.config, march=march, max_cycles=MAX_CYCLES, passed=npass, failed=nfail,
                           not_applicable=napp, results=res), f, indent=1)
    sys.exit(1 if nfail else 0)


if __name__ == "__main__":
    main()
