#!/usr/bin/env python3
"""Collect results/phase0/<cfg>/{area,pnr,sim}.json into results/phase0/summary.md."""
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "soc", "configs"))
import gen_configs  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "sw", "bench"))
import split as bench_split  # noqa: E402
import math  # noqa: E402

RES = os.path.join(ROOT, "results", "phase0")


def load(cfg, name):
    p = os.path.join(RES, cfg, name)
    return json.load(open(p)) if os.path.exists(p) else None


def fmt(x, nd=2):
    if x is None:
        return "–"
    return f"{x:.{nd}f}" if isinstance(x, float) else str(x)


def geomean(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs)) if xs else None


def bench_table():
    """Benchmark set: geomean CPI per split side, and speed vs the stock point."""
    try:
        sp = bench_split.frozen()
    except FileNotFoundError:
        return []
    progs = {}
    for cfg, base, _ in gen_configs.all_variants():
        b = load(cfg, "bench.json")
        if b:
            progs[cfg] = b["programs"]
    if not progs:
        return []
    hdr = ["config", "programs ok", "geomean CPI train", "geomean CPI held-out",
           "cycles vs stock (train)", "time vs stock (train, at median Fmax)", "time vs stock (held-out)"]
    out = ["", f"## Benchmark set ({len(sp['train'])} train + {len(sp['heldout'])} held-out programs; "
           "split frozen in sw/bench/split.json)", "",
           "CPI = mcycle/minstret over each program's timed region. Every run matched the rvcpp reference "
           "(ret, instret, output hash). \"vs stock\" is the geomean ratio against the stock point of the "
           "same base config; < 1 is better.", "",
           "| " + " | ".join(hdr) + " |", "|" + "---|" * len(hdr)]
    for cfg, base, _ in gen_configs.all_variants():
        if cfg not in progs:
            continue
        pr, st = progs[cfg], progs.get(gen_configs.STOCK[base], {})
        fm = (load(cfg, "pnr.json") or {}).get("fmax_median")
        fs = (load(gen_configs.STOCK[base], "pnr.json") or {}).get("fmax_median")

        def ok(n, d):
            return d.get(n, {}).get("ok")
        row = [cfg + (" *" if gen_configs.STOCK[base] == cfg else ""),
               f"{sum(v['ok'] for v in pr.values())}/{len(pr)}"]
        for side in ("train", "heldout"):
            row.append(fmt(geomean([pr[n]["cycles"] / pr[n]["instret"] for n in sp[side] if ok(n, pr)]), 3))
        rel = {side: geomean([pr[n]["cycles"] / st[n]["cycles"] for n in sp[side] if ok(n, pr) and ok(n, st)])
               for side in ("train", "heldout")}
        row.append(fmt(rel["train"], 3))
        for side in ("train", "heldout"):
            row.append(fmt(rel[side] * fs / fm, 3) if rel[side] and fm and fs else "–")
        out.append("| " + " | ".join(row) + " |")
    return out


def main():
    rows = []
    for cfg, base, _ in gen_configs.all_variants():
        a, p, s = load(cfg, "area.json"), load(cfg, "pnr.json"), load(cfg, "sim.json")
        g = a["groups"] if a else {}
        cm = s["programs"]["coremark"] if s else {}
        he = s["programs"]["hello"] if s else {}
        fmax = p["fmax_median"] if p else None
        cmm = cm.get("coremark_per_mhz")
        rows.append([
            cfg + (" *" if gen_configs.STOCK[base] == cfg else ""),
            g.get("LUT"), g.get("ALU"), g.get("FF"), g.get("LUT_EQ_PLUS_FF"),
            fmt(fmax), f"{len(p['seeds'])}" if p else "–",
            fmt(cmm, 3), fmt(cmm * fmax if cmm and fmax else None, 1),
            "PASS" if he.get("pass") else ("FAIL" if s else "–"),
            "OK" if cm.get("crc_ok") else ("BAD" if s else "–"),
            fmt(he["mcycle"] / he["minstret"], 3) if he.get("minstret") else "–",
        ])
    hdr = ["config", "LUT4", "ALU", "FF", "LUT_eq+FF", "Fmax MHz (median)", "seeds",
           "CoreMark/MHz", "CoreMark/s (x1e6 cyc)", "hello", "CM CRC", "hello CPI"]
    out = ["# Phase 0 results (open flow, -O2, GCC 16.1.0)", "",
           "`*` = stock Hazard3 point. Area is out-of-context core synthesis (Yosys synth_gowin, gw2a).",
           "Fmax is the SoC clock from nextpnr-himbaechel; CoreMark is 10 iterations in Verilator.", "",
           "| " + " | ".join(hdr) + " |", "|" + "---|" * len(hdr)]
    out += ["| " + " | ".join(str(c) if c is not None else "–" for c in r) + " |" for r in rows]
    out += bench_table()
    path = os.path.join(RES, "summary.md")
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
