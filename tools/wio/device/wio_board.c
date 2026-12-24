/* The Wio Terminal's clocks, LCD, microSD and buttons, straight on the SAMD51's
 * registers. Never run on a real Wio yet: tested against wio_model.c. */
#include "wio_board.h"
#include "samd51.h"
#include <string.h>

#define MHZ 120u
enum { LCD_MISO = PB(18), LCD_MOSI = PB(19), LCD_SCK = PB(20), LCD_CS = PB(21),
       LCD_LIGHT = PC(5), LCD_DC = PC(6), LCD_RESET = PC(7),
       SD_MOSI = PC(16), SD_SCK = PC(17), SD_MISO = PC(18), SD_CS = PC(19) };
/* The lowest channel goes first: a late read loses a byte, a late write only waits.
 * All on one priority level: with several, the first chips can stall (errata 2.10.2). */
enum { DMA_SD_RX, DMA_SD_TX, DMA_LCD, DMA_COUNT };

typedef struct { uint16_t ctrl, count; uint32_t src, dst, next; } dma_t;
static dma_t desc[DMA_COUNT] __attribute__((aligned(16)));
static volatile dma_t wrb[DMA_COUNT] __attribute__((aligned(16)));

/* ---------------------------------------------------------------- basics */

static void high(int p) { wr32(PORT_REG(p, OUTSET), PORT_BIT(p)); }
static void low(int p) { wr32(PORT_REG(p, OUTCLR), PORT_BIT(p)); }
/* Strong drive everywhere: at 30 pF the weak setting may take 40 ns to rise, the
 * strong one 10 (datasheet table 54-14), and half an LCD bit is 10 to 20 ns. */
static void output(int p, int on) { wr8(PORT_REG(p, PINCFG) + (p & 31), DRVSTR); if (on) high(p); else low(p); wr32(PORT_REG(p, DIRSET), PORT_BIT(p)); }
static void pull_up(int p) { high(p); wr8(PORT_REG(p, PINCFG) + (p & 31), INEN | PULLEN); }
static void peripheral(int p, int mux)
{
    uint32_t a = PORT_REG(p, PMUX) + (p & 31) / 2;
    uint8_t v = rd8(a);
    wr8(a, p & 1 ? (v & 0x0F) | mux << 4 : (v & 0xF0) | mux);
    wr8(PORT_REG(p, PINCFG) + (p & 31), PMUXEN | INEN | DRVSTR);
}

static uint32_t us_last, us_part, us_now;
uint32_t hal_us(void)                   /* call it at least every 35 s */
{
    uint32_t t = rd32(DWT_CYCCNT);
    us_part += t - us_last;
    us_last = t;
    us_now += us_part / MHZ;
    us_part %= MHZ;
    return us_now;
}
void delay_ms(uint32_t ms) { for (uint32_t t = hal_us(); hal_us() - t < ms * 1000; ) ; }

static void gen(int n, uint32_t v)
{
    wr32(GCLK_GEN(n), v | GENEN);
    while (rd32(GCLK_SYNC) & 4u << n) ;
}

/* CPU 120 MHz from DPLL0, the SPI units 100 MHz from DPLL1, both from the
 * chip's own 48 MHz oscillator, which runs from reset. */
static void clocks(void)
{
    wr32(SCB_DEMCR, rd32(SCB_DEMCR) | 1u << 24);
    wr32(DWT_CTRL, rd32(DWT_CTRL) | 1);
    gen(0, SRC_DFLL);                   /* in case the bootloader left the PLL on */
    gen(5, SRC_DFLL | 48u << 16);       /* 1 MHz */
    for (int n = 0; n < 2; n++) {
        wr8(DPLL_CTRLA(n), 0);
        while (rd32(DPLL_SYNC(n)) & 2) ;
        wr32(GCLK_CHAN(CH_DPLL0 + n), 5 | CHEN);
        while (!(rd32(GCLK_CHAN(CH_DPLL0 + n)) & CHEN)) ;
        wr32(DPLL_RATIO(n), n ? 99 : 119);
        while (rd32(DPLL_SYNC(n)) & 4) ;
        wr32(DPLL_CTRLB(n), 1u << 11);  /* reference GCLK; ignore the lock signal, a known fault of early chips */
        wr8(DPLL_CTRLA(n), 2);
        while (rd32(DPLL_SYNC(n)) & 2) ;
        while ((rd32(DPLL_STATUS(n)) & 3) != 3) ;
    }
    gen(2, SRC_DPLL1);
    gen(0, SRC_DPLL0);
    wr32(CMCC_CTRL, 1);
}

