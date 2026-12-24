#!/usr/bin/env python3
"""Build the Verilator SoC model for each config and run the benchmark set.

  zh_sim_matrix.py [--configs a,b,...] [--iterations N] [--jobs J]

For each config: build soc/sim/build/<cfg>/Vzh_soc, build each program with the
config's -march (identical binaries for every variant of a base config), run
it, and save cycles/instret/CoreMark ticks to results/phase0/<cfg>/sim.json.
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

GCC = os.path.join(ROOT, "tools", "riscv", "bin", "riscv32-unknown-elf-gcc")


def sh(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{r.stdout[-3000:]}{r.stderr[-3000:]}")
    return r.stdout


def build_progs(base, iterations):
    march = gen_configs.MARCH[base]
    sh(["make", f"MARCH={march}", f"OUT=build/{base}"], cwd=os.path.join(ROOT, "sw", "hello"))
    sh(["make", f"MARCH={march}", f"ITERATIONS={iterations}", f"OUT=build/{base}_it{iterations}"],
       cwd=os.path.join(ROOT, "sw", "coremark"))
    return {
        "hello": os.path.join(ROOT, "sw", "hello", "build", base, "hello.hex"),
        "coremark": os.path.join(ROOT, "sw", "coremark", "build", f"{base}_it{iterations}", "coremark.hex"),
    }


def run_sim(cfg, hexfile):
    exe = os.path.join(ROOT, "soc", "sim", "build", cfg, "Vzh_soc")
    r = subprocess.run([exe, f"+bin={hexfile}"], capture_output=True, text=True, timeout=3600)
    m = re.search(r"exit code (-?\d+) after (\d+) cycles", r.stderr)
    return r.stdout, (int(m.group(1)) if m else None), (int(m.group(2)) if m else None)


def do_config(cfg, base, progs, iterations):
    sh(["make", f"CONFIG={cfg}"], cwd=os.path.join(ROOT, "soc", "sim"))
    res = {"config": cfg, "march": gen_configs.MARCH[base], "gcc": sh([GCC, "--version"]).splitlines()[0],
           "opt": "-O2", "programs": {}}
    out, code, cyc = run_sim(cfg, progs["hello"])
    h = dict(re.findall(r"^(result|mcycle|minstret)\s*([0-9a-f]{8})$", out, re.M))
    res["programs"]["hello"] = {
        "exit": code, "sim_cycles": cyc,
        "mcycle": int(h["mcycle"], 16) if "mcycle" in h else None,
        "minstret": int(h["minstret"], 16) if "minstret" in h else None,
        "pass": code == 0,
    }
    out, code, cyc = run_sim(cfg, progs["coremark"])
    ticks = re.search(r"Total ticks\s*:\s*(\d+)", out)
    crcs = dict(re.findall(r"(seedcrc|\[0\]crclist|\[0\]crcmatrix|\[0\]crcstate|\[0\]crcfinal)\s*:\s*(0x[0-9a-f]+)", out))
    ref = {"seedcrc": "0xe9f5", "[0]crclist": "0xe714", "[0]crcmatrix": "0x1fd7", "[0]crcstate": "0x8e3a"}
    t = int(ticks.group(1)) if ticks else None
    res["programs"]["coremark"] = {
        "iterations": iterations, "ticks": t, "sim_cycles": cyc, "exit": code, "crcs": crcs,
        "crc_ok": all(crcs.get(k) == v for k, v in ref.items()),
        "coremark_per_mhz": iterations * 1e6 / t if t else None,
    }
    d = os.path.join(ROOT, "results", "phase0", cfg)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "sim.json"), "w") as f:
        json.dump(res, f, indent=1)
    hp, cp = res["programs"]["hello"], res["programs"]["coremark"]
    return (f"{cfg:<15} hello {'PASS' if hp['pass'] else 'FAIL'} cyc={hp['mcycle']} ins={hp['minstret']}  "
            f"coremark crc={'OK' if cp['crc_ok'] else 'BAD'} ticks={cp['ticks']} "
            f"CM/MHz={cp['coremark_per_mhz'] and round(cp['coremark_per_mhz'], 3)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default="")
    ap.add_argument("--iterations", type=int, default=10)
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    variants = [(v, b) for v, b, _ in gen_configs.all_variants()]
    if a.configs:
        want = a.configs.split(",")
        variants = [(v, b) for v, b in variants if v in want]
    progs = {b: build_progs(b, a.iterations) for b in sorted({b for _, b in variants})}
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = [ex.submit(do_config, v, b, progs[b], a.iterations) for v, b in variants]
        for f in futs:
            try:
                print(f.result(), flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"FAILED: {e}", flush=True)


if __name__ == "__main__":
    main()
