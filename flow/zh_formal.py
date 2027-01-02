#!/usr/bin/env python3
"""riscv-formal on Hazard3 with a ZeroHazard config's CPU parameters.

  zh_formal.py setup  CONFIG            generate build/formal/CONFIG (wrapper, check groups)
  zh_formal.py run    CONFIG [-j N] [--group G]   run the checks (make -k), then report
  zh_formal.py report CONFIG            summarise results -> results/phase0/CONFIG/formal.json
  --depth N (all three commands): cap the 25-cycle bounds (insn, pc_fwd, pc_bwd, unique,
  causal) at N, in build/formal/CONFIG_dN, results in formal_dN.json. A shallower, faster,
  weaker proof: used on full, where BRANCH_PREDICTOR=1 makes depth 25 take many hours a
  check. The mul/div and liveness bounds are not lowered (they must cover a sequential
  mul/div), nor are the shallower ones (reg, bus_*).
  CONFIG may be "upstream": Hazard3's own riscv-formal setup, unchanged (harness check).

Based on Hazard3's riscv-formal setup (test/formal/riscv-formal). The wrapper is
Hazard3's, with the CPU parameters taken from our config header instead of its fixed
list, apart from these, which keep upstream's riscv-formal values because riscv-formal
can't model them or they don't change the pipeline: RESET_VECTOR=0, DEBUG_SUPPORT=0,
Xh3irq/Xh3pmpm/Xh3power off, NUM_IRQS=1 (but see OWN_IRQ_CTRL), U_MODE=0, PMP_REGIONS=0, and Zcmp/A only in the
check groups that enable them (as upstream). Everything that shapes the pipeline comes
from the config: extensions, REDUCED_BYPASS, FAST_BRANCHCMP, MUL_FAST, MUL_FASTER,
MULH_FAST, MULDIV_UNROLL, BRANCH_PREDICTOR, RESET_REGFILE.

Check groups follow upstream's (base, rv32ib, rv32izbk, zcmp; not 1port, as the SoC
uses the 2-port CPU), with the ISA cut down to what the config implements. With the
sequential multiplier/divider (MUL_FAST=0, small MULDIV_UNROLL) a mul/div takes more
cycles than the default BMC depth, so those instruction checks get a deeper bound
instead of passing without ever seeing the instruction retire.

One fix to Hazard3's RVFI monitor (observation only) is applied to the copy: see
patch_monitor(). With BRANCH_PREDICTOR=1 (upstream's riscv-formal never enables it) the
wrapper also assumes the BTB's branch keeps its encoding: see STABLE_BTB_SRC and STABLE_BTB_D.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import zh_flow  # noqa: E402  (generated_core)
import zh_swtests  # noqa: E402  (config_params)

H3 = os.path.join(ROOT, "third_party", "Hazard3")
H3RF = os.path.join(H3, "test", "formal", "riscv-formal")
OSS = os.path.expanduser("~/oss-cad-suite/bin")
MULDIV = ("mul", "mulh", "mulhsu", "mulhu", "div", "divu", "rem", "remu")

# Our config's parameters that are set from the config; the rest are forced below.
FROM_CONFIG = ["EXTENSION_M", "EXTENSION_ZBA", "EXTENSION_ZBB", "EXTENSION_ZBC", "EXTENSION_ZBKB",
               "EXTENSION_ZBKX", "EXTENSION_ZBS", "EXTENSION_ZIFENCEI", "EXTENSION_XH3BEXTM", "CSR_M_MANDATORY",
               "CSR_M_TRAP", "CSR_COUNTER", "REDUCED_BYPASS", "MULDIV_UNROLL", "MUL_FAST", "MUL_FASTER",
               "MULH_FAST", "FAST_BRANCHCMP", "RESET_REGFILE", "BRANCH_PREDICTOR", "MTVEC_WMASK"]
FORCED = dict(RESET_VECTOR="0", EXTENSION_E="0", EXTENSION_ZILSD="0", EXTENSION_ZCLSD="0", EXTENSION_XH3IRQ="0",
              EXTENSION_XH3PMPM="0", EXTENSION_XH3POWER="0", DEBUG_SUPPORT="0", NUM_IRQS="1", U_MODE="0",
              PMP_REGIONS="0")
# A core with a generated interrupt controller is checked with it, because the pipeline waits for it after some CSR
# instructions. Four interrupts are enough for that: zh_gen.py irq proves the controller itself with all of them.
OWN_IRQ_CTRL = dict(EXTENSION_XH3IRQ="1", NUM_IRQS="4", IRQ_PRIORITY_BITS="4", IRQ_INPUT_BYPASS="4'hf")

BASE_DEPTH = """insn                  25
reg             1     20
pc_fwd          1     25
pc_bwd          1     25
liveness        1  15 60
unique          1  15 25
causal          1     25

