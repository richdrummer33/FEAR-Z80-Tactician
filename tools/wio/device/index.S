/* The room's index, built into the program. */
    .section .index, "a"
    .global wio_index
    .balign 8
wio_index:
    .incbin "wio.idx"