static void spi_begin(uint32_t s, int chan, uint32_t dopo, int baud, int rx)
{
    wr32(GCLK_CHAN(chan), 2 | CHEN);
    while (!(rd32(GCLK_CHAN(chan)) & CHEN)) ;
    wr32(s + S_CTRLA, 1);
    while (rd32(s + S_SYNC) & 1) ;
    wr32(s + S_CTRLA, 3u << 2 | dopo << 16 | 2u << 20);         /* host, mode 0, high bit first, data in on pad 2 */
    wr32(s + S_CTRLB, rx ? RXEN : 0);
    while (rd32(s + S_SYNC) & 4) ;
    wr8(s + S_BAUD, baud);
    wr32(s + S_CTRLA, rd32(s + S_CTRLA) | 2);
    while (rd32(s + S_SYNC) & 6) ;      /* on, and the receiver too */
}

static void spi_speed(uint32_t s, int baud)
{
    wr32(s + S_CTRLA, rd32(s + S_CTRLA) & ~2u);
    while (rd32(s + S_SYNC) & 2) ;
    wr8(s + S_BAUD, baud);
    wr32(s + S_CTRLA, rd32(s + S_CTRLA) | 2);
    while (rd32(s + S_SYNC) & 2) ;
}

static void dma_start(int c, uint32_t trig, uint32_t ctrl, const void *src, volatile void *dst, uint32_t n)
{
    dma_t *d = &desc[c];
    d->ctrl = (uint16_t)(DESC_VALID | ctrl);
    d->count = (uint16_t)n;
    /* a moving address is given by its end */
    d->src = (uint32_t)(uintptr_t)src + (ctrl & DESC_SRCINC ? n : 0);
    d->dst = (uint32_t)(uintptr_t)dst + (ctrl & DESC_DSTINC ? n : 0);
    d->next = 0;
    __asm__ volatile("dmb" ::: "memory");
    wr8(DMA_INTFLAG(c), TERR | TCMPL);
    wr32(DMA_CTRLA(c), trig << 8 | DMA_BURST);
    wr32(DMA_CTRLA(c), trig << 8 | DMA_BURST | DMA_ENABLE);
}

/* ---------------------------------------------------------------- LCD: ILI9341 */

static void lcd_flush(void) { while (!(rd8(SERCOM7 + S_INTFLAG) & TXC)) ; }
static void lcd_byte(uint8_t v)
{
    while (!(rd8(SERCOM7 + S_INTFLAG) & DRE)) ;
    wr32(SERCOM7 + S_DATA, v);
}
static void lcd_cmd(uint8_t c, const uint8_t *arg, int n)
{
    low(LCD_DC);
    lcd_byte(c);
    lcd_flush();
    high(LCD_DC);
    while (n--) lcd_byte(*arg++);
    lcd_flush();
}

static void lcd_window(int x, int w, int y, int h)
{
    int x1 = x + w - 1, y1 = y + h - 1;
    /* the panel's own scan: its columns are our rows, its lines our columns */
    lcd_cmd(0x2A, (uint8_t[]){ 0, (uint8_t)y, 0, (uint8_t)y1 }, 4);
    lcd_cmd(0x2B, (uint8_t[]){ (uint8_t)(x >> 8), (uint8_t)x, (uint8_t)(x1 >> 8), (uint8_t)x1 }, 4);
    lcd_cmd(0x2C, 0, 0);
}

void hal_lcd_start(const uint16_t *px, int x, int n)
{
    lcd_window(x, n, 0, 240);
    dma_start(DMA_LCD, TRIG_SERCOM7_TX, DESC_SRCINC, px, (void *)(SERCOM7 + S_DATA), (uint32_t)n * 480);
}
/* Its scroll register counts lines the way the glass is wired, against our columns. */
void hal_lcd_scroll(int off)
{
    int line = off ? 320 - off : 0;
    lcd_cmd(0x37, (uint8_t[]){ (uint8_t)(line >> 8), (uint8_t)line }, 2);
}
int hal_lcd_done(void)
{
    uint8_t f = rd8(DMA_INTFLAG(DMA_LCD));
    if (rd32(DMA_CTRLA(DMA_LCD)) & DMA_ENABLE && !(f & (TCMPL | TERR))) return 0;
    return !!(rd8(SERCOM7 + S_INTFLAG) & TXC);
}

