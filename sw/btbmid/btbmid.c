// See btbmid_asm.S. Prints the iteration count the loop left on; 3 is correct.
#include <stdint.h>
#include "tb_cxxrtl_io.h"
extern uint32_t btbmid(void);
int main(void) {
	uint32_t n = btbmid();
	tb_printf("btbmid: left loop after %u iterations (%s)\n", n, n == 3 ? "correct" : "WRONG");
	tb_exit(n == 3 ? 0 : 1);
}
