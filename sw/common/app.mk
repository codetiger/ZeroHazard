# Shared build rules for ZeroHazard SoC software.
# Usage from an app directory:  make MARCH=<march> [OUT=build/<cfg>]
# Produces $(OUT)/$(APP).elf/.bin/.hex/.dis. The same binary runs on every core.

ROOT     := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
H3SIM    := $(ROOT)/third_party/Hazard3/test/sim/common
TOOLBIN  := $(ROOT)/tools/riscv/bin
CROSS    ?= $(TOOLBIN)/riscv32-unknown-elf-
MARCH    ?= rv32i_zicsr_zifencei
MABI     ?= ilp32
OPT      ?= -O2
OUT      ?= build/$(MARCH)
LDSCRIPT ?= $(ROOT)/sw/common/zh_memmap.ld

CFLAGS   := -march=$(MARCH) -mabi=$(MABI) $(OPT) -g -ffunction-sections -fdata-sections \
            -I$(H3SIM) -I$(ROOT)/sw/common $(EXTRA_CFLAGS)
LDFLAGS  := -march=$(MARCH) -mabi=$(MABI) -T $(LDSCRIPT) -Wl,--gc-sections \
            -Wl,--no-warn-rwx-segments $(EXTRA_LDFLAGS)

.PHONY: all clean
all: $(OUT)/$(APP).hex

$(OUT)/$(APP).elf: $(SRCS) $(H3SIM)/init.S
	mkdir -p $(OUT)
	$(CROSS)gcc $(CFLAGS) $(LDFLAGS) $(H3SIM)/init.S $(SRCS) -o $@

$(OUT)/$(APP).bin: $(OUT)/$(APP).elf
	$(CROSS)objcopy -O binary $< $@
	$(CROSS)objdump -h -d $< > $(OUT)/$(APP).dis

$(OUT)/$(APP).hex: $(OUT)/$(APP).bin
	python3 $(ROOT)/sw/common/bin2hex.py $< $@

clean:
	rm -rf build
