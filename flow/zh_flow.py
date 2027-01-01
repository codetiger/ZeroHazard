#!/usr/bin/env python3
"""ZeroHazard FPGA flow for the Tang Nano 20K (GW2AR-LV18QN88C8/I7).

Subcommands:
  area  CONFIG                 out-of-context core synthesis -> LUT/FF counts
  pnr   CONFIG [--seeds N]     SoC synth + nextpnr over N seeds -> Fmax median
  bitstream CONFIG --mhz F     SoC at PLL frequency F -> .fs bitstream
  area-seeds CONFIG [--seeds N]  core area over N shuffled netlists, default and relaxed mapping
  pnr CONFIG --netlist-seeds   as pnr, but every seed also gets its own shuffled netlist
  chipdb                       build the corrected-timing GW2A-18C chip database (see below)

Timing model: nextpnr's Gowin chip database gives every async CLEAR/PRESET pin a
combinational arc to Q, so its timing analysis chains the reset tree into the data paths
(reset-sync -> CLEAR -> Q -> ... -> D). Those paths only exist while reset is asserted;
every critical path nextpnr reported for the SoC went through them, which put the reported
Fmax 20-35% low. pnr and bitstream therefore use a chip database rebuilt from the same
nextpnr commit and Apicula with only those arcs removed (flow/nextpnr_patch/; the CLEAR/
PRESET recovery and removal checks stay). --stock-timing uses the shipped database.
The rebuilt database also gets the delay of the hardware multiplier (MULT36X36, 4.7 ns, from the same
Gowin data). Without it nextpnr doesn't time paths through the multiplier at all, so Fmax was too high
for configs with MUL_FAST. Results marked "noasyncq" are from before; designs without a multiplier are the same.

Netlist seeds: abc9's result depends on the order of its input netlist, so one synthesis
run can be 10% or more off the typical area for the same logic. A netlist seed gives all
wires and cells random names and re-sorts them just before LUT mapping; the logic is the same.
Compare designs by medians over seeds. The relaxed mapping (no delay pressure) varies far
less, so it is the check for "same logic?"; it is much slower on the FPGA, so it is
never a reported area.

Every result JSON records the tool versions, the Hazard3 commit and the seeds.
Uses the open flow (Yosys synth_gowin + nextpnr-himbaechel + Apicula).
"""
import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
H3 = os.path.join(ROOT, "third_party", "Hazard3")
H3HDL = os.path.join(H3, "hdl")
CFGDIR = os.path.join(ROOT, "soc", "configs", "generated")
RTL = os.path.join(ROOT, "soc", "rtl")
BOARD = os.path.join(ROOT, "soc", "board")
BUILD = os.path.join(ROOT, "build")
RESULTS = os.path.join(ROOT, "results", "phase0")

OSS = os.path.expanduser("~/oss-cad-suite/bin")
# Every tool comes from the one oss-cad-suite build, so Yosys's Gowin cell
# library matches nextpnr/Apicula. (Before 2026-12-16 a Homebrew Yosys on PATH
# was used by mistake: 0.71+post 5628c13 vs oss-cad-suite 0.71+77 11d972c.)
YOSYS = os.path.join(OSS, "yosys")
NEXTPNR = os.path.join(OSS, "nextpnr-himbaechel")
GOWIN_PACK = os.path.join(OSS, "gowin_pack")
GOWIN_PLL = os.path.join(OSS, "gowin_pll")

TIMING_MODEL = "noasyncq-mult"
CHIPDB_ZH = os.path.join(ROOT, "tools", "chipdb", f"chipdb-GW2A-18C-{TIMING_MODEL}.bin")
CHIPDB_PATCHES = [os.path.join(ROOT, "flow", "nextpnr_patch", f) for f in ("gowin_no_async_q_arc.diff", "gowin_mult36x36.diff")]
STOCK_TIMING = False

DEVICE = "GW2AR-LV18QN88C8/I7"
FAMILY = "GW2A-18C"
PLL_DEVICE = "GW2AR-18 C8/I7"
XTAL_MHZ = 27.0
BAUD = 115200

SOC_RTL = ["zh_soc.v", "zh_ram.v", "zh_io.v", "zh_uart.v", "zh_loader.v"]


