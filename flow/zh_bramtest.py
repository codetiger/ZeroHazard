#!/usr/bin/env python3
"""Build and run the CPU-free BSRAM access-sequence tester (soc/bramtest).

  zh_bramtest.py build --flow open|gowin [--mhz 15] [--w 1] [--rm 0] [--wm 1] [--seed 1]
  zh_bramtest.py run BITSTREAM_DIR [--trials 1000000] [--set NAME] [--port P] [--no-program]

The tester drives NB DPB blocks (NB*W = 32 bits) with exact per-cycle sequences
and reports read errors and persistent corruption (see soc/bramtest/bt_core.v for
the command format). `run` loads the bitstream into SRAM (never flash), runs a named
set of configurations and writes results.json next to the bitstream.
"""
import argparse
import glob
import json
import os
import struct
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "flow"))
import zh_flow  # noqa: E402
import zh_board  # noqa: E402

BT = os.path.join(ROOT, "soc", "bramtest")
GOWIN_APP = "/Applications/GowinIDE.app/Contents/Resources/Gowin_EDA/IDE"


def build(a):
    tag = f"{a.flow}_w{a.w}_r{a.rm}_m{a.wm}_{a.mhz:g}" + (f"_s{a.seed}" if a.seed != 1 else "")
    out = os.path.join(ROOT, "build", "bramtest", tag)
    os.makedirs(out, exist_ok=True)
    f_sys = zh_flow.gen_pll(a.mhz, os.path.join(out, "zh_pll.v"))
    cpb = round(f_sys * 1e6 / zh_flow.BAUD)
    nb = 32 // a.w
    params = dict(CLKS_PER_BIT=cpb, W=a.w, NB=nb, RM=a.rm, WM=a.wm)
    rtl = [os.path.join(BT, "bt_core.v"), os.path.join(BT, "bt_top_tn20k.v"),
           os.path.join(zh_flow.RTL, "zh_uart.v"), os.path.join(out, "zh_pll.v")]
    cst = os.path.join(zh_flow.BOARD, "tn20k.cst")
    info = dict(flow=a.flow, pll_mhz=f_sys, params=params, seed=a.seed)
    if a.flow == "open":
        ys = os.path.join(out, "synth.ys")
        with open(ys, "w") as f:
            f.write(f"read_verilog {' '.join(rtl)}\n")
            f.write("chparam " + " ".join(f"-set {k} {v}" for k, v in params.items()) + " bt_top_tn20k\n")
            f.write(f"synth_gowin -family gw2a -top bt_top_tn20k -json {out}/bt.json\n")
            f.write(f"tee -q -o {out}/stat.txt stat\n")
        zh_flow.run([zh_flow.YOSYS, "-q", "-l", os.path.join(out, "yosys.log"), "-s", ys],
                    os.path.join(out, "yosys.out"))
        cmd = [zh_flow.NEXTPNR, "--json", os.path.join(out, "bt.json"), "--write", os.path.join(out, "pnr.json"),
               "--device", zh_flow.DEVICE, "--vopt", f"family={zh_flow.FAMILY}", "--vopt", f"cst={cst}",
               "--freq", str(a.mhz), "--seed", str(a.seed), "--report", os.path.join(out, "report.json")]
        zh_flow.run(cmd, os.path.join(out, "nextpnr.log"))
        fs = os.path.join(out, "bt.fs")
        zh_flow.run([zh_flow.GOWIN_PACK, "-d", zh_flow.FAMILY, "-o", fs, os.path.join(out, "pnr.json")],
                    os.path.join(out, "pack.log"))
        rep = json.load(open(os.path.join(out, "report.json")))
        info["fmax"] = {k: v.get("achieved") for k, v in rep.get("fmax", {}).items()}
    else:
        top = os.path.join(out, "bt_gowin_top.v")
        with open(top, "w") as f:
            f.write("module bt_gowin_top (input wire clk27, input wire uart_rx, output wire uart_tx,"
                    " output wire [5:0] led_n);\nbt_top_tn20k #(" +
                    ", ".join(f".{k}({v})" for k, v in params.items()) +
                    ") u (.clk27(clk27), .uart_rx(uart_rx), .uart_tx(uart_tx), .led_n(led_n));\nendmodule\n")
        sdc = os.path.join(out, "bt.sdc")
        with open(sdc, "w") as f:
            f.write("create_clock -name clk27 -period 37.037 -waveform {0 18.518} [get_ports {clk27}]\n")
        tcl = os.path.join(out, "build.tcl")
        with open(tcl, "w") as f:
            f.write(f"set_device -device_version C {zh_flow.DEVICE}\n")
            for x in rtl + [top]:
                f.write(f"add_file -type verilog {x}\n")
            f.write(f"add_file -type cst {cst}\nadd_file -type sdc {sdc}\n")
            f.write("set_option -top_module bt_gowin_top\nset_option -verilog_std v2001\n")
            f.write("set_option -output_base_name bt\nset_option -use_sspi_as_gpio 1\n"
                    "set_option -use_mspi_as_gpio 1\nrun all\n")
        lib = os.path.join(GOWIN_APP, "lib")
        r = subprocess.run([os.path.join(GOWIN_APP, "bin", "gw_sh"), tcl], capture_output=True, text=True,
                           cwd=out, env=dict(os.environ, DYLD_LIBRARY_PATH=lib, DYLD_FRAMEWORK_PATH=lib))
        open(os.path.join(out, "gw_sh.log"), "w").write(r.stdout + r.stderr)
        fs = os.path.join(out, "impl", "pnr", "bt.fs")
        if r.returncode != 0 or not os.path.exists(fs):
            sys.exit(f"gw_sh failed, see {out}/gw_sh.log")
    info["bitstream"] = fs
    json.dump(info, open(os.path.join(out, "build.json"), "w"), indent=1)
    print(json.dumps(info, indent=1))


