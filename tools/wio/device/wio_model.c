/* A pretend Wio Terminal below the drivers: the SAMD51 registers that
 * wio_board.c touches, an ILI9341 on SERCOM7 and an SD card on SERCOM6, byte by
 * byte. Runs on QEMU's Cortex-M4 (qemu/link.ld). It is strict: a register, bit
 * or order it does not expect stops the run. Written from the datasheets by the
 * same hand as the drivers, so it cannot catch a misread datasheet.
 *
 * Semihosting command line: ms, then a letter: p player, c hardware check; then,
 * if wanted, f: the card's data has a wrong bit now and then, b: one block is always
 * wrong, e: the DMA's checksum unit works some other way than the datasheet reads,
 * r: walk path.bin by itself instead of tour.bin's buttons, and note every strip's time.
 *
 * Time: under the cycle plugin (full.sh) the program's own instructions count, on
 * top of the hardware's; long DMA transfers then go in one piece, not byte by byte.
 * Without the plugin only register accesses pass time.
 * Files: disk.img (FAT32 card), tour.bin (in), model.bin (out, m4.bin's layout). */
#include "../wio_player.h"
#include "wio_board.h"
#include "samd51.h"
#include <math.h>
#include <string.h>

extern uint32_t data_load, data_start, data_end, bss_start, bss_end, stack_top, stack_low;
extern const uint8_t wio_index[];
int wio_main(void);
void SysTick_Handler(void);
void DMAC_0_Handler(void);

/* ---- the host */
void reset(void);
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
static void hex(uint32_t v)
{
    char s[10] = "00000000";
    for (int i = 7; i >= 0; i--, v >>= 4) s[i] = "0123456789ABCDEF"[v & 15];
    say(s);
}
static void bad(const char *s, uint32_t v) { say("MODEL: "); say(s); say(" "); hex(v); say("\n"); quit(96); }
static void fault(void) { bad("fault", 0); }
static int file(const char *name, int mode)
{
    uint32_t a[3] = { (uint32_t)name, (uint32_t)mode, strlen(name) };
    int h = host(1, a);
    if (h < 0) bad(name, 0);
    return h;
}
static void put(int h, const void *p, uint32_t n) { uint32_t a[3] = { (uint32_t)h, (uint32_t)p, n }; host(5, a); }

static uint64_t now, stolen;            /* CPU cycles at 120 MHz; those spent in interrupts */
static int in_irq, out, strips;
volatile uint64_t cycles;               /* the plugin's count of the program's own work; 0 without it */
static uint64_t counted, polls;
__attribute__((noinline)) void clock_trap(void) { __asm__ volatile("" ::: "memory"); }
static uint32_t since(uint32_t guess)   /* the program's time since its last register access, and this one */
{
    clock_trap();
    if (!cycles) return guess;
    uint64_t d = cycles - counted;
    counted = cycles;
    polls++;
    return (uint32_t)d + 6;
}

/* ---- the screen */
static uint16_t gram[320][240] __attribute__((section(".lcd"))), up[320][240] __attribute__((section(".lcd")));
static struct { int cs, dc, rst, light, awake, on, cmd, n; uint8_t a[16], madctl, pixfmt, hi; int c0, c1, p0, p1, c, p, top; uint64_t t_rst, t_wake; uint32_t pixels; } lcd;

