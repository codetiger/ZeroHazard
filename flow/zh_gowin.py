#!/usr/bin/env python3
"""Vendor flow: build the ZeroHazard SoC with Gowin EDA (gw_sh).

  zh_gowin.py CONFIG --mhz F [--board-safe] [--docker [--image zh-gowin:1.9.11.03]]

Default backend: the native macOS Gowin IDE in /Applications (GowinIDE.app,
Education v1.9.11.03, arm64). Its gw_sh needs DYLD_LIBRARY_PATH set to the bundle's
lib folder, as the app's own launcher does. --docker uses the Linux build instead
(tools/gowin/Dockerfile).

Uses the same RTL, the same PLL module (from gowin_pll) and the same pin
constraints as the open flow. Output: build/gowin/<CONFIG>_<F>[_safe]/ with the
Gowin project, impl/pnr/*.fs and the timing report, and gowin.json with the
Fmax that Gowin's timing analyser reports. Board bitstreams built here must
still pass `zh_bench.py qualify`.

"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "flow"))
import zh_flow  # noqa: E402

GOWIN_APP = "/Applications/GowinIDE.app/Contents/Resources/Gowin_EDA/IDE"
DEVICE = "GW2AR-LV18QN88C8/I7"
DEVICE_VERSION = "C"


def rel(p):
    return os.path.relpath(p, ROOT)


def gowin_version():
    p = os.path.join(GOWIN_APP, "..", "..", "..", "Info.plist")
    try:
        import plistlib
        with open(os.path.normpath(p), "rb") as f:
            return plistlib.load(f).get("CFBundleShortVersionString")
    except Exception:  # noqa: BLE001
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("config")
    ap.add_argument("--mhz", type=float, required=True)
    ap.add_argument("--board-safe", action="store_true",
                    help="falling-edge RAM inputs (the register file stays as Gowin maps it)")
    ap.add_argument("--docker", action="store_true", help="use the Linux build in Docker")
    ap.add_argument("--image", default="zh-gowin:1.9.11.03")
    a = ap.parse_args()
    # Paths as gw_sh sees them: /work/... in Docker, absolute on macOS.
    P = (lambda x: f"/work/{rel(x)}") if a.docker else os.path.abspath

    out = os.path.join(ROOT, "build", "gowin", f"{a.config}_{a.mhz}" + ("_safe" if a.board_safe else ""))
    os.makedirs(out, exist_ok=True)
    f_sys = zh_flow.gen_pll(a.mhz, os.path.join(out, "zh_pll.v"))
    cpb = round(f_sys * 1e6 / zh_flow.BAUD)

    # Gowin's synthesis has no command-line defines, so the macros go in a header file
    # compiled first, in the same compilation unit.
    defs = os.path.join(out, "zh_defines.v")
    with open(defs, "w") as f:
        f.write(f'`define ZH_CONFIG "cfg_{a.config}.vh"\n')
        if a.board_safe:
            f.write("`define ZH_RAM_NEGEDGE_IN\n")
    # CLKS_PER_BIT is a parameter of the top, so it's set with a tiny wrapper.
    top = os.path.join(out, "zh_gowin_top.v")
    with open(top, "w") as f:
        f.write("module zh_gowin_top (input wire clk27, input wire uart_rx, output wire uart_tx,"
                " output wire [5:0] led_n);\n"
                f"zh_top_tn20k #(.CLKS_PER_BIT({cpb})) u (.clk27(clk27), .uart_rx(uart_rx),"
                " .uart_tx(uart_tx), .led_n(led_n));\nendmodule\n")
    sdc = os.path.join(out, "zh.sdc")
    with open(sdc, "w") as f:
        f.write("create_clock -name clk27 -period 37.037 -waveform {0 18.518} [get_ports {clk27}]\n")
        # The PLL output clock is derived automatically by Gowin's timing analyser from the
        # rPLL parameters. If it isn't, add create_generated_clock here on u/pll/pll/CLKOUT.

    files = ([defs] + [os.path.join(zh_flow.RTL, x) for x in zh_flow.SOC_RTL] + zh_flow.cpu_files(a.config)
             + zh_flow.DBG_FILES + [os.path.join(zh_flow.BOARD, "zh_top_tn20k.v"),
                                    os.path.join(out, "zh_pll.v"), top])
    tcl = os.path.join(out, "build.tcl")
    with open(tcl, "w") as f:
        f.write(f"set_device -device_version {DEVICE_VERSION} {DEVICE}\n")
        for x in files:
            f.write(f"add_file -type verilog {P(x)}\n")
        f.write(f"add_file -type cst {P(os.path.join(zh_flow.BOARD, 'tn20k.cst'))}\n")
        f.write(f"add_file -type sdc {P(sdc)}\n")
        f.write("set_option -top_module zh_gowin_top\n")
        f.write("set_option -verilog_std v2001\n")
        f.write(f"set_option -include_path {{{P(zh_flow.H3HDL)};{P(zh_flow.CFGDIR)}}}\n")
        f.write(f"set_option -output_base_name zh\n")
        f.write("set_option -use_sspi_as_gpio 1\nset_option -use_mspi_as_gpio 1\n")
        f.write("set_option -timing_driven 1\n")
        f.write("run all\n")
    if a.docker:
        cmd = ["docker", "run", "--rm", "--platform", "linux/amd64", "-v", f"{ROOT}:/work",
               "-w", f"/work/{rel(out)}", a.image, "gw_sh", f"/work/{rel(tcl)}"]
        env = None
    else:
        cmd = [os.path.join(GOWIN_APP, "bin", "gw_sh"), tcl]
        lib = os.path.join(GOWIN_APP, "lib")
        env = dict(os.environ, DYLD_LIBRARY_PATH=lib, DYLD_FRAMEWORK_PATH=lib)
    print(" ".join(cmd), flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=out, env=env)
    with open(os.path.join(out, "gw_sh.log"), "w") as f:
        f.write(r.stdout + r.stderr)
    if r.returncode != 0:
        sys.exit(f"gw_sh failed, see {out}/gw_sh.log")

    fs = glob.glob(os.path.join(out, "impl", "pnr", "*.fs"))
    tr = glob.glob(os.path.join(out, "impl", "pnr", "*.tr.html")) + glob.glob(os.path.join(out, "impl", "pnr", "*.tr"))
    fmax, hold_viol, setup_viol = None, None, None
    for t in glob.glob(os.path.join(out, "impl", "pnr", "*_tr_content.html")):
        import html as _html
        txt = _html.unescape(re.sub(r"<[^>]+>", " ", open(t, errors="replace").read()))
        txt = re.sub(r"\s+", " ", txt)
        m = re.search(r"pll\S*/CLKOUT\.default_gen_clk [0-9.]+\(MHz\) ([0-9.]+)\(MHz\)", txt)
        fmax = float(m.group(1)) if m else None
        m = re.search(r"Numbers of Setup Violated Endpoints (\d+)", txt)
        setup_viol = int(m.group(1)) if m else None
        m = re.search(r"Numbers of Hold Violated Endpoints (\d+)", txt)
        hold_viol = int(m.group(1)) if m else None
    util = {}
    rpt = os.path.join(out, "impl", "pnr", "zh.rpt.txt")
    if os.path.exists(rpt):
        r_ = open(rpt, errors="replace").read()
        m = re.search(r"<Tool Version>:\s*(.+)", r_)
        if m:
            util["tool_version"] = m.group(1).strip()
        m = re.search(r"--LUT,ALU,ROM16\s*\|\s*(\d+)\((\d+) LUT, (\d+) ALU", r_)
        if m:
            util.update(LUT=int(m.group(2)), ALU=int(m.group(3)))
        for k, rx in (("FF", r"Logic Register as FF\s*\|\s*(\d+)/"), ("BSRAM", r"BSRAM\s*\|\s*(\d+)/"),
                      ("DSP", r"DSP\s*\|\s*(\d+)/"), ("SSRAM", r"SSRAM\(RAM16\)\s*\|\s*(\d+)")):
            m = re.search(rx, r_)
            if m:
                util[k] = int(m.group(1))
    info = {"config": a.config, "flow": "gowin", "board_safe": a.board_safe, "qualified": None,
            "pll_mhz": f_sys, "clks_per_bit": cpb, "baud": zh_flow.BAUD,
            "fmax_mhz": fmax, "setup_violations": setup_viol, "hold_violations": hold_viol,
            "utilization": util, "bitstream": fs[0] if fs else None,
            "gowin": (a.image if a.docker else "macOS GowinIDE") + " " + str(util.pop("tool_version", ""))}
    with open(os.path.join(out, "bitstream.json"), "w") as f:
        json.dump(info, f, indent=1)
    print(json.dumps(info, indent=1))


if __name__ == "__main__":
    main()
