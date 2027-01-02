#!/usr/bin/env python3
"""ZeroHazard generator: pipeline description -> Hazard3-compatible core.

  zh_gen.py build  NAME...   write the core and its config header
  zh_gen.py equiv  NAME...   prove a core cycle-equivalent to stock Hazard3 (Yosys equiv_*)
  zh_gen.py queue  NAME...   prove a generated fetch unit equal to Hazard3's
  zh_gen.py csr    NAME...   prove generated CSRs equal to Hazard3's
  zh_gen.py irq    NAME...   prove a generated interrupt controller equal to Hazard3's with registered inputs
  zh_gen.py list             describe every pipeline in gen/pipelines/

NAME is a file in gen/pipelines/ without .json. A generated core is a config of its own,
<base>_zh_<NAME>, so every flow script takes it like a Hazard3 config:
  build/gen/<config>/hazard3_core.v           replaces hazard3_core.v (same ports and parameters)
  build/gen/<config>/hazard3_frontend.v       only with fetch_queue = "lutram": replaces hazard3_frontend.v
  build/gen/<config>/hazard3_csr.v            only with csr_storage = "lutram" or irq_ctrl = "tree": replaces hazard3_csr.v
  build/gen/<config>/hazard3_irq_ctrl.v       only with irq_ctrl = "tree": replaces hazard3_irq_ctrl.v
  build/gen/<config>/hazard3_rvfi_monitor.vh  only with jumps from M or a stage D: matching RVFI monitor
  soc/configs/generated/cfg_<config>.vh       CPU parameters
Hazard3's other modules are used unchanged.

Pipeline description (JSON):
  base            feature set: "min" (RV32I), "minc" (RV32IC), "mcu" (RV32IMC, sequential multiply/divide),
                  "mcua" (RV32IMAC), "mcub" (mcua plus Zba, Zbb, Zbs, Zbkb: only the ALU differs)
                  "mcuz" (mcub plus Zcb and Zcmp; below) "mcui" (mcuz plus the RP2350's interrupts; below)
                  or "mcup" (mcui plus the RP2350's memory protection and user mode)
  stages          stage names: ["F", "X", "M"] or ["F", "D", "X", "M"]
  decode          stage that holds hazard3_decode.v: "X" with three stages, "D" with four
  branch_resolve  stage that sends jumps and taken branches to the frontend, "X" or "M" (below)
  fast_branchcmp  true: separate branch comparator; false: compare in the ALU
  early_jump      "none", "static" or "static_ret": D sends some jumps itself (below); needs stage D;
                  default "none"
  operand_hold    "reread", "hold" or "capture": how X's operands survive a stall (below); default "reread"
  fetch_queue     "regs" (stock) or "lutram": what holds the fetched instructions; default "regs"
  csr_storage     "regs" (stock) or "lutram": what holds the counters and mscratch; default "regs"
  operand_swap    true: D swaps the operands of add, mul, ... to save a wait (below); default false
  irq_ctrl        "stock" or "tree": Hazard3's interrupt controller or a faster one (below); default "stock"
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

mul (base "mcux"): the chip's hardware multiplier takes about 5 ns, more with the wires to it. "X", as the RP2350's
Hazard3: the product is ready at the end of X. "M": X's operands go into registers and the product is ready at the
end of M, so an instruction that needs it at once waits a cycle, as after a load; a store of it doesn't wait.

Branch predictor (base "mcuy"): Hazard3's fetch unit remembers one backward branch and follows it by itself, so a loop
loses no cycle. Without a stage D the rest is Hazard3's too. With one, the branch is remembered when it jumps, usually
as a guess from D, and D then passes on a branch that the fetch has followed like one it has guessed itself. Unlike
Hazard3, a wrong guess does not clear the entry: D would guess the same again.

Stage D (four_stage()): decode and the register file read move ahead of X, with pipeline registers
dx_* between them. X, M and W are the three-stage core's, working on dx_* instead of decode's outputs,
so hazards are handled the same way. A jump sent from X flushes the frontend and D, one instruction
more than with three stages, so it costs one more cycle. Decode's own handling of a stalled jump (the
CIR lock) assumes the jump is in decode's stage; jumps from X look like traps to it instead
(x_jump_not_except = 0), and x_jump_done keeps a stalled X from sending its jump twice.

early_jump "static": D sends JAL and backward branches (guessed taken) as soon as it has them. JAL
is then finished except for its link value. A guessed branch goes to X with its condition inverted
and its offset set to 4, so if the guess was wrong X jumps back to the next instruction. D doesn't
jump while X holds a branch or jump: the fetch address mux then only needs X's branch type, not the late
result of its comparison. X handles such an instruction as if there were no early jump.

early_jump "static_ret": also returns, that is JALR to exactly x1. D keeps its own copy of x1, written
together with the register file. It is x1's true value unless X or M holds an instruction that writes
x1, and then D leaves the return to X. So this is not a guess, and X has nothing to check. Reset does
not clear x1, so D also leaves returns to X until x1 is first written.

operand_hold "capture": as "hold", but there is no writeback buffer W. A result leaving M goes straight
into the operand registers, or into xm_result as store data, wherever the instruction in D or X needs
it; "W" in bypass then means this path. The immediate shares rs2's operand register, and exceptions
take their return address from X's PC alone, so interrupts wait one cycle after a flush. An early
return takes its target from the register file's rs1 port instead of a copy of x1.

operand_swap true (with "capture"): rs2 has no path from M, so an instruction waits a cycle if the one ahead makes its rs2.
Where the operands can change places (add, and, mul, beq, ...) D then swaps them, as rs1 has that path.

Zcmp (base "mcuz"): the frontend turns a push, pop or double move into up to 16 micro-ops, which pass
through the pipeline like instructions. All but the last keep the PC, don't count as retired and report
their own address if they raise an exception. The last ones (from the return on, or the stack pointer's
update) are atomic: an interrupt waits while X holds one. Any earlier interrupt restarts the instruction.
The return in cm.popret comes before the stack pointer's update, which stays in decode's stage while the
frontend is redirected (the CIR lock). A jump from X would flush that update, so with a stage D the return
waits in D, with bubbles going to X, until D has sent its jump (d_ret_wait).

irq_ctrl "tree" (base "mcui"): Hazard3's interrupt controller compares every interrupt with the preemption levels,
chooses one and updates the levels in one cycle, which limits the clock whatever the pipeline. This one takes two
(IRQ_TREE). It behaves in every cycle like Hazard3's with all inputs registered (IRQ_INPUT_BYPASS = 0), whatever that
parameter says ("irq" proves it), except in the cycle after a CSR instruction that can change the choice. The next
instruction waits for that cycle in X.

pmp_check "registered" (base "mcup", with a stage D and operand_hold = capture): Hazard3 adds up a load/store address, checks it
against every PMP region and masks the bus request in one cycle, which limits the clock. Here the answer goes
into a register, and a load or store waits in X for it, for one cycle. Nothing goes out on the bus before. In
M-mode with no region that applies to M-mode, nothing can be forbidden, so there it doesn't wait. The region masks
are decoded into registers too, a cycle after a write to the PMP; the instructions after such a write are fetched
again, so they never see the old ones. "pmp" proves the answers equal to Hazard3's (pmp_text()).

fetch_queue "lutram": the two-entry fetch queue keeps its instructions in LUT RAM, with a one-bit read
and write pointer, instead of shifting them through registers. The valid and error bits stay in
registers, so the fetch unit behaves the same in every cycle ("queue" proves it). It is Hazard3's
hazard3_frontend.v with only those lines changed (frontend_text()).

csr_storage "lutram": mscratch and all but the low CNT_LO bits of mcycle and minstret share one LUT RAM,
since a program can only reach one of them at a time. When the low bits wrap, a flag remembers the carry
until a cycle in which X has no CSR instruction; reads add a waiting carry, so they are always exact.
If a carry has waited too long, X stalls a CSR instruction for a cycle (csr_busy): only after some 30
cycles of nothing but CSR instructions, if such instructions wrap a counter's lower half twice in a row and write again,
or in the first cycles after reset, when the RAM is cleared.
hazard3_csr.v is Hazard3's with only those parts changed (csr_text()).

The template gen/core_min.v.in is Hazard3's hazard3_core.v cut down to the min feature set,
with the stall, bypass and store-forwarding logic left to this script.
"""
import argparse
import hashlib
import json
import os
import re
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


# What operand_hold = capture supports: rs2 can't come from M, everything else can be forwarded.
CAPTURE_BYPASS = dict(rs1=["M", "W"], rs2=["W"], store_data=["W"])


BASES = ("min", "minc", "mcu", "mcua", "mcub", "mcuz", "mcui", "mcup", "mcux", "mcuy")


def load(name):
    with open(os.path.join(PIPES, name + ".json")) as f:
        p = json.load(f)
    want = {"base", "stages", "decode", "branch_resolve", "fast_branchcmp", "bypass"}
    p.setdefault("operand_hold", "reread")
    p.setdefault("early_jump", "none")
    p.setdefault("fetch_queue", "regs")
    p.setdefault("csr_storage", "regs")
    p.setdefault("irq_ctrl", "stock")
    p.setdefault("pmp_check", "stock")
    p.setdefault("mul", "X")
    p.setdefault("operand_swap", False)
    keys = set(p) - {"description", "operand_hold", "early_jump", "fetch_queue", "csr_storage", "irq_ctrl", "pmp_check", "mul", "operand_swap"}
    if keys != want:
        sys.exit(f"{name}: missing {sorted(want - keys)}, unknown {sorted(keys - want)}")
    if p["base"] not in BASES:
        sys.exit(f"{name}: base = {p['base']!r} is not supported yet (only {', '.join(BASES)})")
    p["c"] = bool(gen_configs.CONFIGS[p["base"]]["EXTENSION_C"])
    p["m"] = bool(gen_configs.CONFIGS[p["base"]]["EXTENSION_M"])
    p["fast_mul"] = bool(gen_configs.CONFIGS[p["base"]]["MUL_FAST"])
    p["bp"] = bool(gen_configs.CONFIGS[p["base"]]["BRANCH_PREDICTOR"])
    p["a"] = bool(gen_configs.CONFIGS[p["base"]]["EXTENSION_A"])
    p["zcmp"] = bool(gen_configs.CONFIGS[p["base"]]["EXTENSION_ZCMP"])
    p["pmp"] = bool(gen_configs.CONFIGS[p["base"]]["PMP_REGIONS"])
    if (p["stages"], p["decode"]) not in ((["F", "X", "M"], "X"), (["F", "D", "X", "M"], "D")):
        sys.exit(f"{name}: stages must be F, X, M with decode in X, or F, D, X, M with decode in D")
    if p["branch_resolve"] not in ("X", "M"):
        sys.exit(f"{name}: branch_resolve must be X or M")
    if p["branch_resolve"] == "M" and p["m"]:
        sys.exit(f"{name}: branch_resolve = M is not supported with multiply/divide")
    if p["branch_resolve"] == "M" and "D" in p["stages"]:
        sys.exit(f"{name}: branch_resolve = M is not supported with stage D")
    if p["early_jump"] not in ("none", "static", "static_ret") or p["early_jump"] != "none" and "D" not in p["stages"]:
        sys.exit(f"{name}: early_jump must be none, or static or static_ret with a stage D")
    if p["operand_hold"] not in ("reread", "hold", "capture"):
        sys.exit(f"{name}: operand_hold must be reread, hold or capture")
    if p["operand_hold"] == "capture" and (p["early_jump"] != "static_ret" or p["bypass"] != CAPTURE_BYPASS):
        sys.exit(f"{name}: operand_hold = capture needs early_jump = static_ret and bypass = {CAPTURE_BYPASS}")
    if p["c"] and p["early_jump"] == "static_ret" and p["operand_hold"] != "capture":
        sys.exit(f"{name}: with compressed instructions, early_jump = static_ret needs operand_hold = capture")
    if p["a"] and "D" in p["stages"] and p["operand_hold"] != "capture":
        sys.exit(f"{name}: with atomics, a stage D needs operand_hold = capture")
    if p["zcmp"] and "D" in p["stages"] and p["early_jump"] != "static_ret":
        sys.exit(f"{name}: with Zcmp, a stage D needs early_jump = static_ret (see 'Zcmp' in zh_gen.py)")
    if p["fetch_queue"] not in ("regs", "lutram"):
        sys.exit(f"{name}: fetch_queue must be regs or lutram")
    if p["csr_storage"] not in ("regs", "lutram"):
        sys.exit(f"{name}: csr_storage must be regs or lutram")
    if p["irq_ctrl"] not in ("stock", "tree"):
        sys.exit(f"{name}: irq_ctrl must be stock or tree")
    if p["irq_ctrl"] == "tree" and not gen_configs.CONFIGS[p["base"]]["EXTENSION_XH3IRQ"]:
        sys.exit(f"{name}: irq_ctrl = tree needs a base with Hazard3's interrupt controller")
    if p["pmp_check"] not in ("stock", "registered"):
        sys.exit(f"{name}: pmp_check must be stock or registered")
    if p["pmp_check"] == "registered" and not (p["pmp"] and p["operand_hold"] == "capture"):
        sys.exit(f"{name}: pmp_check = registered needs a base with a PMP, and operand_hold = capture")
    if p["pmp_check"] == "registered" and (gen_configs.CONFIGS[p["base"]]["PMP_MATCH_TOR"] or gen_configs.CONFIGS[p["base"]]["PMP_REGIONS"] > 15):
        sys.exit(f"{name}: pmp_check = registered supports up to 15 regions, without TOR")
    if p["bp"] and (p["branch_resolve"] == "M" or not p["c"] or "D" in p["stages"] and p["early_jump"] == "none"):
        sys.exit(f"{name}: the branch predictor needs compressed instructions, branch_resolve = X and, with a stage D, early_jump")
    if p["operand_swap"] and p["operand_hold"] != "capture":
        sys.exit(f"{name}: operand_swap needs operand_hold = capture (elsewhere rs2 can have its own path from M)")
    if p["mul"] not in ("X", "M") or p["mul"] == "M" and not p["fast_mul"]:
        sys.exit(f"{name}: mul must be X, or M with a base that has the fast multiplier")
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
        if p["operand_hold"] != "reread":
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


def replace_once(txt, old, new, what):
    assert txt.count(old) == 1, f"{what}: {txt.count(old)} of {old!r}"
    return txt.replace(old, new)


# Decode outputs registered into X: width, and the value of a bubble (None: don't care).
DX_REGS = dict(
    d_pc=("W_ADDR", None), d_imm=("W_DATA", None), d_rs1=("W_REGADDR", "{W_REGADDR{1'b0}}"),
    d_rs2=("W_REGADDR", "{W_REGADDR{1'b0}}"), d_rd=("W_REGADDR", "{W_REGADDR{1'b0}}"),
    d_funct3_32b=("3", None), d_funct7_32b=("7", None), d_alusrc_a=("W_ALUSRC", None), d_alusrc_b=("W_ALUSRC", None),
    d_aluop=("W_ALUOP", None), d_memop=("W_MEMOP", "MEMOP_NONE"), d_csr_ren=("1", "1'b0"), d_csr_wen=("1", "1'b0"),
    d_csr_wtype=("2", None), d_csr_w_imm=("1", None), d_branchcond=("W_BCOND", "BCOND_NEVER"),
    d_addr_offs=("W_ADDR", None), d_addr_is_regoffs=("1", None), d_except=("W_EXCEPT", "EXCEPT_NONE"),
    d_sleep_wfi=("1", "1'b0"), d_sleep_block=("1", "1'b0"), d_sleep_unblock=("1", "1'b0"),
    d_fence_i=("1", "1'b0"), d_fence_d=("1", "1'b0"))


def dx(name):
    return "dx" + name[1:]