static void lcd_take(uint8_t v)
{
    if (lcd.cs || !lcd.rst) bad("LCD byte while not selected", v);
    if (now - lcd.t_rst < 5 * 120000) bad("LCD byte too soon after reset", v);
    if (!lcd.dc) {
        if (lcd.t_wake && now - lcd.t_wake < 5 * 120000) bad("LCD command too soon after waking", v);
        lcd.cmd = v;
        lcd.n = 0;
        if (v == 0x11) { lcd.awake = 1; lcd.t_wake = now; }
        if (v == 0x29) { if (!lcd.awake || now - lcd.t_wake < 120 * 120000) bad("LCD on too soon", v); lcd.on = 1; }
        if (v == 0x2C) { lcd.c = lcd.c0; lcd.p = lcd.p0; }
        return;
    }
    int n = lcd.n++;
    if (lcd.cmd == 0x2C) {
        if (!(n & 1)) { lcd.hi = v; return; }
        if (lcd.pixfmt != 0x55 || lcd.madctl & 0x20) bad("LCD pixels in an unmodelled mode", lcd.madctl);
        if (lcd.p > lcd.p1) bad("LCD window overrun", lcd.n);
        int c = lcd.madctl & 0x40 ? 239 - lcd.c : lcd.c, p = lcd.madctl & 0x80 ? 319 - lcd.p : lcd.p;
        gram[p][c] = (uint16_t)(lcd.hi << 8 | v);
        lcd.pixels++;
        if (++lcd.c > lcd.c1) { lcd.c = lcd.c0; lcd.p++; }
        return;
    }
    if (n < 16) lcd.a[n] = v;
    if (lcd.cmd == 0x36) lcd.madctl = v;
    if (lcd.cmd == 0x3A) lcd.pixfmt = v;
    if (n == 5 && lcd.cmd == 0x33 && (lcd.a[0] | lcd.a[1] | lcd.a[4] | lcd.a[5] || (lcd.a[2] << 8 | lcd.a[3]) != 320)) bad("LCD scroll area", lcd.a[3]);
    if (n == 1 && lcd.cmd == 0x37) { lcd.top = lcd.a[0] << 8 | lcd.a[1]; if (lcd.top > 319 || lcd.madctl & 0x10) bad("LCD scroll", (uint32_t)lcd.top); }
    if (n == 3 && lcd.cmd == 0x2A) { lcd.c0 = lcd.a[0] << 8 | lcd.a[1]; lcd.c1 = lcd.a[2] << 8 | lcd.a[3]; if (lcd.c0 > lcd.c1 || lcd.c1 > 239) bad("LCD columns", lcd.c1); }
    if (n == 3 && lcd.cmd == 0x2B) { lcd.p0 = lcd.a[0] << 8 | lcd.a[1]; lcd.p1 = lcd.a[2] << 8 | lcd.a[3]; if (lcd.p0 > lcd.p1 || lcd.p1 > 319) bad("LCD lines", lcd.p1); }
}
/* as someone holding the Wio sees it: Seeed's upright rotation 3 turns both axes round */
static const void *seen(void)
{
    if (!lcd.on || !lcd.light) bad("LCD dark", 0);
    if (!(lcd.madctl & 8)) bad("LCD red and blue swapped", lcd.madctl);
    for (int x = 0; x < 320; x++)
        for (int y = 0; y < 240; y++) up[x][y] = __builtin_bswap16(gram[(319 - x + lcd.top) % 320][239 - y]);
    return up;
}

/* ---- the card: SDHC in SPI mode */
static int trouble;                     /* the letter after p or c */
static struct { int cs, spi, acmd, app, tries, in, multi, ready, warm; uint8_t f[6], q[600]; int qn, qi, busy; uint32_t sector, reads, bent; int bend; uint64_t t_block; int h; uint8_t was; } card;

