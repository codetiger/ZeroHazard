# GW2A dual-port BSRAM write fault: root cause, reproducer and fix

Status: **root cause found and fixed** (2026-12-16). This replaces an earlier hold-race
diagnosis, which was wrong.

## Summary

On the Tang Nano 20K (GW2AR-LV18QN88C8/I7, GW2A-18C fabric), a DPB block RAM port in
**normal** or **write-through** mode sometimes also writes its data into the address that
the same port **last read**, or into an address that mixes bits of that address and the
write address. It happens when the port's previous access was a read of a *different*
address, however many CE-low cycles lie between them, and at any clock frequency. In
**read-before-write** mode (`WRITE_MODE = 2'b10`) it never happened in 160M stress trials.

The ZeroHazard SoC hit it on every `sw` followed directly by a `lw`. zh_ram buffers the
store, the load reads port B, and the store then retires on port B one cycle later.

Fix: zh_ram's 32 DPBs are instantiated explicitly with port B in read-before-write mode
(`ZH_RAM_DPB_RBW`, on for every open-flow SoC build). No cycle changes, no RTL behaviour
changes visible to the CPU, same cells and mapping as before.

## How it was found

1. Benchmark-level symptoms (earlier): fft, coremark, rijndael_dec and qsort failed on some
   bitstreams, deterministically per bitstream. A debug-module bisection traced one fft
   failure to `sw a0,-4(s10)` followed by `lw a0,-4(s11)`: a word at an address mixing bits
   of the two addresses lost one bit. That was read as a hold race at the BSRAM inputs, and
   falling-edge BSRAM inputs ("board-safe") made the benchmarks pass on the open flow.
2. `sw/memstress` (directed RAM stress, 32 KiB buffer, every store writes back the value
   already there) showed that **every** bitstream fails, including both "qualified" open-flow
   bitstreams and the falling-edge ones:

   | bitstream | memstress errors (2 x 100k iterations x 11 patterns) |
   |---|---|
   | Gowin full 7.7 MHz | 240 |
   | Gowin full 20 MHz | 465 |
   | Gowin board-safe 15 MHz | 953 |
   | open flow full 7.7 MHz (qualified 117/117 x2) | 187 |
   | open flow board-safe 10 MHz (qualified 117/117 x2) | 200 |
   | open flow full 15 MHz | 596 |

   Only patterns where a port-B read is directly followed by a port-B write fail (`sw;lw`,
   `sw;lw;lw`, `sb;lw`, `sh;lw`, `sw;sw;lw`); `sw;nop;lw`, `lw;sw`, `sw;sw`, `lw;lw` are
   clean. A load right after a store to an address one bit away fails ~30x more often.
   So: not a timing problem (frequency, flow and falling-edge inputs don't matter).
3. `soc/bramtest` (below) reproduces it with no CPU and pins down the rule.

## The reproducer: `soc/bramtest`

`bt_core.v` drives NB DPB primitives (NB x W = 32 bits, W = 1 matches the SoC's 16K x 1
mapping) directly from flops, one access per clock, from a sequencer configured at run
time over the UART. A trial is `idle, idle, OP1, gap x G, OP2, idle...` with OP1/OP2 =
"read B" / "write A" in either order. After the write it re-reads B (verify read), and
every 4096 trials it scans the whole array and rewrites it with a new seed. All
configurations report zero errors against an ideal DPB model in simulation (`bt_tb.v`,
`bt_dpb_sim.v`), and an injected fault is detected.

```
python3 flow/zh_bramtest.py build --flow open|gowin [--w 1|8|16] [--wm 0|1|2] [--mhz 15]
python3 flow/zh_bramtest.py run build/bramtest/<dir> --set study [--trials 1000000] [-v]
```

Results go to `build/bramtest/<dir>/results_<set>.json`.

### Results (x1 blocks, 15 MHz, 1M trials per row; verify errors / corrupted bits)

| sequence | Gowin WT | open WT | open normal | Gowin normal | Gowin WT + out reg | **open RBW** |
|---|---|---|---|---|---|---|
| fill + scan only (null trials) | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | **0/0** |
| read B, write A, A = B ^ 1 bit | 1517/1232 | 1188/961 | 58919/65634 | 66615/78219 | 864/704 | **0/0** |
| same, write data all zeros | 1443/1741 | 1225/1341 | 63671/97832 | 71814/114896 | 1269/1355 | **0/0** |
| same, write data all ones | 690/822 | 625/787 | 55929/94603 | 62117/107033 | 514/589 | **0/0** |
| read B, write A, A near B (low 3 bits) | 2750/2257 | 2059/1675 | 79227/94886 | 94686/121581 | 1706/1375 | **0/0** |
| read B, write A, random A | 6/31 | 5/25 | 370/3117 | 421/3839 | 2/12 | **0/0** |
| read A, write A | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | **0/0** |
| read B, 1-3 CE-low cycles, write A (1 bit) | ~1200/~1000 | ~950/~770 | ~54000/~58000 | ~61000/~69000 | ~690/~550 | **0/0** |
| read B, read 0, write A (1 bit) | 24/126 | 14/64 | 1129/6895 | 1251/8706 | 0/0 | **0/0** |
| write A, then read B | 5/26 | 4/17 | 562/2934 | 650/3478 | 2/15 | **0/0** |
| read B on port B, write A on port A | 6/13 | 3/8 | 14/81 | 25/111 | 0/8 | **0/0** |
| as row 2, port A busy with random reads | 2108/1785 | 1584/1305 | 63649/74428 | 71950/88887 | 1266/1070 | **0/0** |

Read-before-write also gave 0/0 with 10M trials per row (160M trials in all), at 50 MHz,
and with another placement seed. Write-through at 50 MHz fails at the same rate as at
15 MHz. In x8 mode (2K x 8 blocks) errors are ~50x rarer and appear in one physical block
of four; one x16 build with only two blocks showed none.

### What the data says

* The corrupted word is the address the port last read (B), or for distant addresses a mix of
  B's and A's bits (the fft case). The corrupted bits take the written data's value: write
  zeros and bits clear, write ones and bits set.
* Most "read errors" are later reads of words corrupted earlier. The write-data dependence of
  the immediate read errors comes from that too.
* What matters is the port's previously *latched* address: CE-low cycles don't help, an
  intervening read of another address moves the corruption to addresses made of that
  address's and A's bits ("read B, read 0, write A" corrupts e.g. 0x0300 when A = 0x0304).
* "Read A, write A" never fails, in any mode. Read-before-write mode does exactly that inside
  the block, and never fails.
* There is a weaker cross-port effect in normal/write-through mode (read on port B, write on
  port A): a few per million.
* Error rates depend strongly on the physical block, which is why the same bitstream fails
  the same few bits, and why placement changes which benchmarks fail.

Gowin's UG285 says GW2A dual-port BSRAM has no read-before-write mode, and Gowin EDA rejects
`WRITE_MODE = 2'b10` on DPB (PA2122), even on an explicit instance. Yosys/apicula pack it
(apicula >= 2026-10-20 applies `WRITE_MODE0/1` per port) and the silicon honours it.
Reported upstream 2026-12-16: https://github.com/YosysHQ/yosys/issues/6365#issuecomment-7767569870.
Related public reports: YosysHQ/yosys#6365 (GW2A DP byte-enable writes lose data on
back-to-back writes; read-before-write gave 0 failures there too) and YosysHQ/apicula#557.