void lcd_fill(int x, int y, int w, int h, uint16_t c)
{
    while (!hal_lcd_done()) ;
    lcd_window(x, w, y, h);
    for (int i = 0; i < w * h; i++) { lcd_byte((uint8_t)(c >> 8)); lcd_byte((uint8_t)c); }
    lcd_flush();
}

/* 5 columns a letter, lowest bit on top; from ' ' to 'Z' */
static const uint8_t font[][5] = {
    {0,0,0,0,0},{0,0,95,0,0},{0,7,0,7,0},{20,127,20,127,20},{36,42,127,42,18},{35,19,8,100,98},{54,73,85,34,80},{0,5,3,0,0},
    {0,28,34,65,0},{0,65,34,28,0},{20,8,62,8,20},{8,8,62,8,8},{0,80,48,0,0},{8,8,8,8,8},{0,96,96,0,0},{32,16,8,4,2},
    {62,81,73,69,62},{0,66,127,64,0},{66,97,81,73,70},{33,65,69,75,49},{24,20,18,127,16},{39,69,69,69,57},{60,74,73,73,48},
    {1,113,9,5,3},{54,73,73,73,54},{6,73,73,41,30},{0,54,54,0,0},{0,86,54,0,0},{8,20,34,65,0},{20,20,20,20,20},{0,65,34,20,8},
    {2,1,81,9,6},{50,73,121,65,62},{126,17,17,17,126},{127,73,73,73,54},{62,65,65,65,34},{127,65,65,34,28},{127,73,73,73,65},
    {127,9,9,9,1},{62,65,73,73,122},{127,8,8,8,127},{0,65,127,65,0},{32,64,65,63,1},{127,8,20,34,65},{127,64,64,64,64},
    {127,2,12,2,127},{127,4,8,16,127},{62,65,65,65,62},{127,9,9,9,6},{62,65,81,33,94},{127,9,25,41,70},{70,73,73,73,49},
    {1,1,127,1,1},{63,64,64,64,63},{31,32,64,32,31},{63,64,56,64,63},{99,20,8,20,99},{7,8,112,8,7},{97,81,73,69,67} };

void lcd_text(int x, int y, int z, const char *s, uint16_t c)
{
    for (; *s; s++, x += 6 * z)
        for (int i = 0; i < 5; i++)
            for (int j = 0; j < 7; j++)
                if (*s >= ' ' && *s <= 'Z' && font[*s - ' '][i] >> j & 1) lcd_fill(x + i * z, y + j * z, z, z, c);
}

void lcd_speed(int baud) { while (!hal_lcd_done()) ; spi_speed(SERCOM7, baud); }

