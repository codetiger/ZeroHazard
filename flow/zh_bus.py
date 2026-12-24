#!/usr/bin/env python3
"""Check that a config's CPU keeps the AHB rules on both ports, for any legal bus timing.

  zh_bus.py CONFIG... [--depth 25] [-j N]

This is Hazard3's own bus_compliance_2port testbench (bounded model check from reset), with our
config's parameters. The bus may insert any number of wait states and errors, which neither the
SoC nor the benchmarks do. The main rule: a request that is waiting must not change or go away.
Writes results/phase0/CONFIG/bus.json; a failure leaves a trace in build/bus/CONFIG/tb.vcd. One assertion is added: see WITHDRAWN.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(__file__))
import zh_flow  # noqa: E402

FORMAL = os.path.join(zh_flow.H3, "test", "formal")
SMTBMC = os.path.join(zh_flow.OSS, "yosys-smtbmc")


# Hazard3's assertion that a waiting request is stable only applies while HTRANS isn't IDLE, so it
# misses a request that is withdrawn altogether.
WITHDRAWN = """
always @ (posedge clk) if (rst_n && $past(rst_n)) begin: zh_no_withdrawn_request
	if ($past(i_htrans[1] && !i_hready && !i_hresp)) assert(i_htrans[1]);
	if ($past(d_htrans[1] && !d_hready && !d_hresp)) assert(d_htrans[1]);
end
"""


def check(cfg, depth):
    out = os.path.join(zh_flow.BUILD, "bus", cfg)
    os.makedirs(out, exist_ok=True)
    tb = open(os.path.join(FORMAL, "bus_compliance_2port", "tb.v")).read()
    old = "hazard3_cpu_2port dut ("
    assert tb.count(old) == 1, "bus_compliance_2port/tb.v changed: review zh_bus.py"
    tb = tb.replace(old, f'`include "cfg_{cfg}.vh"\nhazard3_cpu_2port #(\n`include "hazard3_config_inst.vh"\n) dut (')
    assert tb.count("endmodule") == 1
    tb = tb.replace("endmodule", WITHDRAWN + "endmodule")
    open(os.path.join(out, "tb.v"), "w").write(tb)
    files = [os.path.join(out, "tb.v")] + zh_flow.cpu_files(cfg) + [
        os.path.join(FORMAL, "common", f + ".v")
        for f in ("ahbl_slave_assumptions", "ahbl_master_assertions", "sbus_assumptions")]
    ys = os.path.join(out, "prep.ys")
    with open(ys, "w") as f:
        f.write(f"read_verilog -formal -DHAZARD3_ASSERTIONS -I{zh_flow.H3HDL} -I{zh_flow.CFGDIR} {' '.join(files)}\n"
                f"prep -flatten -top tb\nasync2sync\ndffunmap\nwrite_smt2 -wires {out}/tb.smt2\n")
    zh_flow.run([zh_flow.YOSYS, "-q", "-s", ys], os.path.join(out, "prep.log"))
    env = dict(os.environ, PATH=zh_flow.OSS + ":" + os.environ["PATH"])
    t = time.time()
    r = subprocess.run([SMTBMC, "-s", "boolector", "--dump-vcd", os.path.join(out, "tb.vcd"), "-t", str(depth),
                        os.path.join(out, "tb.smt2")], capture_output=True, text=True, env=env)
    log = r.stdout + r.stderr
    open(os.path.join(out, "bmc.log"), "w").write(log)
    ok = r.returncode == 0 and "Status: PASSED" in log
    if not ok and "Assert failed" not in log:
        sys.exit(f"{cfg}: the check itself failed, see {out}/bmc.log\n{log[-800:]}")
    fails = sorted(set(re.findall(r"Assert failed in \S+ (\S+)", log)))
    res = {"config": cfg, "kind": "bus_compliance_2port", "versions": zh_flow.versions(cfg), "depth": depth,
           "result": "PASS" if ok else "FAIL", "failed_asserts": fails, "seconds": round(time.time() - t)}
    zh_flow.save(res, cfg, "bus.json")
    print(f"{cfg}: {res['result']} at depth {depth} ({res['seconds']} s)" + "".join("\n    " + x for x in fails), flush=True)
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config", nargs="+")
    ap.add_argument("--depth", type=int, default=25)
    ap.add_argument("-j", "--jobs", type=int, default=3)
    a = ap.parse_args()
    with ThreadPoolExecutor(a.jobs) as ex:
        sys.exit(0 if all(list(ex.map(lambda c: check(c, a.depth), a.config))) else 1)


if __name__ == "__main__":
    main()
