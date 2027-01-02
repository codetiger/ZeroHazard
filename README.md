# ZeroHazard

ZeroHazard generates faster pipelines for [Hazard3](https://github.com/Wren6991/Hazard3), the 3-stage RISC-V core in the RP2350. You describe a pipeline in a JSON file: its stages, its forwarding paths, the stage that resolves branches. The generator writes a core with the same ports and parameters as Hazard3's. I measure area and clock for a Sipeed Tang Nano 20K (Gowin GW2AR-18).

With the RP2350's instruction set, interrupts, memory protection, multiplier and branch predictor, my four-stage design takes 10% less area than Hazard3 and runs CoreMark 70% faster. Part of that comes from a faster interrupt controller. If Hazard3 gets the same controller, my design is 62% faster and 9% larger.

## Status

The generator covers the RP2350's Hazard3 config except:

- debug support and the four breakpoint triggers
- the Xh3bextm and Xh3power extensions
- `fence.i` (Zifencei)

I picked the designs below through guided experiments on a training set of benchmarks. An automatic search, with models that predict cycle counts and clock speed, comes after the features above.

## Results

Each row adds a feature and compares my best four-stage design with Hazard3 built for the same features. "Held-out" covers 35 benchmarks that I kept out of the design work, CoreMark and Dhrystone among them.

| Config | Features | Area (LUT + FF) | Clock (MHz) | CoreMark speed (95% interval) | Held-out speed |
|---|---|---|---|---|---|
| `min` | RV32I | 3294 → 3032 (−8%) | 56.0 → 67.3 | +12% (+9 to +15) | +11% |
| `minc` | RV32IC | 3748 → 3448 (−8%) | 47.4 → 60.7 | +20% (+16 to +23) | +19% |
| `mcu` | RV32IMC | 4514 → 4180 (−7%) | 47.5 → 59.8 | +23% (+20 to +25) | +20% |
| `mcua` | RV32IMAC | 4830 → 4538 (−6%) | 46.8 → 60.6 | +26% (+24 to +30) | +23% |
| `mcub` | `mcua` + Zba, Zbb, Zbs, Zbkb | 5526 → 5198 (−6%) | 44.2 → 58.0 | +28% (+26 to +31) | +25% |
| `mcuz` | `mcub` + Zcb, Zcmp | 5732 → 5385 (−6%) | 40.7 → 54.0 | +30% (+26 to +32) | +26% |
| `mcui` | `mcuz` + Xh3irq, 52 interrupts | 9610 → 7242 (−25%) | 30.3 → 52.5 | +70% (+66 to +74) | +65% |
| `mcup` | `mcui` + PMP (11 regions), Xh3pmpm, U-mode | 11458 → 10216 (−11%) | 28.7 → 51.2 | +75% (+72 to +78) | +70% |
| `mcux` | `mcup` + single-cycle multiply, faster divide | 11503 → 10246 (−11%) | 28.5 → 50.2 | +68% (+64 to +74) | +64% |
| `mcuy` | `mcux` + branch predictor | 11749 → 10627 (−10%) | 28.4 → 50.1 | +70% (+64 to +75) | +66% |

Clock is the median of 30 place-and-route runs (29 for `minc`), area the median of 10 synthesis runs. Speed combines that clock with cycle counts from simulation. A small change to a design can move its speed by a few points.

### How much comes from the pipeline

Hazard3's interrupt controller limits `mcui` and the configs after it to about 30 MHz. The generator has a faster one, which sees a change on an interrupt line one cycle later. I gave Hazard3 that controller and compared again:

| Config | Four-stage area | Four-stage CoreMark speed (95% interval) |
|---|---|---|
| `mcui` | −5% | +31% (+28 to +33) |
| `mcup` | +8% | +65% (+63 to +69) |
| `mcux` | +8% | +60% (+57 to +66) |
| `mcuy` | +9% | +62% (+57 to +67) |

The area savings come from two other changes as well: the design keeps queued instructions and counters in LUT RAM. Hazard3 would shrink with the same changes.

## The design

Hazard3 fetches, executes and accesses memory in three stages. My design adds a decode stage between fetch and execute, which shortens the slow paths. An extra stage costs cycles on jumps and register dependencies, 2% to 7% on CoreMark. These choices recover some of them:

- **Early jumps:** decode sends direct jumps, returns and backward branches, which it guesses taken.
- **Operand capture:** a result goes straight into the registers that hold the next instruction's operands. Its second operand has no path from the memory stage, so some instructions wait a cycle.
- **Operand swap (`mcuy`):** decode swaps the operands of instructions such as `add` to avoid that wait.
- **Registered memory protection (from `mcup`):** a load or store waits one cycle for its permission check, in user mode or if a region also applies to machine mode. The benchmarks run in machine mode without such regions and skip the wait. With the wait on each load and store, the `mcup` gain on CoreMark would drop from 75% to about 58%.

The docstring in `gen/zh_gen.py` explains each option, and `gen/pipelines/` holds the pipeline descriptions. Designs in the table start with `four_cap_qc`; the letters after it name the options and features, as in `four_cap_qctps_cmabzipxy` for `mcuy`.

## Verification

The ten four-stage designs in the results table pass these checks:

- Hazard3's software tests and riscv-arch-test
- riscv-formal, for a bounded number of cycles from reset, with memory protection and user mode off
- a bus check with any mix of wait states and errors, for 25 cycles from reset
- the benchmarks in lockstep with Spike
- two passes of the benchmarks on the FPGA, with cycle counts that match simulation

The set has 117 benchmarks; `min` and `minc` run 115 of them. CoreMark's lockstep run ends early because the program reads a timer that Spike can't reproduce.

From `mcu` on, a test program also takes an interrupt at each cycle of a mixed code sequence. Designs with atomics and push/pop have extra proofs for those instructions. I haven't added the scripts for these proofs to this repo yet.

For each config, Yosys proves that the generator can rebuild Hazard3's own pipeline, cycle for cycle. `gen/zh_gen.py` also proves the replaced units against Hazard3's: the fetch queue, the CSRs, the interrupt controller and the memory protection check.

The highest clocks I tested on the board:

| Config | Hazard3 | Four-stage design |
|---|---|---|
| `min` | 54.0 MHz | 60.0 MHz |
| `minc` | 45.0 MHz | 54.0 MHz |
| `mcu` | 43.9 MHz | 54.0 MHz |
| `mcua` | 43.2 MHz | 54.0 MHz |
| `mcub` | 43.2 MHz | 54.0 MHz |
| `mcuz` | 37.8 MHz | 54.0 MHz |
| `mcui` | 30.0 MHz | 54.0 MHz |
| `mcup` | 27.0 MHz | 54.0 MHz |
| `mcux` | 27.0 MHz | 54.0 MHz |
| `mcuy` | 27.0 MHz | 51.0 MHz |

### Hazard3 fixes

[My fork](https://github.com/codetiger/Hazard3) fixes seven bugs in Hazard3's hardware and five in its assertions and verification code, [one commit each](https://github.com/codetiger/Hazard3/compare/8af9929...stable). The hardware fixes cover the branch predictor, atomics and the `minstret` counter. Upstream knew about three of these bugs: two in the predictor ([#55](https://github.com/Wren6991/Hazard3/issues/55)), and an atomics hang that its `develop` branch fixes.

The latest one corrects the return address that Hazard3 saves if it can't fetch a branch that the predictor remembers. riscv-formal covers the fixed Hazard3 pipeline for 22 cycles after reset for failed fetches. For other exceptions the solver ran out of time after 18 cycles. The four-stage design passes all 22 cycles for both.

## Hazard3 baseline

I compiled the benchmarks with GCC 16.1.0 at `-O2`. On the board, Hazard3's results and cycle counts match simulation.

| Config | Features | CoreMark/MHz | Board clock |
|---|---|---|---|
| `min` | RV32I | 1.13 | 54.0 MHz |
| `mcu` | RV32IMC | 1.51 | 43.9 MHz |
| `full` | RP2350 feature set | 3.34 | 27.0 MHz |

I measured `full` before the return address fix.

## Getting started

You need a Tang Nano 20K for the board steps; simulation and synthesis run without one. Follow [docs/setup.md](docs/setup.md) to clone Hazard3 next to this repo and build the tools.

Build a bitstream for Hazard3 and run a program on the board:

```sh
python3 flow/zh_flow.py bitstream full_rb0_fbc1 --mhz 27
python3 flow/zh_board.py program <bitstream>.fs
make -C sw/hello
python3 flow/zh_board.py run sw/hello/build/rv32i_zicsr_zifencei/hello.bin
```

Generate a core and test it:

```sh
python3 gen/zh_gen.py list
python3 gen/zh_gen.py build four_cap_qctps_cmabzipxy
python3 flow/zh_swtests.py --config mcuy_zh_four_cap_qctps_cmabzipxy
```

The generator writes the Verilog to `build/gen/mcuy_zh_four_cap_qctps_cmabzipxy/`. Other scripts take that name as their config:

| Script | Use |
|---|---|
| `flow/zh_flow.py` | Synthesis, place and route, bitstreams |
| `flow/zh_bench.py` | Benchmarks in simulation and on the board |
| `flow/zh_swtests.py` | Hazard3's software tests |
| `flow/zh_archtest.py` | riscv-arch-test against Spike |
| `flow/zh_formal.py` | riscv-formal |
| `flow/zh_btb_proof.py` | Proof of what riscv-formal assumes about the four-stage branch predictor |
| `flow/zh_bus.py` | AHB bus rules |
| `flow/zh_lockstep.py` | Benchmarks in lockstep with Spike |

## Layout

| Path | Contents |
|---|---|
| `gen/` | The generator, its core template and the pipeline descriptions |
| `soc/` | Test SoC, core configs, Verilator harness and board files |
| `sw/` | Test programs and the benchmark set |
| `flow/` | Scripts for synthesis, simulation, verification and the board, plus patches to upstream tools |
| `tools/` | RISC-V GCC build script and Gowin EDA notes |
| `docs/` | Setup steps and the block RAM fault write-up |

## FPGA notes

- **Block RAM fault:** on my board, a write to a GW2A dual-port block RAM can corrupt the address that port last read. The test SoC avoids it with read-before-write mode. Read [docs/bsram_fault.md](docs/bsram_fault.md) for the reproducer and data.
- **Multiplier timing:** nextpnr has no delay for the FPGA's hardware multiplier and ignores the paths through it. `flow/nextpnr_patch/` adds the delay from Gowin's data.
