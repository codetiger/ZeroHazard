// Multiply/divide self-test for the ZeroHazard SoC. Compares every M-extension
// instruction against a shift-and-add / restoring-division reference written
// without multiply or divide, over random and edge-case operands, in three code
// shapes: independent, back-to-back dependent, and load-then-use.
#include <stdint.h>
#include "tb_cxxrtl_io.h"

static uint32_t lfsr = 0xace1u;
static uint32_t rnd(void) {
	// xorshift32
	lfsr ^= lfsr << 13; lfsr ^= lfsr >> 17; lfsr ^= lfsr << 5;
	return lfsr;
}

// 32x32 -> 64 unsigned product by shift-and-add.
static void umul64(uint32_t a, uint32_t b, uint32_t *hi, uint32_t *lo) {
	uint32_t h = 0, l = 0, ah = 0, al = a;
	for (int i = 0; i < 32; ++i) {
		if ((b >> i) & 1) {
			uint32_t nl = l + al;
			h += ah + (nl < l);
			l = nl;
		}
		ah = (ah << 1) | (al >> 31);
		al <<= 1;
	}
	*hi = h; *lo = l;
}
static uint32_t neg_hi(uint32_t hi, uint32_t lo) { return ~hi + (lo == 0); }
static uint32_t ref_mul(uint32_t a, uint32_t b)    { uint32_t h, l; umul64(a, b, &h, &l); return l; }
static uint32_t ref_mulhu(uint32_t a, uint32_t b)  { uint32_t h, l; umul64(a, b, &h, &l); return h; }
static uint32_t ref_mulh(uint32_t a, uint32_t b) {
	int na = (int32_t)a < 0, nb = (int32_t)b < 0;
	uint32_t h, l; umul64(na ? -a : a, nb ? -b : b, &h, &l);
	return (na ^ nb) ? neg_hi(h, l) : h;
}
static uint32_t ref_mulhsu(uint32_t a, uint32_t b) {
	int na = (int32_t)a < 0;
	uint32_t h, l; umul64(na ? -a : a, b, &h, &l);
	return na ? neg_hi(h, l) : h;
}
static void udivrem(uint32_t n, uint32_t d, uint32_t *q, uint32_t *r) {
	if (d == 0) { *q = 0xffffffffu; *r = n; return; }
	uint32_t qq = 0, rr = 0;
	for (int i = 31; i >= 0; --i) {
		rr = (rr << 1) | ((n >> i) & 1);
		if (rr >= d) { rr -= d; qq |= 1u << i; }
	}
	*q = qq; *r = rr;
}
static uint32_t ref_divu(uint32_t a, uint32_t b) { uint32_t q, r; udivrem(a, b, &q, &r); return q; }
static uint32_t ref_remu(uint32_t a, uint32_t b) { uint32_t q, r; udivrem(a, b, &q, &r); return r; }
static uint32_t ref_div(uint32_t a, uint32_t b) {
	if (b == 0) return 0xffffffffu;
	if (a == 0x80000000u && b == 0xffffffffu) return a;
	int na = (int32_t)a < 0, nb = (int32_t)b < 0;
	uint32_t q = ref_divu(na ? -a : a, nb ? -b : b);
	return (na ^ nb) ? -q : q;
}
static uint32_t ref_rem(uint32_t a, uint32_t b) {
	if (b == 0) return a;
	if (a == 0x80000000u && b == 0xffffffffu) return 0;
	int na = (int32_t)a < 0, nb = (int32_t)b < 0;
	uint32_t r = ref_remu(na ? -a : a, nb ? -b : b);
	return na ? -r : r;
}

