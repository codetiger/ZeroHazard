// ZeroHazard benchmark harness implementation. See zhb.h.
#include <errno.h>
#include <setjmp.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/times.h>
#include "zhb.h"

#define IO_BASE       0xc0000000u
#define IO_PRINT_CHAR (*(volatile uint32_t *)(IO_BASE + 0x0))

static inline uint32_t rd_mcycle(void)   { unsigned long x; __asm__ volatile ("csrr %0, mcycle"   : "=r"(x)); return x; }
static inline uint32_t rd_minstret(void) { unsigned long x; __asm__ volatile ("csrr %0, minstret" : "=r"(x)); return x; }

static uint32_t c0, i0;
static uint32_t acc_cycles, acc_instret;
static int running, regions;
static uint32_t out_hash = 0x811c9dc5u;   // FNV-1a offset basis

// The counter reads bracket the region identically on every core.
void __attribute__((noinline)) zhb_start(void) {
	if (running) return;
	running = 1;
	i0 = rd_minstret();
	c0 = rd_mcycle();
}

void __attribute__((noinline)) zhb_stop(void) {
	uint32_t c1 = rd_mcycle();
	uint32_t i1 = rd_minstret();
	if (!running) return;
	running = 0;
	acc_cycles += c1 - c0;
	acc_instret += i1 - i0;
	++regions;
}

void zhb_nop(void) {}

void setStats(int enable) {
	if (enable) zhb_start(); else zhb_stop();
}

// ---------------------------------------------------------------------------
// Report (direct to the IO port, no stdio)

static void putc_io(char c) { IO_PRINT_CHAR = (uint32_t)c; }
static void puts_io(const char *s) { while (*s) putc_io(*s++); }
static void puthex_io(uint32_t x) {
	for (int i = 28; i >= 0; i -= 4) putc_io("0123456789abcdef"[(x >> i) & 0xf]);
}

// ---------------------------------------------------------------------------
// argv and embedded input files come from zhb_gen.c, generated per benchmark
// by flow/zh_bench.py.

extern char *zhb_argv[];
extern const int zhb_argc;
struct zhb_file { const char *name; const unsigned char *data; unsigned len; };
extern const struct zhb_file zhb_files[];

int zhb_app_main(int argc, char **argv);   // the benchmark's main(), renamed

// exit() inside a benchmark (MiBench) comes back here via -Dexit=zhb_exit,
// so the report is still printed.
static jmp_buf zhb_jmp;
static volatile int zhb_exit_code;
void __attribute__((noreturn)) zhb_exit(int code) {
	zhb_exit_code = code;
	longjmp(zhb_jmp, 1);
}

// ---------------------------------------------------------------------------
// Embedded input files (MiBench): -Dfopen=zhb_fopen in benchmark sources.

static int hash_write(void *cookie, const char *buf, int n) {
	(void)cookie;
	extern int _write(int, const char *, int);
	return _write(1, buf, n);
}

FILE *zhb_fopen(const char *name, const char *mode) {
	if (mode[0] == 'r') {
		for (const struct zhb_file *f = zhb_files; f->name; ++f)
			if (!strcmp(f->name, name))
				return fmemopen((void *)f->data, f->len, "r");
		errno = ENOENT;
		return NULL;
	}
	// Written files go into the output hash.
	return funopen(NULL, NULL, hash_write, NULL, NULL);
}

// Stack/heap collision check: paint free RAM before the run, then find the
// stack low-water mark and compare it with the final heap end.
#define PAINT 0x5a17c0deu
extern char _end;
extern void *_sbrk(int);
static uint32_t *paint_lo, *paint_hi;

// Leaf function with no stack frame: it paints everything from the end of
// .bss up to the caller's stack pointer, so every frame the benchmark later
// uses starts out with the same contents on every platform (on the board,
// unpainted RAM would hold whatever the previous program left there).
static void __attribute__((noinline)) paint_free(void) {
	uint32_t sp;
	__asm__ volatile ("mv %0, sp" : "=r"(sp));
	paint_lo = (uint32_t *)(((uintptr_t)&_end + 3) & ~3u);
	paint_hi = (uint32_t *)(sp & ~3u);
	for (uint32_t *p = paint_lo; p < paint_hi; ++p) *p = PAINT;
}

// Flags the run if fewer than 64 untouched bytes remain between the final
// heap end and the stack's low-water mark.
static int stack_heap_collided(void) {
	uint32_t *h = (uint32_t *)_sbrk(0);
	if (h < paint_lo) h = paint_lo;
	if (h >= paint_hi) return 1;
	uint32_t *p = h;
	while (p < paint_hi && *p == PAINT) ++p;
	return (p - h) < 16;
}

int main(void) {
	int argc = zhb_argc;
	paint_free();
	// Whole-program region, used only if the program marks none of its own
	uint32_t wi0 = rd_minstret(), wc0 = rd_mcycle();
	int ret;
	if (setjmp(zhb_jmp) == 0)
		ret = zhb_app_main(argc, zhb_argv);
	else
		ret = zhb_exit_code;
	uint32_t wc1 = rd_mcycle(), wi1 = rd_minstret();
	fflush(stdout);
	fflush(stderr);
	if (!regions) {
		acc_cycles = wc1 - wc0;
		acc_instret = wi1 - wi0;
	}
	puts_io("\nZHB ret=");     puthex_io((uint32_t)ret);
	puts_io(" cycles=");       puthex_io(acc_cycles);
	puts_io(" instret=");      puthex_io(acc_instret);
	puts_io(" hash=");         puthex_io(out_hash);
	puts_io(" regions=");      puthex_io((uint32_t)regions);
	puts_io(" memok=");        putc_io(stack_heap_collided() ? '0' : '1');
	putc_io('\n');
	return ret;
}

// ---------------------------------------------------------------------------
// newlib syscalls: stdio output is hashed, never sent to the UART.

int _write(int fd, const char *buf, int n) {
	(void)fd;
	for (int i = 0; i < n; ++i) {
		out_hash ^= (uint8_t)buf[i];
		out_hash *= 16777619u;
	}
	return n;
}
int _read(int fd, char *buf, int n)        { (void)fd; (void)buf; (void)n; return 0; }
int _close(int fd)                         { (void)fd; return -1; }
int _lseek(int fd, int off, int whence)    { (void)fd; (void)off; (void)whence; return 0; }
int _isatty(int fd)                        { (void)fd; return 1; }
int _fstat(int fd, struct stat *st)        { (void)fd; memset(st, 0, sizeof(*st)); st->st_mode = S_IFCHR; return 0; }
int _open(const char *p, int f, int m)     { (void)p; (void)f; (void)m; errno = ENOENT; return -1; }
int _kill(int pid, int sig)                { (void)pid; (void)sig; errno = EINVAL; return -1; }
int _getpid(void)                          { return 1; }
int _gettimeofday(struct timeval *tv, void *tz) {
	(void)tz;
	if (tv) { tv->tv_sec = 0; tv->tv_usec = 0; }
	return 0;
}
clock_t _times(struct tms *t) { if (t) memset(t, 0, sizeof(*t)); return 0; }
