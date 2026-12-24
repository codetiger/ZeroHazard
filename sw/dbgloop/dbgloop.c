// Target for flow/zh_debug.py: spins forever incrementing a0.
// dbg_loop is the address of the addi; the jump follows it.
#include "tb_cxxrtl_io.h"

int main(void) {
	tb_puts("dbgloop running\n");
	asm volatile (
		".global dbg_loop\n"
		"li a0, 0\n"
		"dbg_loop:\n"
		"addi a0, a0, 1\n"
		"j dbg_loop\n"
		::: "a0");
	return 0;
}