static uint8_t crc7(const uint8_t *p, int n)
{
    uint8_t c = 0;
    while (n--) { uint8_t d = *p++; for (int i = 0; i < 8; i++, d <<= 1) { c <<= 1; if ((d ^ c) & 0x80) c ^= 9; } }
    return (uint8_t)(c << 1 | 1);
}
static uint16_t crc16(uint16_t c, uint8_t v)            /* a bit at a time, as in the SD specification */
{
    for (int i = 7; i >= 0; i--) c = (uint16_t)(c << 1 ^ ((c >> 15 ^ v >> i) & 1 ? 0x1021 : 0));
    return c;
}
static void queue(uint8_t v) { card.q[card.qn++] = v; }
static void command(void)
{
    int c = card.f[0] & 63, app = card.app;
    uint32_t arg = (uint32_t)card.f[1] << 24 | card.f[2] << 16 | card.f[3] << 8 | card.f[4];
    if ((c == 0 || c == 8) && crc7(card.f, 5) != card.f[5]) bad("card: checksum of command", (uint32_t)c);
    if (!card.spi && c) return;                         /* deaf before CMD0 */
    if (card.multi && c != 12) bad("card: command during a read", (uint32_t)c);
    card.app = 0;
    card.qn = card.qi = card.bend = 0;
    queue(0xFF);                                        /* it thinks for a byte or two */
    if (c == 12) queue(0xFF);
    int r1 = card.ready ? 0 : 1;
    switch (c) {
    case 0: card.spi = 1; card.ready = 0; queue(1); break;
    case 8: queue(1); queue(0); queue(0); queue((arg >> 8) & 15); queue((uint8_t)arg); break;
    case 55: card.app = 1; queue((uint8_t)r1); break;
    case 41:
        if (!app || !(arg >> 30 & 1)) bad("card: wrong wake-up", arg);
        if (++card.tries > 30) card.ready = 1;
        queue(card.ready ? 0 : 1);
        break;
    case 58: queue((uint8_t)r1); queue(card.ready ? 0xC0 : 0); queue(0xFF); queue(0x80); queue(0); break;
    case 18:
        if (!card.ready) bad("card: read before ready", arg);
        queue(0);
        card.multi = 1;
        card.sector = arg;
        card.t_block = now + 120 * 700;                 /* 0.7 ms to the first block */
        break;
    case 12: card.multi = 0; queue(0); card.busy = 5; break;
    default: bad("card: unknown command", (uint32_t)c);
    }
}
static uint8_t card_take(uint8_t v)
{
    uint8_t o = 0xFF;
    if (card.h < 0) return o;
    if (card.cs) { card.in = 0; if (!card.spi) card.warm += 8; return o; }
    if (card.qi < card.qn) { o = card.q[card.qi++]; if (card.bend && card.qi == card.qn) { card.bend = 0; card.bent++; } }     /* bent and taken */
    else if (card.busy) { card.busy--; o = 0; }
    else if (card.multi && now >= card.t_block) {
        static uint8_t b[512];
        uint32_t a[2] = { (uint32_t)card.h, card.sector * 512 }, g[3] = { (uint32_t)card.h, (uint32_t)b, 512 };
        if (host(10, a) || host(6, g)) bad("card: past its end", card.sector);
        card.sector++;
        card.reads++;
        card.qn = card.qi = card.bend = 0;
        o = 0xFE;
        uint16_t c = 0;
        for (int i = 0; i < 512; i++) { queue(b[i]); c = crc16(c, b[i]); }
        queue((uint8_t)(c >> 8)); queue((uint8_t)c);
        if (trouble == 'f' && card.reads % 9 == 5) { card.q[card.reads * 37 % 514] ^= (uint8_t)(1 << card.reads % 8); card.bend = 1; }
        if (trouble == 'f' && card.reads % 50 == 49) { o = 0xFC; card.bend = 0; card.bent += v == 0xFF && !card.in; }      /* nobody looks during a command */
        if (trouble == 'b' && card.reads > 100) card.q[7] ^= 1;
        card.t_block = now + 120 * 8 * 515 / 25 + 120 * (card.reads % 7 ? 3 : 90);      /* a gap, sometimes long */
    }
    if (!card.in && (v & 0xC0) == 0x40) { if (!card.spi && card.warm < 74) bad("card: too few clocks before CMD0", (uint32_t)card.warm); card.f[card.in++] = v; }
    else if (card.in) { card.f[card.in++] = v; if (card.in == 6) { card.in = 0; command(); } }
    else if (v != 0xFF) bad("card: stray byte", v);
    return o;
}

/* ---- the chip */
static struct { uint32_t gen[12], chan[48], ratio[2], ctrlb[2], apbd, csr, rvr, dmac, base, iser, crcsrc, crc; uint64_t t_tick, t_pll[2]; uint8_t pll[2]; } chip;
static struct { uint32_t out[4], dir[4]; uint8_t pmux[4][16], cfg[4][32]; } port;
typedef struct { uint32_t ctrla, ctrlb, baud; int full, rxc, txc, lost; uint8_t tx, rx; uint64_t t_done, t_quiet; int busy; } spi_t;
static spi_t spi[2];                    /* SERCOM6, SERCOM7 */
static struct { uint32_t ctrla; uint8_t flag, en; uint32_t left, src, dst, ctrl; uint64_t whole; } ch[4];    /* whole: when a one-piece transfer ends */
static uint32_t buttons;

static uint32_t hz(int gen)
{
    uint32_t s = chip.gen[gen] & 15, d = chip.gen[gen] >> 16, f = 0;
    if (!(chip.gen[gen] & GENEN)) bad("clock generator off", (uint32_t)gen);
    if (s == SRC_DFLL) f = 48000000;
    else if (s == SRC_DPLL0 || s == SRC_DPLL1) {
        int n = s - SRC_DPLL0;
        if (!(chip.pll[n] & 2) || !(chip.chan[1 + n] & CHEN)) bad("PLL off", s);
        f = hz(chip.chan[1 + n] & 15) * (chip.ratio[n] + 1);
        if (f < 96000000 || f > 200000000) bad("PLL out of range", f);
    } else bad("clock source", s);
    return f / (d ? d : 1);
}
static int held(int p, int level)       /* a pin driven by hand, strongly */
{
    return !(port.cfg[p >> 5][p & 31] & PMUXEN) && port.cfg[p >> 5][p & 31] & DRVSTR
        && port.dir[p >> 5] & PORT_BIT(p) && !!(port.out[p >> 5] & PORT_BIT(p)) == level;
}
/* A byte over the card's wires. The card samples on the rising edge: in mode 1
 * our data changes there, so that wire has to be held. It answers on the falling
 * edge, 14 ns late at worst; the chip wants 18 ns, and the wires take 3. The chip
 * samples half a clock later in mode 0, a whole one in mode 1. Too soon gives
 * every bit's predecessor. */
