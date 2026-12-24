// riscv-arch-test model header for the ZeroHazard test SoC (flow/zh_archtest.py).
// Based on Hazard3's riscof plugin (test/sim/riscv-compliance/.../hazard3/env), with one
// change: at the end the test prints its own signature, one word per line via the IO
// block's print_u32 register (0xc0000004, "%08x\n"), then writes 0 to exit (0xc0000008).
// So the same binary reports its signature on the Verilator model and on the board, with
// no memory dump from the testbench. Base RV32I instructions only.
#ifndef _COMPLIANCE_MODEL_H
#define _COMPLIANCE_MODEL_H
#if XLEN == 64
  #define ALIGNMENT 3
#else
  #define ALIGNMENT 2
#endif

#define RVMODEL_DATA_SECTION \
        .align 8; .global begin_regstate; begin_regstate:               \
        .word 128;                                                      \
        .align 8; .global end_regstate; end_regstate:                   \
        .word 4;

#define RVMODEL_HALT              ;\
__test_exit:                      ;\
  la   t0, begin_signature        ;\
  la   t1, end_signature          ;\
  lui  t2, 0xc0000000 >> 12       ;\
1:                                ;\
  bgeu t0, t1, 2f                 ;\
  lw   t3, 0(t0)                  ;\
  sw   t3, 4(t2)                  ;\
  addi t0, t0, 4                  ;\
  j    1b                         ;\
2:                                ;\
  sw   zero, 8(t2)                ;\
3:                                ;\
  j    3b                         ;

#define RVMODEL_BOOT \
.pushsection .text.init         ;\
  j __default_trap_handler      ;\
.p2align 6                      ;\
.option push                    ;\
.option arch, +zicsr            ;\
  csrw mstatus, zero            ;\
.option pop                     ;\
  j _start                      ;\
.global __default_trap_handler  ;\
__default_trap_handler:         ;\
lui a0, 0xc0000000 >> 12        ;\
li a1, -1                       ;\
sw a1, 8(a0)                    ;\
1:                              ;\
  j 1b                          ;\
.popsection                     ;\
.p2align 12                     ;\
.global _start                  ;\
_start:                         ;\

#define RVMODEL_DATA_BEGIN                                              \
  RVMODEL_DATA_SECTION                                                  \
  .pushsection .test_signature, "a" ;                                   \
  .align ALIGNMENT;                                                     \
  .global begin_signature; begin_signature:

#define RVMODEL_DATA_END                                                \
  .global end_signature; end_signature: ;                               \
  .popsection

#define RVMODEL_IO_INIT
#define RVMODEL_IO_WRITE_STR(_R, _STR)
#define RVMODEL_IO_CHECK()
#define RVMODEL_IO_ASSERT_GPR_EQ(_S, _R, _I)
#define RVMODEL_IO_ASSERT_SFPR_EQ(_F, _R, _I)
#define RVMODEL_IO_ASSERT_DFPR_EQ(_D, _R, _I)
#define RVMODEL_SET_MSW_INT
#define RVMODEL_CLEAR_MSW_INT
#define RVMODEL_CLEAR_MTIMER_INT
#define RVMODEL_CLEAR_MEXT_INT

#endif // _COMPLIANCE_MODEL_H
