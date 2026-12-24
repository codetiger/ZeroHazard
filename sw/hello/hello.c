// Smoke test for the ZeroHazard test SoC: UART output, counters, exit code.
// Runs unchanged on Hazard3's own testbench, the Verilator SoC model and the board.
#include <stdint.h>
#include "tb_cxxrtl_io.h"

static inline uint32_t rd_mcycle(void)   { uint32_t x; asm volatile ("csrr %0, mcycle"   : "=r"(x)); return x; }
static inline uint32_t rd_minstret(void) { uint32_t x; asm volatile ("csrr %0, minstret" : "=r"(x)); return x; }

// A small fixed workload, so the cycle counts can be compared exactly.
static uint32_t work(void) {
	volatile uint32_t buf[64];
	uint32_t acc = 0x12345678u;
	for (int i = 0; i < 64; ++i)
		buf[i] = acc = acc * 1103515245u + 12345u;
	for (int r = 0; r < 8; ++r)
		for (int i = 0; i < 64; ++i)
			acc ^= (buf[i] >> (r & 7)) + (uint32_t)i;
	return acc;
}

int main(void) {
	tb_puts("Hello from ZeroHazard SoC\n");
	uint32_t c0 = rd_mcycle(), i0 = rd_minstret();
	uint32_t r = work();
	uint32_t c1 = rd_mcycle(), i1 = rd_minstret();
	tb_puts("result  "); tb_put_u32(r);
	tb_puts("mcycle  "); tb_put_u32(c1 - c0);
	tb_puts("minstret"); tb_put_u32(i1 - i0);
	return r == 0x566c085bu ? 0 : 1;   // expected value from an independent Python model
}