static uint8_t card_wire(uint8_t v)
{
    int late = !!(spi[0].ctrla & CPHA), hand = held(PC(16), 1);
    if (late && !hand && !card.cs) bad("card: our data changes as it samples", v);
    uint8_t r = card_take(hand ? 0xFF : v), was = card.was;
    card.was = r & 1;
    return (uint32_t)(late ? 20 : 10) * (spi[0].baud + 1) < 14 + 18 + 3 ? (uint8_t)(was << 7 | r >> 1) : r;
}
static uint32_t byte_time(int i)
{
    static const uint8_t pins[2][3] = { { PC(16), PC(17), PC(18) }, { PB(19), PB(20), PB(20) } };
    uint32_t c = chip.chan[36 + i], f = hz(c & 15);
    if (!(c & CHEN) || !(chip.apbd >> (2 + i) & 1)) bad("SPI unit has no clock", (uint32_t)i);
    if (f > 100000000) bad("SPI unit clocked too fast", f);
    if ((spi[i].ctrla & 0x7F33001Eu & (i ? ~0u : ~(uint32_t)CPHA)) != (i ? 0x0022000Eu : 0x0020000Eu)) bad("SPI set-up", spi[i].ctrla);
    for (int k = 0; k < 3; k++) {
        int p = pins[i][k];
        if (!i && !k && held(p, 1)) continue;           /* card_wire() looks at what that means */
        if (k < 2 && !(port.cfg[p >> 5][p & 31] & DRVSTR)) bad("SPI pin on weak drive", (uint32_t)p);
        if (!(port.cfg[p >> 5][p & 31] & PMUXEN) || (port.pmux[p >> 5][(p & 31) / 2] >> (p & 1) * 4 & 15) != (i ? MUX_D : MUX_C)) bad("SPI pin", (uint32_t)p);
    }
    return (uint32_t)(8ull * 2 * (spi[i].baud + 1) * 120000000 / f);
}
static void spi_step(int i)
{
    spi_t *s = &spi[i];
    if (s->busy && now >= s->t_done) {
        s->busy = 0;
        uint8_t r = i ? (lcd_take(s->tx), 0xFF) : card_wire(s->tx);
        s->t_quiet = s->t_done + (s->ctrla & CPHA ? 0 : byte_time(i) / 16);     /* sampled; mode 0 has half a clock to go */
        if (s->ctrlb & RXEN) { if (s->rxc) s->lost = 1; s->rx = r; s->rxc = 1; }
        if (!s->full) s->txc = 1;
    }
    if (!s->busy && s->full) { s->tx = (uint8_t)s->full; s->full = 0; s->busy = 1; s->t_done = now + byte_time(i); }
}
static void spi_write(int i, uint8_t v)
{
    if (!(spi[i].ctrla & 2)) bad("SPI write while off", v);
    if (spi[i].full) bad("SPI write while full", v);
    spi[i].full = v | 0x100;
    spi[i].txc = 0;
    spi_step(i);
}
static uint8_t spi_read(int i)
{
    if (spi[i].lost) bad("SPI lost a byte", (uint32_t)i);
    spi[i].rxc = 0;
    return spi[i].rx;
}
static uint8_t crc_in(int c, uint8_t v) { if (chip.crcsrc == CRC_CHANNEL + (uint32_t)c) chip.crc = crc16((uint16_t)chip.crc, v); return v; }
/* counting cycles: a whole strip or block at once, at the time its last byte is through */
static void one_piece(int c)
{
    int i = c == 2;
    if (!cycles || c == 0) return;      /* the card's two channels go together, on the second */
    byte_time(i);                       /* checks the set-up */
    if (spi[i].busy || spi[i].full) bad("DMA on a busy SPI unit", (uint32_t)c);
    if (i && (lcd.cs || !lcd.dc || lcd.cmd != 0x2C || lcd.n || lcd.pixfmt != 0x55 || lcd.madctl & 0x20
        || ch[c].left != (uint32_t)(lcd.c1 - lcd.c0 + 1) * (uint32_t)(lcd.p1 - lcd.p0 + 1) * 2)) bad("LCD strip", ch[c].left);
    if (!i && (!(ch[0].ctrla & 2) || ch[0].left != ch[1].left)) bad("card channels", ch[1].left);
    ch[c].whole = now + ch[c].left * 16ull * (spi[i].baud + 1) * 120000000 / hz(chip.chan[36 + i] & 15);
    spi[i].txc = 0;
}
static void piece_done(int c)
{
    ch[c].whole = 0;
    if (c == 2) {
        const uint8_t *s = (const uint8_t *)ch[2].src;
        for (int p = lcd.p0; p <= lcd.p1; p++)
            for (int k = lcd.c0; k <= lcd.c1; k++, s += 2)
                gram[lcd.madctl & 0x80 ? 319 - p : p][lcd.madctl & 0x40 ? 239 - k : k] = (uint16_t)(s[0] << 8 | s[1]);
        lcd.n = (int)ch[2].left;
        lcd.p = lcd.p1 + 1;
        lcd.pixels += ch[2].left / 2;
        if (strips) { uint32_t r[2] = { (uint32_t)(now / 120), (uint32_t)lcd.p0 }; put(strips, r, sizeof r); }
    } else {
        for (uint32_t k = 0; k < ch[0].left; k++) ((uint8_t *)ch[0].dst)[k] = crc_in(0, card_wire(0xFF));
        ch[0].ctrla &= ~2u;
        ch[0].flag |= TCMPL;
    }
    ch[c].ctrla &= ~2u;
    ch[c].flag |= TCMPL;
    spi[c == 2].txc = 1;
    spi[c == 2].t_quiet = now;
}
static void dma_step(int c)
{
    if (ch[c].whole) { if (now >= ch[c].whole) piece_done(c); return; }
    if (!(ch[c].ctrla & DMA_ENABLE) || (c == 0 && ch[1].whole)) return;
    int trig = ch[c].ctrla >> 8 & 127, i = (trig - 16) >> 1, tx = trig & 1;
    if (tx ? spi[i].full : !spi[i].rxc) return;
    uint8_t v = tx ? *(uint8_t *)ch[c].src : 0;
    if (tx) spi_write(i, v); else *(uint8_t *)ch[c].dst = spi_read(i);
    if (!tx && chip.crcsrc == CRC_CHANNEL + (uint32_t)c) chip.crc = crc16((uint16_t)chip.crc, trouble == 'e' ? (uint8_t)~spi[i].rx : spi[i].rx);
    if (ch[c].ctrl & DESC_SRCINC) ch[c].src++;
    if (ch[c].ctrl & DESC_DSTINC) ch[c].dst++;
    if (!--ch[c].left) { ch[c].ctrla &= ~2u; ch[c].flag |= TCMPL; }
}
static void irqs(void)
{
    if (in_irq) return;
    in_irq = 1;
    uint64_t t = now, got = 0;
    if (ch[0].flag & ch[0].en && chip.iser >> 31 & 1) got = now += 12;
    else if ((chip.csr & 7) == 7 && now >= chip.t_tick) got = now += 12;
    if (ch[0].flag & ch[0].en && chip.iser >> 31 & 1) DMAC_0_Handler();
    if ((chip.csr & 7) == 7 && now >= chip.t_tick) { chip.t_tick = now + chip.rvr + 1; SysTick_Handler(); }
    if (got) { if (cycles) now += since(0) + 10; stolen += now - t; }     /* in, out, and what it did after its last register */
    in_irq = 0;
}
static uint32_t frames;
static uint64_t t_start, t_end;
static int player;
static void watch(void);
static void pass(uint32_t cycles)
{
    uint64_t end = now + cycles;
    do {
        uint64_t next = end;            /* go on to whatever happens first */
        for (int i = 0; i < 2; i++) if (spi[i].busy && spi[i].t_done < next) next = spi[i].t_done;
        for (int c = 1; c < 3; c++) if (ch[c].whole && ch[c].whole < next) next = ch[c].whole;
        if (chip.csr & 1 && !in_irq && chip.t_tick > now && chip.t_tick < next) next = chip.t_tick;
        if (next > now) now = next;
        for (int i = 0; i < 2; i++) spi_step(i);
        for (int c = 0; c < 4; c++) dma_step(c);
        uint64_t was = stolen;
        irqs();
        end += stolen - was;            /* the program waited meanwhile */
        for (int i = 0; i < 2; i++) spi_step(i);
    } while (now < end);
}