EARLY_JUMP = """\
// Early jumps: JAL and backward branches (guessed taken) go out from D, unless X holds a jump or
// branch. Not for a target that isn't word-aligned: X raises that exception.
wire d_is_jal    = fd_cir[6:2] == 5'b11011;
wire d_is_backbr = fd_cir[6:2] == 5'b11000 && fd_cir[31] && fd_cir[14:13] != 2'b01;
wire x_has_jump  = dx_branchcond != BCOND_NEVER;
reg  d_jump_done; // the jump is out, but its instruction is still held in D

assign d_jump_req = (d_is_jal || d_is_backbr) && !(d_is_jal ? fd_cir[21] : fd_cir[8]) &&
	!d_starved && ~|fd_cir_err && !fd_cir_invalid_16bit && !d_jump_done && !x_has_jump && !m_trap_enter_vld;

wire [W_ADDR-1:0] d_jump_target = d_pc + {
	{12{fd_cir[31]}},
	d_is_jal ? {fd_cir[19:12], fd_cir[20], fd_cir[30:21]}
	         : {{8{fd_cir[31]}}, fd_cir[7], fd_cir[30:25], fd_cir[11:8]},
	1'b0
};

wire d_jumped = d_jump_done || d_jump_req && f_jump_rdy;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n)
		d_jump_done <= 1'b0;
	else
		d_jump_done <= d_jumped && x_hold && !d_flush;
end

// Decode drops the branch condition once the jump is out; X still has to check the guess.
reg  [W_BCOND-1:0] d_branchcond_held;
wire [W_BCOND-1:0] d_branchcond_true = d_jump_done ? d_branchcond_held : d_branchcond;
always @ (posedge clk) d_branchcond_held <= d_branchcond_true;

wire [W_BCOND-1:0] d_branchcond_x =
	!d_jumped                        ? d_branchcond_true :
	d_branchcond_true == BCOND_ZERO  ? BCOND_NZERO       :
	d_branchcond_true == BCOND_NZERO ? BCOND_ZERO        : BCOND_NEVER;
wire [W_ADDR-1:0] d_addr_offs_x = d_jumped ? 32'd4 : d_addr_offs;

"""


# static_ret: (old, new) in EARLY_JUMP, and the x1 copy, placed after M's writeback.
EARLY_RET = (
    ("reg  d_jump_done;", """\
reg  [W_ADDR-1:0] d_ra; // copy of x1, for returns
wire d_is_ret    = fd_cir[6:2] == 5'b11001 && fd_cir[31:12] == {12'h000, 5'd1, 3'h0} &&
	dx_rd != 5'd1 && xm_rd != 5'd1;
reg  d_jump_done;"""),
    ("(d_is_jal || d_is_backbr) && !(d_is_jal ? fd_cir[21] : fd_cir[8])",
     "(d_is_jal && !fd_cir[21] || d_is_backbr && !fd_cir[8] || d_is_ret && !d_ra[1])"),
    ("wire [W_ADDR-1:0] d_jump_target = d_pc + {", "wire [W_ADDR-1:0] d_jump_target = fd_cir[6:2] == 5'b11001 ? {d_ra[W_ADDR-1:1], 1'b0} : d_pc + {"))
RA_COPY = """\
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n)
		d_ra <= {{W_ADDR-2{1'b0}}, 2'b10}; // x1 isn't reset: bit 1 leaves returns to X until x1 is written
	else if (m_reg_wen && xm_rd == 5'd1)
		d_ra <= m_result;
end

"""


# With compressed instructions any even address is a valid target, and the instruction after a branch
# may be two bytes on. Decode and the register numbers need nothing: the frontend expands compressed
# instructions before D. (old, new) in EARLY_JUMP, after EARLY_RET:
EARLY_C = {
    "static": (
        (" && !(d_is_jal ? fd_cir[21] : fd_cir[8]) &&", " &&"),),
    "static_ret": (
        ("(d_is_jal && !fd_cir[21] || d_is_backbr && !fd_cir[8] || d_is_ret && !d_ra[1])",
         "(d_is_jal || d_is_backbr || d_is_ret)"),)}
EARLY_C_ALL = (
    ("// branch. Not for a target that isn't word-aligned: X raises that exception.\n", "// branch.\n"),
    ("d_jumped ? 32'd4 : d_addr_offs", "!d_jumped ? d_addr_offs : fd_cir_is_32bit ? 32'd4 : 32'd2"))


# Zcmp: (old, new) in EARLY_JUMP, after EARLY_C. A bus error in the halfword behind the return is not the return's.
EARLY_ZCMP = (
    ("!d_starved && ~|fd_cir_err &&", "!d_starved && !fd_cir_err[0] && !(fd_cir_is_32bit && fd_cir_err[1]) &&"),
    ("wire d_jumped = d_jump_done || d_jump_req && f_jump_rdy;\n",
     "wire d_jumped = d_jump_done || d_jump_req && f_jump_rdy;\n\n"
     "// The return in cm.popret and cm.popretz leaves D only after its jump: one from X would flush the stack\n"
     "// pointer's update behind it.\n"
     "assign d_ret_wait = fd_cir_uop_nonfinal && !fd_cir_uop_no_pc_update && !d_jumped;\n"))
# Decode outputs registered into X only with Zcmp, as DX_REGS
DX_ZCMP = dict(d_no_pc_increment=("1", None), d_uninterruptible=("1", "1'b0"))


def zcmp(p, txt):
    """Let the three-stage core use decode's micro-op signals."""
    return replace_once(txt, "			xm_no_pc_increment <= 1'b0;", "			xm_no_pc_increment <= d_no_pc_increment;",
                        "core template changed: review zcmp()")


# Branch predictor. (old, new) in the three-stage core: Hazard3's logic.
BP_THREE = (
    ("wire              x_branch_cmp = x_branch_cmp_noinvert;\n"
     "wire              x_branch_was_predicted = 1'b0; // for the RVFI monitor\n"
     "wire              x_predbranch_refetch = 1'b0;   // for the RVFI monitor\n",
     "// The fetch has already followed a predicted branch: its condition is inverted and it jumps to the next instruction\n"
     "wire              x_branch_was_predicted = fd_cir_predbranch[0];\n"
     "wire              x_branch_cmp = x_branch_cmp_noinvert ^ x_branch_was_predicted;\n\n"
     "// Only half of a 32-bit instruction is tagged as the predicted branch: decode jumps to the instruction itself\n"
     "wire              x_predbranch_refetch = !d_starved && fd_cir_is_32bit && ^fd_cir_predbranch;\n"),
    ("assign x_btb_set = 1'b0;\nassign x_btb_clear = 1'b0;\nassign x_btb_set_src_addr = {W_ADDR{1'b0}};\n"
     "assign x_btb_set_target_addr = {W_ADDR{1'b0}};\nassign x_btb_set_src_size = 1'b0;\n",
     "// The predictor remembers the last backward branch taken. A refetch must clear it, or it repeats for ever.\n"
     "assign x_btb_set = x_jump_req_unchecked && d_addr_offs[W_ADDR - 1] && !x_branch_was_predicted &&\n"
     "	(d_branchcond == BCOND_NZERO || d_branchcond == BCOND_ZERO);\n"
     "assign x_btb_clear = d_fence_i || (m_trap_enter_vld && m_trap_enter_rdy) ||\n"
     "	|fd_cir_predbranch && x_jump_req_unchecked;\n"
     "assign x_btb_set_src_addr = d_pc;\nassign x_btb_set_target_addr = x_jump_target;\nassign x_btb_set_src_size = fd_cir_is_32bit;\n"))
# With a stage D (before four_stage() renames decode's signals; @D_PC@ stays decode's). See "predictor" in the module doc.
BP_FOUR = (
    ("wire              x_branch_was_predicted = 1'b0; // for the RVFI monitor\n"
     "wire              x_predbranch_refetch = 1'b0;   // for the RVFI monitor\n",
     "wire              x_predbranch_refetch = d_refetch;\n"),
    (BP_THREE[1][0],
     "// The predictor remembers the last backward branch that jumped, from D (a guess) or from X. It changes only together\n"
     "// with the jump, which flushes every instruction fetched with the old entry. A refetch must clear it, or it repeats.\n"
     "assign x_btb_set = f_jump_now && (x_has_jump ? d_addr_offs[W_ADDR - 1] && d_branchcond != BCOND_ALWAYS : d_is_backbr);\n"
     "assign x_btb_clear = d_fence_i || x_flush || x_predbranch_refetch && x_jump_req && f_jump_rdy;\n"
     "assign x_btb_set_src_addr = x_has_jump ? d_pc : @D_PC@;\nassign x_btb_set_target_addr = f_jump_target;\n"
     "assign x_btb_set_src_size = x_has_jump ? dx_is_32bit : fd_cir_is_32bit;\n"))
# (old, new) in EARLY_JUMP, after the others
EARLY_BP = (
    ("wire x_has_jump  = dx_branchcond != BCOND_NEVER;\n",
     "wire x_has_jump  = dx_branchcond != BCOND_NEVER;\n"
     "// The fetch has already followed this branch; or only half of the instruction is tagged as it, and X fetches it again\n"
     "wire d_refetch   = !d_starved && fd_cir_is_32bit && ^fd_cir_predbranch;\n"
     "wire d_predicted = fd_cir_predbranch[0] && !d_refetch;\n"),
    ("!d_jump_done && !x_has_jump &&", "!d_jump_done && !x_has_jump && !d_predicted && !d_refetch &&"),
    ("	!d_jumped                        ? d_branchcond_true :\n", "	!d_jumped && !d_predicted        ? d_branchcond_true :\n"))


def predictor(p, txt):
    """Add the branch predictor to the three-stage core, or what four_stage() makes the four-stage one's from."""
    what = "core template changed: review predictor()"
    for old, new in BP_FOUR if "D" in p["stages"] else BP_THREE:
        txt = replace_once(txt, old, new, what)
    if p["fetch_queue"] == "lutram" and "D" not in p["stages"]:  # the queue relies on it; a waiting jump is sent again, so nothing else changes
        txt = replace_once(txt, "assign x_btb_set = x_jump_req_unchecked &&", "assign x_btb_set = f_jump_now && !m_trap_enter_vld && x_jump_req_unchecked &&", what)
    return replace_once(txt, "assign x_instr_ret = |df_cir_use &&", "assign x_instr_ret = |df_cir_use && !x_predbranch_refetch &&", what)


def four_stage(p, txt):
    """Three-stage core -> F, D, X, M (see the module doc)."""
    dx_regs = {**DX_REGS, **(DX_ZCMP if p["zcmp"] else {}), **(dict(d_refetch=("1", "1'b0")) if p["bp"] else {})}
    early = p["early_jump"] != "none"
    early_jump = EARLY_JUMP
    what = "core template changed: review four_stage()"
    mark = "// Pipe Stage X (Execution Logic)\n"
    head, x = replace_once(txt, mark, "\0", what).split("\0")
    # Exceptions return to the oldest instruction after M: X's, or with X empty, decode's PC.
    x = replace_once(x, "assign m_exception_return_addr = d_pc -", "assign m_exception_return_addr = (dx_vld ? dx_pc : @D_PC@) -", what)
    if p["pmp"]:  # A write to the PMP refetches what follows it: from X's PC too, not decode's (which Hazard3 uses)
        x = replace_once(x, "	.debug_dpc_rdata            (debug_dpc_rdata),\n",
                         "	.debug_dpc_rdata            (dx_vld ? dx_pc : @D_PC@), // where to refetch from\n", what)
    for name in dx_regs:
        x = re.sub(rf"\b{name}\b", dx(name), x)
    x = x.replace("@D_PC@", "d_pc")
    x = re.sub(r"\bd_starved\b", "!dx_vld", x)
    x = re.sub(r"\bfd_cir\b", "dx_cir", x)
    x = re.sub(r"\bf_(rs[12])_(coarse|fine)\b", r"d_\1_raw", x)
    x = replace_once(x, "|df_cir_use", "dx_vld && !x_stall" + (" && !dx_no_pc_increment" if p["zcmp"] else ""), what)
    x = replace_once(x, "df_cir_use == 2'd2", "dx_is_32bit" if p["c"] else "1'b1 /* no C extension */", what)
    x = replace_once(x, "assign x_jump_req = x_jump_req_unchecked && !x_jump_misaligned;",
                     "assign x_jump_req = x_jump_req_unchecked && !x_jump_misaligned && !x_jump_done;", what)
    if early:
        x = replace_once(x, "assign f_jump_req = x_jump_req || m_trap_enter_vld;",
                         "assign f_jump_req = x_jump_req || m_trap_enter_vld || d_jump_req;", what)
        x = replace_once(x, "m_trap_addr : x_jump_target;", "m_trap_addr : x_has_jump ? x_jump_target : d_jump_target;", what)
    x = replace_once(x, "assign x_jump_not_except = !m_trap_enter_vld;", "assign x_jump_not_except = " +
                     ("!m_trap_enter_vld && !x_has_jump;" if early else "1'b0;"), what)
    if p["early_jump"] == "static_ret":
        for old, new in EARLY_RET:
            early_jump = replace_once(early_jump, old, new, "EARLY_JUMP")
    if early and p["c"]:
        for old, new in EARLY_C[p["early_jump"]] + EARLY_C_ALL:
            early_jump = replace_once(early_jump, old, new, "EARLY_JUMP")
    if p["zcmp"]:
        for old, new in EARLY_ZCMP:
            early_jump = replace_once(early_jump, old, new, "EARLY_JUMP")
        head = replace_once(head, "wire x_stall;\n", "wire x_stall;\nwire d_ret_wait; // D keeps a micro-op return until its jump is out\n", what)
    if p["bp"]:
        for old, new in EARLY_BP:
            early_jump = replace_once(early_jump, old, new, "EARLY_JUMP")
    if p["early_jump"] == "static_ret":
        x = replace_once(x, "`ifdef RISCV_FORMAL\n", RA_COPY + "`ifdef RISCV_FORMAL\n", what)
        x = replace_once(x, "reg  [W_REGADDR-1:0] xm_rd;\n", "", what)
        early_jump = "reg  [W_REGADDR-1:0] xm_rd;\n" + early_jump
    head = replace_once(head, ".x_stall                 (x_stall),", f".x_stall                 (x_hold{' || d_ret_wait' if p['zcmp'] else ''}),", what)
    head = replace_once(head, "wire x_stall;\n", "wire x_stall;\nwire x_hold; // X holds an instruction and can't take D's\n", what)

    def value(name):
        return name + "_x" if early and name in ("d_branchcond", "d_addr_offs") else name
    ctrl = {n: b for n, (_, b) in dx_regs.items() if b}
    regs = "".join(f"reg  {'' if w == '1' else f'[{w}-1:0] '}{dx(n)};\n" for n, (w, _) in dx_regs.items())
    regs = regs.replace("[3-1:0]", "[2:0]").replace("[7-1:0]", "[6:0]").replace("[2-1:0]", "[1:0]")
    stage = f"""// Pipeline registers between D (decode, register file read) and X

reg  dx_vld;
reg  [31:0] dx_cir;
{"reg  dx_is_32bit;" + chr(10) if p["c"] else ""}{regs}
assign x_hold = dx_vld && x_stall;

// Register numbers for the register file and the bypass selects ({'fd_cir is expanded' if p['c'] else 'no C extension'})
wire [W_REGADDR-1:0] d_rs1_raw = fd_cir[19:15];
wire [W_REGADDR-1:0] d_rs2_raw = fd_cir[24:20];

wire x_jump_req;
wire m_trap_enter_vld;

// A trap or a jump from X flushes D; a trap also flushes X.
wire x_flush = m_trap_enter_vld && f_jump_rdy;
wire d_flush = x_flush || x_jump_req && f_jump_rdy;

// X has sent its jump but is still stalled: don't send it again.
reg x_jump_done;
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n)
		x_jump_done <= 1'b0;
	else
		x_jump_done <= (x_jump_done || x_jump_req && f_jump_rdy) && x_stall && !x_flush;
end

{"wire d_jump_req;" + chr(10) + early_jump if early else ""}always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		dx_vld <= 1'b0;
{"".join(f"{chr(9)*2}{dx(n)} <= {b};{chr(10)}" for n, b in ctrl.items())}	end else if (x_flush || !x_hold) begin
		if (d_starved || d_flush{' || d_ret_wait' if p['zcmp'] else ''}) begin
			dx_vld <= 1'b0;
{"".join(f"{chr(9)*3}{dx(n)} <= {b};{chr(10)}" for n, b in ctrl.items())}		end else begin
			dx_vld <= 1'b1;
{"".join(f"{chr(9)*3}{dx(n)} <= {value(n)};{chr(10)}" for n in ctrl)}		end
	end
end

always @ (posedge clk) begin
	if (!x_hold) begin
		dx_cir <= fd_cir;
{chr(9) * 2 + "dx_is_32bit <= fd_cir_is_32bit;" + chr(10) if p["c"] else ""}{"".join(f"{chr(9)*2}{dx(n)} <= {value(n)};{chr(10)}" for n in dx_regs if n not in ctrl)}	end
end

// ----------------------------------------------------------------------------
"""
    # The stage logic declares these two early:
    for decl in ("wire x_jump_req;\n", "wire                 m_trap_enter_vld;\n"):
        x = replace_once(x, decl, "", what)
    return head + stage + mark + x