bus_imem        1     15
bus_imem_fault  1     15
bus_dmem        1     15
bus_dmem_fault  1     15"""
COMMON_DEFINES = """`define RISCV_FORMAL_ALIGNED_MEM
`define RISCV_FORMAL_ALTOPS
`define RISCV_FORMAL_MEM_FAULT"""
SCRIPT = """[script-sources]
read_verilog -formal @basedir@/cores/@core@/hdl/*.v
prep -flatten"""


def raw_params(cfg):
    """Every localparam of the config header, as Verilog text."""
    p = {}
    path = os.path.join(ROOT, "soc", "configs", "generated", f"cfg_{cfg}.vh")
    for m in re.finditer(r"localparam\s+(\w+)\s*=\s*(.+?);\s*$", open(path).read(), re.M):
        p[m.group(1)] = m.group(2).strip()
    return p


def muldiv_cycles(p):
    if not p.get("EXTENSION_M"):
        return 0
    return 32 // max(1, p.get("MULDIV_UNROLL", 1)) + 2


def make_wrapper(cfg, dst, own_btb=False):
    p, raw = zh_swtests.config_params(cfg), raw_params(cfg)
    src = open(os.path.join(H3RF, "tb", "hazard3_rvfi_wrapper.v")).read()
    lines = []
    for k in FROM_CONFIG:
        lines.append(f"\t.{k:<20}({raw[k]}),")
    gen = zh_flow.generated_core(cfg)
    own_irq = gen and os.path.exists(os.path.join(os.path.dirname(gen), "hazard3_irq_ctrl.v"))
    for k, v in dict(FORCED, **(OWN_IRQ_CTRL if own_irq else {})).items():
        lines.append(f"\t.{k:<20}({v}),")
    if own_irq:
        one = "(* keep *) `rvformal_rand_reg irq;"
        assert src.count(one) == 1
        src = src.replace(one, "(* keep *) `rvformal_rand_reg [3:0] irq;")
    c = int(bool(p.get("EXTENSION_C")))
    lines += [f"\t.{'EXTENSION_C':<20}(COMPRESSED && {c}),",
              f"\t.{'EXTENSION_ZCB':<20}(COMPRESSED && {int(bool(p.get('EXTENSION_ZCB')))}),",
              f"\t.{'EXTENSION_ZCMP':<20}(EXTENSION_ZCMP && {int(bool(p.get('EXTENSION_ZCMP')))}),",
              f"\t.{'EXTENSION_A':<20}(EXTENSION_A && {int(bool(p.get('EXTENSION_A')))})"]
    # The SoC has no global monitor and ties d_hexokay to 1 (zh_soc.v), so model that.
    # Upstream leaves it free (one refused exclusive access allowed); on upstream's own setup
    # an interrupt entry plus an AMO retried once, all at 3 wait states, outlasted the
    # 45-cycle liveness window (the core resumes at step 60: a window length effect).
    tie = "(* keep *) `rvformal_rand_reg         d_hexokay;"
    assert src.count(tie) == 1
    src = src.replace(tie, "(* keep *) wire                       d_hexokay = 1'b1; // as zh_soc.v")
    a = src.index("hazard3_cpu_2port #(\n`endif\n") + len("hazard3_cpu_2port #(\n`endif\n")
    b = src.index(") dut (", a)
    hdr = (f"// Generated by flow/zh_formal.py from Hazard3's hazard3_rvfi_wrapper.v: CPU parameters\n"
           f"// from ZeroHazard config {cfg} (see zh_formal.py for the ones kept at upstream values).\n")
    out = src[:a] + "\n".join(lines) + "\n" + src[b:]
    if p.get("BRANCH_PREDICTOR") and not own_btb:
        end = out.rindex("endmodule")
        out = out[:end] + STABLE_BTB_SRC + out[end:]
    open(dst, "w").write(hdr + out)