uint32_t model_read(uint32_t a, int bytes)
{
    pass(since(a == DWT_CYCCNT ? 60 : 6));
    watch();
    if (a >= 0x41008000 && a < 0x41008200) {
        int g = (a >> 7) & 3, o = a & 127;
        if (o == PIN_IN) return g == 2 ? ~(buttons & 0x1C000000) : g == 3 ? ~(buttons & 0x101700) : ~0u;
        if (o >= PMUX && o < PINCFG) return port.pmux[g][o - PMUX];
    }
    if (a >= SERCOM6 && a < SERCOM7 + 0x400) {
        int i = a >= SERCOM7, o = a & 0x3FF;
        spi_t *s = &spi[i];
        if (o == S_CTRLA) return s->ctrla;
        if (o == S_SYNC) return 0;
        if (o == S_INTFLAG) return (s->full ? 0 : DRE) | (s->txc && now >= s->t_quiet ? TXC : 0) | (s->rxc ? RXC : 0);
        if (o == S_DATA) return spi_read(i);
    }
    if (a >= 0x4100A040 && a < 0x4100A080) {
        int c = (a - 0x4100A040) >> 4, o = a & 15;
        if (o == 0) return ch[c].ctrla;
        if (o == 14) return ch[c].flag;
    }
    if (a >= GCLK_CHAN(0) && a < GCLK_CHAN(48)) return chip.chan[(a - GCLK_CHAN(0)) / 4];
    for (int n = 0; n < 2; n++) {
        if (a == DPLL_SYNC(n)) return 0;
        if (a == DPLL_STATUS(n)) return chip.pll[n] & 2 && now > chip.t_pll[n] ? 3 : 0;
    }
    switch (a) {
    case DWT_CYCCNT: return (uint32_t)now;
    case MCLK_APBDMASK: return chip.apbd;
    case DMAC_CTRL: return chip.dmac;
    case DMAC_CRCSUM: if (chip.crcsrc < CRC_CHANNEL || ch[chip.crcsrc - CRC_CHANNEL].ctrla & 2) bad("checksum read too soon", chip.crcsrc); return chip.crc;
    case GCLK_SYNC: case SCB_DEMCR: case DWT_CTRL: return 0;
    }
    bad("read of", a + (uint32_t)(bytes << 28 & 0));
    return 0;
}

