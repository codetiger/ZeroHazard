#!/usr/bin/env python3
"""Generate the Phase 0 reference Hazard3 configurations.

Each reference config (min, mcu, full) is emitted in four variants, the
corners of {REDUCED_BYPASS} x {FAST_BRANCHCMP}:

    cfg_<name>_rb<0|1>_fbc<0|1>.vh

The "stock" point of each config is marked in STOCK below.

Sources:
  * full = RP2350 datasheet, Table 387 (section 3.8.8 "Configuration") and
    section 3.8.8.1 "Hardwired PMP regions". Parameters that exist in Hazard3
    v1.1.1 but not in the RP2350 (v1.0-rc1) table are set to their RP2350
    equivalent (off): EXTENSION_E/ZBKX/ZCLSD/ZILSD = 0. MIMPID_VAL no longer
    exists as a parameter in v1.1.1 and is dropped.
  * Deviation for ALL configs: RESET_REGFILE = 0 (RP2350 uses 1). A resettable
    register file can't map to FPGA LUT-RAM/BSRAM and adds about 1K flip-flops
    that have nothing to do with pipeline control. It's the same for Hazard3
    and every ZeroHazard core, so the comparison stays fair.
  * RESET_VECTOR / MTVEC_INIT match Hazard3's own testbench (RAM at
    0x80000000), so Hazard3's software tests run unchanged on the test SoC.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

ORDER = [
    "RESET_VECTOR", "MTVEC_INIT",
    "EXTENSION_A", "EXTENSION_C", "EXTENSION_E", "EXTENSION_M",
    "EXTENSION_ZBA", "EXTENSION_ZBB", "EXTENSION_ZBC", "EXTENSION_ZBKB",
    "EXTENSION_ZBKX", "EXTENSION_ZBS", "EXTENSION_ZCB", "EXTENSION_ZCLSD",
    "EXTENSION_ZCMP", "EXTENSION_ZIFENCEI", "EXTENSION_ZILSD",
    "EXTENSION_XH3BEXTM", "EXTENSION_XH3IRQ", "EXTENSION_XH3PMPM",
    "EXTENSION_XH3POWER",
    "CSR_M_MANDATORY", "CSR_M_TRAP", "CSR_COUNTER", "U_MODE",
    "PMP_REGIONS", "PMP_GRAIN", "PMP_MATCH_NAPOT", "PMP_MATCH_TOR",
    "PMP_HARDWIRED", "PMP_HARDWIRED_ADDR", "PMP_HARDWIRED_CFG",
    "DEBUG_SUPPORT", "BREAKPOINT_TRIGGERS",
    "NUM_IRQS", "IRQ_PRIORITY_BITS", "IRQ_INPUT_BYPASS",
    "MVENDORID_VAL", "MCONFIGPTR_VAL",
    "REDUCED_BYPASS", "MULDIV_UNROLL", "MUL_FAST", "MUL_FASTER", "MULH_FAST",
    "FAST_BRANCHCMP", "RESET_REGFILE", "BRANCH_PREDICTOR", "MTVEC_WMASK",
]

# Minimal: RV32I + mandatory M-mode CSRs + traps. CSR_COUNTER=1 is required:
# mcycle/minstret are the measurement read-out for every config.
MIN = dict(
    RESET_VECTOR="32'h80000040", MTVEC_INIT="32'h80000000",
    EXTENSION_A=0, EXTENSION_C=0, EXTENSION_E=0, EXTENSION_M=0,
    EXTENSION_ZBA=0, EXTENSION_ZBB=0, EXTENSION_ZBC=0, EXTENSION_ZBKB=0,
    EXTENSION_ZBKX=0, EXTENSION_ZBS=0, EXTENSION_ZCB=0, EXTENSION_ZCLSD=0,
    EXTENSION_ZCMP=0, EXTENSION_ZIFENCEI=0, EXTENSION_ZILSD=0,
    EXTENSION_XH3BEXTM=0, EXTENSION_XH3IRQ=0, EXTENSION_XH3PMPM=0,
    EXTENSION_XH3POWER=0,
    CSR_M_MANDATORY=1, CSR_M_TRAP=1, CSR_COUNTER=1, U_MODE=0,
    PMP_REGIONS=0, PMP_GRAIN=0, PMP_MATCH_NAPOT=1, PMP_MATCH_TOR=0,
    PMP_HARDWIRED="1'b0", PMP_HARDWIRED_ADDR="32'h0", PMP_HARDWIRED_CFG="8'h00",
    DEBUG_SUPPORT=0, BREAKPOINT_TRIGGERS=0,
    NUM_IRQS=1, IRQ_PRIORITY_BITS=0, IRQ_INPUT_BYPASS="1'b0",
    MVENDORID_VAL="32'h0", MCONFIGPTR_VAL="32'h0",
    REDUCED_BYPASS=0, MULDIV_UNROLL=1, MUL_FAST=0, MUL_FASTER=0, MULH_FAST=0,
    FAST_BRANCHCMP=1, RESET_REGFILE=0, BRANCH_PREDICTOR=0,
    MTVEC_WMASK="32'hfffffffd",
)

# Minimal plus compressed instructions: the first step from min to full (gen/zh_gen.py).
MINC = dict(MIN, EXTENSION_C=1)

# MCU: RV32IMC, Hazard3 default (sequential) multiply/divide.
MCU = dict(MIN, EXTENSION_M=1, EXTENSION_C=1)

# MCU plus atomics: the next step from mcu to full (gen/zh_gen.py).
MCUA = dict(MCU, EXTENSION_A=1)

# MCUA plus standard bit manipulation: the next step from mcua to full (gen/zh_gen.py).
MCUB = dict(MCUA, EXTENSION_ZBA=1, EXTENSION_ZBB=1, EXTENSION_ZBS=1, EXTENSION_ZBKB=1)

# MCUB plus Zcb and Zcmp (push/pop): the next step from mcub to full (gen/zh_gen.py).
MCUZ = dict(MCUB, EXTENSION_ZCB=1, EXTENSION_ZCMP=1)

# MCUZ plus the RP2350's interrupts, 52 lines with 16 priorities: the next step from mcuz to full (gen/zh_gen.py).
MCUI = dict(MCUZ, EXTENSION_XH3IRQ=1, NUM_IRQS=52, IRQ_PRIORITY_BITS=4, IRQ_INPUT_BYPASS="{52{1'b1}}")

# MCUI plus the RP2350's memory protection and user mode: the next step from mcui to full (gen/zh_gen.py).
MCUP = dict(
    MCUI, U_MODE=1, EXTENSION_XH3PMPM=1,
    PMP_REGIONS=11, PMP_GRAIN=3, PMP_MATCH_NAPOT=1, PMP_MATCH_TOR=0,
    PMP_HARDWIRED="11'h700",
    # Regions 8..10 (index i at bits [32*i +: 32]): ROM 0x0-0x0fffffff,
    # peripherals 0x40000000-0x5fffffff, SIO 0xd0000000-0xdfffffff (NAPOT).
    PMP_HARDWIRED_ADDR="{32'h35ffffff, 32'h13ffffff, 32'h01ffffff, {8{32'h0}}}",
    # NAPOT (A=3) + U-mode RWX, unlocked.
    PMP_HARDWIRED_CFG="{8'h1f, 8'h1f, 8'h1f, {8{8'h00}}}",
)

# MCUP plus the RP2350's fast multiply (the chip's hardware multiplier) and two-bit-per-cycle divide: the next step
# from mcup to full (gen/zh_gen.py).
MCUX = dict(MCUP, MULDIV_UNROLL=2, MUL_FAST=1, MUL_FASTER=1, MULH_FAST=1)

# MCUX plus the RP2350's branch predictor: the next step from mcux to full.
MCUY = dict(MCUX, BRANCH_PREDICTOR=1)

# Full: RP2350 (datasheet Table 387).
FULL = dict(
    MIN,
    EXTENSION_A=1, EXTENSION_C=1, EXTENSION_M=1,
    EXTENSION_ZBA=1, EXTENSION_ZBB=1, EXTENSION_ZBC=0, EXTENSION_ZBS=1,
    EXTENSION_ZCB=1, EXTENSION_ZCMP=1, EXTENSION_ZBKB=1, EXTENSION_ZIFENCEI=1,
    EXTENSION_XH3BEXTM=1, EXTENSION_XH3IRQ=1, EXTENSION_XH3PMPM=1,
    EXTENSION_XH3POWER=1,
    CSR_M_MANDATORY=1, CSR_M_TRAP=1, CSR_COUNTER=1, U_MODE=1,
    PMP_REGIONS=11, PMP_GRAIN=3, PMP_MATCH_NAPOT=1, PMP_MATCH_TOR=0,
    PMP_HARDWIRED="11'h700",
    # Regions 8..10 (index i at bits [32*i +: 32]): ROM 0x0-0x0fffffff,
    # peripherals 0x40000000-0x5fffffff, SIO 0xd0000000-0xdfffffff (NAPOT).
    PMP_HARDWIRED_ADDR="{32'h35ffffff, 32'h13ffffff, 32'h01ffffff, {8{32'h0}}}",
    # NAPOT (A=3) + U-mode RWX, unlocked.
    PMP_HARDWIRED_CFG="{8'h1f, 8'h1f, 8'h1f, {8{8'h00}}}",
    DEBUG_SUPPORT=1, BREAKPOINT_TRIGGERS=4,
    NUM_IRQS=52, IRQ_PRIORITY_BITS=4, IRQ_INPUT_BYPASS="{52{1'b1}}",
    MVENDORID_VAL="32'h00000493", MCONFIGPTR_VAL="32'h0",
    REDUCED_BYPASS=0, MULDIV_UNROLL=2, MUL_FAST=1, MUL_FASTER=1, MULH_FAST=1,
    FAST_BRANCHCMP=1, BRANCH_PREDICTOR=1,
)

CONFIGS = {"min": MIN, "minc": MINC, "mcu": MCU, "mcua": MCUA, "mcub": MCUB, "mcuz": MCUZ, "mcui": MCUI, "mcup": MCUP, "mcux": MCUX, "mcuy": MCUY, "full": FULL}

# GCC -march for each config's binaries (same binaries on every core).
# All but full list zifencei only so GCC finds a multilib (the toolchain has none for
# rv32i_zicsr or rv32imc_zicsr; minc links the rv32i one, mcub the rv32imac one). Those cores don't implement it (EXTENSION_ZIFENCEI=0:
# fence.i traps as illegal). GCC emits no fence.i from C, and zh_bench.py build rejects
# any binary for a core without Zifencei that contains one.
MARCH = {
    "min": "rv32i_zicsr_zifencei",
    "minc": "rv32ic_zicsr_zifencei",
    "mcu": "rv32imc_zicsr_zifencei",
    "mcua": "rv32imac_zicsr_zifencei",
    "mcub": "rv32imac_zicsr_zifencei_zba_zbb_zbkb_zbs",
    "mcuz": "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs",
    "mcui": "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs",
    "mcup": "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs",
    "mcux": "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs",
    "mcuy": "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs",
    "full": "rv32ima_zca_zcb_zcmp_zicsr_zifencei_zba_zbb_zbkb_zbs",
}

# Stock Hazard3 point per config (FAST_BRANCHCMP=1 is the Hazard3 default and
# the RP2350 setting; REDUCED_BYPASS=0 likewise).
STOCK = {name: f"{name}_rb0_fbc1" for name in CONFIGS}


def emit(name, params):
    lines = [
        f"// Generated by gen_configs.py -- do not edit. Config: {name}",
        "",
    ]
    for k in ORDER:
        lines.append(f"localparam {k:<20}= {params[k]};")
    lines.append("localparam W_ADDR              = 32;")
    lines.append("localparam W_DATA              = 32;")
    return "\n".join(lines) + "\n"


def all_variants():
    for base, params in CONFIGS.items():
        for rb in (0, 1):
            for fbc in (0, 1):
                yield f"{base}_rb{rb}_fbc{fbc}", base, dict(
                    params, REDUCED_BYPASS=rb, FAST_BRANCHCMP=fbc)


def main():
    out = os.path.join(HERE, "generated")
    os.makedirs(out, exist_ok=True)
    for vname, base, params in all_variants():
        with open(os.path.join(out, f"cfg_{vname}.vh"), "w") as f:
            f.write(emit(vname, params))
    if "--list" in sys.argv:
        for vname, base, _ in all_variants():
            print(vname, MARCH[base], "stock" if STOCK[base] == vname else "")


if __name__ == "__main__":
    main()
