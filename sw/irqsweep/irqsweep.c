// Interrupt sweep for the ZeroHazard SoC: a timer interrupt on every cycle of a mixed piece of code.
//
// body.S runs loads, stores, branches, calls, returns, multiplies, divides, CSR instructions, a critical
// section, exceptions and, where there are any, atomics and Hazard3's own interrupts (-DZH_XH3IRQ). It is run once undisturbed, then again and again with the timer set one cycle
// later each time. Whatever the cycle, nothing the code can see may change:
//   - the same registers and memory at the end, and the same exceptions at the same addresses;
//   - the same number of instructions retired, plus the handler's;
//   - no interrupt inside the critical section.
// Three rounds: one interrupt; one that raises a second, pending when the handler returns; and
// interrupts that keep coming at a fixed period.
//
// It prints the number of different return addresses, the range of response times (from the timer's
// match to the handler's first look at the clock) and a digest of both over all runs, which must be the
// same in simulation and on the board. Exit code: number of errors (capped).
#include <stdint.h>
#include "tb_cxxrtl_io.h"

#define IO(a) (*(volatile uint32_t *)(0xc0000000u + (a)))
#define MTIME IO(0x100)
#define MTIMECMP IO(0x108)
#define MTIMECMPH IO(0x10c)
#define NREG 17
#define NDATA 8
#define TIMER_INSNS 36           // instructions in the handler (body.S), timer interrupt
#ifdef ZH_XH3IRQ
#define SOFT_INSNS 31            // and software interrupt
#define MIE_EXT (1u << 11)
#else
#define SOFT_INSNS 29
#define MIE_EXT 0
#endif
#define LRSC_INSNS 4             // in the lr/sc loop in body.S

void body(uint32_t *regs, uint32_t *data);
void irq_handler(void);
extern char body_start[], body_end[], crit_start[], crit_end[];
volatile struct { uint32_t latency, mepc, count, soft_count, period, soft, soft_mepc; } irq_log;
volatile uint32_t exc_hash;

struct result { uint32_t regs[NREG], data[NDATA], exc, instret, cycles; };
static uint32_t data[NDATA];
static uint8_t seen[1024];
static uint32_t errors;

static void puts_(const char *x) { while (*x) tb_putc(*x++); }
static void kv(const char *k, uint32_t v)
{
	puts_(k);
	for (int i = 28; i >= 0; i -= 4) tb_putc("0123456789abcdef"[(v >> i) & 15]);
}

// Timer interrupt `delay` cycles from now, or none if delay is negative.
static void __attribute__((noinline)) run(struct result *r, int delay)
{
	for (int i = 0; i < NDATA; ++i) data[i] = 0x01020304u * (i + 1);
	exc_hash = 0;
	irq_log.count = irq_log.soft_count = 0;
	uint32_t i0, i1, c0, c1;
	uint32_t *regs = r->regs;
	MTIMECMP = delay < 0 ? -1u : MTIME + delay;
	asm volatile ("csrr %0, minstret\n csrr %1, mcycle" : "=r"(i0), "=r"(c0));
	body(regs, data);
	asm volatile ("csrr %0, minstret\n csrr %1, mcycle" : "=r"(i1), "=r"(c1));
	MTIMECMP = -1u;
	(void)MTIMECMP;
	asm volatile ("nop\n nop\n nop\n nop");
	for (int i = 0; i < NDATA; ++i) r->data[i] = data[i];
	r->exc = exc_hash;
	r->instret = i1 - i0;
	r->cycles = c1 - c0;
}

static void err(const char *what, int round, int n, uint32_t got, uint32_t want)
{
	if (errors++ < 10) { puts_("ERR "); puts_(what); kv(" round=", round); kv(" n=", n); kv(" mepc=", irq_log.mepc); kv(" got=", got); kv(" want=", want); puts_("\n"); }
}

int main(void)
{
	static struct result ref, r;
	MTIMECMPH = 0;
	MTIMECMP = -1u;
	asm volatile ("csrw mtvec, %0\n csrw mcountinhibit, zero" :: "r"(irq_handler));
	asm volatile ("csrw mie, %0\n csrsi mstatus, 8" :: "r"((1u << 7) | (1u << 3) | MIE_EXT));
	run(&ref, -1);
	run(&ref, -1);
	kv("cycles ", ref.cycles); kv(" instret ", ref.instret); kv(" exceptions ", ref.exc); puts_("\n");
	kv("result ", ref.regs[7]); puts_("\n");
	for (int round = 0; round < 3; ++round)
	{
		uint32_t taken = 0, pcs = 0, lo = -1u, hi = 0, digest = 0;
		int runs = round == 2 ? 300 : ref.cycles + 60;
		irq_log.soft = round == 1;
		for (int i = 0; i < (int)sizeof(seen); ++i) seen[i] = 0;
		for (int n = 0; n < runs; ++n)
		{
			irq_log.period = round == 2 ? 120 + n : 0;
			run(&r, n);
			for (int i = 0; i < NREG; ++i) if (r.regs[i] != ref.regs[i]) err("register", round, n, r.regs[i], ref.regs[i]);
			for (int i = 0; i < NDATA; ++i) if (r.data[i] != ref.data[i]) err("memory", round, n, r.data[i], ref.data[i]);
			if (r.exc != ref.exc) err("exceptions", round, n, r.exc, ref.exc);
			uint32_t count = irq_log.count, pc = irq_log.mepc, extra = r.instret - ref.instret;
			if (round == 1 && irq_log.soft_count != count) err("second interrupt", round, n, irq_log.soft_count, count);
			if (!count) continue;
			taken += count;
			// Interrupts before or after the counters were read add nothing to the count.
			if (pc >= (uint32_t)body_start && pc < (uint32_t)body_end)
			{
				if (round < 2)
				{
					uint32_t want = TIMER_INSNS + (round ? SOFT_INSNS : 0);
					int32_t diff = extra - want;
#ifdef __riscv_atomic
					// The interrupt can make the lr/sc loop run once more.
					if (diff == LRSC_INSNS) diff = 0;
#endif
					if (diff) err("instructions", round, n, extra, want);
				}
				uint32_t k = (pc - (uint32_t)body_start) >> 1;
				if (k < sizeof(seen) && !seen[k]) { seen[k] = 1; ++pcs; }
				if (pc >= (uint32_t)crit_start && pc <= (uint32_t)crit_end) err("critical section", round, n, pc, 0);
				if (irq_log.latency < lo) lo = irq_log.latency;
				if (irq_log.latency > hi) hi = irq_log.latency;
			}
			// After the body the timer may already be off when the handler reads it: no response time then.
			uint32_t latency = pc >= (uint32_t)body_start && pc < (uint32_t)body_end ? irq_log.latency : 0;
			digest = ((digest << 5) + digest) ^ pc ^ (latency << 24) ^ count;
		}
		kv("round ", round); kv(" runs ", runs); kv(" interrupts ", taken); kv(" addresses ", pcs);
		kv(" latency ", lo); kv(" to ", hi); kv(" digest ", digest); puts_("\n");
		if (taken < (uint32_t)runs / 2) err("too few interrupts", round, 0, taken, runs);
	}
	asm volatile ("csrci mstatus, 8");
	kv("TOTAL ", errors); puts_("\n");
	return errors > 255 ? 255 : errors;
}