static void lcd_begin(void)
{
    /* Seeed's settings for this panel: command, count, values */
    static const uint8_t set[] = {
        0xEF,3,0x03,0x80,0x02, 0xCF,3,0x00,0xC1,0x30, 0xED,4,0x64,0x03,0x12,0x81, 0xE8,3,0x85,0x00,0x78,
        0xCB,5,0x39,0x2C,0x00,0x34,0x02, 0xF7,1,0x20, 0xEA,2,0x00,0x00, 0xC0,1,0x23, 0xC1,1,0x10, 0xC5,2,0x3E,0x28, 0xC7,1,0x86,
        0x36,1,0xC8,                    /* scan: down our columns, upright on the Wio, blue first */
        0x33,6,0x00,0x00,0x01,0x40,0x00,0x00,   /* all 320 lines scroll */
        0x3A,1,0x55,                    /* 16 bits a pixel */
        0xB1,2,0x00,0x13, 0xB6,3,0x08,0x82,0x27, 0xF2,1,0x00, 0x26,1,0x01,
        0xE0,15,0x0F,0x31,0x2B,0x0C,0x0E,0x08,0x4E,0xF1,0x37,0x07,0x10,0x03,0x0E,0x09,0x00,
        0xE1,15,0x00,0x0E,0x14,0x03,0x11,0x07,0x31,0xC1,0x48,0x08,0x0F,0x0C,0x31,0x36,0x0F };
    output(LCD_LIGHT, 0);
    output(LCD_CS, 1);
    output(LCD_DC, 1);
    output(LCD_RESET, 1);
    peripheral(LCD_MOSI, MUX_D);
    peripheral(LCD_SCK, MUX_D);
    spi_begin(SERCOM7, CH_SERCOM7, 2, LCD_BAUD, 0);
    delay_ms(5);
    low(LCD_RESET);
    delay_ms(1);
    high(LCD_RESET);
    delay_ms(120);
    low(LCD_CS);                        /* alone on its wires: stays selected */
    /* TXC only rises after a first byte: send a no-op without waiting for it */
    low(LCD_DC);
    lcd_byte(0x00);
    lcd_flush();
    for (const uint8_t *p = set; p < set + sizeof set; p += 2 + p[1]) lcd_cmd(p[0], p + 2, p[1]);
    lcd_cmd(0x11, 0, 0);
    delay_ms(120);
    lcd_fill(0, 0, 320, 240, 0);
    lcd_cmd(0x29, 0, 0);
    high(LCD_LIGHT);
}

/* ---------------------------------------------------------------- microSD, in SPI mode */

/* A transfer runs by itself: SysTick looks for a block's start token, then the
 * DMA fetches the block, summing it on the way, and its interrupt goes on to
 * the next one, or fetches the same one again if the sum is not the card's. */
enum { SD_IDLE, SD_TOKEN, SD_DATA };
static struct {
    volatile uint8_t state;
    uint8_t blocks;                     /* the card counts in blocks, not bytes */
    uint8_t baud, tries;
    uint8_t *buf;
    uint32_t at, left, waited, base, size;      /* base: the file's first sector on the card */
    uint32_t rereads;
    const char *volatile err;
} sd;
static const uint8_t ones = 0xFF;
#define TOKEN_US 20

static uint8_t sd_byte(uint8_t v)
{
    while (!(rd8(SERCOM6 + S_INTFLAG) & DRE)) ;
    wr32(SERCOM6 + S_DATA, v);
    while (!(rd8(SERCOM6 + S_INTFLAG) & RXC)) ;
    v = (uint8_t)rd32(SERCOM6 + S_DATA);
    while (!(rd8(SERCOM6 + S_INTFLAG) & TXC)) ;         /* the last bit is in half a clock before the clock is done */
    return v;
}

/* The card changes its data on the falling edge, up to 14 ns late, and the chip
 * wants it 18 ns early: too much for half a clock at 25 MHz, fine for a whole one.
 * So listen in SPI mode 1, which samples on the next falling edge. But the card
 * samples on the rising edge, where mode 1 changes our data: talk in mode 0, and
 * while listening keep that wire high by hand. The clock wire is held low by hand
 * during the change, since the SPI unit lets go of it. */
static void sd_mode(int listen)
{
    wr8(PORT_REG(SD_SCK, PINCFG) + (SD_SCK & 31), DRVSTR);
    wr8(PORT_REG(SD_MOSI, PINCFG) + (SD_MOSI & 31), DRVSTR);
    wr32(SERCOM6 + S_CTRLA, rd32(SERCOM6 + S_CTRLA) & ~2u);
    while (rd32(SERCOM6 + S_SYNC) & 2) ;
    uint32_t a = rd32(SERCOM6 + S_CTRLA) & ~(uint32_t)CPHA;
    if (listen && SD_LATE) a |= CPHA;
    wr32(SERCOM6 + S_CTRLA, a);
    wr8(SERCOM6 + S_BAUD, sd.baud);
    wr32(SERCOM6 + S_CTRLA, a | 2);
    while (rd32(SERCOM6 + S_SYNC) & 6) ;                /* on, and the receiver too */
    wr8(PORT_REG(SD_SCK, PINCFG) + (SD_SCK & 31), PMUXEN | INEN | DRVSTR);
    if (!listen) wr8(PORT_REG(SD_MOSI, PINCFG) + (SD_MOSI & 31), PMUXEN | INEN | DRVSTR);
}

