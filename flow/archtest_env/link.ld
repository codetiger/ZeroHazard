/* riscv-arch-test linker script for the ZeroHazard SoC model with 2 MiB RAM (RAM_AW=19).
   As Hazard3's plugin (hazard3/env/link.ld), but the signature stays in RAM. */
MEMORY
{
  RAM (wx) : ORIGIN = 0x80000000, LENGTH = 2032K
}
OUTPUT_FORMAT("elf32-littleriscv", "elf32-littleriscv", "elf32-littleriscv")
OUTPUT_ARCH(riscv)
ENTRY(_start)
SECTIONS
{
  .text : {
    KEEP(*(.text.init .text.init.*))
    . = ALIGN(0x1000);
    *(.text*)
  } > RAM
  .data : { *(.data) *(.data.*) } > RAM
  .rodata : { *(.rodata) *(.rodata.*) } > RAM
  .bss : { *(.bss) } > RAM
  .test_signature : { *(.test_signature .test_signature.*) } > RAM
}
