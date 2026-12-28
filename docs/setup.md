# Setup

Upstream code, tools and generated files are not in git. Run these from the repo root to recreate them.

## Hazard3

`third_party/Hazard3` is a submodule: the `zerohazard` branch of [my fork](https://github.com/codetiger/Hazard3/tree/zerohazard), which is upstream commit `8af9929` plus one commit per fix. The fork's `stable` branch is upstream, unchanged.

```sh
git submodule update --init --recursive third_party/Hazard3
```

To change Hazard3, commit and push on `zerohazard`, then commit the new submodule version here.

## Upstream sources

| Path | Source | Commit |
|---|---|---|
| `third_party/bench/tacle-bench` | https://github.com/tacle/tacle-bench | `c6a0d73e47bbd2bc86e34637156fb26dd4d5cf08` |
| `third_party/bench/polybench` | https://github.com/MatthiasJReisinger/PolyBenchC-4.2.1 | `3e872547cef7e5c9909422ef1e6af03cf4e56072` |
| `third_party/bench/mibench` | https://github.com/embecosm/mibench | `0f3cbcf6b3d589a2b0753cfb9289ddf40b6b9ed8` |
| `tools/src/riscv-gnu-toolchain` | https://github.com/riscv-collab/riscv-gnu-toolchain | tag `2026.12.08` |
| `tools/src/riscv-isa-sim` (Spike) | https://github.com/riscv-software-src/riscv-isa-sim | `129eaa195093de986dda812ba283f923f6883062` |

## Files derived from them

```sh
# Reference simulator, and the copy with extra tracing used by flow/zh_diverge.py
cp -R third_party/Hazard3/test/sim/rvcpp tools/rvcpp_zh
patch -d tools/rvcpp_zh -p1 < flow/rvcpp_trace.diff
make -C third_party/Hazard3/test/sim/rvcpp
make -C tools/rvcpp_zh

# Dhrystone (util.c and util.h in sw/bench/dhrystone are ours)
cp third_party/Hazard3/test/sim/dhrystone/src/dhrystone{.c,.h,_main.c} sw/bench/dhrystone/

# Core configs
python3 soc/configs/gen_configs.py
```

## Tools

- Yosys, nextpnr and Apicula: oss-cad-suite build 20261122, in `~/oss-cad-suite`.
- RISC-V GCC 16.1.0: `tools/build_toolchain.sh`, installs to `tools/riscv`.
- Spike: configure with `--prefix=<repo>/tools/spike`, then `make install`.
- Corrected GW2A timing database: `python3 flow/zh_flow.py chipdb`.
- Gowin EDA (optional): see `tools/gowin/README.md`.