# ----------------------------------------------------------------------------
# Configurations

def cfg(gap=0, rel=0, abusy=0, idlerd=0, wdata=0, wr1st=0, wra=0, null=0):
    return (gap | rel << 2 | abusy << 4 | idlerd << 5 | wdata << 6), (wr1st | wra << 1 | null << 2)


REL = ["rand", "1bit", "same", "near"]
WD = ["f(A)", "0", "1", "~f(B)"]


def name(c, c2):
    s = f"{'W>R' if c2 & 1 else 'R>W'} gap{c & 3} {REL[(c >> 2) & 3]:4s} wd={WD[c >> 6]:5s}"
    s += " idle=" + ("rd0" if c & 32 else "ce0") + (" portA" if c & 16 else "") + (" wr@A" if c2 & 2 else "")
    return "null trials" + (" portA" if c & 16 else "") if c2 & 4 else s


SETS = {
    # The SoC's failing case and its neighbours.
    "core": [cfg(gap=g, rel=r, idlerd=i, abusy=b) for g in (0, 1) for r in (0, 1, 3) for i in (0, 1) for b in (0, 1)]
            + [cfg(gap=0, rel=1, wdata=w) for w in (1, 2, 3)]
            + [cfg(gap=0, rel=1, wr1st=1), cfg(gap=0, rel=0, wr1st=1), cfg(gap=0, rel=2, wr1st=1)]
            + [cfg(gap=0, rel=1, wra=1), cfg(gap=0, rel=0, wra=1)],
    # Mechanism study: baseline, read/write order and gaps, data, address distance.
    "study": [cfg(null=1), cfg(null=1, abusy=1),
              cfg(gap=0, rel=1), cfg(gap=0, rel=1, wdata=1), cfg(gap=0, rel=1, wdata=2),
              cfg(gap=0, rel=3), cfg(gap=0, rel=0), cfg(gap=0, rel=2),
              cfg(gap=1, rel=1), cfg(gap=2, rel=1), cfg(gap=3, rel=1),
              cfg(gap=1, rel=1, idlerd=1), cfg(gap=0, rel=1, wr1st=1), cfg(gap=1, rel=1, wr1st=1),
              cfg(gap=0, rel=1, wra=1), cfg(gap=0, rel=1, abusy=1)],
    "quick": [cfg(gap=0, rel=1), cfg(gap=1, rel=1), cfg(gap=0, rel=0), cfg(gap=0, rel=1, idlerd=1, abusy=1)],
}


