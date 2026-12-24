/* The Wio player on an emulated Cortex-M4 (QEMU mps2-an386): start-up, the
 * wio_hal.h functions, and the walk. Everything in this file is pretend
 * hardware, so the cycle plugin does not count it. Time is the plugin's count
 * of the player's own instructions; the LCD wire and the card run beside it.
 *
 * argv (semihosting command line): lcd_hz sd_bytes_per_s sd_jump_us walk every
 * Files, in QEMU's working folder: sd.bin, tour.bin (in), m4.bin (out). */
#include "../wio_hal.h"
#include "../wio_player.h"
#include <string.h>

#define CPU_HZ 120000000ull
#define FLASH ((const void *)0x21000000)
/* guesses for what the missing drivers would cost the CPU */
#define DRIVER_START 300
#define DRIVER_POLL 10

extern uint32_t stack_top, stack_low, data_load, data_start, data_end, bss_start, bss_end;
volatile uint64_t cycles;               /* the plugin writes this */
static uint64_t driver;                 /* cycles charged here, on top of the plugin's */
static uint64_t t0, lcd_free, sd_free, lcd_busy, sd_busy;
static uint32_t lcd_hz, sd_bps, sd_jump, sd_next = ~0u, bad;
static int card;
static struct { uint32_t ms, buttons; } tour[32];
static int legs;
static uint16_t screen[320 * 240] __attribute__((section(".lcd")));

void reset(void);
int main(void);
static void fault(void);
__attribute__((section(".vectors"), used)) static void *const vectors[16] = {
    &stack_top, reset, fault, fault, fault, fault, fault, 0, 0, 0, 0, fault, fault, 0, fault, fault };

static int host(int op, const void *arg)
{
    register int r0 __asm__("r0") = op;
    register const void *r1 __asm__("r1") = arg;
    __asm__ volatile("bkpt 0xab" : "+r"(r0) : "r"(r1) : "memory");
    return r0;
}
static void quit(int code) { uint32_t a[2] = { 0x20026, (uint32_t)code }; host(0x20, a); for (;;) ; }
static void say(const char *s) { host(4, s); }
static void fault(void) { say("FAULT\n"); quit(99); }
static int file(const char *name, int mode)
{
    uint32_t a[3] = { (uint32_t)name, (uint32_t)mode, strlen(name) };
    int h = host(1, a);
    if (h < 0) { say("cannot open "); say(name); say("\n"); quit(98); }
    return h;
}
static int get(int h, void *p, uint32_t n) { uint32_t a[3] = { (uint32_t)h, (uint32_t)p, n }; return host(6, a); }
static int put(int h, const void *p, uint32_t n) { uint32_t a[3] = { (uint32_t)h, (uint32_t)p, n }; return host(5, a); }

__attribute__((noinline)) void clock_trap(void) { __asm__ volatile("" ::: "memory"); }
static uint64_t now(void) { clock_trap(); return cycles + driver; }

uint32_t hal_us(void) { return (uint32_t)((now() - t0) / 120); }

uint32_t hal_buttons(void)
{
    uint32_t ms = (uint32_t)((now() - t0) / 120000), end = 0;
    for (int i = 0; i < legs; i++)
        if (ms < (end += tour[i].ms)) return tour[i].buttons;
    return 0;
}

void hal_sd_start(uint32_t sector, uint32_t count, void *buf)
{
    driver += DRIVER_START;
    uint64_t t = now();
    uint32_t a[2] = { (uint32_t)card, sector * 512 };
    if (t < sd_free || host(10, a) != 0 || get(card, buf, count * 512) != 0) { bad++; return; }
    uint64_t d = count * 512 * CPU_HZ / sd_bps;
    if (sector != sd_next) d += sd_jump * (CPU_HZ / 1000000);
    sd_next = sector + count;
    sd_free = t + d;
    sd_busy += d;
}
int hal_sd_done(void) { driver += DRIVER_POLL; return now() >= sd_free; }

