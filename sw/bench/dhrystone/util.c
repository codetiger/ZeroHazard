#include <stdarg.h>
#include <stdio.h>
#include "util.h"
void debug_printf(const char *fmt, ...) {
	va_list ap;
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
}
