/* The Wio Terminal's memory sizes on QEMU's mps2-an386 board: a program that
 * links here fits the real chip. The board's PSRAM at 0x21000000 stands in for
 * the memory-mapped external flash and for the pretend LCD's own memory. */
ENTRY(reset)
MEMORY {
    FLASH (rx) : ORIGIN = 0x00000000, LENGTH = 512K
    RAM (rwx)  : ORIGIN = 0x20000000, LENGTH = 192K
    LCD (rw)   : ORIGIN = 0x21800000, LENGTH = 1M
}
stack_size = 8K;
SECTIONS {
    .vectors : { KEEP(*(.vectors)) } > FLASH
    .hal : ALIGN(16) {
        hal_start = .;
        *m4_*.o(.text .text.* .rodata .rodata.*)
        hal_end = .;
    } > FLASH
    .player : ALIGN(16) {
        player_start = .;
        *wio_player.o(.text .text.* .rodata .rodata.*)
        *m_player_*.o(.text .text.* .rodata .rodata.*)
        player_end = .;
    } > FLASH
    .text : { *(.text .text.*) *(.rodata .rodata.*) } > FLASH
    .ARM.exidx : { *(.ARM.exidx*) } > FLASH
    .data : ALIGN(4) { data_start = .; *(.data .data.*) . = ALIGN(4); data_end = .; } > RAM AT > FLASH
    data_load = LOADADDR(.data);
    .bss (NOLOAD) : ALIGN(4) { bss_start = .; *(EXCLUDE_FILE(*m4_model.o) .bss EXCLUDE_FILE(*m4_model.o) .bss.*) *(COMMON) . = ALIGN(4); bss_end = .; } > RAM
    .stack (NOLOAD) : ALIGN(8) { stack_low = .; . += stack_size; } > RAM
    .lcd (NOLOAD) : { *(.lcd) *m4_model.o(.bss .bss.*) } > LCD
    stack_top = ORIGIN(RAM) + LENGTH(RAM);
}
