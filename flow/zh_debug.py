#!/usr/bin/env python3
"""Debug Module test for the ZeroHazard test SoC, over the UART DMI bridge.

  zh_debug.py ELF [--port P] [--sim]

Loads ELF (its .bin next to it), runs it, then checks the debug features the
plan lists for Phase 3 step 8 (halt, resume, abstract register access), plus
single-step, a hardware breakpoint, system bus access and halt-on-reset. The
same script runs against the board and against a Verilator model started
with +pty.
The program must be sw/dbgloop (spins on `dbg_loop: addi a0,a0,1; j dbg_loop`).
"""
import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zh_board as zb  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
NM = os.path.join(ROOT, "tools", "riscv", "bin", "riscv32-unknown-elf-nm")

DATA0, DMCONTROL, DMSTATUS, ABSTRACTCS, COMMAND = 0x04, 0x10, 0x11, 0x16, 0x17
PROGBUF0, PROGBUF1, SBCS, SBADDRESS0, SBDATA0 = 0x20, 0x21, 0x38, 0x39, 0x3C
DMACTIVE, NDMRESET, SETRESETHALTREQ, CLRRESETHALTREQ = 1 << 0, 1 << 1, 1 << 3, 1 << 2
ACKHAVERESET, RESUMEREQ, HALTREQ = 1 << 28, 1 << 30, 1 << 31
ALLHALTED, ALLRUNNING, ALLRESUMEACK, ALLHAVERESET = 1 << 9, 1 << 11, 1 << 17, 1 << 19
CSR_DCSR, CSR_DPC, CSR_TSELECT, CSR_TDATA1, CSR_TDATA2 = 0x7B0, 0x7B1, 0x7A0, 0x7A1, 0x7A2
EBREAK = 0x00100073
RESET_VECTOR = 0x80000040


class Fail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Fail(msg)