def capture(p, txt):
    """operand_hold "capture", applied to a four-stage core (see the module doc)."""
    t = txt
    what = "four-stage core changed: review capture()"

    def r(old, new, n=1):
        nonlocal t
        assert t.count(old) == n, f"{what}: {t.count(old)} of {old!r}"
        t = t.replace(old, new)

    def rx(old, new, n):
        nonlocal t
        t, k = re.subn(old, new, t)
        assert k == n, f"{what}: {k} of {old!r}"

    # Register numbers and function codes: fields of dx_cir instead of registers of their own
    i=t.index("reg [W_REGADDR-1:0] d_rs1_predecoded;"); j=t.index("wire [W_REGADDR-1:0] d_rs1_predecoded_nxt")
    t=t[:i]+"wire [W_REGADDR-1:0] d_rs1_predecoded = dx_cir[19:15] & REGADDR_MASK;\nwire [W_REGADDR-1:0] d_rs2_predecoded = dx_cir[24:20] & REGADDR_MASK;\n\n"+t[j:]
    for k,f in (('1','19:15'),('2','24:20')):
        r(f"reg  [W_REGADDR-1:0] dx_rs{k};",f"reg  dx_rs{k}_used;\nwire [W_REGADDR-1:0] dx_rs{k} = dx_cir[{f}] & {{W_REGADDR{{dx_rs{k}_used}}}} & REGADDR_MASK;")
        r(f"dx_rs{k} <= {{W_REGADDR{{1'b0}}}};",f"dx_rs{k}_used <= 1'b0;",2)
        r(f"dx_rs{k} <= d_rs{k};",f"dx_rs{k}_used <= |d_rs{k};")
        rx(rf"\|(xm_rd|mw_rd) && \1 == dx_rs{k};",rf"dx_rs{k}_used && \1 == (dx_cir[{f}] & REGADDR_MASK);",2)
    r(".funct3_32b (dx_funct3_32b)",".funct3_32b (dx_cir[14:12])"); r(".funct7_32b (dx_funct7_32b)",".funct7_32b (dx_cir[31:25])")

    # One PC for exceptions. With X empty, dx_pc follows decode's PC a cycle late. That only matters after a
    # flush: otherwise decode's PC doesn't change while X is empty, and only an interrupt can come that early.
    r("(dx_vld ? dx_pc : d_pc) - (","dx_pc - (")
    if p["pmp"]:
        r("(dx_vld ? dx_pc : d_pc),", "(dx_pc),")
    un = "dx_uninterruptible" if p["zcmp"] else "d_uninterruptible"
    r(f"(m_delay_irq_entry || {un})",f"(m_delay_irq_entry || {un} || d_flushed)")
    r("reg x_jump_done;\n","// The cycle after a flush, dx_pc isn't the next instruction's PC yet: no interrupts.\nreg d_flushed;\nalways @ (posedge clk or negedge rst_n) begin\n	if (!rst_n)\n		d_flushed <= 1'b1;\n	else\n		d_flushed <= d_flush;\nend\n\nreg x_jump_done;\n")

    # No writeback buffer: operand registers and xm_result take M's result as it is written.
    # The immediate shares rs2's operand register; no instruction needs both in the ALU.
    r("	if (dx_alusrc_b)\n		x_op_b = dx_imm;\n	else\n		x_op_b = x_rs2_bypass;", "	x_op_b = x_rs2_bypass; // or the immediate")
    r("reg  [W_REGADDR-1:0] mw_rd;\nreg  [W_DATA-1:0]    mw_result;\n","")
    r("wire [W_REGADDR-1:0] mw_rd_nxt;\n","")
    rx(r"wire x_rs[12]_hit_mw = .*\n","",2)
    i=t.index("wire [2:0] x_rs1_select_regs_xm_mw_starved"); j=t.index("always @ (*) begin\n	if (" + ("x_amo_phase == 3'h2)" if p["a"] else "dx_alusrc_a)"))
    t=t[:i]+"""// rs1 comes from M's instruction, or from its operand register
reg x_rs1_from_xm;
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n)
		x_rs1_from_xm <= 1'b0;
	else
		x_rs1_from_xm <=
			x_operand_hold ? |d_rs1_predecoded && m_stall && xm_rd == d_rs1_predecoded :
			!dx_vld        ? |(d_rs1_raw & REGADDR_MASK) && m_stall && xm_rd == (d_rs1_raw & REGADDR_MASK) :
			                 |(d_rs1_raw & REGADDR_MASK) && !m_trap_enter_soon && dx_rd == (d_rs1_raw & REGADDR_MASK);
end
assign x_rs1_bypass = x_rs1_from_xm ? xm_result : x_rdata1;
assign x_rs2_bypass = x_rdata2;

"""+t[j:]
    alu = "dx_aluop == ALUOP_MULDIV ? x_muldiv_result : x_alu_result;" if p["m"] else "x_alu_result;"
    if p["fast_mul"]:
        alu = "|MUL_FASTER && x_use_fast_mul ? m_fast_mul_result : " + alu
    if p["a"]:
        alu = "x_amo_phase == 3'h3 ? x_rs2_bypass : x_amo_phase == 3'h1 ? m_result : " + alu
    r("		xm_result <= dx_csr_ren ? x_csr_rdata : " + alu,"		// Store data can come from the instruction ahead; anything else that needs it stalls.\n		xm_result <= dx_csr_ren ? x_csr_rdata : x_rs2_hit_xm ? m_result : " + alu)
    r("reg  [1:0]           xm_addr_align;\n","reg  [1:0]           xm_addr_align;\nreg [W_DATA-1:0] m_result;\n"); r("reg [W_DATA-1:0] m_wdata;\nreg [W_DATA-1:0] m_result;\n","reg [W_DATA-1:0] m_wdata;\n")
    i=t.index("	// Local forwarding of store data\n"); j=t.index("	// Replicate store data"); t=t[:i]+"	m_wdata = xm_result;\n"+t[j:]
    i=t.index("always @ (posedge clk or negedge rst_n) begin\n	if (!rst_n) begin\n		mw_result"); j=t.index("// A held operand loads only"); t=t[:i]+t[j:]
    i=t.index("always @ (posedge clk) begin\n	if (!x_operand_hold || (|mw_rd"); j=t.index("always @ (posedge clk or negedge rst_n) begin\n	if (!rst_n)\n		d_ra")
    t=t[:i]+"""wire [W_REGADDR-1:0] opreg_rs1 = x_operand_hold ? d_rs1_predecoded : d_rs1_raw & REGADDR_MASK;
wire [W_REGADDR-1:0] opreg_rs2 = x_operand_hold ? d_rs2_predecoded : d_rs2_raw & REGADDR_MASK;
wire opreg_rs1_hit = m_reg_wen && xm_rd == opreg_rs1;
wire opreg_rs2_hit = m_reg_wen && xm_rd == opreg_rs2;

always @ (posedge clk) begin
	if (!x_operand_hold && ~|(d_rs1_raw & REGADDR_MASK))
		x_rdata1 <= {W_DATA{1'b0}};
	else if (!x_operand_hold || opreg_rs1_hit)
		x_rdata1 <= opreg_rs1_hit ? m_result : regs[d_rs1_raw];
end

always @ (posedge clk) begin
	if (!x_operand_hold && !d_alusrc_b && ~|(d_rs2_raw & REGADDR_MASK))
		x_rdata2 <= {W_DATA{1'b0}};
	else if (!x_operand_hold || opreg_rs2_hit && !dx_alusrc_b)
		x_rdata2 <= !x_operand_hold && d_alusrc_b ? d_imm : opreg_rs2_hit ? m_result : regs[d_rs2_raw];
end

"""+t[j:]
    # A return's rs1 is x1, so the register file already reads its target. Only x1's bit 1 is copied, to know
    # early that the target is misaligned.
    r("reg  [W_ADDR-1:0] d_ra; // copy of x1, for returns", "reg  d_ra_misaligned; // copy of x1's bit 1, for returns\n"
      "reg  [W_DATA-1:0] regs [0:EXTENSION_E ? 15 : 31];\nwire [W_DATA-1:0] d_rs1_rdata = regs[d_rs1_raw];")
    r("reg [W_DATA-1:0] regs [0:EXTENSION_E ? 15 : 31];\n\n", "")
    if not p["c"]:
        r("d_is_ret && !d_ra[1]", "d_is_ret && !d_ra_misaligned")
    r("{d_ra[W_ADDR-1:1], 1'b0}", "{d_rs1_rdata[W_ADDR-1:1], 1'b0}")
    r("d_ra <= {{W_ADDR-2{1'b0}}, 2'b10};", "d_ra_misaligned <= 1'b1;")
    r("		d_ra <= m_result;", "		d_ra_misaligned <= m_result[1];")
    if p["c"]:  # every return target is aligned, so no copy of x1 at all
        r("reg  d_ra_misaligned; // copy of x1's bit 1, for returns\n", "")
        i = t.index("always @ (posedge clk or negedge rst_n) begin\n	if (!rst_n)\n		d_ra_misaligned")
        t = t[:i] + t[t.index("`ifdef RISCV_FORMAL\n", i):]
        assert "d_ra_mis" not in t, what
    r("m_result : regs[d_rs1_raw]", "m_result : d_rs1_rdata")
    assert not re.search(r"\bmw_|dx_imm\b(?!;| <=)", t), what
    return t


OPERAND_SWAP = """\
// Instructions whose operands can change places: add, xor, or, and, xnor, mul, mulh, mulhu, min, max, beq, bne.
// Their rs1 and rs2 do so if rs2 is the result of the instruction ahead: only rs1 has a path from M.
wire d_commutes =
	fd_cir[6:2] == 5'b11000 ? fd_cir[14:13] == 2'b00 :
	fd_cir[6:2] == 5'b01100 && (
		fd_cir[31:25] == 7'h00 ? fd_cir[14:12] == 3'h0 || fd_cir[14] && fd_cir[13:12] != 2'b01 :
		fd_cir[31:25] == 7'h01 ? fd_cir[14:12] == 3'h0 || fd_cir[14:12] == 3'h1 || fd_cir[14:12] == 3'h3 :
		fd_cir[31:25] == 7'h05 ? fd_cir[14] :
		fd_cir[31:25] == 7'h20 && fd_cir[14:12] == 3'h4);
wire d_swap = d_commutes && |dx_rd && dx_rd == (d_rs2_raw & REGADDR_MASK);
wire [W_REGADDR-1:0] d_opr1 = d_swap ? d_rs2_raw : d_rs1_raw;
wire [W_REGADDR-1:0] d_opr2 = d_swap ? d_rs1_raw : d_rs2_raw;
wire [W_DATA-1:0] d_rs2_rdata = regs[d_rs2_raw];

"""


def operand_swap(txt):
    """operand_swap, applied to a core with operand_hold = capture. The register file is read as before and the values
    change places behind it, as an early return uses what rs1 reads."""
    what = "capture() changed: review operand_swap()"
    for old, new in (
            ("always @ (posedge clk) begin\n	if (!x_hold) begin\n		dx_cir <= fd_cir;\n",
             OPERAND_SWAP + "always @ (posedge clk) begin\n	if (!x_hold) begin\n"
             "		dx_cir <= {fd_cir[31:25], d_opr2, d_opr1, fd_cir[14:0]};\n"),
            ("			dx_rs1_used <= |d_rs1;\n			dx_rs2_used <= |d_rs2;\n",
             "			dx_rs1_used <= d_swap ? |d_rs2 : |d_rs1;\n			dx_rs2_used <= d_swap ? |d_rs1 : |d_rs2;\n"),
            ("|(d_rs1_raw & REGADDR_MASK) && m_stall && xm_rd == (d_rs1_raw & REGADDR_MASK)",
             "|(d_opr1 & REGADDR_MASK) && m_stall && xm_rd == (d_opr1 & REGADDR_MASK)"),
            ("|(d_rs1_raw & REGADDR_MASK) && !m_trap_enter_soon && dx_rd == (d_rs1_raw & REGADDR_MASK)",
             "|(d_rs1_raw & REGADDR_MASK) && !m_trap_enter_soon && dx_rd == (d_rs1_raw & REGADDR_MASK) ||\n"
             "			                 d_swap && !m_trap_enter_soon"),
            ("x_operand_hold ? d_rs1_predecoded : d_rs1_raw & REGADDR_MASK;", "x_operand_hold ? d_rs1_predecoded : d_opr1 & REGADDR_MASK;"),
            ("x_operand_hold ? d_rs2_predecoded : d_rs2_raw & REGADDR_MASK;", "x_operand_hold ? d_rs2_predecoded : d_opr2 & REGADDR_MASK;"),
            ("if (!x_operand_hold && ~|(d_rs1_raw & REGADDR_MASK))", "if (!x_operand_hold && ~|(d_opr1 & REGADDR_MASK))"),
            ("if (!x_operand_hold && !d_alusrc_b && ~|(d_rs2_raw & REGADDR_MASK))", "if (!x_operand_hold && !d_alusrc_b && ~|(d_opr2 & REGADDR_MASK))"),
            ("opreg_rs1_hit ? m_result : d_rs1_rdata;", "opreg_rs1_hit ? m_result : d_swap ? d_rs2_rdata : d_rs1_rdata;"),
            ("opreg_rs2_hit ? m_result : regs[d_rs2_raw];", "opreg_rs2_hit ? m_result : d_swap ? d_rs1_rdata : d_rs2_rdata;")):
        txt = replace_once(txt, old, new, what)
    return txt


# The monitor reports the operands as the instruction names them
SWAP_MONITOR = """\
reg rvfm_x_swap, rvfm_m_swap, rvfi_swap_r;
always @ (posedge clk) begin
	if (!x_hold) rvfm_x_swap <= d_swap;
	if (!x_stall) rvfm_m_swap <= rvfm_x_swap;
	rvfi_swap_r <= rvfm_m_swap;
end
assign rvfi_rs1_addr = rvfi_swap_r ? rvfi_rs2_addr_r : rvfi_rs1_addr_r;
assign rvfi_rs2_addr = rvfi_swap_r ? rvfi_rs1_addr_r : rvfi_rs2_addr_r;
assign rvfi_rs1_rdata = rvfi_swap_r ? rvfi_rs2_rdata_r : rvfi_rs1_rdata_r;
assign rvfi_rs2_rdata = rvfi_swap_r ? rvfi_rs1_rdata_r : rvfi_rs2_rdata_r;
"""


CAPTURE_MONITOR = """\
// The last result written, for the monitor only: the core keeps no copy
reg [4:0]  mw_rd;
reg [31:0] mw_result;
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		mw_rd <= 5'h0;
		mw_result <= 32'h0;
	end else if (m_reg_wen_if_nonzero) begin
		mw_rd <= xm_rd;
		mw_result <= m_result;
	end
end

"""