def generated_core(config):
    """Path of a ZeroHazard-generated hazard3_core.v (gen/zh_gen.py), or None for a Hazard3 config."""
    if "_zh_" not in config:
        return None
    path = os.path.join(BUILD, "gen", config, "hazard3_core.v")
    if not os.path.exists(path):
        sys.exit(f"{path} missing: run gen/zh_gen.py build {config.split('_zh_')[1]}")
    return path


def generated_units_sha256(config):
    """Hashes of the other Hazard3 modules the generator replaces for this config."""
    core = generated_core(config) if config else None
    paths = [os.path.join(os.path.dirname(core), n) for n in ("hazard3_frontend.v", "hazard3_csr.v", "hazard3_irq_ctrl.v", "hazard3_pmp.v")] if core else []
    return {os.path.basename(q): sha256(q) for q in paths if os.path.exists(q)}


def cpu_files(config):
    """Hazard3's files, each replaced by the generated one of the same name if there is one."""
    core = generated_core(config)
    gen = os.path.dirname(core) if core else None
    with open(os.path.join(H3HDL, "hazard3.f")) as f:
        names = [l.split()[1] for l in f if l.startswith("file ")]
    return [os.path.join(gen if gen and os.path.exists(os.path.join(gen, n)) else H3HDL, n) for n in names]


# Debug Module + reset synchroniser used by the SoC (not part of the core).
DBG_FILES = [os.path.join(H3HDL, "debug", "dm", "hazard3_dm.v"),
             os.path.join(H3HDL, "debug", "cdc", "hazard3_reset_sync.v")]


def run(cmd, log, cwd=None):
    with open(log, "w") as f:
        r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=cwd)
    if r.returncode != 0:
        with open(log) as f:
            tail = f.readlines()[-30:]
        sys.exit(f"command failed ({' '.join(cmd[:2])}...), see {log}\n" + "".join(tail))