#define HW(op) static uint32_t hw_##op(uint32_t a, uint32_t b) { \
	uint32_t r; __asm__ volatile (#op " %0, %1, %2" : "=r"(r) : "r"(a), "r"(b)); return r; }
HW(mul) HW(mulh) HW(mulhsu) HW(mulhu) HW(div) HW(divu) HW(rem) HW(remu)

typedef uint32_t (*fn)(uint32_t, uint32_t);
static const struct { const char *name; fn hw, ref; } ops[] = {
	{"mul", hw_mul, ref_mul}, {"mulh", hw_mulh, ref_mulh}, {"mulhsu", hw_mulhsu, ref_mulhsu},
	{"mulhu", hw_mulhu, ref_mulhu}, {"div", hw_div, ref_div}, {"divu", hw_divu, ref_divu},
	{"rem", hw_rem, ref_rem}, {"remu", hw_remu, ref_remu},
};
#define NOPS (sizeof(ops) / sizeof(ops[0]))

static uint32_t operand(void) {
	static const uint32_t edge[] = {0, 1, 2, 0x7fffffffu, 0x80000000u, 0xffffffffu, 0xfffffffeu,
	                                0x00010000u, 0x0000ffffu, 0xffff0000u, 0x80000001u, 3};
	uint32_t r = rnd();
	switch (r & 7) {
	case 0: return edge[(r >> 3) % 12];
	case 1: return r >> (r & 31);            // small magnitudes
	case 2: return (uint32_t)-(int32_t)(r >> ((r >> 8) & 31));
	default: return rnd();
	}
}

static int report(const char *what, uint32_t a, uint32_t b, uint32_t got, uint32_t want, int *shown) {
	if (*shown < 6) {
		tb_puts("FAIL "); tb_puts(what); tb_puts("\n a="); tb_put_u32(a);
		tb_puts(" b="); tb_put_u32(b); tb_puts(" got="); tb_put_u32(got);
		tb_puts(" want="); tb_put_u32(want);
		++*shown;
	}
	return 1;
}

volatile uint32_t mem_a[64], mem_b[64];

int main(void) {
	int errs[NOPS] = {0}, chain_errs = 0, load_errs = 0, shown = 0;
	const int N = 4000;
	for (int i = 0; i < N; ++i) {
		uint32_t a = operand(), b = operand();
		for (unsigned k = 0; k < NOPS; ++k) {
			uint32_t g = ops[k].hw(a, b), w = ops[k].ref(a, b);
			if (g != w) errs[k] += report(ops[k].name, a, b, g, w, &shown);
		}
		// Back-to-back dependent sequence in one asm block.
		uint32_t x;
		__asm__ volatile (
			"mul    %0, %1, %2\n\t"
			"mulhu  %0, %0, %2\n\t"
			"mulh   %0, %0, %1\n\t"
			"add    %0, %0, %1\n\t"
			"mulhsu %0, %0, %2\n\t"
			"mul    %0, %0, %0\n\t"
			: "=&r"(x) : "r"(a), "r"(b));
		uint32_t y = ref_mul(a, b);
		y = ref_mulhu(y, b); y = ref_mulh(y, a); y += a; y = ref_mulhsu(y, b); y = ref_mul(y, y);
		if (x != y) chain_errs += report("chain", a, b, x, y, &shown);
		// Load immediately followed by a multiply using the loaded value.
		mem_a[i & 63] = a; mem_b[i & 63] = b;
		volatile uint32_t *pa = &mem_a[i & 63], *pb = &mem_b[i & 63];
		uint32_t z;
		__asm__ volatile (
			"lw     t0, 0(%1)\n\t"
			"lw     t1, 0(%2)\n\t"
			"mulhu  %0, t0, t1\n\t"
			"mul    t0, t0, t1\n\t"
			"xor    %0, %0, t0\n\t"
			: "=&r"(z) : "r"(pa), "r"(pb) : "t0", "t1");
		if (z != (ref_mulhu(a, b) ^ ref_mul(a, b))) load_errs += report("load-use", a, b, z, ref_mulhu(a, b) ^ ref_mul(a, b), &shown);
	}
	int total = chain_errs + load_errs;
	for (unsigned k = 0; k < NOPS; ++k) {
		tb_puts(ops[k].name); tb_puts(" errors "); tb_put_u32(errs[k]);
		total += errs[k];
	}
	tb_puts("chain errors "); tb_put_u32(chain_errs);
	tb_puts("load-use errors "); tb_put_u32(load_errs);
	return total ? 1 : 0;
}
