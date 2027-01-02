"""Hazard3's source: the clone next to this repo (docs/setup.md), at the commit this version of ZeroHazard was tested with."""
import os
import subprocess
import sys

H3 = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "Hazard3"))
COMMIT = "51df3adc7872646f1539ed708f015e469d67f35b"


def check():
    """Stop without the clone; warn if it isn't the tested version."""
    if not os.path.exists(os.path.join(H3, "hdl", "hazard3_core.v")):
        sys.exit(f"Hazard3 not found in {H3}: see docs/setup.md")
    git = lambda *a: subprocess.run(["git", "-C", H3, *a], capture_output=True, text=True).stdout.strip()
    head = git("rev-parse", "HEAD")
    if head != COMMIT:
        print(f"WARNING: {H3} is at {head[:9] or 'an unknown commit'}, not the tested {COMMIT[:9]} (flow/hazard3.py)", file=sys.stderr)
    if git("status", "--porcelain", "--untracked-files=no"):
        print(f"WARNING: {H3} has uncommitted changes", file=sys.stderr)


if not os.environ.get("ZH_HAZARD3_CHECKED"):  # once, not again in every script this one starts
    check()
    os.environ["ZH_HAZARD3_CHECKED"] = "1"