void hal_lcd_start(const uint16_t *px, int x, int n)
{
    driver += DRIVER_START;
    uint64_t t = now();
    if (t < lcd_free || x < 0 || x + n > 320) { bad++; return; }
    memcpy(screen + x * 240, px, (size_t)n * 480);      /* kept column by column */
    uint64_t d = (n * 240 * 16 + 88) * CPU_HZ / lcd_hz;
    lcd_free = t + d;
    lcd_busy += d;
}
static int off;
void hal_lcd_scroll(int o) { off = o; }
int hal_lcd_done(void) { driver += DRIVER_POLL; return now() >= lcd_free; }

static uint32_t number(char **p)
{
    uint32_t v = 0;
    while (**p == ' ') ++*p;
    while (**p >= '0' && **p <= '9') v = v * 10 + (uint32_t)(*(*p)++ - '0');
    return v;
}

int main(void)
{
    static char line[160];
    uint32_t a[2] = { (uint32_t)line, sizeof line };
    host(0x15, a);
    char *p = line;
    while (*p && *p != ' ') p++;                        /* the program's name */
    lcd_hz = number(&p); sd_bps = number(&p); sd_jump = number(&p);
    uint32_t walk = number(&p), every = number(&p);
    float start[3];
    int f = file("tour.bin", 1), o = file("m4.bin", 5);
    get(f, start, sizeof start);
    legs = (int)((sizeof tour - (uint32_t)get(f, tour, sizeof tour)) / sizeof tour[0]);
    uint32_t total = 0;
    for (int i = 0; i < legs; i++) total += tour[i].ms;
    card = file("sd.bin", 1);

    int rc = wio_init(FLASH, start[0], start[1], (uint16_t)start[2], (float)walk, 150);
    if (rc) { say("wio_init failed\n"); quit(97); }
    const wio_stats_t *s = wio_stats();
    uint64_t init = now(), last, held = 0;
    lcd_busy = sd_busy = 0;
    t0 = last = init;
    uint32_t frames = 0, was_held = 0, passes = 0;
    while (now() - t0 < total * (CPU_HZ / 1000)) {
        wio_frame();
        uint64_t t = now();
        passes++;
        if (s->held != was_held) { held += t - last; was_held = s->held; }
        int drew = s->frames != frames;
        frames = s->frames;
        uint32_t r[15] = { (uint32_t)((t - t0) / 120), (uint32_t)((t - last) / 120), frames, (uint32_t)drew,
            (uint32_t)s->x, (uint32_t)s->y, (uint32_t)s->z, s->yaw, s->shown_yaw, (uint32_t)s->shown_spot | s->expo << 16,
            drew && !s->mixed && frames % every == 0, s->new_spots, s->tiles, s->errors, hal_buttons() };
        if (drew) {
            put(o, r, sizeof r);
            if (r[10]) { put(o, screen + off * 240, (320 - off) * 480u); if (off) put(o, screen, off * 480u); }
        }
        last = t;
    }
    uint32_t *q = &stack_low;
    while (*q == 0xC5C5C5C5u) q++;
    uint32_t e[14] = { 0xFFFFFFFF, (uint32_t)((now() - t0) / 120), (uint32_t)(held / 120), (uint32_t)(lcd_busy / 120),
        (uint32_t)(sd_busy / 120), bad, passes, s->sd_bytes, (uint32_t)((&stack_top - q) * 4),
        wio_ram_bytes(), (uint32_t)(init / 120), (uint32_t)(driver / 120), s->held, s->tiles };
    put(o, e, sizeof e);
    return 0;
}

void reset(void)
{
    *(volatile uint32_t *)0xE000ED88 |= 0xFu << 20;     /* the FPU is off at reset */
    __asm__ volatile("dsb; isb");
    for (uint32_t *d = &data_start, *l = &data_load; d < &data_end; ) *d++ = *l++;
    for (uint32_t *b = &bss_start; b < &bss_end; ) *b++ = 0;
    for (uint32_t *k = &stack_low; k < (uint32_t *)__builtin_frame_address(0) - 32; ) *k++ = 0xC5C5C5C5u;
    quit(main());
}
