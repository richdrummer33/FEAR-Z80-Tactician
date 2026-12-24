/* What the player needs from the hardware. host_hal.c fakes it on a PC with a
 * simulated clock; a Wio Terminal build would supply SERCOM/DMA versions. */
#ifndef WIO_HAL_H
#define WIO_HAL_H
#include <stdint.h>

enum { BTN_UP = 1, BTN_DOWN = 2, BTN_LEFT = 4, BTN_RIGHT = 8, BTN_A = 16, BTN_C = 32, BTN_B = 64 };

uint32_t hal_us(void);
uint32_t hal_buttons(void);

/* microSD: one DMA read at a time, whole 512-byte sectors */
void hal_sd_start(uint32_t sector, uint32_t count, void *buf);
int hal_sd_done(void);

/* LCD, scanned column by column (its native portrait order): n columns of 240
 * RGB565 pixels, high byte first. One DMA transfer at a time. */
void hal_lcd_start(const uint16_t *px, int x, int n);
int hal_lcd_done(void);
/* Slide the whole picture without sending it again: from the panel's next scan, screen column x
 * shows column (x + off) % 320 of what was sent. Only between transfers. */
void hal_lcd_scroll(int off);

/* Simulation only: charge CPU time for work just done. Nothing on hardware. */
#ifdef WIO_HOST
void hal_charge(uint32_t cycles);
#else
#define hal_charge(c) ((void)0)
#endif
#endif