def run(a):
    d = a.dir if os.path.isdir(a.dir) else os.path.dirname(a.dir)
    info = json.load(open(os.path.join(d, "build.json")))
    if not a.no_program:
        r = subprocess.run([zh_board.OPENFPGALOADER, "-b", "tangnano20k", info["bitstream"]],
                           capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(r.stdout + r.stderr)
        time.sleep(0.5)
    import serial
    ports = [a.port] if a.port else sorted(glob.glob("/dev/cu.usbserial-*"))
    s = None
    for p in ports:
        try:
            t = serial.Serial(p, zh_board.BAUD, timeout=0.5)
        except serial.SerialException:
            continue
        t.reset_input_buffer()
        t.write(b"P")
        if t.read(1) == b"K":
            s = t
            break
        t.close()
    if s is None:
        sys.exit(f"no bramtest answered on {ports}")
    hz = info["pll_mhz"] * 1e6
    rows = []
    print(f"# {d}  {info['params']}  {info['pll_mhz']} MHz  trials={a.trials}")
    print(f"{'configuration':52s} {'trials':>8s} {'rd_err':>7s} {'1->0':>6s} {'0->1':>6s} {'blocks':>10s} {'verify':>6s} {'corrupt':>7s} {'cblocks':>10s}")
    for c, c2 in SETS[a.set]:
        s.reset_input_buffer()
        s.write(bytes([ord("T"), c, c2, 0]) + struct.pack("<I", a.trials))
        s.timeout = a.trials * 40 / hz + 10
        rep = s.read(181)
        if len(rep) != 181 or rep[0:1] != b"D":
            sys.exit(f"bad reply {rep!r} for {name(c, c2)}")
        w = struct.unpack("<45I", rep[1:])

        def log(k, nmax):
            ents = []
            for e in range(4):
                ab, got, exp = w[9 + 12 * k + 3 * e: 12 + 12 * k + 3 * e]
                if got == exp:
                    continue
                ents.append(dict(a=ab >> 16, b=ab & 0xffff, got=got, exp=exp))
            return ents[:nmax]
        row = dict(cfg=c, cfg2=c2, name=name(c, c2), trials=w[0], rd_err=w[1], b10=w[2], b01=w[3],
                   rd_blocks=w[4], corrupt=w[5], c_blocks=w[6], verify_err=w[8],
                   rd_log=log(0, min(4, w[1])), verify_log=log(1, min(4, w[8])), scan_log=log(2, min(4, w[5])))
        rows.append(row)
        print(f"{row['name']:52s} {w[0]:8d} {w[1]:7d} {w[2]:6d} {w[3]:6d} {w[4]:010x} {w[8]:6d} {w[5]:7d} {w[6]:010x}", flush=True)
        if a.verbose:
            for k in ("rd_log", "verify_log"):
                for e in row[k]:
                    x = e["got"] ^ e["exp"]
                    print(f"    {k[:6]} A={e['a']:04x} B={e['b']:04x} A^B={e['a'] ^ e['b']:04x} got={e['got']:08x}"
                          f" exp={e['exp']:08x} xor={x:08x}")
            for e in row["scan_log"]:
                print(f"    scan   addr={e['b']:04x} got={e['got']:08x} exp={e['exp']:08x} xor={e['got'] ^ e['exp']:08x}")
    res = dict(build=info, trials=a.trials, set=a.set, rows=rows, time=time.strftime("%Y-%m-%d %H:%M:%S"))
    out = os.path.join(d, f"results_{a.set}.json")
    json.dump(res, open(out, "w"), indent=1)
    print(f"# wrote {os.path.relpath(out, ROOT)}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--flow", choices=["open", "gowin"], required=True)
    b.add_argument("--mhz", type=float, default=15.0)
    b.add_argument("--w", type=int, default=1, choices=[1, 8, 16])
    b.add_argument("--rm", type=int, default=0, choices=[0, 1])
    b.add_argument("--wm", type=int, default=1, choices=[0, 1, 2])
    b.add_argument("--seed", type=int, default=1)
    r = sub.add_parser("run")
    r.add_argument("dir")
    r.add_argument("--trials", type=int, default=1000000)
    r.add_argument("--set", default="core", choices=sorted(SETS))
    r.add_argument("--port")
    r.add_argument("--no-program", action="store_true")
    r.add_argument("-v", "--verbose", action="store_true", help="print the event logs")
    a = ap.parse_args()
    build(a) if a.cmd == "build" else run(a)


if __name__ == "__main__":
    main()
