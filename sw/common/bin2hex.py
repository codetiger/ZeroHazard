#!/usr/bin/env python3
"""Flat binary -> $readmemh file, one little-endian 32-bit word per line.

  bin2hex.py in.bin out.hex [max_kib]     (default 64, the SoC's RAM)
"""
import sys

data = open(sys.argv[1], "rb").read()
data += b"\0" * (-len(data) % 4)
max_kib = int(sys.argv[3]) if len(sys.argv) > 3 else 64
if len(data) > max_kib * 1024:
    sys.exit(f"{sys.argv[1]}: {len(data)} bytes does not fit in {max_kib} KiB SoC RAM")
with open(sys.argv[2], "w") as f:
    for i in range(0, len(data), 4):
        f.write(f"{int.from_bytes(data[i:i + 4], 'little'):08x}\n")