## The fix in the SoC

* `soc/rtl/zh_ram.v`, `ZH_RAM_DPB_RBW`: 32 explicit `DPB` (16K x 1, the mapping Yosys
  infers anyway), port B `WRITE_MODE1 = 2'b10`, port A read-only. Port B's read data in a
  write cycle becomes old data instead of new data; zh_ram never uses it (writes retire only
  in cycles without a read data phase).
* `flow/zh_flow.py`: `RAM_DPB_RBW = True` for every open-flow SoC synthesis. `bitstream
  --ram-wt` rebuilds the old inferred write-through RAM to reproduce the fault.
* The falling-edge inputs and the BSRAM register file ("board-safe") are superseded and off
  by default.
* Simulation (Verilator) keeps the behavioural RAM; cycle behaviour is identical.

## Gowin EDA builds

Gowin EDA cannot build the fix (PA2122). With the modes it accepts (normal, write-through,
output register), every zero-wait use of a DPB port for both loads and stores can hit the
fault. A store must never follow a read of a different address on the same port, which
needs extra cycles. Gowin EDA bitstreams are therefore used for timing and area comparison
only, not for board runs. Gowin builds that map Hazard3's register file to SDPB may also be
exposed to the cross-port effect.

## Results on the SoC

| bitstream | memstress | benchmarks |
|---|---|---|
| full, 20.25 MHz, RAM port B read-before-write (nextpnr Fmax 20.32) | 0 errors; 0 in a 10x longer run (~28M store/load sequences) | **117/117 x2, cycles exact: QUALIFIED** |
| the same routed design, only the 32 port-B mode fuses set to write-through (`build/bit/fuse_ab`) | 366 errors | not run |
| the same fuse-only pair, back to read-before-write (A/B/A) | 0 errors | |