def monitor_text(p):
    """Hazard3's RVFI monitor for a core it doesn't fit. Observation logic only.

    Jumps from M: stock's version takes an instruction's next PC from the jump request made while it
    is in X; here that request belongs to the instruction ahead.
    Stage D: the instruction in X is in dx_*, not in the frontend's CIR, and only a request made by
    X itself is its jump. The target of an early jump travels from D with its instruction."""
    with open(os.path.join(ROOT, "third_party", "Hazard3", "hdl", "hazard3_rvfi_monitor.vh")) as f:
        txt = f.read()
    what = "hazard3_rvfi_monitor.vh changed: review monitor_text()"
    if "D" in p["stages"]:
        early = p["early_jump"] != "none"
        jumped, target = ("d_jumped || d_predicted && (d_branchcond_true == BCOND_ZERO || d_branchcond_true == BCOND_NZERO)", "d_jumped ? d_jump_target : d_btb_target_addr") if p["bp"] else ("d_jumped", "d_jump_target")
        for old, new in (
                ("wire rvfm_x_valid = fd_cir_vld >= 2 || (fd_cir_vld >= 1 && fd_cir_raw[1:0] != 2'b11);",
                 "wire rvfm_x_valid = dx_vld;\n\n// D's instruction as fetched, and where its early jump went\n"
                 "reg [31:0] rvfm_x_raw;\nreg        rvfm_x_early;\nreg [31:0] rvfm_x_early_target;\n"
                 "always @ (posedge clk) begin\n\tif (!x_hold) begin\n\t\trvfm_x_raw <= fd_cir_raw;\n"
                 f"\t\trvfm_x_early <= {jumped if early else chr(49) + chr(39) + 'b0'};\n"
                 f"\t\trvfm_x_early_target <= {target if early else '32' + chr(39) + 'd0'};\n\tend\nend"),
                ("rvfm_m_valid <= |df_cir_use &&", "rvfm_m_valid <= dx_vld &&"),
                ("{fd_cir_raw[31:16] & {16{df_cir_use[1]}}, fd_cir_raw[15:0]}", "{rvfm_x_raw[31:16] & {16{dx_is_32bit}}, rvfm_x_raw[15:0]}" if p["c"] else "rvfm_x_raw"),
                ("	if (d_rd != 5'h0)", "	if (dx_rd != 5'h0)"),
                ("	d_starved ||\n", "	!dx_vld ||\n"),
                ("end else if (f_jump_now && !(m_trap", "end else if (f_jump_now && x_jump_req && !(m_trap"),
                ("rvfm_xm_pc <= d_pc;", "rvfm_xm_pc <= dx_pc;"),
                ("f_jump_now        ? f_jump_target            :", "f_jump_now && x_jump_req ? f_jump_target     :"),
                ("x_branch_was_predicted && (d_branchcond == BCOND_ZERO || d_branchcond == BCOND_NZERO) ?\n"
                 "				                    d_btb_target_addr        :",
                 "rvfm_x_early      ? rvfm_x_early_target      :"),
                ("d_pc + (fd_cir_raw[1:0] == 2'b11 ? 32'h4 : 32'h2)", "dx_pc + (dx_is_32bit ? 32'h4 : 32'h2)" if p["c"] else "dx_pc + 32'h4"),
                ("|d_rs1 ? x_rs1", "|dx_rs1 ? x_rs1"), ("|d_rs2 ? x_rs2", "|dx_rs2 ? x_rs2")):
            txt = replace_once(txt, old, new, what)
        if p["zcmp"]:  # only the last micro-op retires; its next PC is where the return went
            for old, new in (
                    ("rvfm_m_valid <= dx_vld &&", "rvfm_m_valid <= dx_vld && !dx_no_pc_increment &&"),
                    ("	fd_cir_uop_nonfinal ||\n", "	dx_no_pc_increment ||\n"),
                    ("if (!(fd_cir_is_uop && fd_cir_uop_atomic)) begin", "if (!dx_uninterruptible) begin"),
                    ("(x_stall || (fd_cir_is_uop && fd_cir_uop_nonfinal))", "x_stall"),
                    ("!x_stall && !(fd_cir_is_uop && fd_cir_uop_nonfinal)", "!x_stall"),
                    (f"		rvfm_x_early <= {jumped};\n		rvfm_x_early_target <= {target};\n",
                     "		if (!(d_uninterruptible && !d_no_pc_increment)) begin // the last micro-op keeps the return's\n"
                     f"			rvfm_x_early <= {jumped};\n			rvfm_x_early_target <= {target};\n		end\n")):
                txt = replace_once(txt, old, new, what)
        if p["a"]:  # the word an AMO reads replaces rs2
            txt = replace_once(txt, "|dx_rs2 ? x_rs2_bypass", "|dx_rs2 ? (x_amo_phase != 3'h0 && rvfm_amo_replaced ? rvfm_amo_rs2 : x_rs2_bypass)", what)
            txt = ("reg [31:0] rvfm_amo_rs2;\nreg rvfm_amo_replaced; // not if it traps before the write\n"
                   "always @ (posedge clk) begin\n	if (x_amo_phase == 3'h1) rvfm_amo_rs2 <= x_rs2_bypass;\n"
                   "	if (!rst_n || x_amo_phase == 3'h0) rvfm_amo_replaced <= 1'b0;\n"
                   "	else if (x_amo_phase == 3'h2 && bus_aph_ready_d && !m_trap_enter_soon) rvfm_amo_replaced <= 1'b1;\nend\n\n" + txt)
        if p["operand_hold"] == "capture":
            txt = CAPTURE_MONITOR + txt
        if p["operand_swap"]:
            txt = replace_once(txt, "assign rvfi_rs1_addr = rvfi_rs1_addr_r;\nassign rvfi_rs2_addr = rvfi_rs2_addr_r;\n"
                               "assign rvfi_rs1_rdata = rvfi_rs1_rdata_r;\nassign rvfi_rs2_rdata = rvfi_rs2_rdata_r;\n", SWAP_MONITOR, what)
        return txt
    for old, new in (
            # The instruction behind a jump is squashed:
            ("!x_predbranch_refetch && !(m_trap_enter_vld", "!x_predbranch_refetch && !xm_jump_vld && !(m_trap_enter_vld"),
            # No jump is issued by an instruction that is still in X:
            ("end else if (f_jump_now && !(m_trap_enter_vld", "end else if (1'b0 && !(m_trap_enter_vld"),
            ("f_jump_now        ? f_jump_target            :", "x_jump_req        ? x_jump_target            :")):
        txt = replace_once(txt, old, new, what)
    return txt


# Hazard3's sequential multiplier/divider in X: X starts it once its operands are ready, then stalls until the
# result is there. A trap ahead of it stops it.
MULDIV = """\
// Multiply/divide

wire [W_DATA-1:0] x_muldiv_result;

generate
if (1) begin: has_muldiv // the names in Hazard3's core, for zh_gen.py equiv
wire              x_muldiv_op_rdy;
wire              x_muldiv_result_vld;
wire [W_DATA-1:0] x_muldiv_result_h;
wire [W_DATA-1:0] x_muldiv_result_l;

reg x_muldiv_posted;
wire x_muldiv_kill = m_trap_enter_soon;
wire x_muldiv_op_vld = d_aluop == ALUOP_MULDIV &&
	!(x_muldiv_posted || x_stall_on_raw || x_muldiv_kill);

always @ (posedge clk or negedge rst_n)
	if (!rst_n)
		x_muldiv_posted <= 1'b0;
	else
		x_muldiv_posted <= (x_muldiv_posted || (x_muldiv_op_vld && x_muldiv_op_rdy)) && x_stall;

hazard3_muldiv_seq #(
`include "hazard3_config_inst.vh"
) muldiv (
	.clk        (clk),
	.rst_n      (rst_n),
	.op         (d_mulop),
	.op_vld     (x_muldiv_op_vld),
	.op_rdy     (x_muldiv_op_rdy),
	.op_kill    (x_muldiv_kill),
	.op_a       (x_rs1_bypass),
	.op_b       (x_rs2_bypass),
	.result_h   (x_muldiv_result_h),
	.result_l   (x_muldiv_result_l),
	.result_vld (x_muldiv_result_vld)
);

wire x_muldiv_result_is_high =
	d_mulop == M_OP_MULH ||
	d_mulop == M_OP_MULHSU ||
	d_mulop == M_OP_MULHU ||
	d_mulop == M_OP_REM ||
	d_mulop == M_OP_REMU;
assign x_muldiv_result = x_muldiv_result_is_high ? x_muldiv_result_h : x_muldiv_result_l;
assign x_stall_muldiv = x_muldiv_op_vld || !x_muldiv_result_vld;
end
endgenerate

"""


def muldiv(p, txt):
    """Add multiply/divide to the three-stage core."""
    what = "core template changed: review muldiv()"
    txt = replace_once(txt, "wire x_stall_on_fence;\nwire x_jump_req;\n",
                       "wire x_stall_on_fence;\nwire x_stall_muldiv;\nwire x_jump_req;\n", what)
    txt = replace_once(txt, "	x_stall_on_fence ||\n", "	x_stall_on_fence ||\n	x_stall_muldiv ||\n", what)
    txt = replace_once(txt, "// Branch handling\n", MULDIV + "// Branch handling\n", what)
    return replace_once(txt, "xm_result <= d_csr_ren ? x_csr_rdata : x_alu_result;",
                        "xm_result <= d_csr_ren ? x_csr_rdata : d_aluop == ALUOP_MULDIV ? x_muldiv_result : x_alu_result;", what)


# Hazard3's fast multiplier (MUL_FAST): one hardware multiply, which gives its result at the end of X (MUL_FASTER), or
# registers its operands and gives it in M; then an instruction that needs it waits for a cycle, as after a load.
FAST_MUL = """\
wire [W_DATA-1:0] m_fast_mul_result;
wire x_use_fast_mul = d_aluop == ALUOP_MULDIV && (
	d_mulop == M_OP_MUL || d_mulop == M_OP_MULH || d_mulop == M_OP_MULHU || d_mulop == M_OP_MULHSU
);

"""
FAST_MUL_UNIT = """\
if (1) begin: has_fast_mul
wire x_issue_fast_mul = x_use_fast_mul && |d_rd && !x_stall && !MUL_FASTER;

hazard3_mul_fast #(
`include "hazard3_config_inst.vh"
) mul_fast (
	.clk        (clk),
	.rst_n      (rst_n),
	.op         (d_mulop),
	.op_vld     (x_issue_fast_mul),
	.op_a       (x_rs1_bypass),
	.op_b       (x_rs2_bypass),
	.result     (m_fast_mul_result),
	.result_vld (m_fast_mul_result_vld)
);
end
end
endgenerate
"""


def fast_mul(txt):
    """Add the fast multiplier to the three-stage core with multiply/divide (and atomics)."""
    what = "MULDIV or the core template changed: review fast_mul()"
    txt = replace_once(txt, "// Multiply/divide\n\nwire [W_DATA-1:0] x_muldiv_result;\n",
                       "// Multiply/divide\n\nwire [W_DATA-1:0] x_muldiv_result;\n" + FAST_MUL, what)
    txt = replace_once(txt, "wire x_muldiv_op_vld = d_aluop == ALUOP_MULDIV &&\n", "wire x_muldiv_op_vld = d_aluop == ALUOP_MULDIV && !x_use_fast_mul &&\n", what)
    old = "assign x_stall_muldiv = x_muldiv_op_vld || !x_muldiv_result_vld;\n"
    txt = replace_once(txt, old + "end\nendgenerate\n", old + "\n" + FAST_MUL_UNIT, what)
    txt = replace_once(txt, "d_aluop == ALUOP_MULDIV ? x_muldiv_result :",
                       "|MUL_FASTER && x_use_fast_mul ? m_fast_mul_result : d_aluop == ALUOP_MULDIV ? x_muldiv_result :", what)
    txt = replace_once(txt, "wire m_generating_result =", "wire m_fast_mul_result_vld;\nwire m_generating_result = m_fast_mul_result_vld ||", what)
    return replace_once(txt, "	end else begin\n		m_result = xm_result;\n",
                        "	end else if (m_fast_mul_result_vld) begin\n		m_result = m_fast_mul_result;\n	end else begin\n		m_result = xm_result;\n", what)


def muldiv_four_stage(txt):
    """With a stage D: the operation is the instruction's funct3. An empty X holds stale control
    signals, so only a valid instruction may start it, and a flush of X also forgets that it was started."""
    what = "MULDIV or four_stage() changed: review muldiv_four_stage()"
    txt = re.sub(r"\(d_mulop\)(?=,\n\t\.op_vld)", "(dx_cir[14:12])", txt)
    txt = re.sub(r"\bd_mulop ==", "dx_cir[14:12] ==", txt)
    txt = replace_once(txt, "wire x_muldiv_op_vld = dx_aluop", "wire x_muldiv_op_vld = dx_vld && dx_aluop", what)
    txt = replace_once(txt, "x_muldiv_op_rdy)) && x_stall;", "x_muldiv_op_rdy)) && x_stall && !x_flush;", what)
    assert txt.count("d_mulop") == 3 and txt.count("dx_cir[14:12]") >= 6, what  # wire, decode port
    return txt


