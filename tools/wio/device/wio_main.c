/* Start-up and main loop for a real Wio Terminal: the player, or with
 * -DWIO_CHECK a hardware check (colours, buttons, card speed). */
#include "../wio_player.h"
#include "wio_board.h"
#include "samd51.h"

extern uint32_t stack_top, data_load, data_start, data_end, bss_start, bss_end;
extern const uint8_t wio_index[];
int main(void);
void SysTick_Handler(void);
void DMAC_0_Handler(void);

#ifndef WIO_MODEL
void reset(void)
{
    wr32(SCB_CPACR, rd32(SCB_CPACR) | 0xFu << 20);      /* the FPU is off at reset */
    __asm__ volatile("dsb; isb");
    for (uint32_t *d = &data_start, *l = &data_load; d < &data_end; ) *d++ = *l++;
    for (uint32_t *b = &bss_start; b < &bss_end; ) *b++ = 0;
    main();
}
static void fault(void) { for (;;) ; }
__attribute__((section(".vectors"), used)) void *const vectors[16 + 32] = {
    &stack_top, reset, fault, fault, fault, fault, fault, 0, 0, 0, 0, fault, fault, 0, fault, SysTick_Handler,
    [16 ... 46] = fault, [47] = DMAC_0_Handler };
#endif

#ifndef WIO_CHECK
static void stop(const char *s)
{
    while (!hal_lcd_done()) ;
    hal_lcd_scroll(0);
    lcd_fill(0, 0, 320, 240, 0);
    lcd_text(10, 100, 2, s, 0xFFFF);
    for (;;) (void)hal_buttons();
}
#else
static char *number(char *p, uint32_t v)        /* writes backwards from p */
{
    *--p = 0;
    do *--p = (char)('0' + v % 10); while (v /= 10);
    return p;
}

static uint8_t buf[14 * 512] __attribute__((aligned(4)));

__attribute__((noreturn)) static void check(void)
{
    static const uint16_t bar[8] = { 0xFFFF, 0xFFE0, 0x07FF, 0x07E0, 0xF81F, 0xF800, 0x001F, 0x0000 };
    static const struct { uint16_t bit, x, y; const char *name; } k[] = {
        { BTN_UP, 60, 130, "U" }, { BTN_LEFT, 20, 170, "L" }, { BTN_PRESS, 60, 170, "P" }, { BTN_RIGHT, 100, 170, "R" },
        { BTN_DOWN, 60, 210, "D" }, { BTN_A, 180, 130, "C" }, { BTN_B, 220, 130, "B" }, { BTN_C, 260, 130, "A" } };
    char s[12];
    uint32_t size, was = ~0u;
    int baud = LCD_BAUD;
    for (int i = 0; i < 8; i++) lcd_fill(i * 40, 0, 40, 60, bar[i]);
    lcd_text(4, 66, 2, "WHITE LEFT, BLACK RIGHT", 0xFFFF);
    const char *e = sd_begin();
    if (!e) e = sd_find("WIO     BIN", &size, buf, 14);
    if (!e) {
        uint32_t t = hal_us(), n = size / 512 < 2800 ? size / 512 / 14 * 14 : 2800;
        for (uint32_t i = 0; i < n; i += 14) { hal_sd_start(i, 14, buf); while (!hal_sd_done()) (void)hal_us(); }
        t = hal_us() - t;
        lcd_text(4, 90, 2, "CARD KB/S:", 0x07E0);
        lcd_text(136, 90, 2, number(s + 12, (uint32_t)(n * 512000ull / (t ? t : 1))), 0x07E0);
        lcd_text(196, 90, 2, "AGAIN:", 0x07E0);        /* blocks that came in wrong and were read again */
        lcd_text(272, 90, 2, number(s + 12, sd_rereads()), 0x07E0);
        e = sd_error();
        if (e) lcd_fill(0, 90, 320, 16, 0);
    }
    if (e) lcd_text(4, 90, 2, e, 0xF800);
    for (;;) {
        uint32_t b = hal_buttons();
        if (b == was) continue;
        for (unsigned i = 0; i < sizeof k / sizeof k[0]; i++) {
            if ((b ^ was) & k[i].bit) {
                lcd_fill(k[i].x, k[i].y, 26, 26, b & k[i].bit ? 0x07E0 : 0x4208);
                lcd_text(k[i].x + 8, k[i].y + 6, 2, k[i].name, 0xFFFF);
            }
        }
        /* the stick's press steps the LCD clock: 25, 50, 16.7 MHz. Garbage means too fast. */
        if (b & ~was & BTN_PRESS && was != ~0u) {
            lcd_speed(baud = (baud + 2) % 3);
            for (int i = 0; i < 8; i++) lcd_fill(i * 40, 0, 40, 60, bar[i]);
            lcd_fill(170, 210, 150, 20, 0);
            lcd_text(170, 210, 2, baud == 0 ? "LCD 50 MHZ" : baud == 1 ? "LCD 25 MHZ" : "LCD 17 MHZ", 0xFFFF);
        }
        was = b;
        delay_ms(20);
    }
}
#endif

int main(void)
{
    board_start();
#ifdef WIO_CHECK
    check();
#else
    uint32_t size;
    const char *e = sd_begin();
    if (!e) e = sd_find("WIO     BIN", &size, wio_ram(), 128);
    if (e) stop(e);
    /* which card file this index belongs to: sizes must match */
    const float *start = (const float *)wio_index;      /* x, y, yaw; then the card file's size */
    if (*(const uint32_t *)(wio_index + 12) != size) stop("CARD AND PROGRAM DIFFER");
    int rc = wio_init(wio_index + 16, start[0], start[1], (uint16_t)start[2], 200, 180);
    if (rc) stop(sd_error() ? sd_error() : rc == -3 ? "CARD DATA BAD" : "BAD INDEX");
    for (uint32_t was = 0, slide = 1, slow = 0, down = 0;;) {
        uint32_t b = hal_buttons(), now = hal_us();
        if (b & ~was & BTN_PRESS) wio_slide((int)(slide ^= 1));     /* the smooth scrolling, on and off */
        if (b & ~was & BTN_B) down = now;               /* B sprints while held; a tap: slow walk, on and off */
        if (~b & was & BTN_B && now - down < 300000) wio_slow((int)(slow ^= 1));
        was = b;
        wio_frame();
        if (sd_error()) stop(sd_error());
    }
#endif
}
