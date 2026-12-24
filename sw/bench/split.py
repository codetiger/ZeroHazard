"""Train / held-out split of the benchmark set. FROZEN 2026-12-16 in split.json.

Rules:
  * The unit of the split is the algorithm family (benchmarks.FAMILY), so the
    same algorithm never appears on both sides, even when it comes from a
    different suite.
  * CoreMark and Dhrystone are always held out: they are the numbers people
    quote, so the tuner must never see them.
  * Every other family is held out when sha256("zh-split-v1:" + family) mod 100
    < 30, a fixed rule that nobody picks by hand.
  * If that leaves a suite with nothing held out, the family of that suite with
    the lowest hash is held out too, so every suite is represented on both sides.
  * Only programs that build and run on every base config (min, mcu, full) are
    used, so every config is scored on the same programs.

  python3 sw/bench/split.py            print the proposal
  python3 sw/bench/split.py --write    write sw/bench/split.json
"""
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import benchmarks  # noqa: E402

RESULTS = os.path.join(HERE, "..", "..", "results", "phase0", "bench")
ALWAYS_HELD = {"coremark", "dhrystone"}
SALT = "zh-split-v1:"
HELD_PCT = 30


def fhash(family):
    return int(hashlib.sha256((SALT + family).encode()).hexdigest(), 16) % 100


def held_families(bs):
    fams = {b["family"] for b in bs}
    held = {f for f in fams if f in ALWAYS_HELD or fhash(f) < HELD_PCT}
    for suite in sorted({b["suite"] for b in bs}):
        sf = {b["family"] for b in bs if b["suite"] == suite}
        if not sf & held:
            held.add(min(sf, key=fhash))
    return held


def runs_everywhere():
    ok = None
    for base in ("min", "mcu", "full"):
        with open(os.path.join(RESULTS, f"{base}_ref.json")) as f:
            r = {n for n, v in json.load(f).items() if v.get("ok")}
        ok = r if ok is None else ok & r
    return ok


def frozen():
    """The agreed split. Use this, not split(), for scoring."""
    with open(os.path.join(HERE, "split.json")) as f:
        return json.load(f)


def split():
    ok = runs_everywhere()
    out = {"train": [], "heldout": [], "dropped": []}
    bs = [b for b in benchmarks.all_benchmarks() if b["name"] in ok]
    held = held_families(bs)
    for b in benchmarks.all_benchmarks():
        if b["name"] not in ok:
            out["dropped"].append(b["name"])
        else:
            out["heldout" if b["family"] in held else "train"].append(b["name"])
    return out


def main():
    s = split()
    fam = {b["name"]: b["family"] for b in benchmarks.all_benchmarks()}
    suite = {b["name"]: b["suite"] for b in benchmarks.all_benchmarks()}
    with open(os.path.join(RESULTS, "full_ref.json")) as f:
        ins = {n: v.get("instret", 0) for n, v in json.load(f).items()}
    for side in ("train", "heldout"):
        names = s[side]
        fams = sorted({fam[n] for n in names})
        print(f"== {side}: {len(names)} programs, {len(fams)} families, "
              f"{sum(ins[n] for n in names) / 1e6:.1f} M instructions (full)")
        print("   by suite:", dict(Counter(suite[n] for n in names)))
        by = defaultdict(list)
        for n in names:
            by[fam[n]].append(n)
        for k in fams:
            print(f"   {k:<16} {' '.join(by[k])}")
    print("== dropped (do not run on every base):", " ".join(s["dropped"]))
    if "--write" in sys.argv:
        with open(os.path.join(HERE, "split.json"), "w") as f:
            json.dump(dict(rule=f"{SALT} sha256 mod 100 < {HELD_PCT}; always held: {sorted(ALWAYS_HELD)}",
                           **s), f, indent=1)
        print("wrote split.json")


if __name__ == "__main__":
    main()