# Hazard3's atomics. An AMO stays in X for two bus transfers; x_amo_phase: 0 and 1 are the read's address and data
# phase, 2 and 3 the write's, 4 raises the exception for a bus fault or a misaligned address.
ATOMIC_STALL = """\
// Atomics. Exclusive accesses are not pipelined on the bus.
wire d_memop_is_amo = d_memop == MEMOP_AMO;

wire x_stall_on_exclusive_overlap =
	(d_memop_is_amo || d_memop == MEMOP_SC_W || d_memop == MEMOP_LR_W) &&
	(xm_memop == MEMOP_SC_W || xm_memop == MEMOP_LR_W);

// AMOs are issued from X, with bubbles passing into M. Phases 0 to 3 are read/write address/data phases.
// Phase 4 is an error: a bus fault, a misaligned address, or no exclusive access here.
reg [2:0] x_amo_phase;
wire x_stall_on_amo = d_memop_is_amo && !m_trap_enter_soon && (
	x_amo_phase < 3'h3 || (x_amo_phase == 3'h3 && (!bus_dph_ready_d || !bus_dph_exokay_d || bus_dph_err_d))
);

"""
ATOMIC_BUS = """\
// Each phase advances only on the end of its own bus phase.
wire x_amo_bus_phase_done = x_amo_phase[0] ? bus_dph_ready_d : bus_aph_ready_d;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		x_amo_phase <= 3'h0;
	end else if (d_memop_is_amo && (
		x_amo_bus_phase_done || m_trap_enter_vld || x_unaligned_addr || x_amo_phase == 3'h4
	)) begin
		if (m_trap_enter_vld) begin
			// Bail out, squash the in-progress AMO.
			x_amo_phase <= 3'h0;
		end else if (x_stall_on_raw || x_stall_on_exclusive_overlap || m_trap_enter_soon) begin
			// The first address phase waits for an instruction ahead. Doesn't happen in later phases.
			x_amo_phase <= 3'h0;
		end else if (x_amo_phase == 3'h4) begin
			// Clear the error once it goes through to M and raises the exception
			if (!x_stall)
				x_amo_phase <= 3'h0;
		end else if (x_unaligned_addr) begin
			x_amo_phase <= 3'h4;
		end else if (x_amo_phase == 3'h1 && !bus_dph_exokay_d) begin
			// This memory doesn't support exclusive accesses.
			x_amo_phase <= 3'h4;
		end else if ((x_amo_phase == 3'h1 || x_amo_phase == 3'h3) && bus_dph_err_d) begin
			x_amo_phase <= 3'h4;
		end else if (x_amo_phase == 3'h3) begin
			x_amo_phase <= 3'h0;
		end else begin
			x_amo_phase <= x_amo_phase + 3'h1;
		end
	end
end

"""
ATOMIC_MONITOR = """\
// Local monitor: set by a load-reserved with a good response from the global monitor, cleared by any
// store-conditional or AMO and on trap exit.
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		mw_local_exclusive_reserved <= 1'b0;
	end else begin
		if (!m_stall || bus_dph_err_d) begin
			if (d_memop_is_amo) begin
				mw_local_exclusive_reserved <= 1'b0;
			end else if (xm_memop == MEMOP_SC_W && (bus_dph_ready_d || bus_dph_err_d)) begin
				mw_local_exclusive_reserved <= 1'b0;
			end else if (xm_memop == MEMOP_LR_W && bus_dph_ready_d) begin
				mw_local_exclusive_reserved <= bus_dph_exokay_d && !bus_dph_err_d;
			end
		end
		if (m_clear_excl_on_trap_exit) begin
			mw_local_exclusive_reserved <= 1'b0;
		end
	end
end

"""
# (old, new) in the three-stage core, after muldiv()
ATOMIC_EDITS = (
    ("wire m_generating_result = xm_memop < MEMOP_SW;\n",
     "wire m_generating_result = xm_memop < MEMOP_SW ||\n	xm_memop == MEMOP_LR_W || xm_memop == MEMOP_SC_W; // sc.w: its success\n"),
    ("// Loads produce their result at the end of stage M.\n", ATOMIC_STALL + "// Loads produce their result at the end of stage M.\n"),
    ("	x_stall_on_raw ||\n	x_stall_on_fence ||\n",
     "	x_stall_on_exclusive_overlap ||\n	x_stall_on_amo ||\n	x_stall_on_raw ||\n	x_stall_on_fence ||\n"),
    ("	if (d_alusrc_a)\n		x_op_a = d_pc;\n",
     "	if (x_amo_phase == 3'h2)\n		x_op_a = mw_result; // the word an AMO has read\n	else if (d_alusrc_a)\n		x_op_a = d_pc;\n"),
    ("wire x_memop_vld = d_memop != MEMOP_NONE;\n",
     "reg mw_local_exclusive_reserved;\n\nwire x_memop_vld = d_memop != MEMOP_NONE && !(\n"
     "	d_memop == MEMOP_SC_W && !mw_local_exclusive_reserved ||\n"
     "	d_memop_is_amo && x_amo_phase != 3'h0 && x_amo_phase != 3'h2\n);\n"),
    ("	d_memop == MEMOP_SH ||\n	d_memop == MEMOP_SB;\n",
     "	d_memop == MEMOP_SH ||\n	d_memop == MEMOP_SB ||\n	d_memop == MEMOP_SC_W ||\n	d_memop_is_amo && x_amo_phase == 3'h2;\n"),
    ("assign bus_aph_excl_d = 1'b0;\n",
     "assign bus_aph_excl_d = d_memop == MEMOP_LR_W || d_memop == MEMOP_SC_W || d_memop_is_amo;\n\n" + ATOMIC_BUS.rstrip("\n") + "\n"),
    ("		x_stall_on_raw ||\n		x_unaligned_addr ||\n", "		x_stall_on_raw ||\n		x_stall_on_exclusive_overlap ||\n		x_unaligned_addr ||\n"),
    ("		xm_delay_irq_entry_on_ls_stagex <= bus_aph_req_d && !bus_aph_ready_d ||\n",
     "		// Also hold off on AMOs, unless the AMO is transitioning to an address phase or completing.\n"
     "		xm_delay_irq_entry_on_ls_stagex <= bus_aph_req_d && !bus_aph_ready_d ||\n"
     "			d_memop_is_amo && !(\n"
     "				x_amo_phase == 3'h3 && bus_dph_ready_d && !bus_dph_err_d ||\n"
     "				x_amo_phase == 3'h1 && bus_dph_ready_d && !bus_dph_err_d && bus_dph_exokay_d\n"
     "			) ||\n"),
    ("	x_unaligned_addr &&  x_memop_write                       ? EXCEPT_STORE_ALIGN    :\n",
     "	x_unaligned_addr && (x_memop_write || d_memop_is_amo ||\n		x_amo_phase == 3'h4)                             ? EXCEPT_STORE_ALIGN    :\n"
     "	x_amo_phase == 3'h4                                      ? EXCEPT_STORE_FAULT    :\n"),
    ("assign m_dphase_in_flight = xm_memop != MEMOP_NONE;", "assign m_dphase_in_flight = xm_memop != MEMOP_NONE && xm_memop != MEMOP_AMO;"),
    ("	.clear_excl_on_trap_exit    (),\n", "	.clear_excl_on_trap_exit    (m_clear_excl_on_trap_exit),\n"),
    ("wire m_wfi_wakeup_req;\n", "wire m_wfi_wakeup_req;\nwire m_clear_excl_on_trap_exit;\n"),
    ("				xm_memop <= MEMOP_LBU ? EXCEPT_LOAD_FAULT", "				xm_memop <= MEMOP_LBU || xm_memop == MEMOP_LR_W ? EXCEPT_LOAD_FAULT"),
    ("	end else if (!m_stall) begin\n		xm_result <= d_csr_ren ? x_csr_rdata : ",
     "	end else if (!m_stall && !(x_amo_phase == 3'h3 && !bus_dph_ready_d)) begin\n"
     "		xm_result <= d_csr_ren ? x_csr_rdata : x_amo_phase == 3'h3 ? mw_result : "),
    ("!bus_dph_ready_d && xm_except == EXCEPT_NONE;",
     "!bus_dph_ready_d && xm_except == EXCEPT_NONE &&\n	!(xm_memop == MEMOP_SC_W && !mw_local_exclusive_reserved);"),
    ("		{MEMOP_LW  , 2'bzz}: m_rdata_pick_sext = bus_rdata_d;\n",
     "		{MEMOP_LW  , 2'bzz}: m_rdata_pick_sext = bus_rdata_d;\n		{MEMOP_LR_W, 2'bzz}: m_rdata_pick_sext = bus_rdata_d;\n"),
    ("	if (xm_memop != MEMOP_NONE) begin\n		m_result = m_rdata_pick_sext;\n",
     "	if (x_amo_phase == 3'h1) begin\n		m_result = bus_rdata_d; // keep it for the ALU\n"
     "	end else if (xm_memop == MEMOP_SC_W) begin\n"
     "		m_result = {31'h0, !(mw_local_exclusive_reserved && bus_dph_exokay_d)};\n"
     "	end else if (xm_memop != MEMOP_NONE && xm_memop != MEMOP_AMO) begin\n		m_result = m_rdata_pick_sext;\n"),
    ("// Note that exception entry prevents writeback,", ATOMIC_MONITOR + "// Note that exception entry prevents writeback,"),
    ("	end else if (m_reg_wen_if_nonzero) begin\n		mw_result <= m_result;\n",
     "	end else if (m_reg_wen_if_nonzero && !x_amo_phase[1]) begin\n		mw_result <= m_result; // not over the word an AMO has read\n"),
)


def atomics(p, txt):
    """Add the A extension to the three-stage core."""
    for old, new in ATOMIC_EDITS:
        txt = replace_once(txt, old, new, "core template changed: review ATOMIC_EDITS")
    return txt


def atomics_capture(txt):
    """Atomics with operand_hold = capture, which has no writeback buffer to keep the word that was read. It goes
    to xm_result instead, and once the write's address phase is accepted, to rs2's operand register: rs2 has
    then been used, and xm_result takes the word to write. rs1, the address, stays."""
    what = "ATOMIC_EDITS or capture() changed: review atomics_capture()"
    for old, new in (
            ("		x_op_a = mw_result; // the word", "		x_op_a = xm_result; // the word"),
            ("	end else if (!m_stall && !(x_amo_phase == 3'h3 && !bus_dph_ready_d)) begin\n",
             "	end else if (!m_stall && !(x_amo_phase == 3'h3 && !bus_dph_ready_d) && !(x_amo_phase == 3'h2 && !bus_aph_ready_d)) begin\n"),
            ("x_amo_phase == 3'h3 ? mw_result : ", "x_amo_phase == 3'h3 ? x_rs2_bypass : x_amo_phase == 3'h1 ? m_result : ")):
        txt = replace_once(txt, old, new, what)
    return txt.replace("mw_local_exclusive_reserved", "local_exclusive_reserved")


def atomics_operands(txt):
    """Second part of atomics_capture(), on the operand registers that capture() writes."""
    what = "capture() changed: review atomics_operands()"
    txt = replace_once(txt, "wire opreg_rs2_hit = m_reg_wen && xm_rd == opreg_rs2;\n",
                       "wire opreg_rs2_hit = m_reg_wen && xm_rd == opreg_rs2 ||\n"
                       "	x_amo_phase == 3'h2 && bus_aph_ready_d && !m_trap_enter_soon; // the word an AMO has read\n", what)
    return txt


PMP_UNIT = """\
// Load/store addresses are checked in time to mask the bus request. Fetch addresses are checked in the
// fetch's data phase, and a failure becomes a bus error on the instruction.
wire x_loadstore_pmp_badperm;
assign x_loadstore_pmp_fail = x_loadstore_pmp_badperm && x_memop_vld && !debug_mode;

generate
if (1) begin: have_pmp // the name in Hazard3's core, for zh_gen.py equiv
hazard3_pmp #(
`include "hazard3_config_inst.vh"
) pmp (
	.clk                       (clk),
	.rst_n                     (rst_n),

	.cfg_addr                  (x_pmp_cfg_addr),
	.cfg_wen                   (x_pmp_cfg_wen),
	.cfg_wdata                 (x_pmp_cfg_wdata),
	.cfg_rdata                 (x_pmp_cfg_rdata),

	.i_addr                    (f_pmp_i_addr),
	.i_m_mode                  (f_pmp_i_m_mode),
	.i_kill                    (f_pmp_i_kill),

	.d_addr                    (bus_haddr_d),
	.d_addr_addend_rs1         (x_rs1_bypass),
	.d_addr_addend_imm         (d_addr_offs),
	.d_addr_addend_lspair_offs ({W_ADDR{1'b0}}),
	.d_m_mode                  (x_mmode_loadstore),
	.d_write                   (bus_hwrite_d),
	.d_kill                    (x_loadstore_pmp_badperm)
);
end
endgenerate
"""

PMP_EDITS = (
    ("wire x_unaligned_addr = d_memop", """wire              x_loadstore_pmp_fail;
wire [11:0]       x_pmp_cfg_addr;
wire              x_pmp_cfg_wen;
wire [W_DATA-1:0] x_pmp_cfg_wdata;
wire [W_DATA-1:0] x_pmp_cfg_rdata;

wire x_unaligned_addr = d_memop"""),
    ("		x_unaligned_addr ||\n		m_trap_enter_soon", "		x_unaligned_addr ||\n		x_loadstore_pmp_fail ||\n		m_trap_enter_soon"),
    ("m_trap_enter_vld || x_unaligned_addr || x_amo_phase == 3'h4\n", "m_trap_enter_vld || x_unaligned_addr || x_loadstore_pmp_fail || x_amo_phase == 3'h4\n"),
    ("		end else if (x_unaligned_addr) begin\n", "		end else if (x_unaligned_addr || x_loadstore_pmp_fail) begin\n"),
    ("// No branch predictor, PMP or triggers in this feature set.", "// No branch predictor or triggers in this feature set."),
    ("assign f_pmp_i_kill = 1'b0;\n", ""),
    ("wire x_instr_ret;\n", PMP_UNIT + "\nwire x_instr_ret;\n"),
    ("	x_csr_write_is_fetch_ordered                             ? EXCEPT_REFETCH ",
     "	x_loadstore_pmp_fail && (d_memop_is_amo || bus_hwrite_d) ? EXCEPT_STORE_FAULT    :\n"
     "	x_loadstore_pmp_fail                                     ? EXCEPT_LOAD_FAULT     :\n"
     "	x_csr_write_is_fetch_ordered                             ? EXCEPT_REFETCH "),
    ("	.pmp_cfg_addr               (),\n", "	.pmp_cfg_addr               (x_pmp_cfg_addr),\n"),
    ("	.pmp_cfg_wen                (),\n", "	.pmp_cfg_wen                (x_pmp_cfg_wen),\n"),
    ("	.pmp_cfg_wdata              (),\n", "	.pmp_cfg_wdata              (x_pmp_cfg_wdata),\n"),
    ("	.pmp_cfg_rdata              ({W_DATA{1'b0}}),\n", "	.pmp_cfg_rdata              (x_pmp_cfg_rdata),\n"),
)


PMP_WAIT = """\
wire x_pmp_free;  // nothing can be forbidden now
wire x_pmp_kill_r, x_pmp_kill_w;
reg  x_pmp_known; // the two below are for the instruction in X
reg  x_pmp_bad_r, x_pmp_bad_w;
assign x_pmp_wait = x_memop_vld && !x_pmp_free && !x_pmp_known;
wire x_loadstore_pmp_badperm = x_pmp_known && (bus_hwrite_d ? x_pmp_bad_w : x_pmp_bad_r);

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n)
		x_pmp_known <= 1'b0;
	else
		x_pmp_known <= x_hold && !x_operand_wait && !x_flush;
end
always @ (posedge clk) begin
	x_pmp_bad_r <= x_pmp_kill_r;
	x_pmp_bad_w <= x_pmp_kill_w;
end
"""

PMP_FAST = """\
// Decoded regions, a cycle after a write to the configuration. Address bits below LO are never compared.
localparam LO = PMP_GRAIN + 2;
reg [W_ADDR-1:0]      dec_mask [0:PMP_REGIONS-1];
reg [W_ADDR-1:0]      dec_addr [0:PMP_REGIONS-1];
reg [PMP_REGIONS-1:0] dec_on, dec_no_r, dec_no_w, dec_no_x;
wire [PMP_REGIONS-1:0] on_m = pmpcfg_l | pmpcfg_m; // applies to M-mode as well

always @ (posedge clk) begin: decode_regions
	integer i;
	for (i = 0; i < PMP_REGIONS; i = i + 1) begin
		dec_mask[i] <= have_napot.match_mask[i];
		dec_addr[i] <= have_napot.match_addr[i];
	end
	dec_no_r <= ~pmpcfg_r;
	dec_no_w <= ~pmpcfg_w;
	dec_no_x <= ~pmpcfg_x;
end

wire [PMP_REGIONS-1:0] region_on;
always @ (posedge clk or negedge rst_n)
	if (!rst_n)
		dec_on <= {PMP_REGIONS{1'b0}};
	else
		dec_on <= region_on;

// The first matching region decides. Leaves are nodes 16 to 31, and a parent takes its lower child if that matches.
// After the last region comes one that matches everything: allowed in M-mode only.
wire [31:0] d_hit, d_no_r, d_no_w, i_hit, i_no_x;
genvar g;
for (g = 0; g < PMP_REGIONS; g = g + 1) begin: on
	assign region_on[g] = pmpcfg_a[g][1];
end
for (g = 0; g < 16; g = g + 1) begin: leaf
	if (g < PMP_REGIONS) begin: region
		assign d_hit[16 + g]  = dec_on[g] && ~|((d_addr[W_ADDR-1:LO] ^ dec_addr[g][W_ADDR-1:LO]) & dec_mask[g][W_ADDR-1:LO]);
		assign i_hit[16 + g]  = dec_on[g] && ~|((i_addr[W_ADDR-1:LO] ^ dec_addr[g][W_ADDR-1:LO]) & dec_mask[g][W_ADDR-1:LO]);
		assign d_no_r[16 + g] = (!d_m_mode || on_m[g]) && dec_no_r[g];
		assign d_no_w[16 + g] = (!d_m_mode || on_m[g]) && dec_no_w[g];
		assign i_no_x[16 + g] = (!i_m_mode || on_m[g]) && dec_no_x[g];
	end else begin: none
		assign d_hit[16 + g]  = 1'b1;
		assign i_hit[16 + g]  = 1'b1;
		assign d_no_r[16 + g] = !d_m_mode;
		assign d_no_w[16 + g] = !d_m_mode;
		assign i_no_x[16 + g] = !i_m_mode;
	end
end
for (g = 1; g < 16; g = g + 1) begin: node
	assign d_hit[g]  = d_hit[2 * g] || d_hit[2 * g + 1];
	assign i_hit[g]  = i_hit[2 * g] || i_hit[2 * g + 1];
	assign d_no_r[g] = d_hit[2 * g] ? d_no_r[2 * g] : d_no_r[2 * g + 1];
	assign d_no_w[g] = d_hit[2 * g] ? d_no_w[2 * g] : d_no_w[2 * g + 1];
	assign i_no_x[g] = i_hit[2 * g] ? i_no_x[2 * g] : i_no_x[2 * g + 1];
end

assign d_kill_r = d_no_r[1];
assign d_kill_w = d_no_w[1];
assign i_kill = i_no_x[1];
assign d_free = d_m_mode && ~|(region_on & on_m);

"""


