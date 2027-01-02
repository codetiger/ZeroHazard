#!/usr/bin/env python3
"""Prove what the riscv-formal checks assume about the branch predictor in a generated core with a stage D.

  zh_btb_proof.py CONFIG [-j N] [--timeout S]     after zh_formal.py setup CONFIG; needs yosys, sby, rIC3 and bitwuzla (oss-cad-suite)
  zh_btb_proof.py CONFIG --bugs                   planted bugs: each must give a counterexample to some step

zh_formal.py's monitor assumes two facts, or each check of a branch takes many hours to find them again:
  fact1  the remembered branch (BTB entry) is a conditional branch with its target;
  fact2  an instruction that stage D treats as predicted is that branch.
Here they are proven for any number of cycles. fact2 goes in small steps, each proven with the earlier ones assumed: ghost
registers follow the address of every fetched word and buffered halfword from the bus to stage D. Values that don't matter
(operands, results, where a trap goes) are left free, which only makes the claims stronger. Every step is proven with and
without push/pop (ISA_ZCMP), the only switch between the check groups that changes the core. `cover` must FAIL: it shows that
a predicted branch is still reachable with all the steps assumed, so they don't contradict each other.
Results: build/formal/btb_<CONFIG>/<setup>/<step>-<engine>/.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CUT = ("x_rs1_bypass x_rs2_bypass x_branch_cmp x_alu_result x_csr_rdata m_trap_addr m_result m_wdata "
       "x_muldiv_result").split()
GHOST = """
reg [31:0] zg_d, zg_f0, zg_f1, zg_b0, zg_b1, zg_b2; // address of the word in its data phase, in the queue; of each buffered halfword
wire [31:0] zg_fa = fifo_empty ? zg_d : zg_f0;
wire [31:0] zg_a0 = fetch_data_hwvld[0] ? zg_fa : zg_fa + 32'd2;
wire [31:0] zg_a1 = zg_fa + 32'd2;
wire [95:0] zg_b = {zg_b2, zg_b1, zg_b0};
wire [95:0] zg_s = cir_use[1] ? {zg_b2, zg_b1, zg_b2} : cir_use[0] ? {zg_b2, zg_b2, zg_b1} : zg_b;
wire [95:0] zg_n = !cir_room_for_fetch ? zg_s : level_next_no_fetch[1] ? {zg_a0, zg_s[63:0]} :
	level_next_no_fetch[0] ? {zg_a1, zg_a0, zg_s[31:0]} : {zg_s[95:64], zg_a1, zg_a0};
