#include "tb_cxxrtl_io.h"
#include <stdint.h>

// Test intent: a 32-bit instruction whose upper halfword is the lower halfword
// of a predicted-taken 32-bit branch. Needs BRANCH_PREDICTOR=1 and C.
//
// The 8 bytes at A-4 .. A+3 decode two ways:
//   from A-4:  addi t6, t1, 0x0e1   then  bne  t1, s1, loop   (loop body)
//   from A-2:  addi t3, t1, 0x18e   then  andi t4, gp, 0      (exit path)
// The loop runs the bne at A (taken), so the BTB holds A -> loop. On iteration
// `n` the beq jumps to A-2. The addi there must write t3 and fall through.
// With n = 1 the bne has not run yet, so the BTB is empty (control case).

/*EXPECTED-OUTPUT***************************************************************

n = 1: left after 1, t3 ok
n = 3: left after 3, t3 ok

*******************************************************************************/

uint32_t btb_overlap(uint32_t n, uint32_t *t3_out);

asm (
"	.section .text.btb_overlap, \"ax\"\n"
"	.globl btb_overlap\n"
"	.option push\n"
"	.option norvc\n"
"	.balign 4\n"
"btb_overlap:\n"
"	addi sp, sp, -16\n"
"	sw   s1, 0(sp)\n"
"	mv   t0, a0\n"          // leave through A-2 on this iteration
"	li   t1, 1\n"           // bne t1, s1 is always taken
"	li   s1, 0\n"
"	li   t2, 0\n"           // iteration count
"	li   t3, 0\n"
"	li   t5, 50\n"          // limit
"	.balign 4\n"
"btbo_loop:\n"
"	addi t2, t2, 1\n"
"	beq  t2, t0, btbo_enter\n"
"	bge  t2, t5, btbo_out\n"
"	.4byte 0x0e130f93\n"    // A-4: addi t6, t1, 0x0e1
"btbo_bne:\n"               // A (word-aligned)
"	bne  t1, s1, btbo_loop\n"      // 0xfe9318e3
"	.2byte 0x0001\n"        // A+4: c.nop (upper half of the andi at A+2)
"	.2byte 0x0001\n"        // A+6: c.nop
"btbo_out:\n"
"	sw   t3, 0(a1)\n"
"	mv   a0, t2\n"
"	lw   s1, 0(sp)\n"
"	addi sp, sp, 16\n"
"	ret\n"
"	.set btbo_enter, btbo_bne - 2\n"
"	.option pop\n"
);

int main() {
	for (uint32_t n = 1; n <= 3; n += 2) {
		uint32_t t3 = 0;
		uint32_t left = btb_overlap(n, &t3);
		tb_printf("n = %u: left after %u, t3 %s\n", n, left, t3 == 1 + 0x18e ? "ok" : "WRONG");
	}
	return 0;
}