def pmp_source():
    with open(os.path.join(ROOT, "third_party", "Hazard3", "hdl", "hazard3_pmp.v")) as f:
        return f.read()


def pmp_text(p=None):
    """Hazard3's PMP with pmp_check = registered."""
    txt = pmp_source()
    what = "hazard3_pmp.v changed: review pmp_text()"
    txt = replace_once(txt, "	input  wire              d_write,\n	output wire              d_kill\n",
                       "	output wire              d_free,   // no load or store can be forbidden now\n"
                       "	output wire              d_kill_r, // forbidden as a load\n"
                       "	output wire              d_kill_w  // forbidden as a store\n", what)
    txt = replace_once(txt, "assign i_kill = 1'b0;\nassign d_kill = 1'b0;\n",
                       "assign i_kill = 1'b0;\nassign d_free = 1'b1;\nassign d_kill_r = 1'b0;\nassign d_kill_w = 1'b0;\n", what)
    # The matching and permission logic goes; the mask decoder stays.
    a, b = "	// We check only the least-addressed byte of each access.", "// ----------------------------------------------------------------------------\n// Decode permissions from matches\n"
    last = "assign i_kill =	(!i_m_mode || i_l || i_m) && !i_x;\n\n"
    assert txt.count(a) == txt.count(b) == txt.count(last) == 1, what
    txt = txt[:txt.index(a)] + "end\n\n" + PMP_FAST + txt[txt.index(last) + len(last):]
    for old in ("""wire [PMP_REGIONS-1:0] d_match_napot;
wire [PMP_REGIONS-1:0] i_match_napot;
wire [PMP_REGIONS-1:0] d_match_tor;
wire [PMP_REGIONS-1:0] i_match_tor;

""", """	reg [PMP_REGIONS-1:0] d_match_napot_r;
	reg [PMP_REGIONS-1:0] i_match_napot_r;

	assign d_match_napot = d_match_napot_r;
	assign i_match_napot = i_match_napot_r;

"""):
        txt = replace_once(txt, old, "", what)
    return "// Generated by gen/zh_gen.py from Hazard3's hazard3_pmp.v (pmp_check = registered)\n" + txt


PMP_RELATION = """
// The cycle after a write to a region or after reset: the core uses no answer then, as it fetches again.
reg fresh;
always @ (posedge clk or negedge rst_n)
	if (!rst_n) fresh <= 1'b1; else fresh <= cfg_wen && cfg_addr != 12'hbd0;
always @ (*) if (rst_n) begin
	assert (gold_grain_ok);
	assert (fresh || gate_dec == gold_dec);
	assert (fresh || gate_i_kill == gold_i_kill);
	assert (fresh || (d_write ? gate_d_kill_w : gate_d_kill_r) == gold_d_kill);
	assert (!(gate_d_free && gold_d_kill));
end
"""


def pmp_equal(name, mutate=None):
    """Prove the answers of the generated PMP equal to Hazard3's, except in the cycle after a change."""
    p = build(name)
    if p["pmp_check"] != "registered":
        sys.exit(f"{name}: uses Hazard3's own PMP")
    n = gen_configs.CONFIGS[p["base"]]["PMP_REGIONS"]
    b = "have_pmp."

    def dec(mask, addr, on, r, w, x):
        return dict(dec=(n * 68, "{" + ", ".join([f"{b}{mask}[{i}], {b}{addr}[{i}]" for i in range(n)] + [on, r, w, x]) + "}"))
    # What a grain above 0 rules out: 4-byte regions, and address bits below it that are 0
    grain = gen_configs.CONFIGS[p["base"]]["PMP_GRAIN"]
    ok = [f"{b}pmpcfg_a[{i}] != 2'b10" for i in range(n) if grain > 0] + [f"&{b}pmpaddr[{i}][{grain - 2}:0]" for i in range(n) if grain > 1]
    return unit_equal(
        p, "hazard3_pmp", pmp_source(), pmp_text(p),
        [f"{b}pmpcfg_{x}" for x in "lxwrm"] + [f"{b}pmpcfg_a[{i}]" for i in range(n)] + [f"{b}pmpaddr[{i}]" for i in range(n)],
        dict(grain_ok=(1, " && ".join(ok) or "1'b1"), **dec("have_napot.match_mask", "have_napot.match_addr", "{" + ", ".join(f"{b}pmpcfg_a[{i}][1]" for i in reversed(range(n))) + "}",
            f"~{b}pmpcfg_r", f"~{b}pmpcfg_w", f"~{b}pmpcfg_x")),
        dec("dec_mask", "dec_addr", b + "dec_on", b + "dec_no_r", b + "dec_no_w", b + "dec_no_x"), PMP_RELATION,
        unchecked=["i_kill", "d_kill"], mutate=mutate, defer=True)


def pmp(txt):
    """Add memory protection to the three-stage core with atomics."""
    for old, new in PMP_EDITS:
        txt = replace_once(txt, old, new, "core template changed: review PMP_EDITS")
    return txt


def own_csrs(p):
    """Whether the core needs a generated hazard3_csr.v."""
    return p["csr_storage"] == "lutram" or p["irq_ctrl"] == "tree"


def core_text(p):
    with open(os.path.join(HERE, "core_min.v.in")) as f:
        txt = f.read()
    slots = dict(NAME=p["name"], RAW_STALL=raw_stall(p), BYPASS=bypass(p), STORE_DATA=store_data(p),
                 REGFILE=regfile(p), RDATA="reg " if p["operand_hold"] != "reread" else "wire",
                 HOLD="wire x_operand_hold = x_stall && !d_starved;\n" if p["operand_hold"] != "reread" else "",
                 **branch(p))
    for slot, val in slots.items():
        n = txt.count(f"@{slot}@")
        if n != 1 and not (slot in ("OR_M_JUMP", "RDATA") and n > 1):
            sys.exit(f"template: {n} of @{slot}@")
        txt = txt.replace(f"@{slot}@", val)
    if p["c"]:
        txt = replace_once(txt, "wire              x_jump_misaligned = x_addr_sum[1];",
                           "wire              x_jump_misaligned = 1'b0; // compressed instructions: any even target is valid",
                           "core template changed: review core_text()")
        txt = replace_once(txt, 'the feature set of the "min" config is kept', f'the feature set of the "{p["base"]}" config is kept', "core template")
    if p["m"]:
        txt = muldiv(p, txt)
    if p["a"]:
        txt = atomics(p, txt)
    if p["fast_mul"]:
        txt = fast_mul(txt)
    if p["pmp"]:
        txt = pmp(txt)
    if p["zcmp"]:
        txt = zcmp(p, txt)
    if p["bp"]:
        txt = predictor(p, txt)
    if "D" in p["stages"]:
        txt = four_stage(p, txt)
        if p["m"]:
            txt = muldiv_four_stage(txt)
    if p["operand_hold"] == "capture":
        txt = capture(p, atomics_capture(txt) if p["a"] else txt)
        if p["a"]:
            txt = atomics_operands(txt)
    if p["operand_swap"]:
        txt = operand_swap(txt)
    if p["csr_storage"] == "lutram":
        x = "dx" if "D" in p["stages"] else "d"
        what = "core changed: review csr_busy"
        txt = replace_once(txt, "assign x_stall =\n", "wire csr_busy; // the CSR RAM needs its port\n\nassign x_stall =\n"
                           f"	csr_busy && ({x}_csr_ren || {x}_csr_wen) ||\n", what)
        txt = replace_once(txt, "	.write_is_fetch_ordered     (x_csr_write_is_fetch_ordered),\n",
                           "	.write_is_fetch_ordered     (x_csr_write_is_fetch_ordered),\n"
                           "	.csr_busy                   (csr_busy),\n", what)
    if p["irq_ctrl"] == "tree":
        what = "core changed: review irq_busy"
        txt = replace_once(txt, "wire x_stall_on_raw =\n",
                           "// The interrupt controller is choosing again after a CSR instruction. The next instruction waits for it like\n"
                           "// for an operand, so an interrupt that has just been enabled or forced is taken before it, as on Hazard3.\n"
                           "wire irq_busy;\n\nwire x_stall_on_raw =\n	irq_busy ||\n", what)
        txt = replace_once(txt, "	.write_is_fetch_ordered     (x_csr_write_is_fetch_ordered),\n",
                           "	.write_is_fetch_ordered     (x_csr_write_is_fetch_ordered),\n"
                           "	.irq_busy                   (irq_busy),\n", what)
    if p["pmp_check"] == "registered":
        what = "core changed: review PMP_WAIT"
        i = txt.index("wire x_stall_on_raw =\n")
        j = txt.index(";\n", i) + 2
        txt = (txt[:i] + "wire x_pmp_wait; // a load or store waits for its PMP check\n\n" +
               txt[i:j].replace("wire x_stall_on_raw", "wire x_operand_wait") +
               "\nwire x_stall_on_raw = x_operand_wait || x_pmp_wait;\n" + txt[j:])
        txt = replace_once(txt, "wire x_loadstore_pmp_badperm;\n", PMP_WAIT, what)
        txt = replace_once(txt, "	.d_write                   (bus_hwrite_d),\n	.d_kill                    (x_loadstore_pmp_badperm)\n",
                           "	.d_free                    (x_pmp_free),\n	.d_kill_r                  (x_pmp_kill_r),\n"
                           "	.d_kill_w                  (x_pmp_kill_w)\n", what)
    return txt


QUEUE_RAM = """
// Queue entries in LUT RAM. Each pointer is one bit; the depth of 16 is that of a RAM16 cell.
always @ (posedge clk)
	if (fifo_push || fifo_dbg_inject)
		fifo_ram[{3'd0, fifo_wptr}] <= fifo_dbg_inject ? dbg_instr_data : mem_data;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		fifo_wptr <= 1'b0;
		fifo_rptr <= 1'b0;
	end else if (jump_now) begin
		fifo_wptr <= 1'b0;
		fifo_rptr <= 1'b0;
	end else begin
		fifo_wptr <= fifo_wptr ^ (fifo_push || fifo_dbg_inject);
		fifo_rptr <= fifo_rptr ^ fifo_pop;
	end
end
"""


def frontend_source():
    with open(os.path.join(ROOT, "third_party", "Hazard3", "hdl", "hazard3_frontend.v")) as f:
        return f.read()


def frontend_text():
    """Hazard3's fetch unit with fetch_queue = lutram."""
    txt = frontend_source()
    for old, new in (
            ("reg  [W_DATA-1:0]    fifo_mem          [0:FIFO_DEPTH];\n",
             '(* ram_style = "distributed" *) reg [W_DATA-1:0] fifo_ram [0:15];\nreg fifo_wptr, fifo_rptr;\n'),
            ("localparam FIFO_DEPTH = 2;", "localparam FIFO_DEPTH = 2; // fixed: fifo_wptr and fifo_rptr are one bit"),
            ("= fifo_mem[0];", "= fifo_ram[{3'd0, fifo_rptr}];"),
            ("	fifo_mem[FIFO_DEPTH] = mem_data;\n", ""),
            ("			fifo_mem[i] <= 32'd0;\n", ""),
            ("				fifo_mem[i]          <= fifo_valid[i + 1] ? fifo_mem[i + 1]          : mem_data;\n", ""),
            ("			fifo_mem[0] <= dbg_instr_data;\n", ""),
            ("		fifo_valid_hw[FIFO_DEPTH] <= 2'b00;\n	end\nend\n",
             "		fifo_valid_hw[FIFO_DEPTH] <= 2'b00;\n	end\nend\n" + QUEUE_RAM)):
        txt = replace_once(txt, old, new, "hazard3_frontend.v changed: review frontend_text()")
    assert "fifo_mem" not in txt
    return "// Generated by gen/zh_gen.py from Hazard3's hazard3_frontend.v (fetch_queue = lutram)\n" + txt


CSR_COUNTERS = """\
// mscratch and the upper parts of the counters share a LUT RAM. Words: 0 mscratch, 4 mcycle, 5 minstret,
// 6 mcycleh, 7 minstreth. The low CNT_LO bits of mcycle and minstret are in registers.
//
// *_pend_l: the low bits have wrapped and word 4 or 5 still has to be incremented.
// *_pend_h: word 4 or 5 has wrapped and word 6 or 7 still has to be incremented.
// *_ones:   word 4 or 5 is all ones, so its waiting increment also carries into word 6 or 7, unless that
//           word has been written since, with the carry in it.
// These are worked off (cnt_svc) when no CSR instruction needs the RAM. After reset they are all set,
// which clears the RAM.
localparam CNT_LO = 6;

(* ram_style = "distributed" *) reg [XLEN-1:0] csr_ram [0:15];
reg              csr_clearing;
reg [CNT_LO-1:0] cy_lo,     ir_lo;
reg              cy_pend_l, ir_pend_l;
reg              cy_pend_h, ir_pend_h;
reg              cy_ones_q, ir_ones_q;
reg              cy_new,    ir_new;

// Checking a CSR instruction's result for all ones in the cycle that writes it would be the longest path in
// the core, so that takes two cycles. *_new: the result is in csr_new_ones, not in *_ones_q.
reg  [6:0] csr_new_ones;
always @ (posedge clk)
	csr_new_ones <= {&wdata_update[31:28], &wdata_update[27:24], &wdata_update[23:20], &wdata_update[19:16],
	                 &wdata_update[15:12], &wdata_update[11:8],  &wdata_update[7:CNT_LO]};
wire cy_ones = cy_new ? &csr_new_ones : cy_ones_q;
wire ir_ones = ir_new ? &csr_new_ones : ir_ones_q;

// Two carries are waiting for the same upper word; a write to the lower word could add a third.
wire cy_two = cy_pend_h && cy_ones && wen_raw;
wire ir_two = ir_pend_h && ir_ones && wen_raw;

// The core stalls a CSR instruction while this is high: a carry has waited for half of the time it has,
// or a write has to let one of two carries go first.
assign csr_busy = csr_clearing ||
	cy_pend_l && (cy_lo[CNT_LO-1] || cy_two) ||
	ir_pend_l && (ir_lo[CNT_LO-1] || ir_two);

wire cnt_svc    = csr_busy || !(ren_soon || wen_soon);
wire cnt_svc_h  = cy_pend_h || ir_pend_h;
wire cnt_svc_ir = cnt_svc_h ? ir_pend_h && (!cy_pend_h || ir_ones) : !cy_pend_l;
wire cnt_svc_any = cnt_svc_h || cy_pend_l || ir_pend_l;

wire [2:0] csr_word =
	!cnt_svc     ? {addr[11], addr[7], addr[1]} :
	!cnt_svc_any ? 3'd0                         : {1'b1, cnt_svc_h, cnt_svc_ir};

// The word with its waiting increments, two at most
wire csr_carry_l = csr_word[0] ? ir_pend_l : cy_pend_l;
wire [1:0] csr_carry_h = csr_word[0] ? ir_pend_h + (ir_pend_l && ir_ones) : cy_pend_h + (cy_pend_l && cy_ones);
wire [XLEN-1:0] csr_ram_rdata = csr_ram[{1'b0, csr_word}] + {
	{XLEN-CNT_LO-1{1'b0}}, csr_word[2] && !csr_word[1] && csr_carry_l,
	{CNT_LO-2{1'b0}},      {2{csr_word[2] && csr_word[1]}} & csr_carry_h
};
wire [XLEN-1:0] cnt_rdata = {csr_ram_rdata[XLEN-1:CNT_LO], csr_word[0] ? ir_lo : cy_lo};

wire cy_wen_l = wen_m_mode && addr == MCYCLE;
wire cy_wen_h = wen_m_mode && addr == MCYCLEH;
wire ir_wen_l = wen_m_mode && addr == MINSTRET;
wire ir_wen_h = wen_m_mode && addr == MINSTRETH;
wire cy_svc_l = cnt_svc && csr_word == 3'd4;
wire ir_svc_l = cnt_svc && csr_word == 3'd5;
wire cy_svc_h = cnt_svc && csr_word == 3'd6;
wire ir_svc_h = cnt_svc && csr_word == 3'd7;

wire [XLEN-1:0] csr_ram_wdata = (cnt_svc ? csr_ram_rdata : wdata_update) & {XLEN{!csr_clearing}};
wire            csr_svc_ones  = &csr_ram_rdata[XLEN-1:CNT_LO] && !csr_clearing;

always @ (posedge clk)
	if (cnt_svc ? cnt_svc_any || csr_clearing :
	    cy_wen_l || cy_wen_h || ir_wen_l || ir_wen_h || wen_m_mode && addr == MSCRATCH)
		csr_ram[{1'b0, csr_word}] <= csr_ram_wdata;

reg mcountinhibit_cy;
reg mcountinhibit_ir;

// Writing to either half suppresses increment of the entire 64-bit register.
// It doesn't just replace the value of one 32-bit half. See:
//   https://github.com/riscv/riscv-isa-manual/issues/1255
wire cy_inc = !(mcountinhibit_cy || debug_mode || cy_wen_l || cy_wen_h);
wire ir_inc = !(mcountinhibit_ir || debug_mode || ir_wen_l || ir_wen_h) && instr_ret;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		csr_clearing <= 1'b1;
		cy_lo <= {CNT_LO{1'b0}};
		ir_lo <= {CNT_LO{1'b0}};
		{cy_pend_l, cy_pend_h, cy_ones_q, cy_new} <= 4'b1100;
		{ir_pend_l, ir_pend_h, ir_ones_q, ir_new} <= 4'b1100;
		// Counters inhibited by default to save energy
		mcountinhibit_cy <= 1'b1;
		mcountinhibit_ir <= 1'b1;
	end else begin
		csr_clearing <= csr_clearing && cnt_svc_any;

		cy_lo <= cy_wen_l ? wdata_update[CNT_LO-1:0] : cy_lo + {{CNT_LO-1{1'b0}}, cy_inc};
		ir_lo <= ir_wen_l ? wdata_update[CNT_LO-1:0] : ir_lo + {{CNT_LO-1{1'b0}}, ir_inc};
		cy_pend_l <= cy_inc && &cy_lo || cy_pend_l && !cy_wen_l && !cy_svc_l;
		ir_pend_l <= ir_inc && &ir_lo || ir_pend_l && !ir_wen_l && !ir_svc_l;

		// Overwriting the lower word must not lose its carry; writing the upper word cancels it.
		cy_pend_h <= (cy_wen_l && cy_pend_l || cy_svc_l) && cy_ones || cy_pend_h && !cy_wen_h && !cy_svc_h;
		ir_pend_h <= (ir_wen_l && ir_pend_l || ir_svc_l) && ir_ones || ir_pend_h && !ir_wen_h && !ir_svc_h;
		cy_new <= cy_wen_l;
		cy_ones_q <= cy_svc_l ? csr_svc_ones : cy_ones && !((cy_wen_h || cy_svc_h) && cy_pend_l);
		ir_new <= ir_wen_l;
		ir_ones_q <= ir_svc_l ? csr_svc_ones : ir_ones && !((ir_wen_h || ir_svc_h) && ir_pend_l);

		if (wen_m_mode && addr == MCOUNTINHIBIT)
			{mcountinhibit_ir, mcountinhibit_cy} <= {wdata_update[2], wdata_update[0]};
	end
end

"""


