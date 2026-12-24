# CoreMark (Hazard3's barebones port) for the ZeroHazard SoC.
#   make MARCH=<march> ITERATIONS=<n> OUT=build/<cfg>
# Timing uses mcycle; CoreMark/MHz = ITERATIONS * 1e6 / "Total ticks".
CM          := $(abspath ../../third_party/Hazard3/test/sim/coremark/dist)
ITERATIONS  ?= 10
APP         := coremark
SRCS        := $(CM)/core_list_join.c $(CM)/core_main.c $(CM)/core_matrix.c \
               $(CM)/core_state.c $(CM)/core_util.c \
               $(CM)/barebones/core_portme.c $(CM)/barebones/ee_printf.c $(CM)/barebones/cvt.c
EXTRA_CFLAGS = -I$(CM) -I$(CM)/barebones -DITERATIONS=$(ITERATIONS) \
               -DPERFORMANCE_RUN=1 -DFLAGS_STR='"$(OPT) -march=$(MARCH)"'
OUT         ?= build/$(MARCH)_it$(ITERATIONS)
include ../common/app.mk
