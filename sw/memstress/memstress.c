// RAM stress test for the ZeroHazard SoC: finds spurious or misdirected RAM writes.
//
// A 32 KiB buffer holds f(index) in every word. Each test pattern runs an exact
// back-to-back instruction sequence (inline asm) on random addresses, and every store
// writes back the value already there. So in a correct SoC the buffer never changes:
//   - a load that returns anything but f(index) counts as a load error;
//   - a word that no longer holds f(index) in the scan after each pattern counts as a
//     spurious write (the store went to the wrong address or wrote at the wrong time).
// The first few errors are printed with the addresses involved.
//
// Exit code: 0 if no errors, otherwise the total error count (capped).
#include <stdint.h>
#include "tb_cxxrtl_io.h"

#define NW 8192                      // 32 KiB buffer
#ifndef ITERS
#define ITERS 100000                 // per pattern per round
#endif
#ifndef ROUNDS
#define ROUNDS 2
#endif

// The buffer goes after the code, 4 KiB aligned; main() checks it ends at least 4 KiB
// below the stack top. (It used to sit at a fixed 0x80004000, which assumed code under
// 16 KiB: the rv32i build is bigger, and overwrote itself.) Every word spans all 32
// one-bit-wide RAM blocks, so where the buffer sits doesn't change what is tested.
static uint32_t bufmem[NW] __attribute__((aligned(4096)));
#define buf ((volatile uint32_t *)bufmem)
extern char __stack_top[];
static uint32_t seed;
static uint32_t rs = 0x1234567u;

static inline uint32_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 17; rs ^= rs << 5; return rs; }
static inline uint32_t f(uint32_t i) { return (i * 0x9e3779b1u) ^ seed; }

// Minimal output (newlib printf would take most of the RAM).
static void puts_(const char *x) { while (*x) tb_putc(*x++); }
static void hex(uint32_t v) { for (int i = 28; i >= 0; i -= 4) tb_putc("0123456789abcdef"[(v >> i) & 15]); }
static void kv(const char *k, uint32_t v) { puts_(k); hex(v); }

#ifndef NPRINT
#define NPRINT 12
#endif
#ifndef PATMASK
#define PATMASK 0xffffffffu
#endif
static uint32_t nerr_total;
static int nprint;
static uint32_t last_sv;             // value stored by the pattern's first store

static void report(const char *what, int pat, uint32_t idx, uint32_t got, uint32_t a, uint32_t b) {
	++nerr_total;
	if (nprint++ < NPRINT)
	{
		puts_("ERR "); puts_(what); kv(" pat=", pat); kv(" word=", (uint32_t)&buf[idx]); kv(" got=", got);
		kv(" exp=", f(idx)); kv(" xor=", got ^ f(idx)); kv(" A=", (uint32_t)&buf[a]); kv(" B=", (uint32_t)&buf[b]);
		kv(" sv=", last_sv); puts_("\n");
	}
}

// Patterns. A, B and C are word indices; every store writes f(index) back.
#define P_SW_LW      0   // sw A ; lw B
#define P_SW_SW      1   // sw A ; sw B
#define P_LW_SW      2   // lw A ; sw B
#define P_SW_LW_LW   3   // sw A ; lw B ; lw C
#define P_SB_LW      4   // sb A ; lw B
#define P_SH_LW      5   // sh A ; lw B
#define P_SW_NOP_LW  6   // sw A ; nop ; lw B
#define P_LW_LW      7   // lw A ; lw B
#define P_SW_LW_1BIT 8   // sw A ; lw A^(1<<k)  (one address bit differs)
#define P_SW_LW_SAME 9   // sw A ; lw A         (write-buffer forwarding)
#define P_SW_SW_LW   10  // sw A ; sw B ; lw C
// Chosen store data (A is restored to f(A) right after, with gaps around the restore):
#define P_SV_ZERO    11  // sw 0 -> A ; lw B
#define P_SV_ONES    12  // sw ~0 -> A ; lw B
#define P_SV_INV     13  // sw ~f(B) -> A ; lw B
#define NPAT 14
static const char *const pname[NPAT] = {
	"sw;lw", "sw;sw", "lw;sw", "sw;lw;lw", "sb;lw", "sh;lw", "sw;nop;lw", "lw;lw",
	"sw;lw(1bit)", "sw;lw(same)", "sw;sw;lw", "sw0;lw", "sw1;lw", "sw~B;lw"};
static uint32_t perr[NPAT], pspur[NPAT];

static void fill(void) {
	for (uint32_t i = 0; i < NW; ++i) buf[i] = f(i);
}

static uint32_t scan(int pat) {
	uint32_t n = 0;
	for (uint32_t i = 0; i < NW; ++i) {
		uint32_t v = buf[i];
		if (v != f(i)) {
			report("spurious", pat, i, v, i, i);
			buf[i] = f(i);
			++n;
		}
	}
	return n;
}