void model_write(uint32_t a, uint32_t v, int bytes)
{
    pass(since(4));
    if (a >= 0x41008000 && a < 0x41008200) {
        int g = (a >> 7) & 3, o = a & 127;
        if (o == DIRSET) { port.dir[g] |= v; }
        else if (o == DIRCLR) port.dir[g] &= ~v;
        else if (o == OUTSET) port.out[g] |= v;
        else if (o == OUTCLR) port.out[g] &= ~v;
        else if (o >= PMUX && o < PINCFG && bytes == 1) { port.pmux[g][o - PMUX] = (uint8_t)v; return; }
        else if (o >= PINCFG && o < PINCFG + 32 && bytes == 1) { port.cfg[g][o - PINCFG] = (uint8_t)v; return; }
        else bad("write of", a);
#define LEVEL(p) (port.dir[(p) >> 5] & PORT_BIT(p) ? !!(port.out[(p) >> 5] & PORT_BIT(p)) : 1)
        int rst = LEVEL(PC(7));
        if (spi[1].busy && lcd.dc != LEVEL(PC(6))) bad("LCD data/command changed mid-byte", v);
        lcd.cs = LEVEL(PB(21));
        lcd.dc = LEVEL(PC(6));
        lcd.light = port.dir[2] >> 5 & 1 && LEVEL(PC(5));
        if (rst && !lcd.rst) { lcd.t_rst = now; lcd.awake = lcd.on = 0; }
        lcd.rst = rst;
        if (card.cs != LEVEL(PC(19)) && (spi[0].busy || now < spi[0].t_quiet)) bad("card select changed mid-byte", v);
        card.cs = LEVEL(PC(19));
        return;
    }
    if (a >= SERCOM6 && a < SERCOM7 + 0x400) {
        int i = a >= SERCOM7, o = a & 0x3FF;
        spi_t *s = &spi[i];
        if (!(chip.apbd >> (2 + i) & 1)) bad("SPI unit without a bus clock", a);
        if (o == S_DATA) { spi_write(i, (uint8_t)v); return; }
        if (s->busy || now < s->t_quiet) bad("SPI set-up mid-byte", a);
        if (o == S_CTRLA) {
            if (v & 1) { memset(s, 0, sizeof *s); return; }
            if (s->ctrla & 2 && (v ^ s->ctrla) & ~2u) bad("SPI CTRLA while on", v);
            if (!i && !card.cs && (v ^ s->ctrla) & 2 && !held(PC(17), 0)) bad("card: clock wire let go", v);
            s->ctrla = v;
            return;
        }
        if (s->ctrla & 2) bad("SPI set-up while on", a);
        if (o == S_CTRLB) { s->ctrlb = v; return; }
        if (o == S_BAUD && bytes == 1) { s->baud = v & 255; return; }
    }
    if (a >= 0x4100A040 && a < 0x4100A080) {
        int c = (a - 0x4100A040) >> 4, o = a & 15;
        if (o == 0) {
            int was = ch[c].ctrla & 2;
            if (was && (v ^ ch[c].ctrla) & ~2u) bad("DMA set-up while on", (uint32_t)c);
            ch[c].ctrla = v;
            if (v & 2 && !was) {
                const uint32_t *d = (const uint32_t *)(chip.base + 16u * (uint32_t)c);
                if ((chip.dmac & 0xF02) != 0xF02 || chip.base & 15) bad("DMA not on", chip.dmac);
                if (!(d[0] & 1) || d[0] & 0xF300 || d[3] || (v & 0x300000) != DMA_BURST) bad("DMA descriptor", d[0]);
                ch[c].ctrl = d[0] & 0xFFFF;
                ch[c].left = d[0] >> 16;
                ch[c].src = d[1] - (ch[c].ctrl & DESC_SRCINC ? ch[c].left : 0);
                ch[c].dst = d[2] - (ch[c].ctrl & DESC_DSTINC ? ch[c].left : 0);
                int trig = v >> 8 & 127;
                uint32_t reg = trig & 1 ? ch[c].dst : ch[c].src, i = (uint32_t)(trig - 16) >> 1;
                if (trig < 0x10 || trig > 0x13 || reg != (i ? SERCOM7 : SERCOM6) + S_DATA) bad("DMA trigger", v);
                one_piece(c);
            }
            return;
        }
        if (o == 5) return;
        if (o == 13) { ch[c].en |= (uint8_t)v; return; }
        if (o == 14) { ch[c].flag &= (uint8_t)~v; return; }
    }
    if (a >= GCLK_GEN(0) && a < GCLK_GEN(12)) { chip.gen[(a - GCLK_GEN(0)) / 4] = v; if (a == GCLK_GEN(0) && hz(0) > 120000000) bad("CPU too fast", hz(0)); return; }
    if (a >= GCLK_CHAN(0) && a < GCLK_CHAN(48)) { chip.chan[(a - GCLK_CHAN(0)) / 4] = v; hz(v & 15); return; }
    for (int n = 0; n < 2; n++) {
        if (a == DPLL_RATIO(n)) { chip.ratio[n] = v; return; }
        if (a == DPLL_CTRLB(n)) { if (chip.pll[n] & 2 || v >> 5 & 7) bad("PLL set-up", v); chip.ctrlb[n] = v; return; }
        if (a == DPLL_CTRLA(n) && bytes == 1) { chip.pll[n] = (uint8_t)v; chip.t_pll[n] = now + 6000; return; }
    }
    switch (a) {
    case SCB_DEMCR: case DWT_CTRL: case CMCC_CTRL: return;
    case MCLK_APBDMASK: chip.apbd = v; return;
    case DMAC_CTRL: if (v & 1 && chip.crcsrc) bad("DMA reset with the checksum on", v); chip.dmac = v & 1 ? 0 : v; return;
    case DMAC_CRCSRC: if (bytes != 1 || (v && chip.crcsrc) || (v && v != CRC_CHANNEL)) bad("checksum set-up", v); chip.crcsrc = v; return;
    case DMAC_CRCSUM: if (chip.crcsrc) bad("checksum set while on", v); chip.crc = v; return;
    case DMAC_BASE: chip.base = v; return;
    case DMAC_WRB: if (v & 15) bad("DMA write-back", v); return;
    case NVIC_ISER(0): chip.iser |= v; return;
    case SYST_RVR: chip.rvr = v; return;
    case SYST_CVR: chip.t_tick = now + chip.rvr + 1; return;
    case SYST_CSR: chip.csr = v; return;
    }
    bad("write of", a);
}

