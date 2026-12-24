/* A real Wio Terminal: behind the 16 KB UF2 bootloader. */
ENTRY(reset)
MEMORY {
    FLASH (rx) : ORIGIN = 0x00004000, LENGTH = 512K - 16K
    RAM (rwx)  : ORIGIN = 0x20000000, LENGTH = 192K
}
stack_size = 6K;
SECTIONS {
    .text : { KEEP(*(.vectors)) *(.text .text.*) *(.rodata .rodata.*) . = ALIGN(4); KEEP(*(.index)) . = ALIGN(4); } > FLASH
    .ARM.exidx : { *(.ARM.exidx*) } > FLASH
    .data : ALIGN(4) { data_start = .; *(.data .data.*) . = ALIGN(4); data_end = .; } > RAM AT > FLASH
    data_load = LOADADDR(.data);
    .bss (NOLOAD) : ALIGN(4) { bss_start = .; *(.bss .bss.*) *(COMMON) . = ALIGN(4); bss_end = .; } > RAM
    .stack (NOLOAD) : ALIGN(8) { . += stack_size; } > RAM
    stack_top = ORIGIN(RAM) + LENGTH(RAM);
}
