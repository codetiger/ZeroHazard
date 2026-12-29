# Build the Verilator model of the ZeroHazard test SoC for one config.
#   make CONFIG=min_rb0_fbc1 [CLKS_PER_BIT=234] [TRACE=1] [SAFE=1] [RAM_AW=14] [RVFI=1]
# RVFI=1 adds the retirement trace (+trace=<file>) into build/<CONFIG>..._rvfi.
# RAM_AW=16 builds a 256 KiB-RAM model into build/<CONFIG>_ram16 (for software tests too big
# for the SoC's 64 KiB; the CPU is unchanged).
# SAFE=1 builds the board-safe RAM (ZH_RAM_NEGEDGE_IN) into build/<CONFIG>_safe.
# Output: build/<CONFIG>/Vzh_soc

ROOT        := $(abspath ../..)
H3          := $(ROOT)/third_party/Hazard3/hdl
CFGDIR      := $(ROOT)/soc/configs/generated
RTL         := $(ROOT)/soc/rtl
CONFIG      ?= min_rb0_fbc1
CLKS_PER_BIT ?= 234
TRACE       ?= 0
SAFE        ?= 0
RAM_AW      ?= 14
CPU_FILES   ?= $(shell sed -n 's/^file //p' $(H3)/hazard3.f | sed 's|^|$(H3)/|')
# ZeroHazard-generated cores (config <base>_zh_<name>, see gen/zh_gen.py) replace hazard3_core.v and,
# if they have their own, other files.
ifneq ($(findstring _zh_,$(CONFIG)),)
GEN_FILES   := $(ROOT)/build/gen/$(CONFIG)/hazard3_core.v $(wildcard $(addprefix $(ROOT)/build/gen/$(CONFIG)/,hazard3_frontend.v hazard3_csr.v hazard3_irq_ctrl.v hazard3_pmp.v))
override CPU_FILES := $(GEN_FILES) $(filter-out $(addprefix $(H3)/,$(notdir $(GEN_FILES))),$(CPU_FILES))
# First on the include path: a generated core can have its own RVFI monitor.
GEN_INC     := -I$(ROOT)/build/gen/$(CONFIG)
endif
DBG_FILES   := $(H3)/debug/dm/hazard3_dm.v $(H3)/debug/cdc/hazard3_reset_sync.v
# Default baud divisor builds go in build/<CONFIG>; others get a suffix.
ifeq ($(CLKS_PER_BIT),234)
BUILD       := build/$(CONFIG)
else
BUILD       := build/$(CONFIG)_b$(CLKS_PER_BIT)
endif
ifeq ($(SAFE),1)
BUILD       := $(BUILD)_safe
endif
ifneq ($(RAM_AW),14)
BUILD       := $(BUILD)_ram$(RAM_AW)
endif
VERILATOR   ?= verilator

VFLAGS := --cc --exe --build -j 0 -O3 --top-module zh_soc \
	-Wno-fatal -Wno-lint -Wno-style -Wno-MULTIDRIVEN \
	-DZH_SIM -DZH_CONFIG=\"cfg_$(CONFIG).vh\" \
	-GCLKS_PER_BIT=$(CLKS_PER_BIT) -GRAM_AW=$(RAM_AW) \
	$(GEN_INC) -I$(H3) -I$(CFGDIR) -I$(ROOT)/soc/configs/ref -I$(ROOT)/third_party/Hazard3/test/sim/tb_common/hdl \
	--x-initial unique --x-assign unique \
	-CFLAGS "-O2 -std=c++17 -DCLKS_PER_BIT=$(CLKS_PER_BIT)"
ifeq ($(TRACE),1)
VFLAGS += --trace
endif
ifeq ($(SAFE),1)
VFLAGS += -DZH_RAM_NEGEDGE_IN
endif
ifeq ($(RVFI),1)
BUILD       := $(BUILD)_rvfi
VFLAGS += -DZH_RVFI -DHAZARD3_RVFI_STANDALONE -CFLAGS -DZH_RVFI
endif
ifeq ($(COLLIDE),1)
BUILD       := $(BUILD)_collide
VFLAGS += -DZH_SIM_COLLIDE
endif

.PHONY: all clean
all: $(BUILD)/Vzh_soc

$(BUILD)/Vzh_soc: tb.cpp $(wildcard $(RTL)/*.v) $(CPU_FILES) $(DBG_FILES) $(wildcard $(CFGDIR)/cfg_$(CONFIG).vh $(ROOT)/soc/configs/ref/cfg_$(CONFIG).vh)
	mkdir -p $(BUILD)
	$(VERILATOR) $(VFLAGS) --Mdir $(BUILD) -o Vzh_soc \
		$(RTL)/zh_soc.v $(RTL)/zh_ram.v $(RTL)/zh_io.v $(RTL)/zh_uart.v $(RTL)/zh_loader.v \
		$(CPU_FILES) $(DBG_FILES) tb.cpp > $(BUILD)/verilator.log 2>&1 || (tail -40 $(BUILD)/verilator.log; exit 1)

clean:
	rm -rf build
