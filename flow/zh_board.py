#!/usr/bin/env python3
"""Run a binary on the ZeroHazard test SoC on the Tang Nano 20K.

  zh_board.py program BITSTREAM.fs          load bitstream into SRAM (openFPGALoader)
  zh_board.py run PROG.bin [--port P]       load, verify, run, print output, return exit code
  zh_board.py ping [--port P]

Talks to the hardware loader in soc/rtl/zh_loader.v. The port defaults to
the first /dev/cu.usbserial-* that answers a ping.
"""
import argparse
import glob
import os
import struct
import subprocess
import sys
import time

import serial

BAUD = int(os.environ.get("ZH_BAUD", "115200"))   # override for experiments only
RAM_BASE = 0x80000000
# Verilator runs the SoC slower than real time; --sim scales every timeout.
TIME_SCALE = 1.0
OPENFPGALOADER = os.path.expanduser("~/oss-cad-suite/bin/openFPGALoader")


def open_port(port):
    s = serial.Serial(port, BAUD, timeout=0.5)
    s.reset_input_buffer()
    return s


def ping(s, tries=3):
    for _ in range(tries):
        s.reset_input_buffer()
        s.write(b"H")          # halt (also acks), in case a program is running
        time.sleep(0.05)
        s.reset_input_buffer()
        s.write(b"P")
        if s.read(1) == b"K":
            return True
    return False


def find_port(port):
    cands = [port] if port else sorted(glob.glob("/dev/cu.usbserial-*"))
    for p in cands:
        try:
            s = open_port(p)
        except serial.SerialException:
            continue
        if ping(s):
            return s
        s.close()
    sys.exit(f"no ZeroHazard loader answered on {cands}")


def wire_time(nbytes):
    """Seconds to move nbytes over the UART, scaled for simulation."""
    return (1.0 + nbytes * 10 / BAUD) * TIME_SCALE


def expect_k(s, what, nbytes=1):
    old = s.timeout
    s.timeout = wire_time(nbytes)
    k = s.read(1)
    s.timeout = old
    if k != b"K":
        sys.exit(f"loader: no ack after {what} (got {k!r})")


def write_mem(s, addr, data, chunk=4096):
    for off in range(0, len(data), chunk):
        part = data[off:off + chunk]
        s.write(b"W" + struct.pack("<II", addr + off, len(part)) + part)
        s.flush()
        expect_k(s, f"write @{addr + off:#x}", len(part))


def read_mem(s, addr, n, chunk=4096):
    out = bytearray()
    for off in range(0, n, chunk):
        m = min(chunk, n - off)
        s.write(b"R" + struct.pack("<II", addr + off, m))
        old = s.timeout
        s.timeout = wire_time(m)
        got = s.read(m + 1)
        s.timeout = old
        if len(got) != m + 1 or got[-1:] != b"K":
            sys.exit(f"loader: short read @{addr + off:#x} ({len(got)}/{m + 1})")
        out += got[:-1]
    return bytes(out)


class Dmi:
    """Debug Module access through the loader's 'q'/'u' commands.

    Replies are framed as 00 'D' d[4] st. Anything else that arrives (program
    output, exit frames) is kept in self.other.
    """
    def __init__(self, s):
        self.s = s
        self.other = bytearray()
        self._buf = bytearray()

    def _reply(self):
        deadline = time.time() + wire_time(8)
        while time.time() < deadline:
            i = self._buf.find(b"\x00D")
            if i >= 0 and len(self._buf) >= i + 7:
                self.other += self._buf[:i]
                frame = bytes(self._buf[i:i + 7])
                del self._buf[:i + 7]
                if frame[6:7] != b"K":
                    raise IOError(f"DMI APB error {frame!r}")
                return struct.unpack("<I", frame[2:6])[0]
            self._buf += self.s.read(max(1, self.s.in_waiting))
        raise TimeoutError("no DMI reply")

    def read(self, addr):
        self.s.write(bytes([ord("q"), addr]))
        return self._reply()

    def write(self, addr, value):
        self.s.write(bytes([ord("u"), addr]) + struct.pack("<I", value & 0xffffffff))
        self._reply()


def run_prog(s, data, timeout, verify=True):
    data += b"\0" * (-len(data) % 4)
    t0 = time.time()
    write_mem(s, RAM_BASE, data)
    t_load = time.time() - t0
    if verify:
        back = read_mem(s, RAM_BASE, len(data))
        if back != data:
            bad = next(i for i in range(len(data)) if back[i] != data[i])
            sys.exit(f"verify failed at offset {bad:#x}: wrote {data[bad]:#04x} read {back[bad]:#04x}")
    s.write(b"G")
    expect_k(s, "go")
    # Collect output until 0x00 'X' code[4]
    buf = bytearray()
    deadline = time.time() + timeout
    while time.time() < deadline:
        b = s.read(256)
        if b:
            buf += b
            i = buf.find(b"\x00X")
            if i >= 0 and len(buf) >= i + 6:
                code = struct.unpack("<I", bytes(buf[i + 2:i + 6]))[0]
                return bytes(buf[:i]), code, t_load
    return bytes(buf), None, t_load


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("program"); p.add_argument("fs")
    r = sub.add_parser("run"); r.add_argument("bin"); r.add_argument("--port")
    r.add_argument("--sim", action="store_true", help="port is a Verilator +pty model (slow timeouts)")
    r.add_argument("--timeout", type=float, default=60); r.add_argument("--no-verify", action="store_true")
    g = sub.add_parser("ping"); g.add_argument("--port")
    g.add_argument("--sim", action="store_true")
    a = ap.parse_args()
    global TIME_SCALE
    if getattr(a, "sim", False):
        TIME_SCALE = 30.0

    if a.cmd == "program":
        sys.exit(subprocess.run([OPENFPGALOADER, "-b", "tangnano20k", a.fs]).returncode)
    s = find_port(getattr(a, "port", None))
    if a.cmd == "ping":
        print(f"loader OK on {s.port}")
        return
    data = open(a.bin, "rb").read()
    out, code, t_load = run_prog(s, data, a.timeout, verify=not a.no_verify)
    sys.stdout.write(out.decode("latin-1"))
    if code is None:
        sys.exit(f"\n[zh_board] timeout after {a.timeout}s on {s.port}")
    print(f"\n[zh_board] exit code {code} (port {s.port}, load {t_load:.2f}s)", file=sys.stderr)
    sys.exit(code & 0xff)


if __name__ == "__main__":
    main()
