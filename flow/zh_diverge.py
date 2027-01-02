#!/usr/bin/env python3
"""Find where a benchmark first goes wrong on the board, using the Debug Module.

  zh_diverge.py PROGRAM [--base full] [--mem] [--port P]

The bitstream must already be on the board. Reference: rvcpp's instruction
trace, replayed to rebuild all 31 GPRs and the instruction count at each
execution of one checkpoint PC. Board: load the program, halt on reset, set
a hardware breakpoint on the checkpoint PC and resume to hit k (the core runs
at full speed between hits). Compare GPRs + PC there with the reference.
Bisect over k to find the last good and first bad hit, then bisect over the
instructions in between with a second breakpoint, to the first instruction
whose result differs. Results: results/phase0/diverge/<PROGRAM>.json.
"""
import argparse
import json
import os
from array import array
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zh_board as zb  # noqa: E402
import zh_debug as zd  # noqa: E402
import numpy as np  # noqa: E402
from hazard3 import H3  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
# Patched rvcpp whose trace lists every GPR an instruction writes (Zcmp push/pop write
# several; the stock trace shows only rd). See docs/setup.md.
RVCPP = os.path.join(ROOT, "tools", "rvcpp_zh", "rvcpp")
ABI = ["x0", "ra", "sp", "gp", "tp", "t0", "t1", "t2", "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
       "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6"]
RIDX = {n: i for i, n in enumerate(ABI)}
CSR_MINSTRET = 0xB02
DM_OPTS = (2 << 28) | (1 << 27) | (1 << 12) | (1 << 6) | (1 << 3) | (1 << 2)  # mcontrol exec, enter debug


SNAP = 1 << 16


def reference(binf, cache):
    """Replay rvcpp's trace: pcs[i] is the PC of retired instruction i; widx/wreg/wval are
    the GPR writes in order; snaps[k] is the register file before instruction k*SNAP."""
    if os.path.exists(cache):
        z = np.load(cache)
        return {k: z[k] for k in z.files}
    p = subprocess.Popen([RVCPP, "--bin", binf, "--memsize", "64", "--cycles", "1000000000", "--trace"],
                         stdout=subprocess.PIPE, text=True, bufsize=1 << 20)
    pcs, widx, wreg, wval = array("I"), array("I"), array("B"), array("I")
    regs = [0] * 32
    snaps = array("I")
    i = 0
    for line in p.stdout:
        if len(line) < 20 or (line[0] != " " and line[8] != ":"):
            continue
        w = line.split(":")
        if line[0] == " ":
            f = w[1].split()
            # Continuation line: an extra register write by the previous instruction.
            if i and len(f) >= 3 and f[1] == "<-" and f[0] in RIDX and f[0] != "x0":
                r, v = RIDX[f[0]], int(f[2], 16)
                regs[r] = v
                widx.append(i - 1)
                wreg.append(r)
                wval.append(v)
            continue
        try:
            pc = int(line[:8], 16)
        except ValueError:
            continue
        if i % SNAP == 0:
            snaps.extend(regs)
        pcs.append(pc)
        f = w[2].split() if len(w) > 2 else []
        if len(f) >= 3 and f[1] == "<-" and f[0] in RIDX and f[0] != "x0":
            r, v = RIDX[f[0]], int(f[2], 16)
            regs[r] = v
            widx.append(i)
            wreg.append(r)
            wval.append(v)
        i += 1
    p.wait()
    ref = dict(pcs=np.frombuffer(pcs, np.uint32), widx=np.frombuffer(widx, np.uint32),
               wreg=np.frombuffer(wreg, np.uint8), wval=np.frombuffer(wval, np.uint32),
               snaps=np.frombuffer(snaps, np.uint32).reshape(-1, 32))
    np.savez(cache, **ref)
    return ref


def regs_before(ref, idx):
    """GPRs just before instruction idx executes."""
    k = idx // SNAP
    regs = [int(x) for x in ref["snaps"][k]]
    a = np.searchsorted(ref["widx"], k * SNAP)
    b = np.searchsorted(ref["widx"], idx)
    for r, v in zip(ref["wreg"][a:b], ref["wval"][a:b]):
        regs[int(r)] = int(v)
    return regs


CSRRSI_DCSR_STEP = (0x7B0 << 20) | (4 << 15) | (6 << 12) | 0x73   # csrrsi x0, dcsr, 4
CSRRCI_DCSR_STEP = (0x7B0 << 20) | (4 << 15) | (7 << 12) | 0x73   # csrrci x0, dcsr, 4
CSRRCI_TDATA1_EXEC = (0x7A1 << 20) | (4 << 15) | (7 << 12) | 0x73  # csrrci x0, tdata1, 4 (execute off)
CSRRSI_TDATA1_EXEC = (0x7A1 << 20) | (4 << 15) | (6 << 12) | 0x73  # csrrsi x0, tdata1, 4 (execute on)


RVCPP_STOCK = os.path.join(H3, "test", "sim", "rvcpp", "rvcpp")


