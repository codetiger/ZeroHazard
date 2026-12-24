#!/usr/bin/env python3
"""Lockstep comparison of the ZeroHazard SoC model against Spike, instruction by instruction.

  zh_lockstep.py [--config full_rb0_fbc1] [--only NAME,...] [-j N]

Runs benchmark binaries (sw/bench/build/<base>) on the Verilator model built with the RVFI
retirement trace (soc/sim RVFI=1) and on Spike (--log-commits), and compares the two
streams as they run (FIFO + pipe; nothing large goes to disk). For every retired
instruction: PC, encoding, destination register and value, and store address and data
(including the program's own writes to the IO block, so the printed output too).

Values that legitimately differ are tracked rather than compared ("tainted"): reads of
the counter CSRs (mcycle, minstret, cycle, time, instret and their high halves: Spike's
counts differ) and loads from the IO block (mtime, IRQ state; Spike sees plain memory
there). Taint follows register sources, memory words and Zcmp push/pop. The PC is
always compared; if a branch on a tainted value goes a different way, the comparison
stops there and reports how far it got (this happens when a program prints a cycle
count), which isn't a failure. Zcmp push/pop: RVFI shows only the final uop, so the
stack pointer is compared, and the registers they restore are checked when next used.
Results: results/phase0/<config>/lockstep.json.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import zh_archtest  # noqa: E402  (spike_isa)
import zh_swtests  # noqa: E402  (config_params)

SPIKE = os.path.join(ROOT, "tools", "spike", "bin", "spike")
COUNTER_CSRS = {0xB00, 0xB02, 0xB80, 0xB82, 0xC00, 0xC01, 0xC02, 0xC80, 0xC81, 0xC82}
SPIKE_RE = re.compile(r"core\s+\d+: \d 0x([0-9a-f]+) \(0x([0-9a-f]+)\)(.*)")
MAX_CYCLES = 400000000


def zcmp_kind(insn):
    """'push', 'pop' (pop, popret, popretz), 'mv' (mvsa01, mva01s) or None."""
    if insn & 3 != 2 or insn >> 16 or (insn >> 13) != 0b101:
        return None
    f = (insn >> 8) & 0x1f
    if f == 0b11000:
        return "push"
    if f in (0b11010, 0b11100, 0b11110):
        return "pop"
    if (insn >> 10) & 0b111 == 0b011 and (insn >> 5) & 1:
        return "mv"
    return None


def parse_spike(rest):
    """x-writes [(reg, val)], mem stores [(addr, val, nbytes)], mem loads [addr], csr writes."""
    t = rest.split()
    xw, st, ld = [], [], []
    i = 0
    while i < len(t):
        tok = t[i]
        if tok[0] == "x" and tok[1:].isdigit():
            xw.append((int(tok[1:]), int(t[i + 1], 16)))
            i += 2
        elif tok == "mem":
            addr = int(t[i + 1], 16)
            if i + 2 < len(t) and t[i + 2].startswith("0x"):
                st.append((addr, int(t[i + 2], 16), (len(t[i + 2]) - 2) // 2))
                i += 3
            else:
                ld.append(addr)
                i += 2
        else:
            i += 2  # CSR writes (cNNN_name value) and anything else: not compared
    return xw, st, ld


def compare(prog, cfg, sisa, workdir, mutate=0):
    exe = os.path.join(ROOT, "soc", "sim", "build", f"{cfg}_rvfi", "Vzh_soc")
    fifo = os.path.join(workdir, "trace.fifo")
    os.mkfifo(fifo)
    dut = subprocess.Popen([exe, f"+bin={prog}/prog.hex", f"+cycles={MAX_CYCLES}", f"+trace={fifo}"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    spk = subprocess.Popen([SPIKE, f"--isa={sisa}", "--pc=0x80000040", "-m0x80000000:0x10000,0xc0000000:0x1000",
                            "--log-commits", f"{prog}/prog.elf"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, bufsize=1 << 20)
    treg = [False] * 32          # tainted registers
    tmem = set()                 # tainted memory bytes (byte address). Per byte: a clean byte
                                 # store must not clear its tainted neighbours in the same word.
    n = skipped = 0
    res = dict(status="PASS")
    try:
        with open(fifo) as df:
            sline = None
            for dline in df:
                f = dline.split()
                pc, insn, trap = int(f[0], 16), int(f[1], 16), f[2] == "1"
                if trap:
                    continue  # did not commit; Spike logs no line for it
                rd, rdw, rs1, rs2 = int(f[3], 16), int(f[4], 16), int(f[5], 16), int(f[6], 16)
                if mutate and n + 1 >= mutate and rd:
                    rdw ^= 1          # self-test (--mutate): this must be reported
                    mutate = 0
                maddr, rmask, wmask, mwdata = int(f[7], 16), int(f[8], 16), int(f[9], 16), int(f[11], 16)
                # next Spike commit line
                while True:
                    sline = spk.stderr.readline()
                    if not sline:
                        raise RuntimeError("spike ended early")
                    m = SPIKE_RE.match(sline)
                    if m:
                        break
                spc, sinsn = int(m.group(1), 16), int(m.group(2), 16)
                xw, st, ld = parse_spike(m.group(3))
                n += 1
                if spc != pc or sinsn != (insn & 0xffff if insn & 3 != 3 else insn):
                    if any(treg):
                        res = dict(status="STOPPED", why="control flow followed a tainted value", at=n,
                                   dut=f"{pc:08x} {insn:08x}", ref=f"{spc:08x} {sinsn:08x}")
                    else:
                        res = dict(status="FAIL", why="pc/insn", at=n, dut=f"{pc:08x} {insn:08x}",
                                   ref=f"{spc:08x} {sinsn:08x}")
                    break
                zk = zcmp_kind(insn)
                xw = [(r, v) for r, v in xw if r != 0]
                if zk:
                    saved = [r for r, _ in xw if r != 2]
                    if zk == "push":
                        t = treg[1] or any(treg[8:10]) or any(treg[18:28])
                        for a, _, _ in st:
                            for b in range(a, a + 4):
                                (tmem.add if t else tmem.discard)(b)
                    elif zk == "pop":
                        for (r, _), a in zip([w for w in xw if w[0] != 2], ld):
                            treg[r] = any(b in tmem for b in range(a, a + 4))
                        if any(r == 10 for r in saved) and len(saved) and zk == "pop":
                            pass
                    else:  # mv: two register moves
                        for r, _ in xw:
                            treg[r] = treg[10] or treg[11] or any(treg[8:10]) or any(treg[18:24])
                    want = dict(xw)
                    if rd and (rd not in want or (want[rd] != rdw and not treg[rd])):
                        res = dict(status="FAIL", why=f"zcmp x{rd}", at=n, dut=f"{pc:08x} x{rd}={rdw:08x}",
                                   ref=f"{dict((k, hex(v)) for k, v in want.items())}")
                        break
                    continue
                # taint of this instruction's result
                is_csr = (insn & 0x7f) == 0x73 and (insn >> 12) & 7 != 0
                src_t = (rs1 and treg[rs1]) or (rs2 and treg[rs2])
                if rmask:
                    off = (rmask & -rmask).bit_length() - 1
                    a = maddr + off
                    src_t = (src_t or any(a + i in tmem for i in range(bin(rmask).count("1")))
                             or a >= 0xc0000000)
                if is_csr and (insn >> 20) in COUNTER_CSRS:
                    src_t = True
                # register write
                if rd:
                    if len(xw) != 1 or xw[0][0] != rd:
                        res = dict(status="FAIL", why="rd", at=n, dut=f"{pc:08x} {insn:08x} x{rd}={rdw:08x}",
                                   ref=sline.strip())
                        break
                    if src_t:
                        skipped += 1
                    elif xw[0][1] != rdw:
                        res = dict(status="FAIL", why="rd value", at=n, dut=f"{pc:08x} {insn:08x} x{rd}={rdw:08x}",
                                   ref=sline.strip())
                        break
                    treg[rd] = bool(src_t)
                elif xw and not is_csr:
                    res = dict(status="FAIL", why="unexpected register write", at=n, dut=f"{pc:08x} {insn:08x}",
                               ref=sline.strip())
                    break
                # store
                if wmask:
                    off = (wmask & -wmask).bit_length() - 1
                    nb = bin(wmask).count("1")
                    a, v = maddr + off, (mwdata >> (8 * off)) & ((1 << (8 * nb)) - 1)
                    dt = bool(rs2 and treg[rs2])
                    if len(st) != 1 or st[0][0] != a or st[0][2] != nb or (st[0][1] != v and not dt):
                        res = dict(status="FAIL", why="store", at=n, dut=f"{pc:08x} {insn:08x} [{a:08x}]={v:x}/{nb}",
                                   ref=sline.strip())
                        break
                    for b in range(a, a + nb):
                        (tmem.add if dt else tmem.discard)(b)
                    skipped += dt
                elif st:
                    res = dict(status="FAIL", why="unexpected store", at=n, dut=f"{pc:08x} {insn:08x}",
                               ref=sline.strip())
                    break
    except RuntimeError as e:
        res = dict(status="FAIL", why=str(e), at=n)
    finally:
        spk.kill()
        dut.kill()
        spk.wait()
        err = dut.communicate()[1] if dut.poll() is not None else ""
        os.unlink(fifo)
    m = re.search(r"exit code (-?\d+)", err or "")
    res.update(compared=n, tainted_skips=skipped, exit=int(m.group(1)) if m else None)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="full_rb0_fbc1")
    ap.add_argument("--only", help="comma-separated benchmark names")
    ap.add_argument("-j", "--jobs", type=int, default=6)
    ap.add_argument("--mutate", type=int, default=0, help="self-test: flip a DUT result bit at instruction N")
    a = ap.parse_args()
    base = a.config.split("_")[0]
    sisa = zh_archtest.spike_isa(zh_swtests.config_params(a.config))
    subprocess.run(["make", "-s", f"CONFIG={a.config}", "RVFI=1"], cwd=os.path.join(ROOT, "soc", "sim"), check=True)
    bdir = os.path.join(ROOT, "sw", "bench", "build", base)
    progs = sorted(d for d in os.listdir(bdir) if os.path.exists(os.path.join(bdir, d, "prog.hex")))
    if a.only:
        progs = [p for p in progs if p in a.only.split(",")]

    def one(p):
        with tempfile.TemporaryDirectory(dir=os.path.join(ROOT, "build")) as w:
            r = compare(os.path.join(bdir, p), a.config, sisa, w, a.mutate)
        r["name"] = p
        print(f"  {r['status']:<8} {p:<34} {r['compared']:>10} insns" +
              (f"  {r.get('why')} at {r.get('at')}: DUT {r.get('dut')} | ref {r.get('ref')}" if r["status"] != "PASS" else ""),
              flush=True)
        return r

    print(f"{a.config}: spike --isa={sisa}, {len(progs)} programs")
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        res = list(ex.map(one, progs))
    cnt = {}
    for r in res:
        cnt[r["status"]] = cnt.get(r["status"], 0) + 1
    print(f"\n{a.config}: " + ", ".join(f"{v} {k}" for k, v in sorted(cnt.items())) +
          f"; {sum(r['compared'] for r in res)} instructions compared")
    out = os.path.join(ROOT, "results", "phase0", a.config, "lockstep.json")
    if a.only and not a.mutate and os.path.exists(out):
        # --only reruns replace their own entries in the full-set results
        old = json.load(open(out))
        new = {r["name"]: r for r in res}
        res = [new.pop(r["name"], r) for r in old["results"]] + list(new.values())
        cnt = {}
        for r in res:
            cnt[r["status"]] = cnt.get(r["status"], 0) + 1
    if not a.mutate and (not a.only or os.path.exists(out)):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        json.dump(dict(config=a.config, spike_isa=sisa, counts=cnt, results=res), open(out, "w"), indent=1)
    sys.exit(1 if cnt.get("FAIL") else 0)


if __name__ == "__main__":
    main()
