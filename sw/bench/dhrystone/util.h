/* Dhrystone shim for the ZeroHazard harness (replaces Hazard3's util.h):
   setStats() marks the timed region; debug_printf goes to hashed stdio. */
#ifndef ZH_DHRY_UTIL_H
#define ZH_DHRY_UTIL_H
#include "zhb.h"
void debug_printf(const char *fmt, ...);
/* Dhrystone's own timer advances by a fixed step per read, so the run count
   and printed output do not depend on the core; real timing comes from
   setStats(). */
static long zh_dhry_fake_time;
#define read_csr(reg) (zh_dhry_fake_time += 100000000L)
#endif