def ref_ram(binf, n_instr):
    """RAM image after rvcpp has retired n_instr instructions (state before instruction n_instr)."""
    out = subprocess.run([RVCPP_STOCK, "--bin", binf, "--memsize", "64", "--cycles", str(n_instr),
                          "--dump", "0x80000000", "0x80010000"], capture_output=True, text=True).stdout
    hexs = out.split("Dumping memory from 80000000 to 80010000:\n")[1].split()
    return np.frombuffer(bytes(int(x, 16) for x in hexs[:65536]), np.uint32)


class Board:
    """Debug Module driver tuned for few UART round trips (each is about 6 ms).
    A plain resume from an armed breakpoint halts again at once on the same
    instruction, and so does a single step (both checked on the board). So to
    get past a breakpoint the trigger's execute bit is cleared, one instruction
    is stepped, and the bit is set again."""

    def __init__(self, port, image):
        self.s = zb.find_port(port)
        self.image = image + b"\0" * (-len(image) % 4)
        self.d = zd.Dbg(zb.Dmi(self.s))

    def start(self, pc0):
        """Load, then release the CPU from reset halted at the reset vector (= pc0)."""
        self.s.write(b"H")
        zb.expect_k(self.s, "halt")
        zb.write_mem(self.s, zb.RAM_BASE, self.image)
        self.d.d.write(zd.DMCONTROL, zd.DMACTIVE)
        self.d.d.write(zd.DMCONTROL, zd.SETRESETHALTREQ | zd.DMACTIVE)
        self.s.write(b"G")
        zb.expect_k(self.s, "go")
        self.d.wait(zd.ALLHALTED, "halt on reset")
        self.d.d.write(zd.DMCONTROL, zd.ACKHAVERESET | zd.CLRRESETHALTREQ | zd.DMACTIVE)
        self.d.d.write(zd.PROGBUF1, zd.EBREAK)
        self.pb0 = None
        self.bp = None
        self.at = pc0
        self.d.write_csr(zd.CSR_TSELECT, 0)
        # The register file has no reset; rvcpp starts with zeros. Match it.
        for r in range(1, 32):
            self.d.write_gpr(r, 0)

    def exec1(self, insn):
        if self.pb0 != insn:
            self.d.d.write(zd.PROGBUF0, insn)
            self.pb0 = insn
        self.d.command((2 << 20) | (1 << 18))

    def set_bp(self, pc):
        if pc == self.bp:
            return
        self.d.write_csr(zd.CSR_TDATA1, 0)
        if pc is not None:
            self.d.write_csr(zd.CSR_TDATA2, pc)
            self.d.write_csr(zd.CSR_TDATA1, DM_OPTS)
        self.pb0 = None
        self.bp = pc

    def resume_wait(self, what, timeout=120):
        self.d.d.write(zd.DMCONTROL, zd.RESUMEREQ | zd.DMACTIVE)
        self.d.wait(zd.ALLHALTED, what, timeout=timeout)
        self.d.d.write(zd.DMCONTROL, zd.DMACTIVE)

    def leg(self, pc, k):
        """Run to the k-th next execution of pc, halting before it executes."""
        self.set_bp(pc)
        for _ in range(k):
            if self.at == pc:
                self.exec1(CSRRCI_TDATA1_EXEC)
                self.exec1(CSRRSI_DCSR_STEP)
                self.resume_wait("step")
                self.exec1(CSRRCI_DCSR_STEP)
                self.exec1(CSRRSI_TDATA1_EXEC)
                self.at = None
                if self.d.read_csr(zd.CSR_DPC) == pc:   # one-instruction loop: already there
                    self.at = pc
                    continue
            self.resume_wait("breakpoint")
            self.at = pc

    def ram(self):
        """Read all RAM. The loader only serves reads with the CPU in reset ('H'), which
        ends this run; RAM contents are kept."""
        self.s.reset_input_buffer()
        self.s.write(b"H")
        zb.expect_k(self.s, "halt")
        return np.frombuffer(zb.read_mem(self.s, zb.RAM_BASE, 65536), np.uint32)

    def state(self):
        regs = [0] + [self.d.read_gpr(n) for n in range(1, 32)]
        return regs, self.d.read_csr(zd.CSR_DPC)


