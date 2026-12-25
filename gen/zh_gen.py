#!/usr/bin/env python3
"""ZeroHazard generator: pipeline description -> Hazard3-compatible core.

  zh_gen.py build  NAME...   write the core and its config header
  zh_gen.py equiv  NAME...   prove a core cycle-equivalent to stock Hazard3 (Yosys equiv_*)
  zh_gen.py list             describe every pipeline in gen/pipelines/

NAME is a file in gen/pipelines/ without .json. A generated core is a config of its own,
<base>_zh_<NAME>, so every flow script takes it like a Hazard3 config:
  build/gen/<config>/hazard3_core.v           replaces hazard3_core.v (same ports and parameters)
  build/gen/<config>/hazard3_rvfi_monitor.vh  only with jumps from M: matching RVFI monitor
  soc/configs/generated/cfg_<config>.vh       CPU parameters
Hazard3's other modules are used unchanged.

Pipeline description (JSON):
  base            feature set; only "min" so far
  stages          stage names; only ["F", "X", "M"] so far
  decode          stage that holds hazard3_decode.v; only "X" so far
  branch_resolve  stage that sends jumps and taken branches to the frontend, "X" or "M" (below)
  fast_branchcmp  true: separate branch comparator; false: compare in the ALU
  operand_hold    "reread" or "hold": how X's operands survive a stall (below); default "reread"
  bypass          for each operand, the stages whose result it can take directly:
      rs1, rs2    operands read in X, from "M" (instruction ahead) and "W" (two ahead)
      store_data  store data replaced in M, from "W"

How hazards are handled: an instruction in X depends on every older instruction still in
flight (PRODUCERS) that writes one of its source registers. The youngest such producer holds
the right value. If the operand has a path from that stage and the value is ready, it is
bypassed; if it is store data that can still be picked up in M, nothing is needed; otherwise
X stalls until the producer has moved on. The stall and the path selection come from the same
description, so removing a path adds exactly the stalls it needs.

Bus rule: once X has gone ahead with a producer in M, it must not stall on that producer later.
A load, store or jump in X may already have its request on the bus, waiting for a ready, while
the producer moves on to W; a new stall would then withdraw the request, which AHB forbids, or
hold X while the bus accepts it, so the transfer is issued twice. So an operand that can come from M (directly, or later as store data) also needs its path from W.
flow/zh_bus.py checks this. The SoC's RAM has no wait states, so no test program shows it.

Branches: the condition and the target are always computed in X. With branch_resolve = "X" (stock)
they drive the fetch address in the same cycle. With "M" they are registered and the jump goes out
from M, which takes the operand -> compare -> fetch address path out of the critical path and costs
a cycle for every taken branch or jump. While a jump is in M:
- the instruction behind it, in X, is on the wrong path: it makes no bus request, fence or CSR
  access, isn't counted and becomes a bubble, as if M were taking a trap;
- interrupts and halts wait, because X's PC, their return address, is wrong until the jump is out;
- M (and so X) stalls until the frontend takes the jump.
Decode sees such a jump as a trap (x_jump_not_except = 0): the jump has left X, so there is no
stalled instruction for it to keep.

Operand hold: the register file is read a cycle before X. With "reread" (stock) a stalled X reads its
registers again every cycle, so X's stall, one of the latest signals in the core, selects the read
address. With "hold" the address always comes from the next instruction, and the stall only decides
whether the read data registers load. What a held operand can miss is a register written after it was
read. That value is in W the cycle after the write, so a held operand loads it from there. The bypass
selects are likewise worked out for both cases, with the stall choosing between them at the end.
The values X uses and the cycle counts are the same as with "reread".

The template gen/core_min.v.in is Hazard3's hazard3_core.v cut down to the min feature set,
with the stall, bypass and store-forwarding logic left to this script.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "soc", "configs"))
sys.path.insert(0, os.path.join(ROOT, "flow"))
import gen_configs  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PIPES = os.path.join(HERE, "pipelines")

# In-flight instructions older than the one in X, youngest first. "ready" is the condition
# for the result to be available for bypass (None: always). "late" is the stage where a store in X
# can still pick up the producer's value: M's instruction will be in W when the store is in M.
# "rd_nxt" is the stage's rd in the next cycle; "rd_go" is the same when X has an instruction that
# moves on (so M isn't stalled), "rd_hold" when X's instruction stays (so M gets a bubble or stalls).
PRODUCERS = [
    dict(stage="M", tag="xm", rd="xm_rd", rd_nxt="xm_rd_nxt", result="xm_result",
         ready="!m_generating_result", late="W",
         rd_go="(m_trap_enter_soon@OR_M_JUMP@ ? 5'h0 : d_rd)", rd_hold="(m_stall ? xm_rd : 5'h0)"),
    dict(stage="W", tag="mw", rd="mw_rd", rd_nxt="mw_rd_nxt", result="mw_result", ready=None, late=None,
         rd_go="(xm_except == EXCEPT_NONE ? xm_rd : mw_rd)", rd_hold="mw_rd_nxt"),
]
OPERANDS = {"rs1": ["M", "W"], "rs2": ["M", "W"], "store_data": ["W"]}
STORE = "(d_memop == MEMOP_SW || d_memop == MEMOP_SH || d_memop == MEMOP_SB)"


def load(name):
    with open(os.path.join(PIPES, name + ".json")) as f:
        p = json.load(f)
    want = {"base", "stages", "decode", "branch_resolve", "fast_branchcmp", "bypass"}
    p.setdefault("operand_hold", "reread")
    keys = set(p) - {"description", "operand_hold"}
    if keys != want:
        sys.exit(f"{name}: missing {sorted(want - keys)}, unknown {sorted(keys - want)}")
    for key, ok in (("base", "min"), ("stages", ["F", "X", "M"]), ("decode", "X")):
        if p[key] != ok:
            sys.exit(f"{name}: {key} = {p[key]!r} is not supported yet (only {ok!r})")
    if p["branch_resolve"] not in ("X", "M"):
        sys.exit(f"{name}: branch_resolve must be X or M")
    if p["operand_hold"] not in ("reread", "hold"):
        sys.exit(f"{name}: operand_hold must be reread or hold")
    if set(p["bypass"]) != set(OPERANDS):
        sys.exit(f"{name}: bypass needs exactly {sorted(OPERANDS)}")
    for op, src in p["bypass"].items():
        if len(set(src)) != len(src) or set(src) - set(OPERANDS[op]):
            sys.exit(f"{name}: bypass.{op} = {src}: allowed sources are {OPERANDS[op]}")
    for op, needs in (("rs1", "M" in p["bypass"]["rs1"]),
                      ("rs2", "M" in p["bypass"]["rs2"] or p["bypass"]["store_data"])):
        if needs and "W" not in p["bypass"][op]:
            sys.exit(f"{name}: {op} can come from M but not from W (see 'Bus rule' in zh_gen.py)")
    p["name"] = name
    p["config"] = f"{p['base']}_zh_{name}"
    return p


def raw_stall(p):
    """X's read-after-write stall."""
    out, terms = [], []
    for op in ("rs1", "rs2"):
        younger = []
        for prod in PRODUCERS:
            hit = f"x_{op}_hit_{prod['tag']}"
            out.append(f"wire {hit} = |{prod['rd']} && {prod['rd']} == d_{op};")
            # When X can go ahead although this producer holds the operand:
            go = []
            if prod["stage"] in p["bypass"][op]:
                go.append(prod["ready"])
            if op == "rs2" and prod["late"] in p["bypass"]["store_data"]:
                go.append(STORE)
            if None not in go:
                cond = [hit] + [f"!{y}" for y in younger]
                if go:
                    cond.append("!(" + " || ".join(go) + ")")
                terms.append(" && ".join(cond))
            younger.append(hit)
    body = " ||\n".join("\t" + t for t in terms) if terms else "\t1'b0"
    return "\n".join(out) + f"\n\nwire x_stall_on_raw =\n{body};\n"