# riscv-formal's instruction memory is free: two fetches of one address can return different
# data. In this model nothing can write instruction memory (the I bus is read-only), so real
# code there never changes. Hazard3's branch predictor relies on that: its one BTB entry is
# keyed by address only, set by a taken backward branch and cleared by fence.i, a trap or a
# not-taken prediction. If the free memory turns the branch at the BTB address into another
# instruction, the frontend still redirects after it (seen on full: a 16-bit c.bnez became a
# 32-bit instruction whose upper half came from the branch target). So assume the last taken
# backward branch keeps its encoding: any later retired instruction that overlaps its
# halfwords agrees with them. Fetch-fault traps report insn = 0 and are left free.
STABLE_BTB_SRC = """
// ZeroHazard (flow/zh_formal.py): instruction memory at the BTB source address is constant.
reg        zh_btb_rec_vld;
reg [31:0] zh_btb_rec_pc;
reg [31:0] zh_btb_rec_insn;
wire zh_is_bcond = rvfi_insn[1:0] == 2'b11 ? rvfi_insn[6:0] == 7'b1100011 :
                   rvfi_insn[1:0] == 2'b01 && rvfi_insn[15:14] == 2'b11;
wire [31:0] zh_back = rvfi_pc_wdata - rvfi_pc_rdata; // negative offset, as x_btb_set (wraps at 0)
always @ (posedge clock) begin
	if (reset) begin
		zh_btb_rec_vld <= 1'b0;
	end else if (rvfi_valid && !rvfi_trap && zh_is_bcond && zh_back[31]) begin
		zh_btb_rec_vld <= 1'b1;
		zh_btb_rec_pc <= rvfi_pc_rdata;
		zh_btb_rec_insn <= rvfi_insn;
	end
end
// Every retired instruction that overlaps the recorded branch's halfwords agrees with them
// (a jump may land in the middle of a 32-bit branch, or just before it).
wire zh_rec_32  = zh_btb_rec_insn[1:0] == 2'b11;
wire zh_insn_32 = rvfi_insn[1:0] == 2'b11;
wire zh_cmp_ok  = !reset && zh_btb_rec_vld && rvfi_valid && !(rvfi_trap && rvfi_insn == 32'h0);
always @ (*) begin
	if (zh_cmp_ok && rvfi_pc_rdata == zh_btb_rec_pc)
		assume (rvfi_insn == zh_btb_rec_insn);
	if (zh_cmp_ok && zh_rec_32 && rvfi_pc_rdata == zh_btb_rec_pc + 32'd2)
		assume (rvfi_insn[15:0] == zh_btb_rec_insn[31:16]);
	if (zh_cmp_ok && zh_insn_32 && rvfi_pc_rdata == zh_btb_rec_pc - 32'd2)
		assume (rvfi_insn[31:16] == zh_btb_rec_insn[15:0]);
end

"""