always @ (posedge clk) begin
	if (mem_addr_vld && mem_addr_rdy) zg_d <= {mem_addr[31:2], 2'b00};
	if (fifo_pop || fifo_push && !fifo_valid[0]) zg_f0 <= fifo_valid[1] ? zg_f1 : zg_d;
	if (fifo_pop || fifo_push && !fifo_valid[1]) zg_f1 <= zg_d;
	{zg_b2, zg_b1, zg_b0} <= zg_n;
end
wire [2:0] zg_tag = {buf_contents[2*W_SLOT + SLOT_PREDBRANCH_BIT], buf_contents[W_SLOT + SLOT_PREDBRANCH_BIT], buf_contents[SLOT_PREDBRANCH_BIT]};
function zg_in; input [31:0] a; zg_in = a == btb_src_addr || btb_src_size && a == btb_src_addr + 32'd2; endfunction
function zg_last; input [31:0] a; zg_last = a == btb_src_addr + (btb_src_size ? 32'd2 : 32'd0); endfunction
// the address after a halfword, tagged or not
function [31:0] zg_nx; input [31:0] a; input t; zg_nx = t && zg_last(a) ? btb_target_addr : a + 32'd2; endfunction
// what comes after the buffer: the queue, the word in its data phase, the next address
wire [31:0] zg_next = {fetch_addr[31:2], !mem_aph_hwvld[0], 1'b0};
wire zg_dph = (pending_fetches > mem_addr_hold) && !(|ctr_flush_pending);
wire [31:0] zg_dfirst = mem_data_hwvld[0] ? zg_d : zg_d + 32'd2;
wire [31:0] zg_after_q = zg_dph ? zg_dfirst : zg_next;
wire [31:0] zg_f0first = fifo_valid_hw[0][0] ? zg_f0 : zg_f0 + 32'd2;
wire [31:0] zg_f1first = fifo_valid_hw[1][0] ? zg_f1 : zg_f1 + 32'd2;
wire [31:0] zg_after_b = fifo_valid[0] ? zg_f0first : zg_after_q;
function [31:0] zg_wnx; input [31:0] w; input [1:0] v, t; zg_wnx = v[1] ? zg_nx(w + 32'd2, t[1]) : zg_nx(w, t[0]); endfunction
// D's instruction stays in the buffer when its jump goes out before it can leave; what is fetched next comes after it
reg zg_lk; reg [31:0] zg_lt;
always @ (posedge clk or negedge rst_n) if (!rst_n) zg_lk <= 1'b0; else if (jump_now) zg_lk <= cir_flush_behind; else if (|cir_use) zg_lk <= 1'b0;
always @ (posedge clk) if (jump_now) zg_lt <= {jump_target[31:1], 1'b0};
wire [31:0] zg_e0 = zg_lk && !cir_is_32bit ? zg_lt : zg_nx(zg_b0, zg_tag[0]);
wire [31:0] zg_e1 = zg_lk && cir_is_32bit ? zg_lt : zg_nx(zg_b1, zg_tag[1]);
wire [31:0] zg_e2 = zg_nx(zg_b2, zg_tag[2]);
function zg_hi; input [31:0] a; input t; zg_hi = t && btb_src_size && a == btb_src_addr + 32'd2; endfunction // a tagged second half
function zg_lo; input [31:0] a; input t; zg_lo = t && a == btb_src_addr; endfunction
// the first half of the remembered branch has left without the second: its fetch failed, or a refetch will follow
reg zg_dead;
always @ (posedge clk or negedge rst_n) if (!rst_n) zg_dead <= 1'b0; else if (jump_now) zg_dead <= 1'b0;
	else if (btb_src_size && (cir_use == 2'd1 && zg_lo(zg_b0, zg_tag[0]) || cir_use == 2'd2 && zg_lo(zg_b1, zg_tag[1]))) zg_dead <= 1'b1;
wire zg_bl = buf_level == 2'd0 ? zg_dead : buf_level == 2'd1 ? zg_lo(zg_b0, zg_tag[0]) : buf_level == 2'd2 ? zg_lo(zg_b1, zg_tag[1]) : zg_lo(zg_b2, zg_tag[2]);
function zg_wl; input [31:0] w; input [1:0] v, t; zg_wl = v[1] ? zg_lo(w + 32'd2, t[1]) : zg_lo(w, t[0]); endfunction
function zg_wh; input [31:0] w; input [1:0] v, t; input l; zg_wh = (!(v[0] && zg_hi(w, t[0])) || l) && (!(v[1] && zg_hi(w + 32'd2, t[1])) || (v[0] ? zg_lo(w, t[0]) : l)); endfunction
wire zg_l0 = fifo_valid[0] ? zg_wl(zg_f0, fifo_valid_hw[0], fifo_predbranch[0]) : zg_bl;
wire zg_l1 = fifo_valid[1] ? zg_wl(zg_f1, fifo_valid_hw[1], fifo_predbranch[1]) : zg_l0;
wire zg_l2 = zg_dph ? zg_wl(zg_d, mem_data_hwvld, mem_data_predbranch) : zg_l1;
wire [3:0] zg_vh = {fifo_valid_hw[1], fifo_valid_hw[0]}; wire [3:0] zg_ft = {fifo_predbranch[1], fifo_predbranch[0]};
assign zh_head = buf_level > 2'd0 ? zg_b0 : zg_after_b;
assign zh_lk = zg_lk;
assign zh_lt = zg_lt;
assign zh_dead = zg_dead;
assign zh_bvalid = btb_valid;
assign zh_bsrc = btb_src_addr;
assign zh_bsize = btb_src_size;
"""
CORE = """
wire zh_ex = dx_refetch && !x_jump_done || dx_except != EXCEPT_NONE || xm_except != EXCEPT_NONE;
always @ (*) if (rst_n) assume (zh_btb_fact1); // proven on its own (lemma_split.py)
"""

# step: (module, claim), in the order of the proof. f: fetch unit, c: core, s: CSRs. `trap` and `fact1` don't use the ghosts.
STEPS = {
 "trap":  ("c", "!m_trap_enter_vld || !m_trap_addr[0]"),
 "fact1": ("c", "zh_btb_fact1"),
 "dbg":   ("f", "!debug_mode"),
 "src":   ("f", "!btb_prev_start_of_overhanging || btb_src_size && btb_src_addr[1] && fetch_addr[31:2] == btb_src_addr[31:2] + 30'd1"),
 "pce":   ("c", "!d_pc[0] && !dx_pc[0] && !d_btb_target_addr[0]"),
 "even":  ("f", "!btb_src_addr[0] && !btb_target_addr[0]"),
 "ptr":   ("f", "fifo_wptr == (fifo_rptr ^ fifo_valid[0] ^ fifo_valid[1]) && (fifo_valid[0] || !fifo_valid[1]) && {2'd0, fifo_valid[0]} + fifo_valid[1] + pending_fetches - ctr_flush_pending <= 3'd2 && pending_fetches >= mem_addr_hold && "
                "pending_fetches - mem_addr_hold <= 2'd1 && ctr_flush_pending <= pending_fetches - mem_addr_hold && cir_vld == (buf_level & ~(buf_level >> 1)) && mem_aph_hwvld[1] && |mem_data_hwvld && (!btb_prev_start_of_overhanging || mem_aph_hwvld[0])"),
 "bus":   ("f", "!mem_data_vld || pending_fetches > mem_addr_hold"),
 "dph":   ("f", "(!mem_data_predbranch[0] || zg_in(zg_d)) && (!mem_data_predbranch[1] || zg_in(zg_d + 32'd2))"),
 "fifo":  ("f", "(!fifo_valid[0] || (!fifo_predbranch[0][0] || zg_in(zg_f0)) && (!fifo_predbranch[0][1] || zg_in(zg_f0 + 32'd2))) && "
                "(!fifo_valid[1] || (!fifo_predbranch[1][0] || zg_in(zg_f1)) && (!fifo_predbranch[1][1] || zg_in(zg_f1 + 32'd2)))"),
 "buf":   ("f", "(!(buf_level > 2'd0) || !zg_tag[0] || zg_in(zg_b0)) && (!(buf_level > 2'd1) || !zg_tag[1] || zg_in(zg_b1)) && (!(buf_level > 2'd2) || !zg_tag[2] || zg_in(zg_b2))"),
 "sz":    ("f", "buf_level == 2'd0 || cir_is_32bit == &buf_contents[1:0]"),
 "val":   ("f", "btb_valid || !btb_prev_start_of_overhanging && !(|mem_data_predbranch) && !(fifo_valid[0] && |fifo_predbranch[0]) && !(fifo_valid[1] && |fifo_predbranch[1]) && "
                "!(buf_level > 2'd0 && zg_tag[0]) && !(buf_level > 2'd1 && zg_tag[1]) && !(buf_level > 2'd2 && zg_tag[2])"),
 "lk":    ("f", "!zg_lk || buf_level >= (cir_is_32bit ? 2'd2 : 2'd1) && !zg_tag[0] && !(cir_is_32bit && zg_tag[1])"),
 "nz":    ("c", "|EXTENSION_ZCMP || !fd_cir_is_uop && !fd_cir_uop_nonfinal && !fd_cir_uop_no_pc_update"),
 "dcsr":  ("s", "!dcsr_ebreakm && !dcsr_ebreaku && !dcsr_step"),
 "uop":   ("c", "~|fd_cir_vld || (!fd_cir_uop_nonfinal || fd_cir_is_uop) && (!fd_cir_uop_no_pc_update || fd_cir_is_uop)"),
 "ctl":   ("c", "(zh_lk == zh_clp && (!zh_lk || !d_starved && (d_jump_done || fd_cir_is_uop && fd_cir_uop_no_pc_update)) && (!d_jump_done || zh_lk)) && (!d_jump_done || !d_starved && !x_has_jump && (fd_cir[6:2] == 5'b11000 ? d_branchcond_held == BCOND_ZERO || d_branchcond_held == BCOND_NZERO : d_branchcond_held == BCOND_ALWAYS && (fd_cir[6:2] == 5'b11011 || fd_cir[6:2] == 5'b11001)))"),
 "x1":    ("c", "!(d_jump_done && fd_cir[6:2] == 5'b11001) || dx_rd != 5'd1 && xm_rd != 5'd1 && fd_cir[19:15] == 5'd1"),
 "xbr":   ("c", "!x_has_jump || dx_branchcond == BCOND_ALWAYS || !dx_addr_is_regoffs"),
 "tgt":   ("f", "!btb_valid || btb_target_addr != btb_src_addr && btb_target_addr != btb_src_addr + 32'd2 && btb_target_addr != btb_src_addr + 32'd4"),
 "same":  ("c", "zh_btb_valid == zh_bvalid && (!zh_bvalid || zh_btb_src == zh_bsrc && zh_btb_32 == zh_bsize)"),
 "cdph":  ("f", "!zg_dph || zg_next == zg_wnx(zg_d, mem_data_hwvld, mem_data_predbranch) && (!(&mem_data_hwvld) || zg_d + 32'd2 == zg_nx(zg_d, mem_data_predbranch[0]))"),
 "cf1":   ("f", "!fifo_valid[1] || zg_after_q == zg_wnx(zg_f1, fifo_valid_hw[1], fifo_predbranch[1]) && (!(&fifo_valid_hw[1]) || zg_f1 + 32'd2 == zg_nx(zg_f1, fifo_predbranch[1][0]))"),
 "cf0":   ("f", "!fifo_valid[0] || (fifo_valid[1] ? zg_f1first : zg_after_q) == zg_wnx(zg_f0, fifo_valid_hw[0], fifo_predbranch[0]) && (!(&fifo_valid_hw[0]) || zg_f0 + 32'd2 == zg_nx(zg_f0, fifo_predbranch[0][0]))"),
 "cbuf":  ("f", "(buf_level < 2'd2 || zg_b1 == zg_e0) && (buf_level < 2'd3 || zg_b2 == zg_e1) && (buf_level == 2'd0 || zg_after_b == (buf_level == 2'd1 ? zg_e0 : buf_level == 2'd2 ? zg_e1 : zg_e2))"),
 "pair":  ("f", "(!(buf_level > 2'd0 && zg_hi(zg_b0, zg_tag[0])) || zg_dead) && (!(buf_level > 2'd1 && zg_hi(zg_b1, zg_tag[1])) || zg_lo(zg_b0, zg_tag[0])) && "
                "(!(buf_level > 2'd2 && zg_hi(zg_b2, zg_tag[2])) || zg_lo(zg_b1, zg_tag[1])) && (!fifo_valid[0] || zg_wh(zg_f0, fifo_valid_hw[0], fifo_predbranch[0], zg_bl)) && "
                "(!fifo_valid[1] || zg_wh(zg_f1, fifo_valid_hw[1], fifo_predbranch[1], zg_l0)) && (!zg_dph || zg_wh(zg_d, mem_data_hwvld, mem_data_predbranch, zg_l1)) && (!btb_prev_start_of_overhanging || zg_l2)"),
 "ljmp":  ("c", "!d_jump_done || d_jump_target == zh_lt"),
 "vx":    ("c", "(dx_vld || !dx_refetch && dx_except == EXCEPT_NONE) && (!dx_refetch || dx_branchcond == BCOND_ALWAYS)"),
 "xj":    ("c", "!x_jump_done || dx_vld && x_has_jump"),
 "trp":   ("c", "xm_except == EXCEPT_NONE || m_trap_enter_vld"),
 "pc":    ("c", "!d_pc[0] && (zh_ex || d_pc == (zh_lk && fd_cir_is_uop && fd_cir_uop_no_pc_update ? zh_lt : zh_head))"),
 "dead":  ("c", "!zh_dead || zh_ex"),
 "fact2": ("c", "zh_btb_fact2"),
}
PORTS = dict(zh_head=32, zh_lk=1, zh_lt=32, zh_dead=1, zh_bvalid=1, zh_bsrc=32, zh_bsize=1)
COVER = "!(d_predicted && !zh_ex && !d_starved && !x_hold)"
ENGINES = dict(ind=("smtbmc bitwuzla", "depth 3\n"), pdr=("aiger rIC3", ""))
BUGS = {  # file, old, new
 "earlyset":   ("core", "assign x_btb_set = f_jump_now && (", "assign x_btb_set = f_jump_req && ("),
 "beyond":     ("frontend", "!btb_src_overhanging && !btb_jumped_beyond;", "!btb_src_overhanging;"),
 "secondhalf": ("frontend", "btb_prev_start_of_overhanging <= btb_match_next_addr;", "btb_prev_start_of_overhanging <= btb_match_word;"),
 "oldtag":     ("frontend", "\t\t\tmem_data_predbranch <= 2'b00;\n\t\tend else if", "\t\tend else if"),
}


def edit(path, *subs):
    s = open(path).read()
    for a, b in subs:
        if s.count(a) != 1:
            sys.exit(f"{path}: {s.count(a)} x {a!r}")
        s = s.replace(a, b)
    open(path, "w").write(s)


def before(s, marker, text, start=0):
    i = s.index(marker, start)
    return s[:i] + text + s[i:]


def before_end(s, text):
    i = s.rindex("endmodule")
    return s[:i] + text + s[i:]


def build(core, out, step, zcmp, bug=None):
    """One step's sources and .sby files."""
    d = os.path.join(out, "hdl_" + step)
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(os.path.join(core, "hdl"), d)
    h = lambda n: os.path.join(d, f"hazard3_{n}")
    if bug:
        edit(h(bug[0] + ".v"), bug[1:])
    names = list(STEPS)
    alone = step in ("trap", "fact1")
    t = {"f": GHOST, "c": CORE, "s": ""}
    for n in names[:names.index(step) + 1] if step != "cover" else names:
        if n == step:
            t[STEPS[n][0]] += f"always @ (posedge clk) if (rst_n) zs_{n}: assert ({STEPS[n][1]});\n"
        elif n == "trap":       # also for the cut trap address, which is free between traps
            t["c"] += "always @ (*) if (rst_n) assume (!m_trap_addr[0]);\n"
        elif not alone:
            t[STEPS[n][0]] += f"always @ (*) if (rst_n) assume ({STEPS[n][1]});\n"
    if step == "cover":
        t["c"] += f"always @ (posedge clk) if (rst_n) zs_cover: assert ({COVER});\n"
    width = lambda p: "[31:0] " if PORTS[p] > 1 else ""
    s = open(h("frontend.v")).read()
    s = before(s, "input  wire", "".join(f"output wire {width(p)}{p},\n\t" for p in PORTS), s.index("module hazard3_frontend"))
    open(h("frontend.v"), "w").write(before_end(s, t["f"]))
    s = open(h("decode.v")).read()
    s = before(s, "input", "output wire zh_clp,\n\t", s.index("module hazard3_decode"))
    open(h("decode.v"), "w").write(before_end(s, "assign zh_clp = cir_lock_prev;\n"))
    s = open(h("csr.v")).read()
    open(h("csr.v"), "w").write(before_end(s, t["s"]))
    edit(h("core.v"), (") frontend (", ") frontend (" + "".join(f"\n\t.{p} ({p})," for p in PORTS)),
         (") decode_u (", ") decode_u (\n\t.zh_clp (zh_clp),"),
         ("hazard3_frontend #(", "".join(f"wire {width(p)}{p};\n" for p in PORTS) + "wire zh_clp;\nhazard3_frontend #("))
    open(h("rvfi_monitor.vh"), "a").write("\n" + t["c"])

    b = open(os.path.join(core, "checks", "causal_ch0.sby")).read()
    b = re.sub(r"^(skip|depth|append) .*\n", "", b, flags=re.M)
    b, n = re.subn(r"read_verilog -formal \S+", f"read_verilog -formal -DZH_BTB_PROVE {d}/*.v", b)  # the monitor must not assume the facts here
    assert n == 1 and "ISA_ZCMP" not in b
    b = b.replace("`define RISCV_FORMAL\n", "`define RISCV_FORMAL\n" + "`define ISA_ZCMP\n" * zcmp)
    cut = [w for w in CUT if step != "trap" or w != "m_trap_addr"]
    b = b.replace("chformal -early", "\n".join([
        f"select -set drop t:$assert t:$check %u c:*zs_{step}* %d", "chformal -assert -remove @drop",
        "cutpoint " + " ".join(f"w:*core.{w}" for w in cut), "opt_clean", f"select -assert-count 1 c:*zs_{step}*", "chformal -early"]))
    for e, (engine, depth) in dict(ENGINES, bmc=("smtbmc boolector", "depth 20\n")).items():
        x = b.replace("smtbmc boolector", engine).replace("mode bmc\n", ("mode prove\n" if e != "bmc" else "mode bmc\n") + depth)
        assert engine in x and "mode prove" in x or e == "bmc"
        open(os.path.join(out, f"{step}-{e}.sby"), "w").write(x)


def prove(out, step, timeout, bug=False):
    """Induction first; PDR for what it leaves open. For a planted bug only a counterexample counts, so search for one."""
    for e in ("bmc",) if step == "cover" or bug else ENGINES:
        d = os.path.join(out, f"{step}-{e}")
        shutil.rmtree(d, ignore_errors=True)
        try:
            subprocess.run(["sby", "-f", f"{step}-{e}.sby"], cwd=out, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["pkill", "-f", d])
        st = os.path.join(d, "status")
        r = open(st).read().split()[0] if os.path.exists(st) else "UNFINISHED"
        if r in ("PASS", "FAIL"):
            break
    return r, e


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config")
    ap.add_argument("--bugs", action="store_true")
    ap.add_argument("-j", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=3600)
    a = ap.parse_args()
    core = os.path.join(ROOT, "build", "formal", a.config, "cores", "hazard3")
    runs = [(b, z) for b in (BUGS if a.bugs else [None]) for z in ((1,) if a.bugs else (0, 1))]
    jobs = []
    for bug, z in runs:
        out = os.path.join(ROOT, "build", "formal", f"btb_{a.config}", (bug or "core") + ("_zcmp" if z else ""))
        os.makedirs(out, exist_ok=True)
        for step in list(STEPS) + ([] if bug else ["cover"]):
            build(core, out, step, z, BUGS.get(bug))
            jobs.append((out, step))
    with ThreadPoolExecutor(a.j) as ex:
        res = list(ex.map(lambda j: (os.path.basename(j[0]), j[1], *prove(*j, a.timeout, a.bugs)), jobs))
    if a.bugs:
        open_ = {b: [s for o, s, r, _ in res if o.startswith(b) and r == "FAIL"] for b in BUGS}
        for b, x in open_.items():
            print(f"{b}: {'caught: ' + ', '.join(x) if x else 'NOT CAUGHT'}")
        return 0 if all(open_.values()) else 1
    bad = [(o, s, r) for o, s, r, _ in res if r != ("FAIL" if s == "cover" else "PASS")]
    for o, s, r, e in res:
        print(f"{o:10} {s:6} {r} ({e})")
    print(f"{a.config}: {len(res) - len(bad)}/{len(res)} as expected" + ("" if bad else ": both facts PROVEN for any number of cycles"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