def bypass(p):
    """Registered one-hot operand select, computed a cycle early, and the AND-OR operand mux.
    A producer without a path needs no select: X stalls while it is the youngest match."""
    out = []
    for op in ("rs1", "rs2"):
        paths = [q for q in PRODUCERS if q["stage"] in p["bypass"][op]]
        n = len(paths) + 1
        sel = f"x_{op}_select_" + "_".join(["regs"] + [q["tag"] for q in paths])
        nxt = f"d_{op}_predecoded_nxt"
        def pick(regnum, rd, indent):
            """Select for source register `regnum`, given each producer's next rd."""
            arms = [("5'h00", f"{n}'b" + "0" * n)]
            arms += [(q[rd], f"{n}'b" + "".join("1" if i == k + 1 else "0" for i in range(n)))
                     for k, q in enumerate(paths)]
            return "".join(f"{indent}{a} == {regnum} ? {v} :\n" for a, v in arms) + f"{indent}{n}'b1{'0' * (n - 1)}"
        if p["operand_hold"] == "hold":
            fine, held = f"(f_{op}_fine & REGADDR_MASK)", f"d_{op}_predecoded"
            decl = "".join(f"wire [{n - 1}:0] {sel}_{case} =\n{pick(reg, rd, chr(9))};\n" for case, reg, rd in (
                ("starved", fine, "rd_nxt"), ("go", fine, "rd_go"), ("hold", held, "rd_hold")))
            nxt_val = f"\t\t\tx_operand_hold ? {sel}_hold : d_starved ? {sel}_starved : {sel}_go"
        else:
            decl, nxt_val = "", pick(nxt, "rd_nxt", "\t\t\t")
        num = "x_rdata" + op[2]
        mux = [f"({num} & {{W_DATA{{{sel}[{n - 1}]}}}})"]
        mux += [f"({q['result']} & {{W_DATA{{{sel}[{n - 2 - k}]}}}})" for k, q in enumerate(paths)]
        out.append(f"{decl}reg [{n - 1}:0] {sel};\n\n"
                   "always @ (posedge clk or negedge rst_n) begin\n\tif (!rst_n) begin\n"
                   f"\t\t{sel} <= {n}'d0;\n\tend else begin\n\t\t{sel} <=\n"
                   + f"{nxt_val};\n\tend\nend\n\n"
                   f"assign x_{op}_bypass =\n\t" + " |\n\t".join(mux) + ";\n")
    return "\n".join(out)