# The same for a generated core with a stage D, whose BTB can also hold a branch that was guessed in D and then not
# taken: here the encoding is recorded when the BTB is set, and every instruction that reaches D must agree with it while
# the entry is valid. Added to the monitor, which is part of the core.
STABLE_BTB_D = """
// ZeroHazard (flow/zh_formal.py): instruction memory at the BTB source address is constant.
reg  [31:0] zh_btb_insn, zh_btb_src; // a copy of the frontend's entry, with the instruction
reg         zh_btb_32, zh_btb_valid;
always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		zh_btb_valid <= 1'b0;
	end else if (x_btb_clear) begin
		zh_btb_valid <= 1'b0;
	end else if (x_btb_set) begin
		zh_btb_valid <= 1'b1;
		zh_btb_src <= x_btb_set_src_addr;
		zh_btb_32 <= x_btb_set_src_size;
		zh_btb_insn <= x_has_jump ? rvfm_x_raw : fd_cir_raw;
	end
end
// Each halfword of D's instruction that a fetch has delivered without an error
wire zh_btb_lo = rst_n && zh_btb_valid && !d_starved && !fd_cir_err[0];
wire zh_btb_hi = rst_n && zh_btb_valid && !d_starved && !fd_cir_err[1] && fd_cir_is_32bit;
always @ (*) begin
	if (zh_btb_lo && d_pc == zh_btb_src)
		assume (fd_cir_raw[15:0] == zh_btb_insn[15:0]);
	if (zh_btb_hi && zh_btb_32 && d_pc == zh_btb_src)
		assume (fd_cir_raw[31:16] == zh_btb_insn[31:16]);
	if (zh_btb_lo && zh_btb_32 && d_pc == zh_btb_src + 32'd2)
		assume (fd_cir_raw[15:0] == zh_btb_insn[31:16]);
	if (zh_btb_hi && d_pc == zh_btb_src - 32'd2)
		assume (fd_cir_raw[31:16] == zh_btb_insn[15:0]);
end

// Two facts about the BTB. flow/zh_btb_proof.py proves them (with ZH_BTB_PROVE), the checks assume them: without them,
// each check of a branch takes many hours to find them again.
// 1. A valid entry is a conditional branch, with its target.
// 2. An instruction tagged as predicted is the entry's, unless a refetch or an exception just ahead is about to flush it.
reg [31:0] zh_btb_target;
always @ (posedge clk) if (x_btb_set && !x_btb_clear) zh_btb_target <= x_btb_set_target_addr;
wire [31:0] zh_btb_imm = zh_btb_32 ?
	{{20{zh_btb_insn[31]}}, zh_btb_insn[7], zh_btb_insn[30:25], zh_btb_insn[11:8], 1'b0} :
	{{24{zh_btb_insn[12]}}, zh_btb_insn[6:5], zh_btb_insn[2], zh_btb_insn[11:10], zh_btb_insn[4:3], 1'b0};
wire zh_btb_fact1 = !zh_btb_valid || zh_btb_target == zh_btb_src + zh_btb_imm && zh_btb_target == d_btb_target_addr &&
	(zh_btb_32 ? zh_btb_insn[6:0] == 7'h63 && zh_btb_insn[14:13] != 2'b01 : zh_btb_insn[1:0] == 2'b01 && zh_btb_insn[15:14] == 2'b11);
wire zh_btb_fact2 = d_starved || dx_refetch || dx_except != EXCEPT_NONE || m_trap_enter_vld || !d_predicted || fd_cir_err[0] || fd_cir_is_32bit && fd_cir_err[1] ||
	zh_btb_valid && d_pc == zh_btb_src && fd_cir_is_32bit == zh_btb_32;
`ifndef ZH_BTB_PROVE
always @ (*) if (rst_n) assume (zh_btb_fact1 && zh_btb_fact2);
`endif
"""


