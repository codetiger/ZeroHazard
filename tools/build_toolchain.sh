#!/usr/bin/env bash
# Build the pinned bare-metal RISC-V GCC used for every ZeroHazard benchmark.
# One toolchain, one version, one set of multilibs.
#
# Multilibs cover exactly the reference configs:
#   minimal : rv32i_zicsr_zifencei
#   MCU     : rv32imc_zicsr_zifencei
#   full    : rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs  (RP2350 ISA)
#   (+ rv32imac for convenience)
set -euo pipefail

TAG=2026.12.08
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/src/riscv-gnu-toolchain"
PREFIX="$HERE/riscv"
BUILD="$HERE/build/riscv-gnu-toolchain"

export PATH="/opt/homebrew/opt/gnu-sed/libexec/gnubin:/opt/homebrew/opt/make/libexec/gnubin:$PATH"

cd "$SRC"
git checkout -q "$TAG"

MULTILIB="rv32i_zicsr_zifencei-ilp32--;rv32imc_zicsr_zifencei-ilp32--;rv32imac_zicsr_zifencei-ilp32--;rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs-ilp32--"

mkdir -p "$BUILD" "$PREFIX"
cd "$BUILD"
"$SRC/configure" \
  --prefix="$PREFIX" \
  --with-arch=rv32i_zicsr_zifencei --with-abi=ilp32 \
  --with-multilib-generator="$MULTILIB" \
  --disable-gdb --disable-qemu-system

make -j"$(sysctl -n hw.ncpu)" newlib

"$PREFIX/bin/riscv32-unknown-elf-gcc" --version | head -1
"$PREFIX/bin/riscv32-unknown-elf-gcc" -print-multi-lib
echo "toolchain tag $TAG built OK" > "$PREFIX/BUILD_INFO"
