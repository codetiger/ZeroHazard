// Hazard3 BRANCH_PREDICTOR=1: a 32-bit instruction whose upper halfword is the
// lower halfword of a predicted-taken branch takes the branch's target as its
// next PC. Same root cause as Wren6991/Hazard3#55 (the BTB tags fetch words, not
// instructions). No interrupts, no bus stalls, fixed memory.
//
// The 8 bytes at A-4..A+3 read two ways:
//   from A-4: addi t6, t1, 0x0e1 | bne t1, s1, loop       (the loop body)
//   from A-2: addi t3, t1, 0x18e | andi t4, gp, 0          (the exit path)
// 1. The loop runs the bne at A (taken): the BTB learns A -> loop.
// 2. On iteration 3 the beq jumps to A-2. The addi there is 32 bits and its
//    upper halfword is the bne's lower halfword at A. Correct: addi, andi,
//    c.nop, return 3. Hazard3: after the addi, the PC goes back to loop, and the
//    loop runs until the t5 limit (returns 50).
	.section .text.btbmid, "ax"
	.globl btbmid
	.option push
	.option norvc
	.balign 4
btbmid:
	li   t1, 1          // bne t1, s1 is always taken
	li   t2, 0          // iteration count
	li   t0, 3          // leave through A-2 on this iteration
	li   t5, 50         // limit, in case the core loops
	mv   a1, s1
	li   s1, 0
	.balign 4
loop:
	addi t2, t2, 1
	beq  t2, t0, enter  // iteration 3: go to A-2
	bge  t2, t5, out
	.4byte 0x0e130f93   // A-4: addi t6, t1, 0x0e1 (upper halfword: start of the exit addi)
the_bne:                // A, word-aligned
	bne  t1, s1, loop   // 0xfe9318e3
	.2byte 0x0001       // A+4: c.nop (upper halfword of the andi at A+2)
	.2byte 0x0001       // A+6: c.nop
out:
	mv   a0, t2         // 3 is correct
	mv   s1, a1
	ret
	.option pop
	.set enter, the_bne - 2
