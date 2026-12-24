// Verilator harness for the ZeroHazard test SoC (zh_soc).
//
// Batch mode (default): RAM is preloaded with +bin=<file.hex>, the CPU runs
// straight out of reset (boot_run=1), UART output goes to stdout, and the run
// ends when software writes the exit register.
//
// PTY mode (+pty): the CPU waits for the loader (boot_run=0), exactly as on
// the board. The harness opens a pseudo-terminal and bit-bangs the UART pins,
// so flow/zh_board.py and flow/zh_debug.py work unchanged against the model:
//   Vzh_soc +pty [+ptyname=<file to write the tty path to>] [+cycles=N]
//
// Common: +cycles=N (limit), +vcd=file (needs TRACE=1 build).
// The full UART timing is simulated in both modes, so cycle counts match
// the board.

#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fcntl.h>
#include <memory>
#include <termios.h>
#include <unistd.h>
#include "verilated.h"
#include "Vzh_soc.h"
#if VM_TRACE
#include "verilated_vcd_c.h"
#endif

#ifndef CLKS_PER_BIT
#define CLKS_PER_BIT 234
#endif

static const char *plusarg(VerilatedContext *ctx, const char *name) {
	const char *s = ctx->commandArgsPlusMatch(name);
	if (!s || !*s) return nullptr;
	return s + 1 + strlen(name);   // skip "+name"
}

struct PtyUart {
	int fd = -1;
	// host -> SoC (drives uart_rxd)
	std::deque<uint8_t> rxq;
	int rx_bit = -1;          // -1 idle, 0 start, 1..8 data, 9 stop
	int rx_ctr = 0;
	uint8_t rx_byte = 0;
	// SoC -> host (decodes uart_txd)
	int tx_bit = -1;
	int tx_ctr = 0;
	uint8_t tx_byte = 0;

	bool open(const char *namefile) {
		fd = posix_openpt(O_RDWR | O_NOCTTY);
		if (fd < 0 || grantpt(fd) || unlockpt(fd)) return false;
		struct termios t;
		tcgetattr(fd, &t);
		cfmakeraw(&t);
		tcsetattr(fd, TCSANOW, &t);
		fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
		const char *name = ptsname(fd);
		fprintf(stderr, "[zh_sim] pty %s\n", name);
		if (namefile) {
			FILE *f = fopen(namefile, "w");
			if (f) { fprintf(f, "%s\n", name); fclose(f); }
		}
		return true;
	}

	void poll_host() {
		uint8_t buf[256];
		ssize_t n = read(fd, buf, sizeof(buf));
		for (ssize_t i = 0; i < n; ++i) rxq.push_back(buf[i]);
	}

	// Called once per cycle; returns the level to drive on uart_rxd.
	int drive_rx() {
		if (rx_bit < 0) {
			if (rxq.empty()) return 1;
			rx_byte = rxq.front();
			rxq.pop_front();
			rx_bit = 0;
			rx_ctr = CLKS_PER_BIT;
		}
		int level = rx_bit == 0 ? 0 : rx_bit == 9 ? 1 : (rx_byte >> (rx_bit - 1)) & 1;
		if (--rx_ctr == 0) {
			rx_ctr = CLKS_PER_BIT;
			if (++rx_bit == 10) rx_bit = -1;
		}
		return level;
	}

	void sample_tx(int txd) {
		if (tx_bit < 0) {
			if (!txd) { tx_bit = 0; tx_ctr = CLKS_PER_BIT / 2; }
			return;
		}
		if (--tx_ctr > 0) return;
		tx_ctr = CLKS_PER_BIT;
		if (tx_bit == 0) {
			tx_bit = txd ? -1 : 1;           // false start
		} else if (tx_bit <= 8) {
			tx_byte = (tx_byte >> 1) | (txd ? 0x80 : 0);
			++tx_bit;
		} else {
			if (txd) { ssize_t w = write(fd, &tx_byte, 1); (void)w; }
			tx_bit = -1;
		}
	}
};

int main(int argc, char **argv) {
	auto ctx = std::make_unique<VerilatedContext>();
	ctx->commandArgs(argc, argv);
	auto top = std::make_unique<Vzh_soc>(ctx.get());

	const bool pty_mode = ctx->commandArgsPlusMatch("pty")[0] != '\0';
	uint64_t max_cycles = pty_mode ? ~0ull : 2'000'000'000ull;
	if (const char *s = plusarg(ctx.get(), "cycles=")) max_cycles = strtoull(s, nullptr, 0);

	PtyUart pty;
	if (pty_mode && !pty.open(plusarg(ctx.get(), "ptyname="))) {
		fprintf(stderr, "[zh_sim] could not open pty: %s\n", strerror(errno));
		return 3;
	}

#if VM_TRACE
	std::unique_ptr<VerilatedVcdC> vcd;
	if (const char *s = plusarg(ctx.get(), "vcd=")) {
		ctx->traceEverOn(true);
		vcd = std::make_unique<VerilatedVcdC>();
		top->trace(vcd.get(), 99);
		vcd->open(s);
	}
#endif

#ifdef ZH_RVFI
	FILE *trace_f = nullptr;
	if (const char *s = plusarg(ctx.get(), "trace=")) trace_f = fopen(s, "w");
#endif
	top->boot_run = pty_mode ? 0 : 1;
	top->uart_rxd = 1;
	top->rst_n = 0;
	top->clk = 0;
	top->eval();

	uint64_t cycle = 0;
	int exit_code = -1;
	bool exited = false;

	for (; cycle < max_cycles; ++cycle) {
		if (cycle == 4) top->rst_n = 1;
		if (pty_mode) {
			if ((cycle & 63) == 0) pty.poll_host();
			top->uart_rxd = pty.drive_rx();
		}
		top->clk = 1;
		top->eval();
#if VM_TRACE
		if (vcd) vcd->dump(cycle * 2);
#endif
#ifdef ZH_RVFI
		// One line per retired instruction (RVFI, sampled after the rising edge):
		// pc insn trap rd rd_wdata rs1 rs2 mem_addr rmask wmask mem_rdata mem_wdata (hex)
		if (trace_f && top->tr_valid) {
			fprintf(trace_f, "%08x %08x %x %02x %08x %02x %02x %08x %x %x %08x %08x%s\n",
				top->tr_pc, top->tr_insn, top->tr_trap, top->tr_rd, top->tr_rd_wdata,
				top->tr_rs1, top->tr_rs2, top->tr_mem_addr, top->tr_mem_rmask,
				top->tr_mem_wmask, top->tr_mem_rdata, top->tr_mem_wdata, top->tr_intr ? " i" : "");
		}
#endif
		if (pty_mode) {
			pty.sample_tx(top->uart_txd);
		} else {
			if (top->tx_push_obs) fputc(top->tx_data_obs, stdout);
			if (top->exit_req && !exited) {
				exited = true;
				exit_code = (int)top->exit_code;
				fflush(stdout);
				fprintf(stderr, "\n[zh_sim] exit code %d after %llu cycles\n",
					exit_code, (unsigned long long)cycle);
				break;
			}
		}
		top->clk = 0;
		top->eval();
#if VM_TRACE
		if (vcd) vcd->dump(cycle * 2 + 1);
#endif
	}
#if VM_TRACE
	if (vcd) vcd->close();
#endif
	top->final();
#ifdef ZH_RVFI
	if (trace_f) fclose(trace_f);
#endif
	if (pty_mode) return 0;
	if (!exited) {
		fprintf(stderr, "\n[zh_sim] timeout after %llu cycles\n", (unsigned long long)cycle);
		return 2;
	}
	return exit_code & 0xff;
}