static uint8_t sd_cmd(int c, uint32_t arg)
{
    uint8_t r = 0xFF;
    if (c != 12) sd_byte(0xFF);
    sd_mode(0);
    sd_byte((uint8_t)(0x40 | c));
    for (int i = 24; i >= 0; i -= 8) sd_byte((uint8_t)(arg >> i));
    sd_byte(c == 0 ? 0x95 : c == 8 ? 0x87 : 0x01);      /* checksums matter only before SPI mode is set */
    sd_mode(1);
    if (c == 12) sd_byte(0xFF);                         /* a stuffing byte */
    for (int i = 0; i < 10 && (r = sd_byte(0xFF)) & 0x80; i++) ;
    return r;
}

static void tick(int on) { wr32(SYST_CVR, 0); wr32(SYST_CSR, on ? 7 : 0); }

static void sd_stop(void)
{
    tick(0);
    sd_cmd(12, 0);
    for (uint32_t t = 0; sd_byte(0xFF) != 0xFF && t < 100000; t++) ;    /* busy: microseconds as a rule */
    high(SD_CS);
    sd_byte(0xFF);                      /* the card lets go of the wire on a clock */
}
static void sd_finish(const char *err)
{
    sd_stop();
    if (err) sd.err = err;
    sd.state = SD_IDLE;
}

/* ask for what is left, up to four times for the same block */
static void sd_go(void)
{
    for (;;) {
        sd.waited = 0;
        low(SD_CS);
        if (sd_cmd(18, sd.blocks ? sd.at : sd.at * 512) == 0) break;
        if (++sd.tries > 3) { sd_finish("CARD REFUSED"); return; }
        sd.rereads++;
        sd_stop();
    }
    sd.state = SD_TOKEN;
    tick(1);
}
static void sd_again(const char *err)
{
    if (++sd.tries > 3) { sd_finish(err); return; }
    sd.rereads++;
    sd_stop();
    sd_go();
}

/* the card's checksum of a block, CRC-16 with 0x1021 from 0, the slow way */
static uint16_t crc16(const uint8_t *p, int n)
{
    uint16_t c = 0;
    while (n--) {
        uint8_t x = (uint8_t)(c >> 8 ^ *p++);
        x ^= x >> 4;
        c = (uint16_t)(c << 8 ^ x << 12 ^ x << 5 ^ x);
    }
    return c;
}

void SysTick_Handler(void)
{
    if (sd.state != SD_TOKEN) { tick(0); return; }
    uint8_t v = 0xFF;
    for (int i = 0; i < 4 && v == 0xFF; i++) v = sd_byte(0xFF);
    if (v == 0xFF) {
        if (++sd.waited > 500000 / TOKEN_US) sd_finish("CARD TOO SLOW");
        return;
    }
    if (v != 0xFE) { sd_again("CARD READ ERROR"); return; }
    tick(0);
    wr8(DMAC_CRCSRC, CRC_OFF);          /* the sum can only be set while it is off */
    wr32(DMAC_CRCSUM, 0);
    wr8(DMAC_CRCSRC, CRC_CHANNEL + DMA_SD_RX);
    sd.state = SD_DATA;
    dma_start(DMA_SD_RX, TRIG_SERCOM6_RX, DESC_DSTINC, (void *)(SERCOM6 + S_DATA), sd.buf, 512);
    dma_start(DMA_SD_TX, TRIG_SERCOM6_TX, 0, &ones, (void *)(SERCOM6 + S_DATA), 512);
}

void DMAC_0_Handler(void)               /* a block is in */
{
    uint8_t f = rd8(DMA_INTFLAG(DMA_SD_RX));
    wr8(DMA_INTFLAG(DMA_SD_RX), TERR | TCMPL);
    if (sd.state != SD_DATA) return;
    uint16_t sum = (uint16_t)(sd_byte(0xFF) << 8);
    sum |= sd_byte(0xFF);
    if (f & TERR) { sd_finish("DMA ERROR"); return; }
    /* on a mismatch the CPU has the last word: should the DMA's sum not work as
     * the datasheet reads, cards only get slower */
    if ((uint16_t)rd32(DMAC_CRCSUM) != sum) {
        __asm__ volatile("" ::: "memory");
        if (crc16(sd.buf, 512) != sum) { sd_again("CARD CHECKSUM"); return; }
    }
    sd.buf += 512;
    sd.at++;
    sd.tries = 0;
    if (!--sd.left) { sd_finish(0); return; }
    sd.waited = 0;
    sd.state = SD_TOKEN;
    tick(1);
    SysTick_Handler();                  /* the next block is often there already */
}