REGFILE_REREAD = """\
hazard3_regfile_1w2r #(
`include "hazard3_config_inst.vh"
) regs (
	.clk    (clk),
	.rst_n  (rst_n),
	// On downstream stall, we feed D's addresses back into regfile
	// so that output does not change.
	.raddr1 (x_stall && !d_starved ? d_rs1 : f_rs1_coarse),
	.rdata1 (x_rdata1),
	.raddr2 (x_stall && !d_starved ? d_rs2 : f_rs2_coarse),
	.rdata2 (x_rdata2),

	.waddr  (xm_rd),
	.wdata  (m_result),
	.wen    (m_reg_wen)
);
"""


def regfile(p):
    if p["operand_hold"] == "reread":
        return REGFILE_REREAD
    out = ["// A held operand loads only a register written since it was read, from W.\n"
           "reg [W_DATA-1:0] regs [0:EXTENSION_E ? 15 : 31];\n\n"
           "always @ (posedge clk) begin\n\tif (m_reg_wen)\n\t\tregs[xm_rd] <= m_result;\nend\n"]
    for op in ("rs1", "rs2"):
        num = "x_rdata" + op[2]
        out.append(f"always @ (posedge clk) begin\n"
                   f"\tif (!x_operand_hold || (|mw_rd && mw_rd == d_{op}_predecoded))\n"
                   f"\t\t{num} <= x_operand_hold ? mw_result : regs[f_{op}_coarse];\nend\n")
    return "\n".join(out)


def store_data(p):
    if "W" in p["bypass"]["store_data"]:
        return ("\t// Local forwarding of store data\n\tif (|mw_rd && xm_rs2 == mw_rd) begin\n"
                "\t\tm_wdata = mw_result;\n\tend else begin\n\t\tm_wdata = xm_result;\n\tend")
    return "\tm_wdata = xm_result;"


def branch(p):
    """Slot values for the stage that sends jumps to the frontend."""
    if p["branch_resolve"] == "X":
        return dict(JUMP_REGS="", X_JUMP_STALL="x_jump_req && !f_jump_rdy", OR_M_JUMP="", AND_NOT_M_JUMP="",
                    M_JUMP_STALL="", JUMP="""\
assign f_jump_req = x_jump_req || m_trap_enter_vld;
assign f_jump_target = m_trap_enter_vld	? m_trap_addr : x_jump_target;
assign f_jump_priv = m_trap_enter_vld ? m_mmode_trap_entry : x_mmode_execution;
assign x_jump_not_except = !m_trap_enter_vld;
""")
    return dict(
        JUMP_REGS="// Jump or taken branch in M, on its way to the frontend\n"
                  "reg                  xm_jump_vld;\nreg  [W_ADDR-1:0]    xm_jump_target;\n",
        X_JUMP_STALL="1'b0", OR_M_JUMP=" || xm_jump_vld", AND_NOT_M_JUMP=" && !xm_jump_vld",
        M_JUMP_STALL="	(xm_jump_vld && !f_jump_rdy) ||\n", JUMP="""\
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		xm_jump_vld <= 1'b0;
		xm_jump_target <= {W_ADDR{1'b0}};
	end else if (!m_stall) begin
		xm_jump_vld <= x_jump_req && !(x_stall || d_starved || m_trap_enter_soon || xm_jump_vld);
		xm_jump_target <= x_jump_target;
	end
end

// A jump in M excludes a trap: it raised no exception itself and it holds off interrupts.
assign f_jump_req = xm_jump_vld || m_trap_enter_vld;
assign f_jump_target = m_trap_enter_vld ? m_trap_addr : xm_jump_target;
assign f_jump_priv = m_trap_enter_vld ? m_mmode_trap_entry : x_mmode_execution;
assign x_jump_not_except = 1'b0;
""")