def groups(cfg):
    """Check-group cfg files for a config, as upstream's, cut to its ISA."""
    p = zh_swtests.config_params(cfg)
    e = lambda n: bool(p.get("EXTENSION_" + n, 0))
    out = {}
    isa = "rv32i" + ("m" if e("M") else "") + ("c" if e("C") else "")
    depth = BASE_DEPTH
    md = muldiv_cycles(p)
    if md + 10 > 25:
        # (and the liveness window: trigger at 15, check at 60 leaves 45 cycles. An interrupt
        # entry kills a mul/div about to finish (x_muldiv_kill, by design, for IRQ latency) and
        # the handler can start with another one, so allow two: seen on mcu at check cycle 94)
        depth += (f"\n\n# Sequential mul/div: ~{md} cycles each, so deepen those instruction checks\n"
                  f"insn_({'|'.join(MULDIV)}) {md + 12}\nliveness        1  15 {60 + 2 * md}")
    out["checks"] = (f"[options]\nisa {isa}\nnbus 2\n\n[depth]\n{depth}\n\n[defines]\n{COMMON_DEFINES}\n"
                     + ("`define ISA_A\n" if e("A") else "") + "`define RISCV_FORMAL_FAIRNESS_MAX_STALL 3\n"
                     + ("" if e("C") else "`define NO_COMPRESSED_ISA\n") + "\n" + SCRIPT + "\n")
    # Upstream runs the bit-manipulation groups with C and A off, because riscv-formal has no
    # instruction list for C + Zb* (the main group covers C). A generated core has C and A fixed
    # on: turning the parameters off would only change its submodules, a mix that is no real core.
    # So leave them on there and tell the instruction models (a jump to a 2-byte boundary is legal).
    zb_mode = "`define NO_COMPRESSED_ISA"
    if e("C") and zh_flow.generated_core(cfg):
        zb_mode = "`define RISCV_FORMAL_COMPRESSED" + ("\n`define ISA_A" if e("A") else "")
    zb = [n for n in ("Zba", "Zbb", "Zbc", "Zbs") if e(n.upper())]
    if zb:
        out["checks_rv32ib"] = (f"[options]\nisa rv32i{'_'.join(zb)}\nnbus 2\n\n[depth]\ninsn                  25\n\n"
                                f"[defines]\n{COMMON_DEFINES}\n{zb_mode}\n\n{SCRIPT}\n")
    zbk = [n for n, k in (("Zbkb", "ZBKB"), ("Zbkc", "ZBC"), ("Zbkx", "ZBKX")) if e(k)]
    if zbk:
        # Only the instructions the rv32ib group doesn't already check.
        ib = set()
        if zb:
            ib = {"andn", "orn", "xnor", "rol", "ror", "rori", "rev8", "clmul", "clmulh"}
        mine = {"Zbkb": ["andn", "orn", "xnor", "rol", "ror", "rori", "rev8", "brev8", "pack", "packh", "zip", "unzip"],
                "Zbkc": ["clmul", "clmulh"], "Zbkx": ["xperm4", "xperm8"]}
        keep = sorted({i for n in zbk for i in mine[n]} - (ib if zb else set()))
        filt = "\n".join(f"+ insn_{i}_ch0" for i in keep) + "\n- insn_*"
        out["checks_rv32izbk"] = (f"[options]\nisa rv32i{'_'.join(zbk)}\nnbus 2\n\n[depth]\ninsn                  25\n\n"
                                  f"[defines]\n{COMMON_DEFINES}\n{zb_mode}\n\n{SCRIPT}\n\n"
                                  f"[filter-checks]\n{filt}\n")
    if e("ZCMP"):
        up = open(os.path.join(H3RF, "riscv-formal", "cores", "hazard3", "checks_zcmp.cfg")).read()
        out["checks_zcmp"] = up.replace("isa rv32imc", f"isa {isa}")
        if e("A") and zh_flow.generated_core(cfg):  # A stays on, as above
            assert up.count("`define ISA_ZCMP\n") == 1
            out["checks_zcmp"] = out["checks_zcmp"].replace("`define ISA_ZCMP\n", "`define ISA_ZCMP\n`define ISA_A\n")
    return out


def cap_depth(txt, n):
    """Lower the instruction/ordering bounds in a check group's [depth] section to n."""
    def cap(m):
        return re.sub(r"\d+", lambda k: str(min(int(k.group()), n)), m.group())
    return re.sub(r"^(insn|pc_fwd|pc_bwd|unique|causal)[ \t].*$", cap, txt, flags=re.M)


def bdir(cfg, depth):
    return os.path.join(ROOT, "build", "formal", f"{cfg}_d{depth}" if depth else cfg)


