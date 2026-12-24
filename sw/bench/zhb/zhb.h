// ZeroHazard benchmark harness.
//
// Every benchmark binary gets the same report line, printed straight to the
// SoC IO port after the program's own main() returns:
//
//   ZHB ret=<hex> cycles=<hex> instret=<hex> hash=<hex> regions=<n>
//
// cycles/instret cover the timed region: the suite's own markers when it has
// them (setStats(1)/setStats(0), Embench start/stop_trigger, PolyBench
// instruments), otherwise the whole of the program's main(). hash is FNV-1a
// over everything written through stdio (printf etc.). That output never goes
// to the UART, so printing costs no UART stall cycles inside the timed region.
//
// Correctness: the same binary runs on rvcpp (Hazard3's ISA simulator). The
// RTL run must reproduce ret, instret and hash exactly.
#ifndef ZHB_H
#define ZHB_H
#include <stdint.h>

void zhb_start(void);
void zhb_stop(void);
void zhb_nop(void);
void setStats(int enable);      // riscv-tests / Dhrystone hook

#endif