/* ---- the walk: press buttons by the clock, note every picture */
static struct { uint32_t ms, bits; } tour[32];
static int legs;
static uint32_t pins(uint32_t b)
{
    static const uint8_t p[8] = { 20, 8, 12, 9, 28, 26, 27, 10 };       /* up down left right, C (step left), A, B, press */
    uint32_t v = 0;
    for (int i = 0; i < 8; i++) if (b >> i & 1) v |= 1u << p[i];
    return v;
}
/* the route by itself, as wio_sim.py's route() does it */
static struct { float x, y; } road[2000] __attribute__((section(".lcd")));
static int road_n, road_at;
static uint32_t steer(void)
{
    const wio_stats_t *s = wio_stats();
    float x = (float)s->x / 65536, y = (float)s->y / 65536, best = 1e9f;
    int near = road_at;
    for (int i = road_at; i < road_at + 30 && i < road_n; i++) {
        float dx = road[i].x - x, dy = road[i].y - y, d = dx * dx + dy * dy;
        if (d < best) { best = d; near = i; }
    }
    road_at = near;
    int t = road_at + 6 < road_n ? road_at + 6 : road_n - 1;
    int turn = (int16_t)(uint16_t)((int)(atan2f(y - road[t].y, road[t].x - x) * 10430.378f) - s->yaw);
    return (turn < 7282 && turn > -7282 ? BTN_UP : 0u) | (turn > 910 ? BTN_RIGHT : turn < -910 ? BTN_LEFT : 0u);
}
static void watch(void)
{
    if (in_irq) return;
    if (!t_start) {
        if (now > 10 * 120000000ull) { put(out, seen(), sizeof up); say("no picture after 10 s\n"); quit(94); }
        if (!lcd.on) return;
        if (player && !wio_stats()->frames) return;
        t_start = now;
    }
    uint32_t ms = (uint32_t)((now - t_start) / 120000), end = 0, b = 0;
    for (int i = 0; i < legs; i++) if (ms < (end += tour[i].ms)) { b = tour[i].bits; break; }
    static uint32_t last_ms = ~0u, steered;
    if (road_n && ms != last_ms) { last_ms = ms; steered = steer(); if (road_at >= road_n - 2) t_end = 0; }
    if (road_n) b = steered;
    buttons = pins(b);
    const wio_stats_t *s = wio_stats();
    static uint32_t p_ms;
    if (road_n && ms - p_ms > 60000) bad("stuck near path point", (uint32_t)road_at);
    if (road_n) { static int p_at; if (p_at != road_at) { p_at = road_at; p_ms = ms; } }
    int idle = !spi[1].busy && !spi[1].full && !(ch[2].ctrla & 2);
    static uint32_t r[15], waiting;
    if (player && s->frames != frames) {        /* its last strip is on the wire: note what was drawn */
        frames = s->frames;
        waiting = 1;
        uint32_t now_r[15] = { ms * 1000, 0, frames, 1, (uint32_t)s->x, (uint32_t)s->y, (uint32_t)s->z, s->yaw, s->shown_yaw,
            (uint32_t)s->shown_spot | s->expo << 16, road_n || frames % 3 == 0, s->new_spots, s->tiles, s->errors, b };
        memcpy(r, now_r, sizeof r);
    }
    if (waiting && idle) {
        waiting = 0;
        put(out, r, sizeof r);
        if (r[10]) put(out, seen(), sizeof up);
    }
    if (now - t_start > t_end) {
        uint32_t e[14] = { 0xFFFFFFFF, ms * 1000, card.reads, card.bent, sd_rereads(), 0, 0, s->sd_bytes, 0, wio_ram_bytes(), (uint32_t)(t_start / 120), (uint32_t)(stolen / 120), s->held, s->tiles };
        for (uint32_t *q = &stack_low; q < &stack_top; q++) if (*q != 0xC5C5C5C5u) { e[8] = (uint32_t)((&stack_top - q) * 4); break; }
        if (!player) put(out, seen(), sizeof up);
        put(out, e, sizeof e);
        if (sd_error()) { say(sd_error()); quit(95); }
        quit(0);
    }
}