class Dbg:
    def __init__(self, dmi):
        self.d = dmi

    def wait(self, bit, what, timeout=2.0):
        deadline = time.time() + timeout * zb.TIME_SCALE
        while time.time() < deadline:
            st = self.d.read(DMSTATUS)
            if st & bit:
                return st
        raise Fail(f"timeout waiting for {what} (dmstatus={st:#x})")

    def halt(self):
        self.d.write(DMCONTROL, HALTREQ | DMACTIVE)
        self.wait(ALLHALTED, "halt")
        self.d.write(DMCONTROL, DMACTIVE)

    def resume(self):
        self.d.write(DMCONTROL, RESUMEREQ | DMACTIVE)
        self.wait(ALLRESUMEACK, "resume ack")
        self.d.write(DMCONTROL, DMACTIVE)

    def command(self, cmd):
        self.d.write(COMMAND, cmd)
        for _ in range(100):
            acs = self.d.read(ABSTRACTCS)
            if not acs & (1 << 12):
                break
        err = (acs >> 8) & 7
        if err:
            self.d.write(ABSTRACTCS, 7 << 8)   # clear cmderr (W1C)
            raise Fail(f"abstract command {cmd:#x} failed, cmderr={err}")

    def read_gpr(self, n):
        self.command((2 << 20) | (1 << 17) | (0x1000 + n))
        return self.d.read(DATA0)

    def write_gpr(self, n, v):
        self.d.write(DATA0, v)
        self.command((2 << 20) | (1 << 17) | (1 << 16) | (0x1000 + n))

    def _exec(self, insn):
        self.d.write(PROGBUF0, insn)
        self.d.write(PROGBUF1, EBREAK)
        self.command((2 << 20) | (1 << 18))     # postexec only

    def read_csr(self, csr):
        s0 = self.read_gpr(8)
        self._exec((csr << 20) | (2 << 12) | (8 << 7) | 0x73)   # csrr s0, csr
        v = self.read_gpr(8)
        self.write_gpr(8, s0)
        return v

    def write_csr(self, csr, v):
        s0 = self.read_gpr(8)
        self.write_gpr(8, v)
        self._exec((csr << 20) | (8 << 15) | (1 << 12) | 0x73)  # csrw csr, s0
        self.write_gpr(8, s0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf")
    ap.add_argument("--port")
    ap.add_argument("--sim", action="store_true")
    a = ap.parse_args()
    if a.sim:
        zb.TIME_SCALE = 30.0

    syms = dict((l.split()[2], int(l.split()[0], 16))
                for l in subprocess.run([NM, a.elf], capture_output=True, text=True).stdout.splitlines()
                if len(l.split()) == 3)
    loop = syms["dbg_loop"]
    binf = os.path.splitext(a.elf)[0] + ".bin"
    image = open(binf, "rb").read()

    s = zb.find_port(a.port)
    zb.write_mem(s, zb.RAM_BASE, image + b"\0" * (-len(image) % 4))
    s.write(b"G")
    zb.expect_k(s, "go")
    time.sleep(0.2 * zb.TIME_SCALE)
    d = Dbg(zb.Dmi(s))
    results = []

    def test(name, fn):
        try:
            fn()
            results.append((name, True, ""))
            print(f"  PASS  {name}")
        except (Fail, IOError, TimeoutError) as e:
            results.append((name, False, str(e)))
            print(f"  FAIL  {name}: {e}")

    def t_dmstatus():
        d.d.write(DMCONTROL, DMACTIVE)
        st = d.d.read(DMSTATUS)
        check(st & 0xF in (2, 3), f"dmstatus.version={st & 0xF}")
        check(st & ALLRUNNING, f"hart not running (dmstatus={st:#x})")

    state = {}

    def t_halt_gpr():
        d.halt()
        state["a0"] = d.read_gpr(10)
        state["dpc"] = d.read_csr(CSR_DPC)
        check(loop <= state["dpc"] <= loop + 4, f"dpc={state['dpc']:#x} not in dbg_loop ({loop:#x})")
        check(state["a0"] > 0, "a0 not counting")

    def t_resume_counts():
        d.resume()
        time.sleep(0.05 * zb.TIME_SCALE)
        d.halt()
        a0 = d.read_gpr(10)
        check(a0 > state["a0"], f"a0 did not advance ({state['a0']:#x} -> {a0:#x})")

    def t_write_gpr():
        d.write_gpr(10, 0x40000000)
        check(d.read_gpr(10) == 0x40000000, "a0 readback after write")
        d.resume()
        time.sleep(0.02 * zb.TIME_SCALE)
        d.halt()
        a0 = d.read_gpr(10)
        check(a0 > 0x40000000 and a0 < 0x50000000, f"a0={a0:#x} did not continue from written value")

    def t_step():
        dcsr = d.read_csr(CSR_DCSR)
        d.write_csr(CSR_DCSR, dcsr | (1 << 2))
        for _ in range(4):
            pc0, a00 = d.read_csr(CSR_DPC), d.read_gpr(10)
            d.resume()
            d.wait(ALLHALTED, "halt after step")
            pc1, a01 = d.read_csr(CSR_DPC), d.read_gpr(10)
            if pc0 == loop:             # stepped over addi
                check(a01 == a00 + 1 and pc1 > pc0, f"step addi: pc {pc0:#x}->{pc1:#x} a0 {a00}->{a01}")
            else:                       # stepped over j
                check(a01 == a00 and pc1 == loop, f"step j: pc {pc0:#x}->{pc1:#x} a0 {a00}->{a01}")
        d.write_csr(CSR_DCSR, dcsr & ~(1 << 2))

    def t_breakpoint():
        jump = loop + (2 if image[loop - zb.RAM_BASE] & 3 != 3 else 4)
        d.write_csr(CSR_TSELECT, 0)
        # mcontrol: type=2, dmode, action=1 (enter debug), m, u, execute
        d.write_csr(CSR_TDATA1, (2 << 28) | (1 << 27) | (1 << 12) | (1 << 6) | (1 << 3) | (1 << 2))
        d.write_csr(CSR_TDATA2, jump)
        d.resume()
        d.wait(ALLHALTED, "breakpoint hit")
        pc = d.read_csr(CSR_DPC)
        cause = (d.read_csr(CSR_DCSR) >> 6) & 7
        d.write_csr(CSR_TDATA1, 0)
        check(pc == jump, f"halted at {pc:#x}, breakpoint at {jump:#x}")
        check(cause == 2, f"dcsr.cause={cause}, expected 2 (trigger)")

    def t_sba():
        d.d.write(SBCS, (2 << 17) | (1 << 20))            # 32-bit, read on address
        d.d.write(SBADDRESS0, zb.RAM_BASE)
        w = d.d.read(SBDATA0)
        ref = int.from_bytes(image[0:4], "little")
        check(w == ref, f"SBA read {w:#x}, image has {ref:#x}")
        scratch = zb.RAM_BASE + 0xFFF0
        d.d.write(SBCS, 2 << 17)
        d.d.write(SBADDRESS0, scratch)
        d.d.write(SBDATA0, 0xA5C3_0F96)
        d.d.write(SBCS, (2 << 17) | (1 << 20))
        d.d.write(SBADDRESS0, scratch)
        w = d.d.read(SBDATA0)
        sbcs = d.d.read(SBCS)
        check(w == 0xA5C30F96, f"SBA write/read-back got {w:#x}")
        check(((sbcs >> 12) & 7) == 0, f"sberror={(sbcs >> 12) & 7}")

    def t_reset_halt():
        d.d.write(DMCONTROL, SETRESETHALTREQ | DMACTIVE)
        d.d.write(DMCONTROL, NDMRESET | DMACTIVE)
        d.d.write(DMCONTROL, DMACTIVE)
        st = d.wait(ALLHALTED, "halt after reset")
        check(st & ALLHAVERESET, f"havereset not set (dmstatus={st:#x})")
        pc = d.read_csr(CSR_DPC)
        d.d.write(DMCONTROL, ACKHAVERESET | CLRRESETHALTREQ | DMACTIVE)
        check(pc == RESET_VECTOR, f"dpc after reset-halt {pc:#x}, expected {RESET_VECTOR:#x}")

    print(f"Debug test on {s.port} (dbg_loop at {loop:#x})")
    for name, fn in [("dmstatus / hart running", t_dmstatus), ("halt + GPR/CSR read", t_halt_gpr),
                     ("resume, hart keeps counting", t_resume_counts), ("GPR write", t_write_gpr),
                     ("single-step", t_step), ("hardware breakpoint", t_breakpoint),
                     ("system bus access", t_sba), ("halt on reset (ndmreset)", t_reset_halt)]:
        test(name, fn)
    try:
        d.resume()
    except Fail:
        pass
    s.write(b"H")
    n_ok = sum(ok for _, ok, _ in results)
    print(f"{n_ok}/{len(results)} debug tests passed")
    sys.exit(0 if n_ok == len(results) else 1)


if __name__ == "__main__":
    main()