def csr_source():
    with open(os.path.join(ROOT, "third_party", "Hazard3", "hdl", "hazard3_csr.v")) as f:
        return f.read()


def csr_text(p):
    """Hazard3's CSRs with csr_storage = lutram, irq_ctrl = tree or both. For configs with CSR_COUNTER and CSR_M_TRAP."""
    txt = csr_source()
    what = "hazard3_csr.v changed: review csr_text()"

    def cut(first, last, new):
        nonlocal txt
        assert txt.count(first) == 1 and txt.count(last) == 1, what
        i, j = txt.index(first), txt.index(last)
        assert i < j, what
        txt = txt[:i] + new + txt[j:]
    if p["csr_storage"] == "lutram":
        txt = replace_once(txt, "	output wire               write_is_fetch_ordered,\n",
                           "	output wire               write_is_fetch_ordered,\n"
                           "	output wire               csr_busy, // a CSR instruction must wait\n", what)
        cut("reg [XLEN-1:0] mscratch;\n", "// Trap vector base\n", "")
        cut("reg mcountinhibit_cy;\n", "// Note we still implement tm,", CSR_COUNTERS)
        txt = replace_once(txt, "rdata = mscratch;", "rdata = csr_ram_rdata;", what)
        for name, val in (("mcycle", "cnt_rdata"), ("minstret", "cnt_rdata"),
                          ("mcycleh", "csr_ram_rdata"), ("minstreth", "csr_ram_rdata")):
            assert txt.count(f"rdata = {name};") == 2, what
            txt = txt.replace(f"rdata = {name};", f"rdata = {val};")
    if p["irq_ctrl"] == "tree":
        txt = replace_once(txt, "	output wire               write_is_fetch_ordered,\n",
                           "	output wire               write_is_fetch_ordered,\n"
                           "	output wire               irq_busy, // the next instruction must wait\n", what)
        txt = replace_once(txt, "		.meicontext_clearts   (meicontext_clearts),\n",
                           "		.irq_busy             (irq_busy),\n		.meicontext_clearts   (meicontext_clearts),\n", what)
        txt = replace_once(txt, "	assign meicontext_clearts = 1'b0;\n", "	assign meicontext_clearts = 1'b0;\n	assign irq_busy = 1'b0;\n", what)
    opts = ", ".join(f"{k} = {p[k]}" for k, v in (("csr_storage", "lutram"), ("irq_ctrl", "tree")) if p[k] == v)
    return f"// Generated by gen/zh_gen.py from Hazard3's hazard3_csr.v ({opts})\n" + txt


# Nodes are numbered like a heap: 1 is the root, 2n and 2n+1 are the children of n, and the last N_LEAF are the
# interrupts. The nodes from IRQ_CUT to 2*IRQ_CUT-1 are registers (a power of two: 1 registers the root).
IRQ_CUT = 2
IRQ_TREE = """// Hazard3 compares every interrupt with both preemption levels and then chooses. Here the highest-priority
// enabled and pending interrupt is chosen first, and only that one is compared: if it is too low, so are the
// others. The choice takes two cycles, so it is made from the inputs of the input registers. Whether any
// interrupt is above the preemption level is worked out in the first one, as the pipeline needs it early.
// Both are wrong in the cycle after an enable, force, priority or level has changed (irq_busy): nothing is
// pending in that cycle, and the next instruction waits.

localparam W_LEAF = NUM_IRQS > 1 ? $clog2(NUM_IRQS) : 1;
localparam N_LEAF = 1 << W_LEAF;
localparam CUT = @CUT@;

wire [5*2*N_LEAF-1:0]      node_key; // enabled and pending, priority
wire [W_LEAF*2*N_LEAF-1:0] node_irq;
assign node_key[0 +: 5] = 5'h00;
assign node_irq[0 +: W_LEAF] = {W_LEAF{1'b0}};

generate
for (g = 1; g < 2 * N_LEAF; g = g + 1) begin: node
	wire [4:0]        key;
	wire [W_LEAF-1:0] num;
	if (g >= N_LEAF + NUM_IRQS) begin: none
		assign key = 5'h00;
		assign num = {W_LEAF{1'b0}};
	end else if (g >= N_LEAF) begin: leaf
		assign key = {(irq[g - N_LEAF] || meifa[g - N_LEAF]) && meiea[g - N_LEAF], meipra[4 * (g - N_LEAF) +: 4]};
		assign num = g - N_LEAF;
	end else begin: choice
		// The lower number wins if both have the same priority
		wire right = node_key[5 * (2 * g + 1) +: 5] > node_key[5 * (2 * g) +: 5];
		assign key = right ? node_key[5 * (2 * g + 1) +: 5]           : node_key[5 * (2 * g) +: 5];
		assign num = right ? node_irq[W_LEAF * (2 * g + 1) +: W_LEAF] : node_irq[W_LEAF * (2 * g) +: W_LEAF];
	end
	if (g >= CUT && g < 2 * CUT) begin: cut
		// Always clocked, like the input registers
		reg [4:0]        key_r;
		reg [W_LEAF-1:0] num_r;
		always @ (posedge clk_always_on or negedge rst_n) begin
			if (!rst_n) begin
				key_r <= 5'h00;
				num_r <= {W_LEAF{1'b0}};
			end else begin
				key_r <= key;
				num_r <= num;
			end
		end
		assign node_key[5 * g +: 5] = key_r;
		assign node_irq[W_LEAF * g +: W_LEAF] = num_r;
	end else begin: no_cut
		assign node_key[5 * g +: 5] = key;
		assign node_irq[W_LEAF * g +: W_LEAF] = num;
	end
end
endgenerate

wire              best_vld = node_key[5 + 4];
wire [3:0]        best_pri = node_key[5 +: 4];
wire [W_LEAF-1:0] best_irq = node_irq[W_LEAF +: W_LEAF];

// The interrupts are above the level if the best of any of these nodes is
localparam LVL = N_LEAF > 8 ? 8 : N_LEAF;
reg above_preempt_nxt;
always @ (*) begin: compare_preempt
	integer i;
	above_preempt_nxt = 1'b0;
	for (i = LVL; i < 2 * LVL; i = i + 1)
		above_preempt_nxt = above_preempt_nxt || node_key[5 * i + 4] && {1'b0, node_key[5 * i +: 4]} >= meicontext_preempt;
end

reg above_preempt;
always @ (posedge clk_always_on or negedge rst_n) begin
	if (!rst_n) begin
		above_preempt <= 1'b0;
	end else begin
		above_preempt <= above_preempt_nxt;
	end
end

reg choosing;
assign irq_busy = choosing;
always @ (posedge clk_always_on or negedge rst_n) begin
	if (!rst_n) begin
		choosing <= 1'b0;
	end else begin
		choosing <= wen_m_mode && (addr == MEIEA || addr == MEIFA || addr == MEIPRA || addr == MEICONTEXT || addr == MEINEXT) ||
			ren_m_mode && addr == MEINEXT || // may clear a force bit
			trapreg_update_enter || trapreg_update_exit;
	end
end

assign external_irq_pending = above_preempt && !choosing;
assign meinext_noirq        = !(best_vld && best_pri >= meicontext_ppreempt);
assign meinext_irq          = best_irq & {W_LEAF{!meinext_noirq}}; // zero-extended

always @ (*) eirq_highest_priority = best_pri & {4{!meinext_noirq}};

"""


def irq_ctrl_source():
    with open(os.path.join(ROOT, "third_party", "Hazard3", "hdl", "hazard3_irq_ctrl.v")) as f:
        return f.read()


def irq_ctrl_text(p=None):
    """Hazard3's interrupt controller with irq_ctrl = tree."""
    txt = irq_ctrl_source()
    what = "hazard3_irq_ctrl.v changed: review irq_ctrl_text()"
    txt = replace_once(txt, "	output wire                meicontext_clearts,\n",
                       "	output wire                irq_busy, // the next instruction must wait\n"
                       "	output wire                meicontext_clearts,\n", what)
    txt = replace_once(txt, "	if (IRQ_INPUT_BYPASS[g]) begin: no_reg\n		assign irq_r[g] = irq[g];\n	end else begin: have_reg\n",
                       "	if (1) begin: have_reg // whatever IRQ_INPUT_BYPASS says\n", what)
    first, last = "reg [NUM_IRQS-1:0] eirq_active_above_preempt;\n", "// ----------------------------------------------------------------------------\n// CSR read\n"
    assert txt.count(first) == 1 and txt.count(last) == 1, what
    txt = txt[:txt.index(first)] + IRQ_TREE.replace("@CUT@", str(IRQ_CUT)) + txt[txt.index(last):]
    return "// Generated by gen/zh_gen.py from Hazard3's hazard3_irq_ctrl.v (irq_ctrl = tree)\n" + txt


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
    if p["mul"] == "M":
        params["MUL_FASTER"] = 0
    write(os.path.join(ROOT, "soc", "configs", "generated", f"cfg_{p['config']}.vh"),
          gen_configs.emit(p["config"], params))
    txt = core_text(p)
    write(core_path(p["config"]), txt)
    monitor = os.path.join(os.path.dirname(core_path(p["config"])), "hazard3_rvfi_monitor.vh")
    if p["branch_resolve"] == "M" or "D" in p["stages"]:
        write(monitor, monitor_text(p))
    elif os.path.exists(monitor):
        os.remove(monitor)
    for own, module, text in ((p["fetch_queue"] == "lutram", "hazard3_frontend.v", lambda p: frontend_text()),
                              (own_csrs(p), "hazard3_csr.v", csr_text),
                              (p["irq_ctrl"] == "tree", "hazard3_irq_ctrl.v", irq_ctrl_text),
                              (p["pmp_check"] == "registered", "hazard3_pmp.v", pmp_text)):
        path = os.path.join(os.path.dirname(core_path(p["config"])), module)
        if own:
            write(path, text(p))
        elif os.path.exists(path):
            os.remove(path)
    print(f"{p['config']}: {core_path(p['config'])} (sha256 {hashlib.sha256(txt.encode()).hexdigest()[:12]})")
    return p


# Two facts about the min feature set, included into both cores through Hazard3's
# HAZARD3_FORMAL_REGRESSION hook. Stock Hazard3 has logic for these cases and the generated core
# leaves it out, so the two differ only in states that can't occur:
# - decode only issues memops of the base's extensions, so no atomic one without A
# - without triggers, the frontend never tags an instruction with a breakpoint
INVARIANT = """// Generated by gen/zh_gen.py
wire zh_memop_ok = xm_memop <= MEMOP_SB || xm_memop == MEMOP_NONE ||
	|EXTENSION_A && (xm_memop == MEMOP_LR_W || xm_memop == MEMOP_SC_W || xm_memop == MEMOP_AMO);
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
    if p["branch_resolve"] != "X" or "D" in p["stages"]:
        sys.exit(f"{name}: not cycle-equivalent to Hazard3 by design (branch_resolve = M or a stage D)")
    if p["fetch_queue"] != "regs" or own_csrs(p):
        sys.exit(f"{name}: prove the LUT RAM units with `queue` and `csr`, and the core without them")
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


# Hazard3's module (gold) and the generated one (gate) with the same inputs. @RELATION@ ties their different
# storage together; it holds after reset and is preserved, which proves the outputs equal in every cycle.
UNIT_MITER = """
module zh_miter #(
	parameter XLEN = 32,