def monitor_text():
    """Hazard3's RVFI monitor for a core whose jumps leave from M. Stock's version takes an
    instruction's next PC from the jump request made while it is in X; here that request belongs to
    the instruction ahead. Observation logic only."""
    with open(os.path.join(ROOT, "third_party", "Hazard3", "hdl", "hazard3_rvfi_monitor.vh")) as f:
        txt = f.read()
    for old, new in (
            # The instruction behind a jump is squashed:
            ("!x_predbranch_refetch && !(m_trap_enter_vld", "!x_predbranch_refetch && !xm_jump_vld && !(m_trap_enter_vld"),
            # No jump is issued by an instruction that is still in X:
            ("end else if (f_jump_now && !(m_trap_enter_vld", "end else if (1'b0 && !(m_trap_enter_vld"),
            ("f_jump_now        ? f_jump_target            :", "x_jump_req        ? x_jump_target            :")):
        assert txt.count(old) == 1, "hazard3_rvfi_monitor.vh changed: review monitor_text()"
        txt = txt.replace(old, new)
    return txt


def core_text(p):
    with open(os.path.join(HERE, f"core_{p['base']}.v.in")) as f:
        txt = f.read()
    slots = dict(NAME=p["name"], RAW_STALL=raw_stall(p), BYPASS=bypass(p), STORE_DATA=store_data(p),
                 REGFILE=regfile(p), RDATA="reg " if p["operand_hold"] == "hold" else "wire",
                 HOLD="wire x_operand_hold = x_stall && !d_starved;\n" if p["operand_hold"] == "hold" else "",
                 **branch(p))
    for slot, val in slots.items():
        n = txt.count(f"@{slot}@")
        if n != 1 and not (slot in ("OR_M_JUMP", "RDATA") and n > 1):
            sys.exit(f"template: {n} of @{slot}@")
        txt = txt.replace(f"@{slot}@", val)
    return txt


def core_path(config):
    return os.path.join(ROOT, "build", "gen", config, "hazard3_core.v")