def patch_monitor(path):
    """Hazard3's RVFI monitor reports rvfi_insn = 0 for EXCEPT_INSTR_MISALIGN as for a fetch
    fault, but Hazard3 raises that exception on the jump itself (x_jump_misaligned: a jump to
    a 2-byte-aligned target on a core without C), whose encoding was fetched fine. With
    insn = 0, bus_imem fails and the jal/jalr checks can't see the trap. Only C=0 configs
    reach this (x_jump_misaligned is constant 0 with C). Observation logic only: the CPU is
    unchanged. Applied to the formal copy; third_party is not modified."""
    txt = open(path).read()
    old = """		rvfi_insn_r <= rvfm_m_instr & {32{
			xm_except != EXCEPT_INSTR_FAULT &&
			xm_except != EXCEPT_INSTR_MISALIGN
		}};"""
    assert txt.count(old) == 1, "hazard3_rvfi_monitor.vh changed: review patch_monitor()"
    open(path, "w").write(txt.replace(old, """		// ZeroHazard (flow/zh_formal.py): misaligned-jump traps keep the jump's encoding.
		rvfi_insn_r <= rvfm_m_instr & {32{
			xm_except != EXCEPT_INSTR_FAULT
		}};"""))


def patch_monitor_rs2(path):
    """For generated cores (gen/zh_gen.py). When the instruction in W wrote the rs2 of the one in M,
    the monitor reports M's store data as its rs2 value. That is mw_result only because stock
    Hazard3 always forwards store data; without that path it is M's own result. Report mw_result,
    the same value on stock. Observation logic only."""
    txt = open(path).read()
    old = "xm_rs2 == mw_rd && |xm_rs2 ? m_wdata : rvfm_xm_rdata2"
    assert txt.count(old) == 1, "hazard3_rvfi_monitor.vh changed: review patch_monitor_rs2()"
    open(path, "w").write(txt.replace(old, old.replace("m_wdata", "mw_result")))


def ensure_isa_list(d, isa):
    """riscv-formal takes the instruction list from insns/isa_<isa>.txt, which exists only for
    some extension combinations; write a missing one as the union of its parts."""
    ins = os.path.join(d, "insns")
    path = os.path.join(ins, f"isa_{isa}.txt")
    if os.path.exists(path):
        return
    m = re.match(r"(rv32[ie][a-z]*)((?:_?Z\w+)?)$", isa)
    parts = [m.group(1)] + [f"rv32i{z}" for z in m.group(2).strip("_").split("_") if z]
    names = set()
    for prt in parts:
        names |= set(open(os.path.join(ins, f"isa_{prt}.txt")).read().split())
    open(path, "w").write("\n".join(sorted(names)) + "\n")


def setup(cfg, depth=None):
    d = bdir(cfg, depth)
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(os.path.join(H3RF, "riscv-formal"), d, ignore=shutil.ignore_patterns("cores"))
    core = os.path.join(d, "cores", "hazard3")
    if cfg == "upstream":
        shutil.copytree(os.path.join(H3RF, "riscv-formal", "cores", "hazard3"), core)
    os.makedirs(os.path.join(core, "hdl"), exist_ok=True)
    env = dict(os.environ, PROJ_ROOT=H3, HDL=os.path.join(H3, "hdl"))
    lf = os.path.join(H3, "scripts", "listfiles")
    flist = os.path.join(H3RF, "tb", "hazard3_rvfi.f")
    files = subprocess.run([lf, flist], env=env, capture_output=True, text=True, check=True).stdout.split()
    incs = subprocess.run([lf, "-f", "flati", flist], env=env, capture_output=True, text=True, check=True).stdout.split()
    for f in files:
        shutil.copy(f, os.path.join(core, "hdl"))
    for i in incs:
        for f in glob.glob(os.path.join(i, "*.vh")):
            shutil.copy(f, os.path.join(core, "hdl"))
    if cfg == "upstream":
        grps = ["checks", "checks_zcmp", "checks_zilsd", "checks_rv32ib", "checks_rv32izbk"]
    else:
        gen = zh_flow.generated_core(cfg)
        gen_monitor = gen and os.path.join(os.path.dirname(gen), "hazard3_rvfi_monitor.vh")
        if gen_monitor and os.path.exists(gen_monitor):
            shutil.copy(gen_monitor, os.path.join(core, "hdl", "hazard3_rvfi_monitor.vh"))
        patch_monitor(os.path.join(core, "hdl", "hazard3_rvfi_monitor.vh"))
        monitor = open(os.path.join(core, "hdl", "hazard3_rvfi_monitor.vh")).read()
        own_btb = "rvfm_x_raw" in monitor and bool(zh_swtests.config_params(cfg).get("BRANCH_PREDICTOR"))
        if own_btb:
            open(os.path.join(core, "hdl", "hazard3_rvfi_monitor.vh"), "w").write(monitor + STABLE_BTB_D)
        make_wrapper(cfg, os.path.join(core, "hdl", "hazard3_rvfi_wrapper.v"), own_btb)
        if gen:
            for f in glob.glob(os.path.join(os.path.dirname(gen), "*.v")):
                shutil.copy(f, os.path.join(core, "hdl"))
            patch_monitor_rs2(os.path.join(core, "hdl", "hazard3_rvfi_monitor.vh"))
        gs = groups(cfg)
        for g, txt in gs.items():
            open(os.path.join(core, g + ".cfg"), "w").write(cap_depth(txt, depth) if depth else txt)
        grps = list(gs)
    env["PATH"] = OSS + ":" + env["PATH"]
    for g in grps:
        isa = re.search(r"^isa (\S+)", open(os.path.join(core, g + ".cfg")).read(), re.M).group(1)
        ensure_isa_list(d, isa)
        subprocess.run([sys.executable, "../../checks/genchecks.py", g], cwd=core, env=env, check=True,
                       capture_output=True)
    json.dump(dict(config=cfg, groups=grps), open(os.path.join(d, "zh_formal.json"), "w"))
    n = sum(len(glob.glob(os.path.join(core, g, "*.sby"))) for g in grps)
    print(f"{cfg}: {n} checks in {', '.join(grps)} -> {core}")