void reset(void)
{
    *(volatile uint32_t *)SCB_CPACR |= 0xFu << 20;
    __asm__ volatile("dsb; isb");
    for (uint32_t *d = &data_start, *l = &data_load; d < &data_end; ) *d++ = *l++;
    for (uint32_t *b = &bss_start; b < &bss_end; ) *b++ = 0;
    for (uint32_t *k = &stack_low; k < (uint32_t *)__builtin_frame_address(0) - 32; ) *k++ = 0xC5C5C5C5u;
    static char line[80];
    uint32_t a[2] = { (uint32_t)line, sizeof line }, ms = 0;
    host(0x15, a);
    char *p = line;
    while (*p && *p != ' ') p++;
    while (*p == ' ') p++;
    while (*p >= '0' && *p <= '9') ms = ms * 10 + (uint32_t)(*p++ - '0');
    player = p[1] == 'p';
    trouble = p[2];
    if (trouble == 'r') {
        int r = file("path.bin", 1);
        uint32_t k[3] = { (uint32_t)r, (uint32_t)road, sizeof road };
        road_n = (int)((sizeof road - (uint32_t)host(6, k)) / sizeof road[0]);
        strips = file("strips.bin", 5);
    }
    t_end = ms * 120000ull;
    float start[3];
    int f = file("tour.bin", 1);
    uint32_t g[3] = { (uint32_t)f, (uint32_t)start, sizeof start }, h[3] = { (uint32_t)f, (uint32_t)tour, sizeof tour };
    host(6, g);
    legs = (int)((sizeof tour - (uint32_t)host(6, h)) / sizeof tour[0]);
    out = file("model.bin", 5);
    uint32_t dk[3] = { (uint32_t)"disk.img", 1, 8 };
    card.h = host(1, dk);               /* no file: no card */
    card.cs = lcd.cs = lcd.dc = lcd.rst = 1;
    chip.gen[0] = 0x106;
    wio_main();
    bad("main came back", 0);
}
