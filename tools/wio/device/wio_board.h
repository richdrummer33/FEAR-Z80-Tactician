/* The Wio Terminal's own hardware, below wio_hal.h. */
#ifndef WIO_BOARD_H
#define WIO_BOARD_H
#include <stdint.h>
#include "../wio_hal.h"

/* LCD bit rate: 100 MHz / (2 * (LCD_BAUD + 1)): 0 = 50 MHz, 1 = 25, 2 = 16.7 */
#ifndef LCD_BAUD
#define LCD_BAUD 1
#endif
#ifndef SD_BAUD
#define SD_BAUD 1
#endif
/* 1: take the card's bits a whole clock after it was told to send them, not half */
#ifndef SD_LATE
#define SD_LATE 1
#endif

enum { BTN_B = 64, BTN_PRESS = 128 };

void board_start(void);                 /* clocks, pins, DMA, LCD on and black */
void lcd_speed(int baud);
void delay_ms(uint32_t ms);
const char *sd_begin(void);             /* 0, or what went wrong */
/* the file hal_sd_start() then counts sectors in; buf, of `blocks` times 512 bytes, is only for the search */
const char *sd_find(const char name83[11], uint32_t *size, void *buf, uint32_t blocks);
const char *sd_error(void);             /* 0, or what stopped a transfer */
uint32_t sd_rereads(void);              /* how often a block had to be fetched again */
void lcd_fill(int x, int y, int w, int h, uint16_t rgb565);
void lcd_text(int x, int y, int scale, const char *s, uint16_t rgb565);
#endif
