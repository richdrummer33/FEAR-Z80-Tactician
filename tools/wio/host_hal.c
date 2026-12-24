/* A pretend Wio Terminal: the wio_hal.h functions on a simulated clock.
 * The LCD wire and the card run in parallel with the CPU, as DMA does; the CPU
 * is charged the cycles the player reports. Polling "done?" costs 5 us, so
 * waiting passes time. Bus speeds are settings, not measurements. */
#include "wio_hal.h"
#include <string.h>

static struct {
    double t, cpu_hz, lcd_hz, sd_bps, sd_lat;       /* seconds, hertz, bytes/s, seconds */
    double lcd_free, sd_free, lcd_busy, sd_busy, stall;
    const uint8_t *sd;
    uint32_t sectors, next, buttons, reads, stall_every, bad;
    uint16_t gram[320 * 240], fb[320 * 240];        /* what was sent, and what the panel shows, row by row */
    int off, next_off;                              /* scrolled by; from the next scan on */
    double scan;                                    /* when that starts */
    void (*eye)(void);                              /* called at every scan */
} h;

void host_config(const uint8_t *sd, uint32_t sectors, double cpu_hz, double lcd_hz,
                     double sd_bps, double sd_lat, uint32_t stall_every, double stall)
{
    memset(&h, 0, sizeof h);
    h.sd = sd; h.sectors = sectors; h.next = 0xFFFFFFFF;
    h.cpu_hz = cpu_hz; h.lcd_hz = lcd_hz; h.sd_bps = sd_bps; h.sd_lat = sd_lat;
    h.stall_every = stall_every; h.stall = stall;
}
void host_buttons(uint32_t b) { h.buttons = b; }
double host_time(void) { return h.t; }
double host_lcd_busy(void) { return h.lcd_busy; }
double host_sd_busy(void) { return h.sd_busy; }
uint32_t host_bad(void) { return h.bad; }
const uint16_t *host_fb(void)
{
    for (int y = 0; y < 240; y++)
        for (int x = 0; x < 320; x++) h.fb[y * 320 + x] = h.gram[y * 320 + (x + h.off) % 320];
    return h.fb;
}
void host_eye(void (*f)(void)) { h.eye = f; }
/* The panel's scans, 100 a second as Seeed sets it. A new scroll position counts from the next one. */
static void scans(void)
{
    if (h.t < h.scan) return;
    h.off = h.next_off;
    while (h.scan <= h.t) h.scan += 0.01;
    if (h.eye) h.eye();
}

uint32_t hal_us(void) { return (uint32_t)(h.t * 1e6); }
uint32_t hal_buttons(void) { return h.buttons; }
void hal_charge(uint32_t cycles) { h.t += cycles / h.cpu_hz; }

void hal_sd_start(uint32_t sector, uint32_t count, void *buf)
{
    if (h.t < h.sd_free || sector + count > h.sectors) { h.bad++; return; }
    memcpy(buf, h.sd + (size_t)sector * 512, (size_t)count * 512);
    double d = count * 512 / h.sd_bps;
    if (sector != h.next) d += h.sd_lat;            /* a jump needs a new command */
    if (h.stall_every && ++h.reads % h.stall_every == 0) d += h.stall;
    h.next = sector + count;
    h.sd_free = h.t + d;
    h.sd_busy += d;
}
int hal_sd_done(void)
{
    if (h.t >= h.sd_free) return 1;
    h.t += 5e-6;
    return 0;
}
void hal_lcd_start(const uint16_t *px, int x, int n)
{
    scans();
    if (h.t < h.lcd_free || x < 0 || x + n > 320) { h.bad++; return; }
    for (int i = 0; i < n; i++)
        for (int y = 0; y < 240; y++) {
            uint16_t v = px[i * 240 + y];
            h.gram[y * 320 + x + i] = (uint16_t)(v >> 8 | v << 8);
        }
    double d = (n * 240 * 16 + 88) / h.lcd_hz;      /* pixels + the window command */
    h.lcd_free = h.t + d;
    h.lcd_busy += d;
}
void hal_lcd_scroll(int off)
{
    if (h.t < h.lcd_free || off < 0 || off >= 320) { h.bad++; return; }
    h.next_off = off;
    h.t += 4e-6;                                    /* a command and two bytes */
}
int hal_lcd_done(void)
{
    scans();
    if (h.t >= h.lcd_free) return 1;
    h.t += 5e-6;
    return 0;
}
