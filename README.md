# ZeroHazard

ZeroHazard aims to tune the pipeline of [Hazard3](https://github.com/Wren6991/Hazard3), a 3-stage RISC-V core. A search tool will pick the stage cuts, the forwarding paths and the stage that resolves branches, then generate a drop-in replacement for Hazard3's pipeline control logic. The target is more CoreMark/s per LUT and flip-flop on the Sipeed Tang Nano 20K (Gowin GW2AR-18).

**Status:** the generator (`gen/zh_gen.py`) works for RV32I (`min`) and with compressed instructions (`minc`), multiply/divide (`mcu`), atomics (`mcua`), bit manipulation (`mcub`), the Zcb and Zcmp compressed instructions (`mcuz`), the RP2350's 52 prioritised interrupts (`mcui`), its memory protection and user mode (`mcup`), its fast multiplier (`mcux`) and Hazard3's branch predictor (`mcuy`) added in turn. The rest of the `full` config and the search do not exist yet. This is its best design so far, `four_cap_qc`, against Hazard3 with the same instructions:

| Config | ISA | Area | Clock | CoreMark speed (95% interval) |
|---|---|---|---|---|
| `min` | RV32I | −8% | +20% | +12% (+9 to +15) |
| `minc` | RV32IC | −8% | +28% | +20% (+16 to +23) |
| `mcu` | RV32IMC | −7% | +26% | +23% (+20 to +25) |
| `mcua` | RV32IMAC | −6% | +29% | +26% (+24 to +30) |
| `mcub` | RV32IMAC + Zba, Zbb, Zbs, Zbkb | −6% | +31% | +28% (+26 to +31) |
| `mcuz` | `mcub` + Zcb, Zcmp | −6% | +33% | +30% (+26 to +32) |
| `mcui` | `mcuz` + Xh3irq, 52 interrupts | −25% | +73% | +70% (+66 to +74) |
| `mcup` | `mcui` + PMP (11 regions), Xh3pmpm, U-mode | −11% | +79% | +75% (+72 to +78) |
| `mcux` | `mcup` + single-cycle multiply, faster divide | −11% | +76% | +68% (+64 to +74) |
| `mcuy` | `mcux` + branch predictor | −10% | +76% | +70% (+64 to +75) |

The design has four stages. Speed is the median clock of 30 place-and-route runs and the cycle count together; a small change to the design can move it by a few points. The area saving comes from keeping counters and queued instructions in LUT RAM, which would shrink stock too.

Much of the `mcui` gain is not from the pipeline. Hazard3's interrupt controller limits that config to about 30 MHz, so the generator replaces it with a faster one that sees a change on an interrupt line one cycle later. Stock Hazard3 with only that replacement is 21% smaller and 30% faster. Against that core, the four-stage design is 5% smaller and runs CoreMark 31% faster (+28 to +33).

In `mcup`, Hazard3's memory protection check limits the clock too. The four-stage design registers its answer, so a load or store waits one cycle, but only in user mode or when a region also applies to machine mode. The benchmarks run in machine mode without such regions and never wait. If every load and store waited, CoreMark would be about 58% faster than on Hazard3 instead of 75%. Against Hazard3 with the faster interrupt controller, the design is 8% larger and runs CoreMark 65% faster (+63 to +69).

In `mcux`, both cores use one of the FPGA's hardware multipliers. nextpnr has no delay for it and ignores the paths through it, so `flow/nextpnr_patch/` adds the delay from Gowin's own data. Against Hazard3 with the faster interrupt controller, the design is 8% larger and runs CoreMark 60% faster (+57 to +66).

In `mcuy`, both cores use Hazard3's branch predictor, which remembers one backward branch. The four-stage design also swaps the operands of instructions such as `add` when that saves a wait. Against Hazard3 with the faster interrupt controller, it is 9% larger and runs CoreMark 62% faster (+57 to +67).

Checking `mcuy` turned up a bug in Hazard3: if fetching the remembered branch fails, the exception saves the wrong return address. My fork fixes it. riscv-formal covers Hazard3's fixed pipeline for 22 cycles after reset when a fetch fails, and for 18 cycles for other exceptions, where the solver ran out of time. The four-stage design passes all 22 for every exception.

## Baseline

I measured stock Hazard3 using GCC 16.1.0 at `-O2`. The `full` build includes the branch predictor and atomics fixes from [my fork](https://github.com/codetiger/Hazard3/tree/zerohazard), except the return address fix above, which came later; those bugs do not affect `min` or `mcu`. At these clocks, the benchmark results and cycle counts on the board match simulation.

| Config | ISA | CoreMark/MHz | Board clock |
|---|---|---|---|
| `min` | RV32I | 1.13 | 54.0 MHz |
| `mcu` | RV32IMC | 1.51 | 43.9 MHz |
| `full` | RP2350 feature set | 3.34 | 27.0 MHz |

## Layout

| Path | Contents |
|---|---|
| `soc/` | Test SoC, core configs, Verilator harness and board files |
| `sw/` | Test programs and the 117-program benchmark set |
| `flow/` | Scripts for synthesis, simulation, board runs and verification, plus patches to upstream code |
| `tools/` | RISC-V GCC build script and Gowin EDA notes |
| `docs/` | Setup steps and the block RAM fault write-up |

## Getting started

Follow [docs/setup.md](docs/setup.md) to fetch the upstream sources and build the tools. Then build a bitstream and run a program:

```sh
python3 flow/zh_flow.py bitstream full_rb0_fbc1 --mhz 27
python3 flow/zh_board.py program <bitstream>.fs
make -C sw/hello
python3 flow/zh_board.py run sw/hello/build/rv32i_zicsr_zifencei/hello.bin
```

These scripts verify a config:

| Script | Check |
|---|---|
| `flow/zh_swtests.py` | Hazard3's software tests |
| `flow/zh_archtest.py` | riscv-arch-test against Spike |
| `flow/zh_formal.py` | riscv-formal |
| `flow/zh_btb_proof.py` | What those checks assume about a four-stage core's branch predictor |
| `flow/zh_lockstep.py` | Benchmarks in lockstep with Spike |

## GW2A block RAM fault

On my board, a write to a GW2A dual-port block RAM can corrupt the address that port last read. The test SoC avoids it with read-before-write mode. If you use dual-port RAM on this FPGA, read [docs/bsram_fault.md](docs/bsram_fault.md) for the reproducer and data.