`include "hazard3_width_const.vh"
) (
	input wire clk, input wire rst_n,
@INPUTS@
);
`include `ZH_CONFIG
@WIRES@
zh_gold #(
@PARAMS@
) gold (.clk (clk), .rst_n (rst_n)@GOLD@);
zh_gate #(
@PARAMS@
) gate (.clk (clk), .rst_n (rst_n)@GATE@);

initial assume (!rst_n);
always @ (*) if (rst_n) begin
@SAME@
end
@RELATION@
endmodule
"""


def unit_equal(p, module, gold, gate, same, gold_state, gate_state, relation, extra=(), unchecked=(), mutate=None, params=None, defer=False, inner=()):
    """Prove a generated module equal to Hazard3's, by induction. same: registers both have.
    gold_state, gate_state: {name: (width, expression)} of the others, for the relation to use as gold_<name>,
    gate_<name>. unchecked: outputs that the relation compares itself. mutate: (old, new) in the
    generated module, to check that the proof can fail. params: other parameters than the config's.
    defer: elaborate only with the config's parameters (the modules' defaults leave out what is compared).
    inner: registers inside units that both modules instantiate, proven equal as well."""
    import zh_flow
    tag = "".join(f"_{k}_{v}" for k, v in (params or {}).items() if isinstance(v, int))
    cfg = p["config"] + tag
    if params:
        write(os.path.join(zh_flow.CFGDIR, f"cfg_{cfg}.vh"), gen_configs.emit(cfg, dict(gen_configs.CONFIGS[p["base"]], **params)))
    out = os.path.join(ROOT, "build", "gen", p["config"], "prove_" + module + tag + (f"_mutated{abs(hash(mutate))}" if mutate else ""))
    if mutate:
        gate = replace_once(gate, *mutate, "mutation")

    def ports(txt):
        found = re.findall(r"^\t(input|output)\s+(?:wire|reg)?\s*(\[[^\]]+\])?\s*(\w+)", txt[:txt.index("\n);")], re.M)
        return [q for q in found if q[2] not in ("clk", "rst_n")]
    text, conn, wires = {}, {}, []
    for tag, txt, state in (("gold", gold, gold_state), ("gate", gate, gate_state)):
        state = dict(state, same=(512, "{" + ", ".join(same) + "}"))
        for d, w, n in ports(txt):
            if d == "output":
                wires.append(f"wire {w} {tag}_{n};")
        wires += [f"wire [{w - 1}:0] {tag}_{n};" for n, (w, _) in state.items()]
        conn[tag] = "".join(f", .{n} ({n if d == 'input' else tag + '_' + n})" for d, _, n in ports(txt)) + \
            "".join(f", .zh_{n} ({tag}_{n})" for n in state)
        txt = replace_once(txt, f"module {module} ", f"module zh_{tag} ", module)
        k = txt.index("\n) (\n") + len("\n) (\n")
        txt = txt[:k] + "".join(f"	output wire [{w - 1}:0] zh_{n},\n" for n, (w, _) in state.items()) + txt[k:]
        k = txt.rindex("endmodule")
        text[tag] = txt[:k] + "".join(f"assign zh_{n} = {e};\n" for n, (_, e) in state.items()) + txt[k:]
    outs = [n for d, _, n in ports(gold) if d == "output" and n not in unchecked]
    miter = UNIT_MITER
    for slot, val in dict(WIRES="\n".join(wires), GOLD=conn["gold"], GATE=conn["gate"], RELATION=relation,
                          INPUTS=",\n".join(f"	input wire {w} {n}" for d, w, n in ports(gold) if d == "input"),
                          SAME="\n".join(f"	assert (gold_{n} == gate_{n});" for n in outs + ["same"])).items():
        miter = replace_once(miter, f"@{slot}@", val, "miter")
    miter = miter.replace("@PARAMS@", '`include "hazard3_config_inst.vh"')
    for name, txt in dict(text, miter=miter).items():
        write(os.path.join(out, name + ".v"), txt)
    files = " ".join([os.path.join(out, n + ".v") for n in ("gold", "gate", "miter")] +
                     [os.path.join(zh_flow.H3HDL, n) for n in extra])
    ys = (f"{zh_flow.read_verilog_cmd(cfg)} -formal {'-defer ' if defer else ''}{files}\n"
          "hierarchy -check -top zh_miter\nproc\nflatten\nopt_clean\nmemory\nopt -full\nasync2sync\n"
          f"chformal -lower\nopt_clean\nselect -assert-min {len(outs) + 1} t:$assert\n"
          "sat -tempinduct -prove-asserts " + "".join(f"-prove \\gold.{x} \\gate.{x} " for x in inner) + "-set-assumes -maxsteps 8 -verify zh_miter\n")
    with open(os.path.join(out, "prove.ys"), "w") as f:
        f.write(ys)
    r = subprocess.run([zh_flow.YOSYS, "-q", "-l", os.path.join(out, "prove.log"), "-s", os.path.join(out, "prove.ys")],
                       capture_output=True, text=True)
    print(f"{cfg} vs {module}.v: {'EQUAL' if r.returncode == 0 else 'NOT PROVEN'}")
    if r.returncode:
        print("  " + "\n  ".join((r.stdout + r.stderr).strip().splitlines()[-4:]))
    return r.returncode == 0


# The bus assumptions are what hazard3_cpu_1port.v and hazard3_cpu_2port.v guarantee: data only for an
# accepted request, and a new request accepted only when the one before has its data.
QUEUE_RELATION = """
wire accepted = gold_mem_addr_vld && mem_addr_rdy;
reg dph;
always @ (posedge clk or negedge rst_n)
	if (!rst_n) dph <= 1'b0; else dph <= accepted || dph && !mem_data_vld;
always @ (*) assume (!mem_data_vld || dph);
always @ (*) assume (!(accepted && dph) || mem_data_vld);

always @ (*) if (rst_n) begin
	assert (gold_vld != 2'b10);
	assert (gold_pending == dph + gold_hold);
	assert (gold_flushing <= gold_pending);
	assert (gold_vld[0] + gold_vld[1] + gold_pending - gold_flushing <= 3'd2);
	assert (gate_wptr == gate_rptr ^ gold_vld[0] ^ gold_vld[1]);
	assert (!gold_vld[0] || gold_q0 == (gate_rptr ? gate_q1 : gate_q0));
	assert (!gold_vld[1] || gold_q1 == (gate_rptr ? gate_q0 : gate_q1));
end
"""


# With the branch predictor. The core changes the remembered branch only together with an accepted jump. So the second
# half of a branch that lies across two words is always fetched right after the first, and no fetched word is without a
# valid half, which the one-bit pointers rely on.
QUEUE_RELATION_BP = """
always @ (*) assume (!btb_set || jump_target_vld && gold_jump_target_rdy);
always @ (*) if (rst_n) begin
	assert (gold_aph[1]);
	assert (|gold_dhw);
	assert (!gold_vld[0] || |gold_vh0);
	assert (!gold_vld[1] || |gold_vh1);
	assert (!gold_prev || gold_aph[0]);
	assert (!gold_prev || !gold_bvld || gold_size && gold_src[1] && gold_faddr[31:2] == gold_src[31:2] + 30'd1);
end
"""


def queue(name, mutate=None):
    """Prove the generated fetch unit equal to Hazard3's."""
    p = build(name)
    if p["fetch_queue"] != "lutram":
        sys.exit(f"{name}: uses Hazard3's own fetch unit")
    same = ["fetch_addr", "fetch_priv", "btb_prev_start_of_overhanging", "mem_aph_hwvld", "mem_addr_hold",
            "reset_holdoff", "pending_fetches", "ctr_flush_pending", "mem_data_hwvld", "mem_data_predbranch",
            "buf_contents", "buf_level", "cir_vld"] + [
            f"fifo_{x}[{i}]" for x in ("err", "break_any", "break_d_mode", "predbranch", "valid_hw") for i in (0, 1)]
    return unit_equal(
        p, "hazard3_frontend", frontend_source(), frontend_text(), same,
        dict(vld=(2, "{fifo_valid[1], fifo_valid[0]}"), pending=(2, "pending_fetches"), flushing=(2, "ctr_flush_pending"),
             hold=(1, "mem_addr_hold"), q0=(32, "fifo_mem[0]"), q1=(32, "fifo_mem[1]"),
             **(dict(aph=(2, "mem_aph_hwvld"), dhw=(2, "mem_data_hwvld"), vh0=(2, "fifo_valid_hw[0]"), vh1=(2, "fifo_valid_hw[1]"),
                     prev=(1, "btb_prev_start_of_overhanging"), bvld=(1, "btb_valid"), size=(1, "btb_src_size"),
                     src=(32, "btb_src_addr"), faddr=(32, "fetch_addr")) if p["bp"] else {})),
        dict(wptr=(1, "fifo_wptr"), rptr=(1, "fifo_rptr"), q0=(32, "fifo_ram[0]"), q1=(32, "fifo_ram[1]")),
        QUEUE_RELATION + (QUEUE_RELATION_BP if p["bp"] else ""), extra=["hazard3_instr_decompress.v"], mutate=mutate,
        inner=(["have_decompress.decomp.have_uop_ctr.uop_ctr_r"] if gen_configs.CONFIGS[p["base"]].get("EXTENSION_ZCMP") else []) +
              ([f"have_btb.btb_{x}_r" for x in ("src_addr", "src_size", "target_addr", "valid")] if p["bp"] else []))


# The assumptions are what the core guarantees: accesses are gated versions of the *_soon strobes, and
# don't happen while X is stalled, which csr_busy does to a CSR instruction.
CSR_RELATION = """
always @ (*) assume (!wen || wen_soon && !gate_csr_busy);
always @ (*) assume (!ren || ren_soon && !gate_csr_busy);
always @ (*) assume (!wen_soon || wen_raw);
always @ (*) if (rst_n) begin
	assert (gold_rdata == gate_rdata || gate_csr_busy || !(ren_soon || wen_soon));
	assert (gold_pmp_cfg_wdata == gate_pmp_cfg_wdata && gold_trig_cfg_wdata == gate_trig_cfg_wdata || !wen);
	assert (gate_clearing ? gold_scratch == 0 : gold_scratch == gate_scratch);
end
""" + "".join("""
wire [25:0] CNT_up = gate_CNT_l[31:6];
always @ (*) if (rst_n) begin
	assert (gold_CNT[5:0] == gate_CNT_lo);
	assert (!gate_CNT_ones || &CNT_up);
	if (gate_clearing) begin
		assert (gold_CNT == 64'd0);
		assert (!gate_CNT_ones && gate_CNT_inhibit);
		assert (gate_CNT_pend_l || CNT_up == 0);
		assert (gate_CNT_pend_h || gate_CNT_h == 0);
	end else begin
		assert (gold_CNT[31:6] == CNT_up + gate_CNT_pend_l);
		assert (gold_CNT[63:32] == gate_CNT_h + gate_CNT_pend_h + (gate_CNT_pend_l && gate_CNT_ones));
		assert (gate_CNT_ones || gate_CNT_pend_l || !(&CNT_up));
		assert (!gate_CNT_pend_l || gate_CNT_lo < 6'd40);
	end
end
""".replace("CNT", c) for c in ("cy", "ir"))


def csr(name, mutate=None):
    """Prove the generated CSRs equal to Hazard3's, in every cycle in which the core may use them."""
    p = build(name)
    if p["csr_storage"] != "lutram":
        sys.exit(f"{name}: uses Hazard3's own CSRs")
    same = ["m_mode", "mstatus_mpie", "mstatus_mie", "mstatus_mpp", "mstatus_mprv", "mstatus_tw", "mtvec_reg", "mepc", "mie",
            "mcause_irq", "mcause_code", "external_irq_pending", "msleep_sleeponblock", "msleep_powerdown",
            "msleep_deepsleep", "mcountinhibit_cy", "mcountinhibit_ir", "mcounteren_cy", "mcounteren_tm", "mcounteren_ir",
            "dcsr_ebreakm", "dcsr_ebreaku", "dcsr_step", "dcsr_cause", "tcontrol_mte", "tcontrol_mpte", "have_just_reset",
            "step_halt_req", "dbg_req_resume_prev", "dbg_req_halt_prev", "dbg_req_halt_on_reset_sticky",
            "pending_dbg_resume_prev", "irq_software_r", "irq_timer_r"]
    gate = dict(clearing=(1, "csr_clearing"), scratch=(32, "csr_ram[0]"))
    for k, c in enumerate(("cy", "ir")):
        gate.update({f"{c}_l": (32, f"csr_ram[{4 + k}]"), f"{c}_h": (32, f"csr_ram[{6 + k}]"), f"{c}_lo": (6, f"{c}_lo"),
                     f"{c}_inhibit": (1, f"mcountinhibit_{c}")})
        gate.update({f"{c}_{x}": (1, f"{c}_{x}") for x in ("pend_l", "pend_h", "ones")})
    irq_regs = [f"have_irq_ctrl.irq_ctrl.{x}" for x in (
        "meiea", "meifa", "meipra", "meicontext_pppreempt", "meicontext_ppreempt", "meicontext_preempt", "meicontext_noirq",
        "meicontext_irq", "meicontext_mreteirq")] if gen_configs.CONFIGS[p["base"]].get("EXTENSION_XH3IRQ") else []
    return unit_equal(
        p, "hazard3_csr", csr_source(), csr_text(dict(p, irq_ctrl="stock")), same,
        dict(scratch=(32, "mscratch"), cy=(64, "{mcycleh, mcycle}"), ir=(64, "{minstreth, minstret}")), gate, CSR_RELATION,
        extra=["hazard3_irq_ctrl.v", "arith/hazard3_onehot_encode.v", "arith/hazard3_onehot_priority.v",
               "arith/hazard3_onehot_priority_dynamic.v", "arith/hazard3_priority_encode.v"],
        unchecked=["rdata", "pmp_cfg_wdata", "trig_cfg_wdata"], mutate=mutate, inner=irq_regs)


# Hazard3's controller is taken with every interrupt input registered (IRQ_INPUT_BYPASS = 0). While choosing, the
# generated one says that nothing is pending. The assumptions are what hazard3_csr.v guarantees: an instruction waits
# for irq_busy, and M enters an external interrupt only if one is pending.
IRQ_RELATION = """
always @ (*) assume (!(wen_m_mode || ren_m_mode) || !gate_irq_busy);
always @ (*) assume (!(trapreg_update_enter && trap_entry_is_eirq) || gate_external_irq_pending);
always @ (*) if (rst_n) begin
	assert (gate_external_irq_pending == (gold_external_irq_pending && !gate_choosing));
	assert (gate_choosing || gate_best == gold_best);
	assert (gold_rdata == gate_rdata || gate_choosing && addr == 12'hbe4);
	assert (gate_irq_busy == gate_choosing);
end
"""


def irq(name, mutate=None, num=None):
    """Prove the generated interrupt controller equal to Hazard3's with registered inputs, whenever the core may use it."""
    p = build(name)
    if p["irq_ctrl"] != "tree":
        sys.exit(f"{name}: uses Hazard3's own interrupt controller")
    gold = replace_once(irq_ctrl_source(), "if (IRQ_INPUT_BYPASS[g])", "if (0)", "hazard3_irq_ctrl.v changed: review irq()")
    best = dict(best=(14, "{meinext_noirq, eirq_highest_priority, meinext_irq}"))
    return unit_equal(
        p, "hazard3_irq_ctrl", gold, irq_ctrl_text(p),
        ["irq_r", "meiea", "meifa", "meipra", "meicontext_pppreempt", "meicontext_ppreempt", "meicontext_preempt", "meicontext_noirq",
         "meicontext_irq", "meicontext_mreteirq"],
        best, dict(best, choosing=(1, "choosing")), IRQ_RELATION,
        extra=["arith/hazard3_onehot_encode.v", "arith/hazard3_onehot_priority.v", "arith/hazard3_onehot_priority_dynamic.v",
               "arith/hazard3_priority_encode.v"],
        unchecked=["rdata", "external_irq_pending"], mutate=mutate,
        params=num and dict(NUM_IRQS=num, IRQ_INPUT_BYPASS=f"{{{num}{{1'b1}}}}"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["build", "equiv", "queue", "csr", "irq", "pmp", "list"])
    ap.add_argument("names", nargs="*")
    a = ap.parse_args()
    if a.cmd == "list":
        for f in sorted(os.listdir(PIPES)):
            p = load(f[:-5])
            print(f"{p['name']:<14} {''.join(p['stages']):<4} fbc={int(p['fast_branchcmp'])} branch={p['branch_resolve']} "
                  f"early_jump={p['early_jump']} operands={p['operand_hold']} queue={p['fetch_queue']} csrs={p['csr_storage']} " +
                  " ".join(f"{k}<-{'+'.join(v) or 'none'}" for k, v in p["bypass"].items()))
        return
    if not a.names:
        ap.error("give at least one pipeline name")
    ok = [dict(build=build, equiv=equiv, queue=queue, csr=csr, irq=irq, pmp=pmp_equal)[a.cmd](n) for n in a.names]
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
