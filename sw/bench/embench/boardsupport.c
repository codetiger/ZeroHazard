/* ZeroHazard SoC board support for Embench-IoT: the timed region is
   start_trigger()..stop_trigger(), recorded by the zhb harness. */
#include <support.h>
#include "zhb.h"

void initialise_board(void) {
	__asm__ volatile ("" : : : "memory");
}

void __attribute__((noinline)) __attribute__((externally_visible)) start_trigger(void) {
	zhb_start();
}

void __attribute__((noinline)) __attribute__((externally_visible)) stop_trigger(void) {
	zhb_stop();
}
