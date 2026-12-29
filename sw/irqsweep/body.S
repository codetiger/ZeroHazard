// The interrupted code and the trap handler of irqsweep.c.
#define MTIME    0x100
#define MTIMECMP 0x108
#define SET_SOFT 0x010
#define CLR_SOFT 0x014
#define SET_IRQ  0x020
#define CLR_IRQ  0x030
// Hazard3's interrupt controller, tested with -DZH_XH3IRQ. Bits 31:16 of the first three are data for the lines
// (four, for priorities) chosen by the low bits.
#define meiea    0xbe0
#define meifa    0xbe2
#define meipra   0xbe3
#define meinext  0xbe4

.option norelax
.section .text.irqsweep, "ax"

// void body(uint32_t *regs_out, uint32_t *data)
// Sets every register it uses from constants, runs the code between body_start and body_end, and stores
// the registers. sp stays valid throughout, for the handler.
.global body
.balign 4
body:
	addi sp, sp, -64
	sw ra, 0(sp)
	sw s0, 4(sp)
	sw s1, 8(sp)
	sw s2, 12(sp)
	sw s3, 16(sp)
	sw s4, 20(sp)
	sw s5, 24(sp)
	sw s6, 28(sp)
	sw s7, 32(sp)
	sw s8, 36(sp)
	sw s9, 40(sp)
	sw s10, 44(sp)
	sw s11, 48(sp)
	sw a0, 52(sp)
	mv s0, a1
	li s1, 0x12345678
	li s2, 0x9abcdef1
	li s3, 7
	li s4, 0
	li s5, 0
	li s6, 0
	li s7, 0
	li s8, 0
	li s9, 0
	li s10, 0
	li s11, 0
	li a2, 0
	li a3, 0
	li a4, 0
	li a5, 0
	li a6, 0
	li a7, 0
	csrw mscratch, zero
.global body_start
body_start:
	// load, use at once, store the result, load it back
	lw a2, 0(s0)
	add a2, a2, s1
	sw a2, 4(s0)
	lw a3, 4(s0)
	addi a3, a3, 1
	sh a3, 8(s0)
	lhu a4, 8(s0)
	sb a4, 11(s0)
	lb a5, 11(s0)
	xor s4, a5, a3
	// backward branches: guessed taken, three times right and once wrong
	li a6, 4
1:	add s5, s5, a6
	lw a7, 0(s0)
	add s5, s5, a7
	addi a6, a6, -1
	bnez a6, 1b
	// forward branches, not taken and taken, and one that depends on a load
	beq s1, s2, 2f
	addi s6, s6, 3
2:	bne s1, s2, 3f
	addi s6, s6, 100
3:	lw a7, 4(s0)
	beq a7, a2, 4f
	addi s6, s6, 1000
4:	addi s6, s6, 5
	// call, return, call through a register, and a call from a call
	jal leaf
	la a7, leaf
	jalr a7
	jal outer
	j 5f
	addi s7, s7, 1000
5:
#ifdef __riscv_mul
	// multiply and divide: with fresh operands, one after another, right after a load, as a jump target
	mul s8, s1, s2
	mulhu a7, s8, s2
	add s8, s8, a7
	lw a7, 0(s0)
	mulhsu a7, a7, s1
	div a5, s2, s3
	add s8, s8, a5
	rem a5, s2, s3
	j 6f
	mul s8, s8, zero
6:	mulh a5, a5, s2
	xor s8, s8, a5
	divu a5, s8, s4
	remu a4, s8, zero
	add s8, a5, a4
	sw s8, 12(s0)
#endif
	// CSR instructions, with and without operands from the instruction ahead
	csrrw a7, mscratch, s5
	addi a7, a7, 9
	csrrs s9, mscratch, a7
	csrrci a7, mscratch, 3
	csrr a5, mscratch
	add s9, s9, a5
	// a critical section: no interrupt from crit_start to crit_end
	csrrci zero, mstatus, 8
.global crit_start
crit_start:
	lw a7, 16(s0)
	addi a7, a7, 1
	sw a7, 16(s0)
	nop