static void read_start(uint32_t sector, uint32_t n, void *buf)
{
    sd.buf = buf;
    sd.at = sector;
    sd.left = n;
    sd.tries = 0;
    sd_go();
}
void hal_sd_start(uint32_t sector, uint32_t n, void *buf)
{
    if ((sector + n) * (uint64_t)512 > sd.size + 511ull) { sd.err = "PAST FILE END"; return; }
    read_start(sd.base + sector, n, buf);
}
int hal_sd_done(void)
{
#ifdef WIO_MODEL
    (void)rd32(DWT_CYCCNT);             /* the model's time only passes on register accesses */
#endif
    if (sd.state != SD_IDLE) return 0;
    __asm__ volatile("" ::: "memory");  /* the DMA filled the buffer behind the compiler's back */
    return 1;
}
const char *sd_error(void) { return sd.err; }
uint32_t sd_rereads(void) { return sd.rereads; }

static const char *read_now(uint32_t sector, uint32_t n, void *buf)
{
    read_start(sector, n, buf);
    while (!hal_sd_done()) (void)hal_us();
    return sd.err;
}

const char *sd_begin(void)
{
    memset(&sd, 0, sizeof sd);
    sd.baud = 124;                      /* 400 kHz until it is awake */
    output(SD_CS, 1);
    output(SD_SCK, 0);                  /* what these two are while the SPI unit is off them */
    output(SD_MOSI, 1);
    peripheral(SD_MOSI, MUX_C);
    peripheral(SD_SCK, MUX_C);
    peripheral(SD_MISO, MUX_C);
    wr8(PORT_REG(SD_MISO, PINCFG) + (SD_MISO & 31), PMUXEN | INEN | PULLEN);    /* an empty slot reads all ones */
    high(SD_MISO);
    spi_begin(SERCOM6, CH_SERCOM6, 0, sd.baud, 1);
    sd_mode(1);
    delay_ms(2);
    for (int i = 0; i < 10; i++) sd_byte(0xFF);
    low(SD_CS);
    int r = 0xFF, v2 = 0;
    for (int i = 0; i < 20 && r != 1; i++) r = sd_cmd(0, 0);
    if (r != 1) { high(SD_CS); return "NO CARD"; }
    if (sd_cmd(8, 0x1AA) == 1) {
        uint32_t v = 0;
        for (int i = 0; i < 4; i++) v = v << 8 | sd_byte(0xFF);
        if ((v & 0xFFF) != 0x1AA) { high(SD_CS); return "CARD VOLTAGE"; }
        v2 = 1;
    }
    for (uint32_t t = hal_us(); ; ) {
        sd_cmd(55, 0);
        if ((r = sd_cmd(41, v2 ? 1u << 30 : 0)) == 0) break;
        if (hal_us() - t > 2000000) { high(SD_CS); return "CARD WILL NOT WAKE"; }
    }
    if (v2 && sd_cmd(58, 0) == 0) {
        sd.blocks = sd_byte(0xFF) >> 6 & 1;
        for (int i = 0; i < 3; i++) sd_byte(0xFF);
    }
    if (!sd.blocks) sd_cmd(16, 512);
    high(SD_CS);
    sd_byte(0xFF);
    sd.baud = SD_BAUD;
    sd_mode(1);
    return 0;
}

static uint32_t u16(const uint8_t *p) { return p[0] | (uint32_t)p[1] << 8; }
static uint32_t u32(const uint8_t *p) { return u16(p) | u16(p + 2) << 16; }

