#!/usr/bin/env python3
"""Long CoreMark run (at least 10 s of board time, as CoreMark's run rules require).

  zh_coremark.py BITSTREAM_DIR [--iterations N] [--no-sim]

Builds the benchmark set's CoreMark (same sources, flags and harness) with ITERATIONS=N into
build/coremark_long/<base> (the frozen set in sw/bench/build is untouched), runs it on the
board with the given qualified bitstream and on the Verilator model, and reports:
CoreMark's own validation line, the cycle count (board and simulation must match exactly),
CoreMark/MHz = iterations * 1e6 / cycles, and the board runtime = cycles / PLL clock.
CoreMark's printed "Total time" assumes a 1 MHz tick and is not used.
Results: results/phase0/<config>/coremark_long.json.
"""
import argparse
import copy
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import zh_bench  # noqa: E402
import zh_board  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bitstream")
    ap.add_argument("--iterations", type=int, default=0, help="default: enough for 12 s at the PLL clock")
    ap.add_argument("--no-sim", action="store_true")
    ap.add_argument("--port")
    a = ap.parse_args()
    info = json.load(open(os.path.join(a.bitstream, "bitstream.json")))
    if not info.get("qualified"):
        sys.exit("bitstream is not qualified (zh_bench.py qualify)")
    cfg, mhz = info["config"], info["pll_mhz"]
    base = cfg.split("_")[0]
    sim10 = json.load(open(os.path.join(ROOT, "results", "phase0", cfg, "bench.json")))["programs"]["coremark.coremark"]
    per_iter = sim10["cycles"] / 10
    n = a.iterations or int(12 * mhz * 1e6 / per_iter) + 1
    b = copy.deepcopy(next(x for x in zh_bench.select("^coremark\\.coremark$")))
    b["defs"] = [d for d in b["defs"] if not d.startswith("ITERATIONS=")] + [f"ITERATIONS={n}"]
    zh_bench.BUILD = os.path.join(ROOT, "build", "coremark_long")
    r = zh_bench.build_one(base, b)
    if not r["ok"]:
        sys.exit(f"build failed: {r}")
    d = zh_bench.bdir(base, b)
    print(f"{cfg} @ {mhz} MHz: CoreMark ITERATIONS={n} (~{n * per_iter / mhz / 1e6:.1f} s expected)", flush=True)

    res = dict(config=cfg, pll_mhz=mhz, iterations=n, bitstream=info["bitstream"])
    p = subprocess.run([zh_board.OPENFPGALOADER, "-b", "tangnano20k", info["bitstream"]], capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"programming failed: {p.stderr[-500:]}")
    s = zh_board.find_port(a.port)
    out, code, _ = zh_board.run_prog(s, open(os.path.join(d, "prog.bin"), "rb").read(), timeout=n * per_iter / mhz / 1e6 * 2 + 60)
    text = out.decode(errors="replace")
    open(os.path.join(d, "board.log"), "w").write(text)
    brd = zh_bench.parse(text)
    res["board"] = dict(exit=code, validated="Correct operation validated" in text, **(brd or {}))
    print(text.strip())
    if not a.no_sim:
        exe = os.path.join(ROOT, "soc", "sim", "build", cfg, "Vzh_soc")
        subprocess.run(["make", "-s", f"CONFIG={cfg}"], cwd=os.path.join(ROOT, "soc", "sim"), check=True)
        sp = subprocess.run([exe, f"+bin={d}/prog.hex", f"+cycles={int(n * per_iter * 1.2) + 10_000_000}"],
                            capture_output=True, text=True)
        sim = zh_bench.parse(sp.stdout)
        res["sim"] = sim
        res["cycles_match"] = bool(brd and sim and brd["cycles"] == sim["cycles"])
    if brd:
        res["coremark_per_mhz"] = n * 1e6 / brd["cycles"]
        res["board_seconds"] = brd["cycles"] / (mhz * 1e6)
        res["coremark_at_clock"] = res["coremark_per_mhz"] * mhz
    print(json.dumps({k: v for k, v in res.items() if k not in ("board", "sim")}, indent=1))
    json.dump(res, open(os.path.join(ROOT, "results", "phase0", cfg, "coremark_long.json"), "w"), indent=1)
    ok = brd and code == 0 and res["board"]["validated"] and res.get("cycles_match", True) and res["board_seconds"] >= 10
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