.global crit_end
crit_end:
	csrrsi zero, mstatus, 8
	// exceptions; the handler returns to the next instruction
	ecall
	addi s10, s10, 1
	.word 0xffffffff
	addi s10, s10, 2
	ebreak
	lw a7, 1(s0)
	add s10, s10, a7
	sw s10, 2(s0)
	lw a7, 20(s0)
	ecall
	beqz zero, 7f
	addi s11, s11, 1000
7:	addi s11, s11, 1
#ifdef __riscv_compressed
	// the same around a 32-bit instruction that isn't word-aligned
	.balign 4
	c.addi s11, 1
	.option push
	.option norvc
	lw a7, 0(s0)
	add s11, s11, a7
	beq a7, a7, 8f
	add s11, s11, a7
	.option pop
	c.nop
8:	.option push
	.option norvc
	addi s11, s11, 7
	jal leaf
	.option pop
	c.ebreak
	c.addi s11, 2
#endif
#ifdef __riscv_atomic
	// atomics: each must take effect exactly once, whatever interrupts it. Operands from the instruction
	// ahead and from a load, the result used at once, back to back, and a misaligned one (exception).
	addi a5, s0, 28
	lw a4, 0(s0)
	amoadd.w a7, a4, (a5)
	add s11, s11, a7
	amoadd.w a7, s11, (a5)
	amoxor.w a4, a7, (a5)
	add s11, s11, a4
	amoswap.w a4, s11, (a5)
	amomax.w a7, a4, (a5)
	sw a7, 4(s0)
	amoand.w a7, s1, (a5)
	mul a4, a7, s1
	amoor.w a4, a4, (a5)
	add s11, s11, a4
	addi a7, s0, 1
	amoadd.w a4, s1, (a7)
	// an interrupt between the two clears the reservation, so repeat until it works
9:	lr.w a7, (a5)
	addi a7, a7, 5
	sc.w a4, a7, (a5)
	bnez a4, 9b
	// this one has no reservation and always fails
	sc.w a4, a7, (a5)
	add s11, s11, a4
	lw a4, 28(s0)
	add s11, s11, a4
#endif
#ifdef __riscv_zbb
	// bit manipulation: operands from a load and from the instruction ahead, the result as an address
	lw a4, 0(s0)
	sh1add a4, a4, s11
	clz a7, a4
	add s11, s11, a7
	rori a7, s11, 7
	maxu a4, a7, a4
	brev8 a4, a4
	bset a7, x0, a7
	xnor s11, a4, a7
	andi a7, s1, 1
	sh2add a7, a7, s0
	lw a4, 0(a7)
	pack s11, a4, s11
#endif
#ifdef __riscv_zcb
	lw a4, 0(s0)
	c.sb a4, 1(s0)
	c.lbu a5, 1(s0)
	c.not a5
	c.sh a5, 2(s0)
	c.lh a4, 2(s0)
	c.lhu a5, 2(s0)
	c.mul a5, a4
	c.zext.b a4
	c.sext.b a5
	c.zext.h a5
	c.sext.h a4
	add s11, s11, a4
	add s11, s11, a5
#endif
#ifdef __riscv_zcmp
	// push, pop and return: an interrupt may restart an instruction, but its effect must be the same. The
	// functions are inside the checked range, so that the instruction count is checked in them too.
	jal zc_all
	add s11, s11, s1
	jal zc_ra
	li a0, 5
	jal zc_zero
	add s11, s11, a0
	la a7, zc_mid
	jalr a7
	jal zc_branch
	// double moves, operands from the instructions ahead, results used at once
	addi a0, s11, 3
	lw a1, 0(s0)
	cm.mvsa01 s3, s4
	add s11, s11, s4
	xor s3, s3, s11
	mv s6, s11
	cm.mva01s s3, s6
	add s11, a0, a1
	cm.mvsa01 s5, s6
	cm.mva01s s6, s5
	add s11, s11, a0
	j zc_end