def write(path, txt):
    """Write only on change, so make doesn't rebuild unchanged models."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path) or open(path).read() != txt:
        with open(path, "w") as f:
            f.write(txt)


def build(name):
    p = load(name)
    params = dict(gen_configs.CONFIGS[p["base"]], REDUCED_BYPASS=0, FAST_BRANCHCMP=int(p["fast_branchcmp"]))
    write(os.path.join(ROOT, "soc", "configs", "generated", f"cfg_{p['config']}.vh"),
          gen_configs.emit(p["config"], params))
    txt = core_text(p)
    write(core_path(p["config"]), txt)
    monitor = os.path.join(os.path.dirname(core_path(p["config"])), "hazard3_rvfi_monitor.vh")
    if p["branch_resolve"] == "M":
        write(monitor, monitor_text())
    elif os.path.exists(monitor):
        os.remove(monitor)
    print(f"{p['config']}: {core_path(p['config'])} (sha256 {hashlib.sha256(txt.encode()).hexdigest()[:12]})")
    return p


# Two facts about the min feature set, included into both cores through Hazard3's
# HAZARD3_FORMAL_REGRESSION hook. Stock Hazard3 has logic for these cases and the generated core
# leaves it out, so the two differ only in states that can't occur:
# - without the A extension, decode never issues an atomic memop
# - without triggers, the frontend never tags an instruction with a breakpoint
INVARIANT = """// Generated by gen/zh_gen.py
wire zh_memop_ok = xm_memop <= MEMOP_SB || xm_memop == MEMOP_NONE;
`ifdef ZH_PROVE
initial assume (!rst_n);
always @ (*) assert (zh_memop_ok);
always @ (*) assert (!fd_cir_break_any);
`else
always @ (*) assume (zh_memop_ok);
always @ (*) assume (!fd_cir_break_any);
`endif
"""
# The breakpoint tags in the fetch queue and the instruction buffer (SLOT_BREAK_ANY_BIT of each
# W_SLOT-bit slot). fd_cir_break_any is only inductive together with these.
W_SLOT, BREAK_BIT = 20, 19
BREAK_REGS = ([f"\\cpu.core.frontend.fifo_break_any[{i}]" for i in range(2)] +
              [f"\\cpu.core.frontend.buf_contents[{W_SLOT * i + BREAK_BIT}]" for i in range(3)])


def equiv(name):
    """Prove the generated core equal to stock Hazard3 with the same branch comparator: every
    same-named signal and every output, for all inputs, by induction. First proves INVARIANT
    on each core on its own (from reset, by induction), then assumes it in the comparison."""
    import zh_flow
    p = build(name)
    if p["branch_resolve"] != "X":
        sys.exit(f"{name}: not cycle-equivalent to Hazard3 by design (branch_resolve = M)")
    stock = f"{p['base']}_rb0_fbc{int(p['fast_branchcmp'])}"
    out = os.path.join(ROOT, "build", "gen", p["config"], "equiv")
    write(os.path.join(out, "hazard3_formal_regression.vh"), INVARIANT)
    ooc = os.path.join(zh_flow.RTL, "zh_cpu_ooc.v")

    def read(cfg, defs=""):
        return (f"{zh_flow.read_verilog_cmd(cfg)} -formal -I{out} -DHAZARD3_FORMAL_REGRESSION {defs} "
                f"{' '.join(zh_flow.cpu_files(cfg) + [ooc])}\n"
                "hierarchy -check -top zh_cpu_ooc\nproc\nflatten\nopt_clean\nmemory\nsetundef -zero\nopt -full\nasync2sync\n"
                "chformal -lower\nopt_clean\n")
    steps = {f"invariant_{tag}": (read(cfg, "-DZH_PROVE") + "select -assert-min 1 t:$assert\n"
                                  "sat -tempinduct -prove-asserts " +
                                  " ".join(f"-prove {x} 0" for x in BREAK_REGS) +
                                  " -set-assumes -maxsteps 4 -verify zh_cpu_ooc\n")
             for tag, cfg in (("stock", stock), ("generated", p["config"]))}
    steps["equiv"] = "".join(read(cfg) + f"rename -top {tag}\ndesign -stash {tag}\n"
                             for tag, cfg in (("gold", stock), ("gate", p["config"]))) + (
        "design -copy-from gold -as gold gold\ndesign -copy-from gate -as gate gate\n"
        "equiv_make gold gate equiv\nhierarchy -top equiv\nopt_clean\n"
        "equiv_simple -undef -set-assumes\nequiv_induct -undef -set-assumes\nequiv_status -assert\n")

    def one(step):
        with open(os.path.join(out, step + ".ys"), "w") as f:
            f.write(steps[step])
        r = subprocess.run([zh_flow.YOSYS, "-q", "-l", os.path.join(out, step + ".log"),
                            "-s", os.path.join(out, step + ".ys")], capture_output=True, text=True)
        return r.returncode == 0, r.stderr
    with ThreadPoolExecutor(3) as ex:
        res = dict(zip(steps, ex.map(one, steps)))
    ok = all(r[0] for r in res.values())
    print(f"{p['config']} vs {stock}: {'EQUIVALENT' if ok else 'NOT PROVEN'}")
    for step, (good, err) in res.items():
        print(f"  {step}: {'proven' if good else 'FAILED'}")
        with open(os.path.join(out, step + ".log")) as f:
            lines = [ln.strip() for ln in f if "Of those cells" in ln or ln.startswith("ERROR")]
        for ln in lines[-2:]:
            print("    " + ln)
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["build", "equiv", "list"])
    ap.add_argument("names", nargs="*")
    a = ap.parse_args()
    if a.cmd == "list":
        for f in sorted(os.listdir(PIPES)):
            p = load(f[:-5])
            print(f"{p['name']:<14} fbc={int(p['fast_branchcmp'])} " +
                  " ".join(f"{k}<-{'+'.join(v) or 'none'}" for k, v in p["bypass"].items()))
        return
    if not a.names:
        ap.error("give at least one pipeline name")
    ok = [build(n) if a.cmd == "build" else equiv(n) for n in a.names]
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