static void run_pattern(int pat) {
	for (uint32_t it = 0; it < ITERS; ++it) {
		uint32_t r = rnd();
		uint32_t a = r & (NW - 1), b = (r >> 13) & (NW - 1), c = rnd() & (NW - 1);
		volatile uint32_t *pa = &buf[a], *pb = &buf[b], *pc = &buf[c];
		uint32_t va = f(a), vb = f(b);
		uint32_t t0 = 0, t1 = 0;
		last_sv = va;
		switch (pat) {
		case P_SW_LW:
			__asm__ volatile("sw %2,0(%3)\n\tlw %0,0(%4)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa), "r"(pb) : "memory");
			if (t0 != vb) report("load", pat, b, t0, a, b);
			break;
		case P_SW_SW:
			__asm__ volatile("sw %2,0(%3)\n\tsw %4,0(%5)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa), "r"(vb), "r"(pb) : "memory");
			break;
		case P_LW_SW:
			__asm__ volatile("lw %0,0(%3)\n\tsw %2,0(%4)" : "=&r"(t0), "=&r"(t1) : "r"(vb), "r"(pa), "r"(pb) : "memory");
			if (t0 != va) report("load", pat, a, t0, a, b);
			break;
		case P_SW_LW_LW:
			__asm__ volatile("sw %2,0(%3)\n\tlw %0,0(%4)\n\tlw %1,0(%5)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa), "r"(pb), "r"(pc) : "memory");
			if (t0 != vb) report("load", pat, b, t0, a, b);
			if (t1 != f(c)) report("load", pat, c, t1, a, c);
			break;
		case P_SB_LW: {
			uint32_t k = r >> 30;          // byte lane
			volatile uint8_t *p8 = (volatile uint8_t *)pa + k;
			uint32_t v8 = (va >> (8 * k)) & 0xff;
			__asm__ volatile("sb %2,0(%3)\n\tlw %0,0(%4)" : "=&r"(t0), "=&r"(t1) : "r"(v8), "r"(p8), "r"(pb) : "memory");
			if (t0 != vb) report("load", pat, b, t0, a, b);
			break;
		}
		case P_SH_LW: {
			uint32_t k = (r >> 31) * 2;    // halfword
			volatile uint8_t *p16 = (volatile uint8_t *)pa + k;
			uint32_t v16 = (va >> (8 * k)) & 0xffff;
			__asm__ volatile("sh %2,0(%3)\n\tlw %0,0(%4)" : "=&r"(t0), "=&r"(t1) : "r"(v16), "r"(p16), "r"(pb) : "memory");
			if (t0 != vb) report("load", pat, b, t0, a, b);
			break;
		}
		case P_SW_NOP_LW:
			__asm__ volatile("sw %2,0(%3)\n\tnop\n\tlw %0,0(%4)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa), "r"(pb) : "memory");
			if (t0 != vb) report("load", pat, b, t0, a, b);
			break;
		case P_LW_LW:
			__asm__ volatile("lw %0,0(%2)\n\tlw %1,0(%3)" : "=&r"(t0), "=&r"(t1) : "r"(pa), "r"(pb) : "memory");
			if (t0 != va) report("load", pat, a, t0, a, b);
			if (t1 != vb) report("load", pat, b, t1, a, b);
			break;
		case P_SW_LW_1BIT: {
			uint32_t bb = a ^ (1u << ((r >> 27) % 13));
			volatile uint32_t *pbb = &buf[bb];
			__asm__ volatile("sw %2,0(%3)\n\tlw %0,0(%4)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa), "r"(pbb) : "memory");
			if (t0 != f(bb)) report("load", pat, bb, t0, a, bb);
			break;
		}
		case P_SW_LW_SAME:
			__asm__ volatile("sw %2,0(%3)\n\tlw %0,0(%3)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa) : "memory");
			if (t0 != va) report("load", pat, a, t0, a, a);
			break;
		case P_SW_SW_LW:
			__asm__ volatile("sw %2,0(%3)\n\tsw %4,0(%5)\n\tlw %0,0(%6)" : "=&r"(t0), "=&r"(t1) : "r"(va), "r"(pa), "r"(vb), "r"(pb), "r"(pc) : "memory");
			if (t0 != f(c)) report("load", pat, c, t0, b, c);
			break;
		case P_SV_ZERO: case P_SV_ONES: case P_SV_INV: {
			uint32_t sv = pat == P_SV_ZERO ? 0 : pat == P_SV_ONES ? ~0u : ~vb;
			last_sv = sv;
			__asm__ volatile("sw %2,0(%3)\n\tlw %0,0(%4)\n\tnop\n\tnop\n\tsw %5,0(%3)\n\tnop\n\tnop"
			                 : "=&r"(t0), "=&r"(t1) : "r"(sv), "r"(pa), "r"(pb), "r"(va) : "memory");
			if (a != b && t0 != vb) report("load", pat, b, t0, a, b);
			break;
		}
		}
	}
}

int main(void) {
	if ((uintptr_t)(bufmem + NW) > (uintptr_t)__stack_top - 4096u) {
		kv("memstress: buffer end ", (uint32_t)(uintptr_t)(bufmem + NW)); puts_(" too close to the stack\n");
		return 254;
	}
	kv("memstress buf=", (uint32_t)buf); kv(" words=", NW); kv(" iters=", ITERS); kv(" rounds=", ROUNDS); puts_("\n");
	for (int round = 0; round < ROUNDS; ++round) {
		seed = 0x5a5a0000u ^ (round * 0x01000193u);
		fill();
		for (int p = 0; p < NPAT; ++p) {
			if (!((PATMASK >> p) & 1)) continue;
			uint32_t before = nerr_total;
			run_pattern(p);
			uint32_t le = nerr_total - before;
			uint32_t se = scan(p);
			perr[p] += le;
			pspur[p] += se;
		}
	}
	for (int p = 0; p < NPAT; ++p)
	{
		puts_(pname[p]); kv(" load_err=", perr[p]); kv(" spurious=", pspur[p]); puts_("\n");
	}
	kv("TOTAL ", nerr_total); puts_("\n");
	tb_exit(nerr_total > 255 ? 255 : nerr_total);
	return 0;
}