zc_all:
	// store data from the instruction ahead; everything saved is overwritten, then loaded back
	addi s1, s1, 1
	cm.push {ra, s0-s11}, -112
	li s1, 1
	li s2, 2
	li s5, 5
	li s10, 10
	li s11, 11
	lw a4, 108(sp) // s11
	sw a4, 4(s0)
	cm.popret {ra, s0-s11}, 112
zc_ra:	// ra is loaded right before the return
	cm.push {ra}, -16
	cm.popret {ra}, 16
	addi s11, s11, 1000
	.balign 4
	c.nop
zc_zero:
	cm.push {ra, s0-s2}, -32
	mul s2, s1, s2
	cm.popretz {ra, s0-s2}, 32
	.balign 4
zc_mid:	// pop without return: the last register and sp used at once. Then the return, not word-aligned
	cm.push {ra, s0-s1}, -48
	li s1, 0
	cm.pop {ra, s0-s1}, 48
	add s11, s11, s1
	cm.push {ra, s0}, -16
	lw a4, 12(sp) // s0
	cm.popret {ra, s0}, 16
	c.addi s11, 1
zc_branch: // the return behind branches not taken and taken, and after a call
	cm.push {ra, s0-s3}, -32
	beq s1, zero, 1f
	jal zc_ra
	lw a4, 0(s0)
	beqz zero, 1f
	cm.popret {ra, s0-s3}, 32
1:	bne a4, a4, 1b
	cm.popret {ra, s0-s3}, 32
zc_end:
#endif
#ifdef ZH_XH3IRQ
	// Interrupts 0 to 3 at priorities 1 to 4. A forced one is taken before the next instruction, whatever that
	// is: the handler mixes its number and return address into exc_hash.
	li a5, 0x43210000
	csrw meipra, a5
	li a5, 0x000f0000
	csrw meiea, a5
	li a6, 0x00010000
	li a7, 0x00050000
	csrs meifa, a7          // two: 2, then 0
	lw a4, 0(s0)
	csrs meifa, a6
	sw a4, 28(s0)
	csrs meifa, a6
	mul a4, s1, a4
	csrs meifa, a6
	divu a4, s2, s3
	csrs meifa, a6
	beqz zero, 1f
	addi s11, s11, 100
1:	csrs meifa, a6
	jal leaf
	csrs meifa, a6
	amoadd.w a4, s3, (s0)
	csrs meifa, a6
	cm.push {ra, s0-s1}, -16
	csrs meifa, a6
	cm.pop {ra, s0-s1}, 16
	csrs meifa, a6
	csrr a4, meinext        // none left
	add s11, s11, a4
	// Read by software with interrupts off: the choice must be up to date straight after each change.
	csrci mstatus, 8
	li a7, 0x000b0000       // 0, 1 and 3
	csrs meifa, a7
	csrr a4, meinext        // 3, and clears it
	slli s11, s11, 1
	add s11, s11, a4
	csrr a4, meinext        // 1
	slli s11, s11, 1
	add s11, s11, a4
	csrs meifa, a7          // 0, 1 and 3 again
	li a5, 0x10550000       // now 0 and 1 share priority 5, and 3 has 1
	csrw meipra, a5
	csrr a4, meinext        // 0
	slli s11, s11, 1
	add s11, s11, a4
	li a5, 0x00010000
	csrc meiea, a5
	csrr a4, meinext        // 1
	slli s11, s11, 1
	add s11, s11, a4
	csrr a4, meinext        // 3
	slli s11, s11, 1
	add s11, s11, a4
	// An input line. The nops allow for registered inputs (IRQ_INPUT_BYPASS = 0)
	lui a5, 0xc0000
	li a4, 4
	sw a4, SET_IRQ(a5)
	lw a4, SET_IRQ(a5)
	nop
	csrr a4, meinext        // 2
	slli s11, s11, 1
	add s11, s11, a4
	li a4, 4
	sw a4, CLR_IRQ(a5)
	lw a4, SET_IRQ(a5)
	nop
	csrr a4, meinext        // none
	slli s11, s11, 1
	add s11, s11, a4
	li a4, 0
	csrsi mstatus, 8
#endif
	fence
	// store data and address from the instructions just ahead
	addi a5, s0, 24
	xor a4, s4, s5
	sw a4, 0(a5)
	lw a4, 24(s0)
	add s11, s11, a4