def report(cfg, depth=None):
    d = bdir(cfg, depth)
    info = json.load(open(os.path.join(d, "zh_formal.json")))
    core = os.path.join(d, "cores", "hazard3")
    res, counts = {}, {}
    for g in info["groups"]:
        for sby in sorted(glob.glob(os.path.join(core, g, "*.sby"))):
            name = os.path.basename(sby)[:-4]
            st = "NOT RUN"
            for f in ("status", "logfile.txt"):
                path = os.path.join(core, g, name, f)
                if os.path.exists(path):
                    txt = open(path).read()
                    m = re.search(r"DONE \((\w+)", txt) or re.match(r"(\w+)", txt)
                    if m:
                        st = m.group(1)
                        break
            res[f"{g}/{name}"] = st
            counts[st] = counts.get(st, 0) + 1
    print(f"{cfg}: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
    for k, v in res.items():
        if v != "PASS":
            print(f"  {v:8s} {k}")
    if cfg != "upstream":
        os.makedirs(os.path.join(ROOT, "results", "phase0", cfg), exist_ok=True)
        json.dump(dict(config=cfg, groups=info["groups"], counts=counts, results=res),
                  open(os.path.join(ROOT, "results", "phase0", cfg, f"formal_d{depth}.json" if depth else "formal.json"), "w"),
                  indent=1)
    return counts


def run(cfg, jobs, group, depth=None):
    d = bdir(cfg, depth)
    info = json.load(open(os.path.join(d, "zh_formal.json")))
    core = os.path.join(d, "cores", "hazard3")
    env = dict(os.environ, PATH=OSS + ":" + os.environ["PATH"])
    for g in info["groups"]:
        if group and g != group:
            continue
        print(f"== {cfg}/{g}", flush=True)
        subprocess.run(["make", "-k", f"-j{jobs}"], cwd=os.path.join(core, g), env=env,
                       stdout=open(os.path.join(core, g + ".make.log"), "w"), stderr=subprocess.STDOUT)
    report(cfg, depth)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for c in ("setup", "run", "report"):
        q = sp.add_parser(c)
        q.add_argument("config")
        q.add_argument("--depth", type=int)
        if c == "run":
            q.add_argument("-j", "--jobs", type=int, default=8)
            q.add_argument("--group")
    a = ap.parse_args()
    {"setup": lambda: setup(a.config, a.depth), "run": lambda: run(a.config, a.jobs, a.group, a.depth),
     "report": lambda: report(a.config, a.depth)}[a.cmd]()


if __name__ == "__main__":
    main()