def versions(config=None):
    def out(cmd):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            return (r.stdout + r.stderr).strip().splitlines()[0]
        except Exception as e:  # noqa: BLE001
            return f"unavailable: {e}"
    h3 = subprocess.run(["git", "-C", H3, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    # Hazard3 is a submodule with our fixes committed. Record anything uncommitted, too.
    import hashlib
    diff = subprocess.run(["git", "-C", H3, "diff", "HEAD", "--", "hdl"], capture_output=True).stdout
    changed = subprocess.run(["git", "-C", H3, "diff", "--name-only", "HEAD", "--", "hdl"],
                             capture_output=True, text=True).stdout.split()
    return {
        "yosys": out([YOSYS, "-V"]),
        "nextpnr": out([NEXTPNR, "--version"]),
        "hazard3_commit": h3,
        "hazard3_hdl_changed": changed,
        "hazard3_hdl_diff_sha256": hashlib.sha256(diff).hexdigest() if diff else None,
        "generated_core_sha256": sha256(generated_core(config)) if config and generated_core(config) else None,
        "generated_units_sha256": generated_units_sha256(config),
        "device": DEVICE,
        "timing_model": "stock" if STOCK_TIMING else TIMING_MODEL,
        "chipdb_sha256": None if STOCK_TIMING else sha256(CHIPDB_ZH),
    }


def sha256(path):
    import hashlib
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def chipdb_args():
    if STOCK_TIMING:
        return []
    if not os.path.exists(CHIPDB_ZH):
        sys.exit(f"{CHIPDB_ZH} missing: run `zh_flow.py chipdb` (or pass --stock-timing)")
    return ["--chipdb", CHIPDB_ZH]


def cmd_chipdb(args):
    """Rebuild the corrected GW2A-18C chip database: clone nextpnr at the installed commit,
    regenerate the stock database and check it is byte-identical to the shipped one (same
    generator, same Apicula), then apply the patch and generate the corrected one."""
    src = os.path.join(ROOT, "tools", "src", "nextpnr")
    ver = subprocess.run([NEXTPNR, "--version"], capture_output=True, text=True)
    commit = re.search(r"-g([0-9a-f]{7,})", ver.stdout + ver.stderr).group(1)
    if not os.path.isdir(src):
        subprocess.run(["git", "clone", "-q", "--filter=blob:none",
                        "https://github.com/YosysHQ/nextpnr.git", src], check=True)
    subprocess.run(["git", "-C", src, "checkout", "-q", "-f", commit], check=True)
    bbasm = os.path.join(ROOT, "tools", "bin", "bbasm")
    if not os.path.exists(bbasm):
        os.makedirs(os.path.dirname(bbasm), exist_ok=True)
        subprocess.run(["c++", "-std=c++17", "-O2", os.path.join(src, "bba", "main.cc"),
                        "-I/opt/homebrew/include", "-L/opt/homebrew/lib", "-lboost_program_options",
                        "-o", bbasm], check=True)
    env = dict(os.environ, PATH=OSS + ":" + os.environ["PATH"])   # oss-cad-suite python (py3bin) + apycula
    gen = os.path.join(src, "himbaechel", "uarch", "gowin", "gowin_arch_gen.py")
    tmp = os.path.join(BUILD, "chipdb")
    os.makedirs(tmp, exist_ok=True)

    def build(name):
        bba = os.path.join(tmp, name + ".bba")
        subprocess.run([os.path.join(os.path.dirname(OSS), "py3bin", "python3"), gen, "-d", FAMILY, "-o", bba], env=env, check=True,
                       capture_output=True)
        subprocess.run([bbasm, "-l", bba, os.path.join(tmp, name + ".bin")], check=True)
        return os.path.join(tmp, name + ".bin")
    shipped = os.path.join(os.path.dirname(OSS), "share", "nextpnr", "himbaechel", "gowin", f"chipdb-{FAMILY}.bin")
    if sha256(build("stock")) != sha256(shipped):
        sys.exit("regenerated stock chip database differs from the shipped one: not patching")
    subprocess.run(["git", "-C", src, "apply", *CHIPDB_PATCHES], check=True)
    try:
        out = build(TIMING_MODEL)
    finally:
        subprocess.run(["git", "-C", src, "checkout", "-q", "--", "."], check=True)
    os.makedirs(os.path.dirname(CHIPDB_ZH), exist_ok=True)
    shutil.copy(out, CHIPDB_ZH)
    print(f"stock regenerated == shipped; wrote {CHIPDB_ZH} (sha256 {sha256(CHIPDB_ZH)[:16]})")


def read_verilog_cmd(config, extra_defs=()):
    defs = [f'-DZH_CONFIG="cfg_{config}.vh"', *extra_defs]
    incs = [f"-I{H3HDL}", f"-I{CFGDIR}"]
    return " ".join(["read_verilog", *defs, *incs])


# ----------------------------------------------------------------------------
# Area (out of context)

CELL_GROUPS = {
    "LUT": re.compile(r"^LUT[1-4]$"),
    "ALU": re.compile(r"^ALU$"),
    "MUXW": re.compile(r"^MUX2_LUT[5-8]$"),
    "FF": re.compile(r"^DFF\w*$"),
    "LUTRAM": re.compile(r"^RAM16\w*$"),
    "BSRAM": re.compile(r"^(SP|SDP|DP)\w*$"),
    "DSP": re.compile(r"^(MULT\w*|PADD\w*|ALU54D)$"),
}


def parse_stat_json(path):
    with open(path) as f:
        stat = json.load(f)
    design = stat.get("design", {})
    cells = design.get("num_cells_by_type", {})
    groups = {k: 0 for k in CELL_GROUPS}
    other = {}
    for cell, n in cells.items():
        for g, rx in CELL_GROUPS.items():
            if rx.match(cell):
                groups[g] += n
                break
        else:
            other[cell] = n
    # LUT-equivalent: each ALU occupies one LUT4 position; each RAM16SDP4
    # occupies a 4-LUT slice pair (4 LUT positions).
    groups["LUT_EQ"] = groups["LUT"] + groups["ALU"] + 4 * groups["LUTRAM"]
    groups["LUT_EQ_PLUS_FF"] = groups["LUT_EQ"] + groups["FF"]
    return {"groups": groups, "cells": cells, "other": other}


RELAXED_DELAY_PS = 100000

# Register optimization for the baseline comparison (--ff-opt), None by default.
#   dff:    abc9 -dff. Moves no registers here: most have an asynchronous reset, which abc9 can't take.
#   retime: ABC's retiming ("abc -dff -D 1") on the gates before mapping. The result is not checked for
#           equivalence, so use it for area and timing only.
FF_OPT = None


def synth_cmds(opts, final_opts="", seed=None, relaxed=False):
    """synth_gowin, optionally with the netlist shuffled (seed >= 1) before LUT mapping."""
    sy = f"synth_gowin {opts}"
    if seed is None:
        return f"{sy} {final_opts}\n"
    delay = f" -D {RELAXED_DELAY_PS}" if relaxed else ""
    dff = " -dff" if FF_OPT == "dff" else ""
    begin = f"{sy} -run begin:map_luts\n"
    if FF_OPT == "retime":
        begin = f"{sy} -run begin:map_ffs\nsimplemap\nabc -dff -D 1\n{sy} -run map_ffs:map_luts\n"
    # The map_luts step of synth_gowin, written out so that abc9 can take a delay target.
    return (begin +
            f"rename -scramble-name -seed {seed}\n"
            "sort\n"
            "read_verilog -icells -lib -specify +/abc9_model.v\n"
            f"abc9{dff} -maxlut 8 -W 500{delay}\n"
            "clean\n"
            f"{sy} {final_opts} -run map_cells:\n")


def area_one(config, seed, relaxed):
    out = os.path.join(BUILD, "area_seeds", config + ff_tag(), f"{'relaxed' if relaxed else 'default'}{seed}")
    os.makedirs(out, exist_ok=True)
    files = " ".join(cpu_files(config) + [os.path.join(RTL, "zh_cpu_ooc.v")])
    script = os.path.join(out, "area.ys")
    with open(script, "w") as f:
        f.write(f"{read_verilog_cmd(config)} {files}\n")
        f.write(synth_cmds("-family gw2a -top zh_cpu_ooc -noiopads", seed=seed, relaxed=relaxed))
        f.write(f"tee -q -o {out}/stat.json stat -json\n")
    run([YOSYS, "-q", "-l", os.path.join(out, "yosys.log"), "-s", script], os.path.join(out, "yosys.out"))
    return parse_stat_json(os.path.join(out, "stat.json"))["groups"]


def ff_tag():
    return f"_{FF_OPT}" if FF_OPT else ""


def cmd_area_seeds(args):
    global FF_OPT
    FF_OPT = args.ff_opt
    seeds = list(range(1, args.seeds + 1))
    jobs = [(relaxed, s) for relaxed in (False, True) for s in seeds]
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        groups = list(ex.map(lambda j: area_one(args.config, j[1], j[0]), jobs))
    res = {"config": args.config, "kind": "area_ooc_seeds", "versions": versions(args.config), "seeds": seeds,
           "relaxed_delay_ps": RELAXED_DELAY_PS, "ff_opt": FF_OPT}
    for relaxed, name in ((False, "default"), (True, "relaxed")):
        runs = [g for (r, _), g in zip(jobs, groups) if r == relaxed]
        v = [g["LUT_EQ_PLUS_FF"] for g in runs]
        res[name] = {"runs": runs, "median": statistics.median(v), "min": min(v), "max": max(v),
                     "stdev": statistics.stdev(v) if len(v) > 1 else 0.0}
        print(f"{args.config}{ff_tag()} {name}: LUT_EQ+FF median {res[name]['median']:.0f} "
              f"(min {min(v)}, max {max(v)}, sd {res[name]['stdev']:.0f}, n={len(v)})")
    save(res, args.config, f"area{ff_tag()}_seeds.json")


def cmd_area(args):
    out = os.path.join(BUILD, "area", args.config)
    os.makedirs(out, exist_ok=True)
    files = " ".join(cpu_files(args.config) + [os.path.join(RTL, "zh_cpu_ooc.v")])
    script = os.path.join(out, "area.ys")
    with open(script, "w") as f:
        f.write(f"{read_verilog_cmd(args.config)} {files}\n")
        f.write("synth_gowin -family gw2a -top zh_cpu_ooc -noiopads\n")
        f.write(f"tee -q -o {out}/stat.json stat -json\n")
        f.write(f"tee -q -o {out}/stat.txt stat\n")
    run([YOSYS, "-q", "-l", os.path.join(out, "yosys.log"), "-s", script],
        os.path.join(out, "yosys.out"))
    res = parse_stat_json(os.path.join(out, "stat.json"))
    res.update(config=args.config, kind="area_ooc", versions=versions(args.config))
    save(res, args.config, "area.json")
    g = res["groups"]
    print(f"{args.config}: LUT={g['LUT']} ALU={g['ALU']} LUTRAM={g['LUTRAM']} "
          f"FF={g['FF']} MUXW={g['MUXW']} BSRAM={g['BSRAM']} DSP={g['DSP']} "
          f"-> LUT_EQ+FF={g['LUT_EQ_PLUS_FF']}")


# ----------------------------------------------------------------------------
# PLL + SoC synthesis

def gen_pll(mhz, path):
    r = subprocess.run([GOWIN_PLL, "-d", PLL_DEVICE, "-i", str(XTAL_MHZ), "-o", str(mhz),
                        "-m", "zh_pll", "-f", path], capture_output=True, text=True)
    with open(path) as f:
        txt = f.read()
    m = re.search(r"Achieved output frequency:\s*([\d.]+)", txt)
    if not m:
        sys.exit(f"gowin_pll failed: {r.stdout}{r.stderr}")
    return float(m.group(1))


# RAM_DPB_RBW: zh_ram as explicit DPB blocks with port B in read-before-write mode
# (ZH_RAM_DPB_RBW). On for every open-flow SoC build since 2026-12-16: in normal and
# write-through modes the GW2A DPB corrupts the address its port last read when it
# then writes a different address (docs/bsram_fault.md). Cells, mapping and timing
# arcs are the same as the inferred RAM; only the port-B mode fuse differs.
RAM_DPB_RBW = True
# Superseded experiments from before the root cause was known (2026-12-16), kept so
# old build directories can be reproduced. Neither fixes the fault; see docs/bsram_fault.md.
#   REGFILE_BSRAM: Hazard3's register file in block RAM instead of LUT-RAM
#   RAM_NEGEDGE:   zh_ram captures its BSRAM inputs on the falling edge (ZH_RAM_NEGEDGE_IN)
REGFILE_BSRAM = False
RAM_NEGEDGE = False


def synth_soc(config, out, pll_mhz, netlist_seed=None):
    os.makedirs(out, exist_ok=True)
    f_sys = gen_pll(pll_mhz, os.path.join(out, "zh_pll.v"))
    cpb = round(f_sys * 1e6 / BAUD)
    files = [os.path.join(RTL, f) for f in SOC_RTL] + cpu_files(config) + DBG_FILES + [
        os.path.join(BOARD, "zh_top_tn20k.v"), os.path.join(out, "zh_pll.v")]
    script = os.path.join(out, "synth.ys")
    with open(script, "w") as f:
        defs = (["-DZH_RAM_DPB_RBW"] if RAM_DPB_RBW else []) + (["-DZH_RAM_NEGEDGE_IN"] if RAM_NEGEDGE else [])
        f.write(f"{read_verilog_cmd(config, defs)} {' '.join(files)}\n")
        f.write(f"chparam -set CLKS_PER_BIT {cpb} zh_top_tn20k\n")
        if REGFILE_BSRAM:
            f.write("hierarchy -top zh_top_tn20k\nproc\n")
            f.write('setattr -set ram_style "block" *regfile_1w2r*/m:*\n')
        f.write(synth_cmds("-family gw2a -top zh_top_tn20k", f"-json {out}/soc.json", seed=netlist_seed))
        f.write(f"tee -q -o {out}/stat.txt stat\n")
    run([YOSYS, "-q", "-l", os.path.join(out, "yosys.log"), "-s", script],
        os.path.join(out, "yosys.out"))
    return f_sys, cpb


def pnr_one(out, seed, freq, pack=False):
    sd = os.path.join(out, f"seed{seed}")
    os.makedirs(sd, exist_ok=True)
    cmd = [NEXTPNR, "--json", os.path.join(out, "soc.json"),
           "--write", os.path.join(sd, "pnr.json"),
           "--device", DEVICE, "--vopt", f"family={FAMILY}",
           "--vopt", f"cst={os.path.join(BOARD, 'tn20k.cst')}",
           "--freq", str(freq), "--seed", str(seed),
           "--report", os.path.join(sd, "report.json"), "--timing-allow-fail", *chipdb_args()]
    r = subprocess.run(cmd, capture_output=True, text=True)
    with open(os.path.join(sd, "nextpnr.log"), "w") as f:
        f.write(r.stdout + r.stderr)
    if r.returncode != 0 or not os.path.exists(os.path.join(sd, "report.json")):
        return {"seed": seed, "ok": False, "log": os.path.join(sd, "nextpnr.log")}
    with open(os.path.join(sd, "report.json")) as f:
        rep = json.load(f)
    fmax = {k: v.get("achieved") for k, v in rep.get("fmax", {}).items()}
    util = {k: v.get("used") for k, v in rep.get("utilization", {}).items()}
    res = {"seed": seed, "ok": True, "fmax": fmax, "utilization": util}
    if pack:
        fs = os.path.join(sd, "soc.fs")
        r2 = subprocess.run([GOWIN_PACK, "-d", FAMILY, "-o", fs, os.path.join(sd, "pnr.json")],
                            capture_output=True, text=True)
        res["bitstream"] = fs if r2.returncode == 0 else None
        if r2.returncode != 0:
            res["pack_error"] = r2.stderr[-2000:]
    return res


def sys_clock_fmax(res):
    """Fmax of the PLL-derived system clock (ignore the 27 MHz input clock)."""
    if not res.get("ok"):
        return None
    cands = {k: v for k, v in res["fmax"].items() if "27" not in k}
    if not cands:
        cands = res["fmax"]
    return min(cands.values()) if cands else None


def set_timing(args):
    global STOCK_TIMING
    STOCK_TIMING = args.stock_timing
    return "_stocktiming" if STOCK_TIMING else ""


def cmd_pnr(args):
    global FF_OPT
    FF_OPT = args.ff_opt
    if FF_OPT and not args.netlist_seeds:
        sys.exit("--ff-opt needs --netlist-seeds")
    sfx = set_timing(args) + ff_tag()
    out = os.path.join(BUILD, "pnr", args.config + sfx)
    seeds = list(range(1, args.seeds + 1))
    if args.netlist_seeds:
        sfx += "_seeds"
        out = os.path.join(BUILD, "pnr", args.config + sfx)

        def one(s):
            d = os.path.join(out, f"net{s}")
            f, _ = synth_soc(args.config, d, args.pll_mhz, netlist_seed=s)
            return f, pnr_one(d, s, args.freq)
        with ThreadPoolExecutor(max_workers=args.jobs) as ex:
            pairs = list(ex.map(one, seeds))
        f_sys, runs = pairs[0][0], [r for _, r in pairs]
    else:
        f_sys, cpb = synth_soc(args.config, out, args.pll_mhz)
        with ThreadPoolExecutor(max_workers=args.jobs) as ex:
            runs = list(ex.map(lambda s: pnr_one(out, s, args.freq), seeds))
    fm = [sys_clock_fmax(r) for r in runs]
    good = [x for x in fm if x]
    res = {
        "config": args.config, "kind": "pnr_soc", "versions": versions(args.config),
        "netlist_seeds": args.netlist_seeds, "ff_opt": FF_OPT, "constraint_mhz": args.freq, "pll_mhz": f_sys, "seeds": seeds, "runs": runs,
        "fmax_mhz": fm,
        "fmax_median": statistics.median(good) if good else None,
        "fmax_min": min(good) if good else None,
        "fmax_max": max(good) if good else None,
    }
    save(res, args.config, f"pnr{sfx}.json")
    print(f"{args.config}{ff_tag()}: Fmax median {res['fmax_median']:.2f} MHz "
          f"(min {res['fmax_min']:.2f}, max {res['fmax_max']:.2f}, n={len(good)}/{len(seeds)})"
          if good else f"{args.config}: all P&R runs failed, see {out}")
    if runs and runs[0].get("ok"):
        print("  utilization (seed 1):", {k: v for k, v in runs[0]["utilization"].items() if v})


def cmd_bitstream(args):
    global REGFILE_BSRAM, RAM_NEGEDGE, RAM_DPB_RBW
    REGFILE_BSRAM = args.regfile_bsram or args.board_safe
    RAM_NEGEDGE = args.board_safe
    RAM_DPB_RBW = not args.ram_wt
    tag = ("_safe" if args.board_safe else ("_rfbram" if REGFILE_BSRAM else "")) + ("_wt" if args.ram_wt else "")
    tag += set_timing(args)
    out = os.path.join(BUILD, "bit", f"{args.config}_{args.mhz}{tag}")
    old = os.path.join(out, "bitstream.json")
    if not STOCK_TIMING and os.path.exists(old) and "timing_model" not in json.load(open(old)).get("versions", {}):
        sys.exit(f"{out} holds a bitstream built before the timing-model change; move it first")
    f_sys, cpb = synth_soc(args.config, out, args.mhz)
    best = None
    for first in range(args.first_seed, args.first_seed + args.seeds, args.jobs):  # a few seeds at a time; the first one that meets the clock is used
        batch = range(first, min(first + args.jobs, args.first_seed + args.seeds))
        with ThreadPoolExecutor(args.jobs) as ex:
            fmax = list(ex.map(lambda s: sys_clock_fmax(pnr_one(out, s, f_sys, pack=False)), batch))
        for seed, fm in zip(batch, fmax):
            print(f"  seed {seed}: Fmax {fm}", flush=True)
        good = [s for s, fm in zip(batch, fmax) if fm and fm >= f_sys]
        if good:
            best = pnr_one(out, good[0], f_sys, pack=True)
            break
    if not best or not best.get("bitstream"):
        sys.exit(f"no seed met {f_sys:.3f} MHz")
    info = {"config": args.config, "board_safe": args.board_safe, "regfile_bsram": REGFILE_BSRAM,
            "ram_mode": "dpb_rbw" if RAM_DPB_RBW else "inferred_wt",
            "qualified": None, "pll_mhz": f_sys, "clks_per_bit": cpb, "baud": BAUD,
            "seed": best["seed"], "fmax_mhz": sys_clock_fmax(best),
            "bitstream": best["bitstream"], "versions": versions(args.config)}
    with open(os.path.join(out, "bitstream.json"), "w") as f:
        json.dump(info, f, indent=1)
    print(json.dumps(info, indent=1))


def save(res, config, name):
    d = os.path.join(RESULTS, config)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "w") as f:
        json.dump(res, f, indent=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("area"); a.add_argument("config"); a.set_defaults(fn=cmd_area)
    q = sub.add_parser("area-seeds"); q.add_argument("config")
    q.add_argument("--seeds", type=int, default=10)
    q.add_argument("--jobs", type=int, default=os.cpu_count())
    q.set_defaults(fn=cmd_area_seeds)
    p = sub.add_parser("pnr"); p.add_argument("config")
    p.add_argument("--seeds", type=int, default=10)
    p.add_argument("--freq", type=float, default=100.0, help="nextpnr target (MHz)")
    p.add_argument("--pll-mhz", type=float, default=50.0)
    p.add_argument("--jobs", type=int, default=os.cpu_count())
    p.add_argument("--netlist-seeds", action="store_true", help="give every seed its own shuffled netlist")
    p.set_defaults(fn=cmd_pnr)
    for x in (q, p):
        x.add_argument("--ff-opt", choices=["dff", "retime"], help="baseline comparison: register optimization")
    b = sub.add_parser("bitstream"); b.add_argument("config")
    b.add_argument("--jobs", type=int, default=1, help="seeds to place at the same time")
    b.add_argument("--first-seed", type=int, default=1)
    b.add_argument("--mhz", type=float, required=True)
    b.add_argument("--seeds", type=int, default=10)
    b.add_argument("--regfile-bsram", action="store_true", help="experiment: register file in block RAM")
    b.add_argument("--board-safe", action="store_true",
                   help="superseded experiment: register file in block RAM + falling-edge RAM inputs")
    b.add_argument("--ram-wt", action="store_true",
                   help="reproduce the fault: inferred write-through RAM instead of DPB read-before-write")
    b.set_defaults(fn=cmd_bitstream)
    for x in (p, b):
        x.add_argument("--stock-timing", action="store_true",
                       help="use the shipped chip database (CLEAR/PRESET->Q arcs, see module doc)")
    c = sub.add_parser("chipdb"); c.set_defaults(fn=cmd_chipdb)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