.global body_end
body_end:
	lw a0, 52(sp)
	sw s4, 0(a0)
	sw s5, 4(a0)
	sw s6, 8(a0)
	sw s7, 12(a0)
	sw s8, 16(a0)
	sw s9, 20(a0)
	sw s10, 24(a0)
	sw s11, 28(a0)
	sw a2, 32(a0)
	sw a3, 36(a0)
	sw a4, 40(a0)
	sw a5, 44(a0)
	sw a6, 48(a0)
	sw a7, 52(a0)
	sw s1, 56(a0)
	sw s2, 60(a0)
	csrr a2, mscratch
	sw a2, 64(a0)
	lw ra, 0(sp)
	lw s0, 4(sp)
	lw s1, 8(sp)
	lw s2, 12(sp)
	lw s3, 16(sp)
	lw s4, 20(sp)
	lw s5, 24(sp)
	lw s6, 28(sp)
	lw s7, 32(sp)
	lw s8, 36(sp)
	lw s9, 40(sp)
	lw s10, 44(sp)
	lw s11, 48(sp)
	addi sp, sp, 64
	ret

leaf:
	addi s7, s7, 1
	ret
outer:
	addi sp, sp, -16
	sw ra, 0(sp)
	jal leaf
	lw ra, 0(sp)
	addi sp, sp, 16
	ret

// Interrupts: log the return address and the response time, then stop the timer or set it again.
// Exceptions: mix cause and address into exc_hash and skip the instruction.
.global irq_handler
.balign 4
irq_handler:
	addi sp, sp, -32
	sw t0, 0(sp)
	lui t0, 0xc0000
	sw t1, 4(sp)
	lw t1, MTIME(t0)
	sw t2, 8(sp)
	sw t3, 12(sp)
	csrr t2, mcause
	bgez t2, exception
	andi t2, t2, 15
	addi t2, t2, -7
	bnez t2, soft
	lw t3, MTIMECMP(t0)
	sub t3, t1, t3
	la t2, irq_log
	sw t3, 0(t2)            // response time
	csrr t3, mepc
	sw t3, 4(t2)
	lw t3, 8(t2)            // interrupts so far
	addi t3, t3, 1
	sw t3, 8(t2)
	lw t3, 16(t2)           // period; 0: stop
	beqz t3, 1f
	add t3, t3, t1
	j 2f
1:	li t3, -1
2:	sw t3, MTIMECMP(t0)
	lw t3, 20(t2)           // also raise a software interrupt?
	sw t3, SET_SOFT(t0)
	lw t3, SET_SOFT(t0)     // the write is done
	j restore
soft:
#ifdef ZH_XH3IRQ
	addi t2, t2, -4
	beqz t2, external
#endif
	li t3, 1
	sw t3, CLR_SOFT(t0)
	lw t3, SET_SOFT(t0)
	la t2, irq_log
	csrr t3, mepc
	sw t3, 24(t2)
	lw t3, 12(t2)
	addi t3, t3, 1
	sw t3, 12(t2)
	j restore
#ifdef ZH_XH3IRQ
external:
	csrrsi t3, meinext, 1
	la t1, exc_hash
	lw t2, 0(t1)
	slli t0, t2, 5
	add t2, t2, t0
	add t2, t2, t3
	csrr t3, mepc
	xor t2, t2, t3
	sw t2, 0(t1)
	j restore
#endif
exception:
	la t1, exc_hash
	lw t3, 0(t1)
	slli t0, t3, 5
	add t3, t3, t0
	add t3, t3, t2
	csrr t2, mepc
	xor t3, t3, t2
	sw t3, 0(t1)
	lhu t1, 0(t2)
	andi t1, t1, 3
	addi t2, t2, 2
	addi t1, t1, -3
	bnez t1, 3f
	addi t2, t2, 2
3:	csrw mepc, t2
restore:
	lw t0, 0(sp)
	lw t1, 4(sp)
	lw t2, 8(sp)
	lw t3, 12(sp)
	addi sp, sp, 32
	mret