/* Find a file in the first folder of a FAT32 card, and check it lies in one piece. */
const char *sd_find(const char name[11], uint32_t *size, void *buf, uint32_t blocks)
{
    uint8_t *b = buf;
    const char *e = read_now(0, 1, b);
    if (e) return e;
    if (u16(b + 510) != 0xAA55) return "FORMAT CARD AS FAT32";
    uint32_t part = 0;
    if (memcmp(b + 82, "FAT32", 5)) {                   /* a partition table, not a volume */
        if (b[450] != 0x0B && b[450] != 0x0C) return "FORMAT CARD AS FAT32";
        part = u32(b + 454);
        if ((e = read_now(part, 1, b))) return e;
        if (memcmp(b + 82, "FAT32", 5)) return "FORMAT CARD AS FAT32";
    }
    uint32_t per = b[13], fat = part + u16(b + 14), data = fat + b[16] * u32(b + 36), c = u32(b + 44), first = 0;
    if (u16(b + 11) != 512 || !per) return "FORMAT CARD AS FAT32";
    for (int guard = 0; !first && c >= 2 && c < 0x0FFFFFF8 && guard < 64; guard++) {
        for (uint32_t s = 0; s < per && !first; s++) {
            if ((e = read_now(data + (c - 2) * per + s, 1, b))) return e;
            for (int i = 0; i < 512 && !first; i += 32) {
                if (!b[i]) return "FILE NOT ON CARD";
                if (b[i] == 0xE5 || b[i + 11] & 0x18 || memcmp(b + i, name, 11)) continue;
                first = u16(b + i + 20) << 16 | u16(b + i + 26);
                sd.size = u32(b + i + 28);
            }
        }
        if (first) break;
        if ((e = read_now(fat + c / 128, 1, b))) return e;
        c = u32(b + c % 128 * 4) & 0x0FFFFFFF;
    }
    if (first < 2) return "FILE NOT ON CARD";
    uint32_t n = (uint32_t)((sd.size + (uint64_t)per * 512 - 1) / (per * 512)), at = ~0u;
    uint32_t last = first + n - 1, got = 0;             /* the links: 4 bytes a cluster, many blocks at a time */
    for (c = first; c < last; c++) {
        if (at == ~0u || c / 128 >= at + got) {
            at = c / 128;
            got = (last - 1) / 128 - at + 1;
            if (got > blocks) got = blocks;
            if ((e = read_now(fat + at, got, b))) return e;
        }
        if ((u32(b + (c - at * 128) * 4) & 0x0FFFFFFF) != c + 1) return "FILE IN PIECES";
    }
    sd.base = data + (first - 2) * per;
    *size = sd.size;
    return 0;
}

/* ---------------------------------------------------------------- buttons */

static const struct { uint8_t pin, bit; } key[] = {
    { PD(20), BTN_UP }, { PD(8), BTN_DOWN }, { PD(12), BTN_LEFT }, { PD(9), BTN_RIGHT }, { PD(10), BTN_PRESS },
    /* on top, the Wio's C is the left button and its A the right one (from a forum post, not Seeed):
     * the player's BTN_A steps left and BTN_C right */
    { PC(28), BTN_A }, { PC(27), BTN_B }, { PC(26), BTN_C } };

uint32_t hal_buttons(void)
{
    uint32_t c = ~rd32(PORT_REG(PC(0), PIN_IN)), d = ~rd32(PORT_REG(PD(0), PIN_IN)), b = 0;
    for (unsigned i = 0; i < sizeof key / sizeof key[0]; i++)
        if ((key[i].pin >= PD(0) ? d : c) & PORT_BIT(key[i].pin)) b |= key[i].bit;
    return b;
}

void board_start(void)
{
    clocks();
    wr32(MCLK_APBDMASK, rd32(MCLK_APBDMASK) | 1u << 2 | 1u << 3);       /* SERCOM6, SERCOM7 */
    for (unsigned i = 0; i < sizeof key / sizeof key[0]; i++) pull_up(key[i].pin);
    wr32(DMAC_CTRL, 0);
    wr32(DMAC_CTRL, 1);                 /* reset */
    while (rd32(DMAC_CTRL) & 1) ;
    wr32(DMAC_BASE, (uint32_t)(uintptr_t)desc);
    wr32(DMAC_WRB, (uint32_t)(uintptr_t)wrb);
    wr32(DMAC_CTRL, 0xF02);             /* on, all four priorities */
    wr8(DMA_INTENSET(DMA_SD_RX), TERR | TCMPL);
    wr32(NVIC_ISER(0), 1u << 31);       /* DMAC channel 0 */
    wr32(SYST_RVR, TOKEN_US * MHZ - 1);
    lcd_begin();
}