def plan(pcs, cur, target, k=30):
    """Breakpoint legs [(pc, hits)] that take the core from just before instruction cur
    to just before instruction target: each leg jumps to the farthest instruction whose
    PC occurs at most k times since the last stop."""
    legs = []
    while cur < target:
        w = pcs[cur + 1:target + 1]
        order = np.argsort(w, kind="stable")
        sw = w[order]
        start = np.r_[0, np.flatnonzero(sw[1:] != sw[:-1]) + 1]
        grp = np.repeat(start, np.diff(np.r_[start, len(sw)]))
        rank = np.empty(len(w), np.int64)
        rank[order] = np.arange(len(sw)) - grp + 1          # occurrences of w[j] in w[:j+1]
        j = int(np.flatnonzero(rank <= k)[-1])
        legs.append((int(w[j]), int(rank[j])))
        cur = cur + 1 + j
    return legs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("program")
    ap.add_argument("--base", default="full")
    ap.add_argument("--port")
    ap.add_argument("--mem", action="store_true",
                    help="also compare all of RAM at each step (about 10 s more per step)")
    a = ap.parse_args()

    bdir = os.path.join(ROOT, "sw", "bench", "build", a.base, a.program)
    binf = os.path.join(bdir, "prog.bin")
    outd = os.path.join(ROOT, "results", "phase0", "diverge")
    os.makedirs(outd, exist_ok=True)
    t0 = time.time()
    ref = reference(binf, os.path.join(bdir, "trace2.npz"))
    pcs = ref["pcs"]
    n = len(pcs)
    print(f"reference: {n} instructions ({time.time() - t0:.0f} s)", flush=True)

    first_write = [n] * 32
    for r in range(1, 32):
        w = np.flatnonzero(ref["wreg"] == r)
        if len(w):
            first_write[r] = int(ref["widx"][w[0]])
    with open(binf, "rb") as f:
        b = Board(a.port, f.read())
    log = dict(program=a.program, steps=[])

    def check_at(target_idx):
        """Run from reset at full speed to just before instruction target_idx; compare state."""
        target_idx = int(target_idx)
        pc = int(pcs[target_idx])
        t = time.time()
        legs = plan(pcs, 0, target_idx)
        b.start(int(pcs[0]))
        for lp, k in legs:
            b.leg(lp, k)
        regs, dpc = b.state()
        exp = regs_before(ref, target_idx)
        diff = [(ABI[r], regs[r], exp[r]) for r in range(1, 32) if regs[r] != exp[r]]
        if dpc != pc:
            diff.insert(0, ("pc", dpc, pc))
        if a.mem:
            bram, rram = b.ram(), ref_ram(binf, target_idx)
            for w in np.flatnonzero(bram != rram):
                if int(w) not in mem_ignore:
                    diff.append((f"[{zb.RAM_BASE + 4 * int(w):#010x}]", int(bram[w]), int(rram[w])))
        log["steps"].append(dict(idx=target_idx, pc=f"{pc:#x}",
                                 diff=[(r, f"{x:#x}", f"{y:#x}") for r, x, y in diff]))
        print(f"  idx {target_idx:>9} pc {pc:#010x} ({len(legs)} legs, {sum(k for _, k in legs)} hits,"
              f" {time.time() - t:.0f} s): " + ("OK" if not diff else
              f"DIFF ({len(diff)}) " + ", ".join(f"{r}={x:#x} (ref {y:#x})" for r, x, y in diff[:6])), flush=True)
        return not diff

    mem_ignore = set()
    lo = 0
    if a.mem:
        # Baseline at zhb_app_main entry: words that already differ there (cycle counts the
        # harness stored, which rvcpp doesn't model) are ignored from then on.
        syms = dict((l.split()[2], int(l.split()[0], 16)) for l in subprocess.run(
            [os.path.join(ROOT, "tools", "riscv", "bin", "riscv32-unknown-elf-nm"), os.path.join(bdir, "prog.elf")],
            capture_output=True, text=True).stdout.splitlines() if len(l.split()) == 3)
        lo = int(np.flatnonzero(pcs == syms["zhb_app_main"])[0])
        regs_ok = check_at(lo)
        base = log["steps"][-1]["diff"]
        mem_ignore = {(int(x[0][1:-1], 16) - zb.RAM_BASE) // 4 for x in base if x[0].startswith("[")}
        log["mem_ignore"] = [x for x in base if x[0].startswith("[")]
        log["steps"].pop()
        # Registers may differ here too (the harness holds the start cycle count); they're
        # overwritten later, and later steps compare them again.
        del regs_ok
        print(f"baseline at zhb_app_main (idx {lo}): ignoring {len(mem_ignore)} RAM words", flush=True)
    # Bisect over instructions. Invariant: state right before lo, wrong before hi.
    hi = n - 1
    if check_at(hi):
        print("registers match at the last instruction (memory may still differ)")
        return
    print(f"between instructions {lo} and {hi}", flush=True)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if check_at(mid):
            lo = mid
        else:
            hi = mid
    # Right before lo, wrong after lo executes: instruction lo produced the first wrong
    # register value (possibly from a load of memory that was already wrong).
    dis = os.path.join(bdir, "prog.dis")
    ctx = []
    if os.path.exists(dis):
        want = {f"{int(pcs[i]):x}:" for i in range(max(0, lo - 12), lo + 2)}
        ctx = [l.rstrip() for l in open(dis) if l.split() and l.split()[0] in want]
    log.update(first_bad_index=hi, culprit_index=lo, culprit_pc=f"{int(pcs[lo]):#x}", context=ctx,
               minutes=round((time.time() - t0) / 60, 1))
    print(f"first wrong result: instruction {lo} at pc {int(pcs[lo]):#x}")
    for l in ctx:
        print("   ", l)
    with open(os.path.join(outd, f"{a.program}.json"), "w") as f:
        json.dump(log, f, indent=1)
    try:
        b.d.resume()
    except Exception:  # noqa: BLE001
        pass
    b.s.write(b"H")


if __name__ == "__main__":
    main()
