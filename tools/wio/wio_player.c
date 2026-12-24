/* Baked-panorama Doom player for the Wio Terminal (SAMD51, 192 KiB RAM).
 *
 * Every standing spot has one 360-degree picture on the microSD card, cut into
 * 32 tiles. Turning slides a window over the tiles already in RAM; walking
 * streams the 8-9 tiles the next spot's view needs. There is no framebuffer:
 * a panorama column maps to a screen column by one stretch, so columns go from
 * the tile cache through the palette into a small strip and out to the LCD.
 * Portable C99: no heap, no OS, hardware only through wio_hal.h. */
#include "wio_player.h"
#include "wio_hal.h"
#include <math.h>
#include <string.h>

/* Cortex-M4 cycles, fitted to m4_sim.py's count of this file's ARM code (slow
 * case for every instruction). Only the PC simulation uses them. */
#define CYC_PIXEL 13
#define CYC_COLUMN 40
#define CYC_LZ_OUT 8                    /* per byte written */
#define CYC_LZ_SEQ 68                   /* per literal-run + match pair */

#define NONE 0xFFFFFFFFu
#define KEY(spot, tile) (((uint32_t)(spot) << 5) | (uint32_t)(tile))

enum { RB_FREE, RB_READING, RB_READY };

static struct {
    uint8_t slot[SLOTS][TILE_BYTES];
    uint8_t rbuf[2][RBUF_BYTES];
    uint16_t strip[2][STRIP_W * LCD_H];
    uint32_t key[SLOTS];                /* what a slot holds, or will once unpacked */
    uint8_t loaded[SLOTS];
    struct { uint8_t state, slot; uint16_t size; } rb[2];
    uint16_t col_yaw[LCD_W];            /* angle of each screen column from the middle */
    uint32_t col_step[LCD_W];           /* 16.16 panorama rows per screen row */
    uint16_t pal[256];                  /* a copy: read for every pixel, and external flash is slow */
    const wio_index_t *ix;
    const uint32_t *sector;
    const uint16_t *size;
    const int16_t *grid;
    int load_spot;
    float walk, turn;                   /* world units / s, yaw units / s */
    float yawf;
    uint32_t last_us;
    int which, dirty, turning;
    wio_stats_t st;
} g;

/* ---------------------------------------------------------------- unpacking */

/* One LZ4 block. Checks every bound: a bad card must not scribble on RAM. */
static int lz4_unpack(const uint8_t *s, uint32_t n, uint8_t *d, uint32_t cap, uint32_t *seqs)
{
    const uint8_t *se = s + n;
    uint8_t *d0 = d, *de = d + cap;
    uint32_t count = 0;
    while (s < se) {
        uint32_t tok = *s++, len = tok >> 4, b;
        count++;
        if (len == 15)
            do { if (s >= se) return -1; b = *s++; len += b; } while (b == 255);
        if (len > (uint32_t)(se - s) || len > (uint32_t)(de - d)) return -1;
        memcpy(d, s, len);
        d += len; s += len;
        if (s >= se) break;             /* the last sequence is literals only */
        if (se - s < 2) return -1;
        uint32_t off = s[0] | (uint32_t)s[1] << 8;
        s += 2;
        len = tok & 15;
        if (len == 15)
            do { if (s >= se) return -1; b = *s++; len += b; } while (b == 255);
        len += 4;
        if (!off || off > (uint32_t)(d - d0) || len > (uint32_t)(de - d)) return -1;
        const uint8_t *m = d - off;
        while (len--) *d++ = *m++;
    }
    *seqs = count;
    return (int)(d - d0);
}

/* ---------------------------------------------------------------- the cache */

static int find(uint32_t key)
{
    for (int i = 0; i < SLOTS; i++)
        if (g.key[i] == key) return i;
    return -1;
}

/* The tiles a view at this yaw touches: first tile, and how many. */
static int view_range(uint16_t yaw, int *n)
{
    uint32_t c0 = (uint16_t)(yaw + g.col_yaw[0]) >> 6;
    uint32_t c1 = (uint16_t)(yaw + g.col_yaw[LCD_W - 1]) >> 6;
    int a = (int)(c0 / TILE_W), b = (int)(c1 / TILE_W);
    *n = ((b - a) & (TILE_N - 1)) + 1;
    return a;
}

static int in_view(uint32_t key, int spot, uint16_t yaw)
{
    int n, a = view_range(yaw, &n);
    return (int)(key >> 5) == spot && (((int)(key & 31) - a) & (TILE_N - 1)) < n;
}

static int complete(int spot, uint16_t yaw)
{
    int n, a = view_range(yaw, &n);
    for (int i = 0; i < n; i++) {
        int s = find(KEY(spot, (a + i) & (TILE_N - 1)));
        if (s < 0 || !g.loaded[s]) return 0;
    }
    return 1;
}

/* A slot that can be overwritten: never one on screen or being filled. The
 * loading spot's tiles are given up only for the shown spot's (urgent). */
static int victim(int urgent)
{
    int spare = -1;
    for (int i = 0; i < SLOTS; i++) {
        uint32_t k = g.key[i];
        if (k == NONE) return i;
        if (!g.loaded[i]) continue;
        if (in_view(k, g.st.shown_spot, g.st.shown_yaw) || in_view(k, g.st.shown_spot, g.st.yaw)) continue;
        if (in_view(k, g.load_spot, g.st.yaw)) { if (urgent) spare = i; continue; }
        return i;
    }
    return spare;
}

static int start_read(int rb, int spot, int tile, int urgent)
{
    int s = victim(urgent);
    if (s < 0) return 0;
    const uint16_t *sz = g.size + spot * TILE_N;
    uint32_t sec = g.sector[spot];
    for (int i = 0; i < tile; i++) sec += (sz[i] + SECTOR - 1u) / SECTOR;
    uint32_t n = (sz[tile] + SECTOR - 1u) / SECTOR;
    g.key[s] = KEY(spot, tile);
    g.loaded[s] = 0;
    g.rb[rb].state = RB_READING;
    g.rb[rb].slot = (uint8_t)s;
    g.rb[rb].size = sz[tile];
    g.st.sd_bytes += n * SECTOR;
    hal_sd_start(sec, n, g.rbuf[rb]);
    return 1;
}

static int read_missing(int rb, int spot, uint16_t yaw, int urgent)
{
    int n, a = view_range(yaw, &n);
    for (int i = 0; i < n; i++) {
        int t = (a + i) & (TILE_N - 1);
        if (find(KEY(spot, t)) < 0) return start_read(rb, spot, t, urgent);
    }
    return 0;
}

/* While turning, fetch the shown spot's next tile before it comes into view. */
static int read_ahead(int rb)
{
    int n, a = view_range(g.st.yaw, &n);
    if (!g.turning) return 0;
    int t = (g.turning > 0 ? a + n : a - 1) & (TILE_N - 1);
    return find(KEY(g.st.shown_spot, t)) < 0 && start_read(rb, g.st.shown_spot, t, 0);
}

/* Keep the card busy and unpack what has arrived. Called between strips. */
static void pump(void)
{
    int reading = 0;
    for (int i = 0; i < 2; i++)
        if (g.rb[i].state == RB_READING) {
            if (hal_sd_done()) g.rb[i].state = RB_READY; else reading = 1;
        }
    for (int i = 0; i < 2 && !reading; i++)
        if (g.rb[i].state == RB_FREE) {
            reading = read_missing(i, g.st.shown_spot, g.st.yaw, 1)
                   || read_missing(i, g.load_spot, g.st.yaw, 0)
                   || read_ahead(i);
            break;
        }
    for (int i = 0; i < 2; i++)
        if (g.rb[i].state == RB_READY) {
            int s = g.rb[i].slot;
            uint32_t seqs = 0;
            if (lz4_unpack(g.rbuf[i], g.rb[i].size, g.slot[s], TILE_BYTES, &seqs) != TILE_BYTES) {
                g.st.errors++;
                g.key[s] = NONE;
            }
            uint32_t c = TILE_BYTES * CYC_LZ_OUT + seqs * CYC_LZ_SEQ;
            g.st.cyc_unpack += c;
            hal_charge(c);
            g.loaded[s] = 1;
            g.rb[i].state = RB_FREE;
            g.st.tiles++;
            break;                      /* one a call, so strips keep flowing */
        }
}

/* ---------------------------------------------------------------- drawing */

void wio_draw_column(uint16_t *d, const uint8_t *src, const uint16_t *pal, uint32_t step)
{
    uint32_t f = (120u << 16) - step * 119u - (step >> 1);
    for (int y = LCD_H; y; y--) {
        *d++ = pal[src[f >> 16]];
        f += step;
    }
}

static void draw(void)
{
    const uint8_t *tile[TILE_N];
    int n, a = view_range(g.st.shown_yaw, &n);
    for (int i = 0; i < n; i++) {
        int t = (a + i) & (TILE_N - 1);
        tile[t] = g.slot[find(KEY(g.st.shown_spot, t))];
    }
    for (int x = 0; x < LCD_W; x += STRIP_W) {
        uint16_t *d = g.strip[g.which];
        for (int i = 0; i < STRIP_W; i++, d += LCD_H) {
            uint32_t c = (uint16_t)(g.st.shown_yaw + g.col_yaw[x + i]) >> 6;
            wio_draw_column(d, tile[c / TILE_W] + (c % TILE_W) * LCD_H, g.pal, g.col_step[x + i]);
        }
        uint32_t cy = STRIP_W * (LCD_H * CYC_PIXEL + CYC_COLUMN);
        g.st.cyc_draw += cy;
        hal_charge(cy);
        do pump(); while (!hal_lcd_done());
        hal_lcd_start(g.strip[g.which], x, STRIP_W);
        g.which ^= 1;
    }
    g.st.frames++;
}

/* ---------------------------------------------------------------- the game */

static int spot_at(float x, float y)
{
    float s = g.ix->spacing;
    int i = (int)floorf(x / s + 0.5f), j = (int)floorf(y / s + 0.5f);
    if (i < 0 || j < 0 || i >= g.ix->nx || j >= g.ix->ny) return -1;
    return g.grid[j * g.ix->nx + i];
}

static void simulate(float dt)
{
    uint32_t b = hal_buttons();
    float turn = (float)(!!(b & BTN_RIGHT) - !!(b & BTN_LEFT));
    float fwd = (float)(!!(b & BTN_UP) - !!(b & BTN_DOWN));
    float side = (float)(!!(b & BTN_C) - !!(b & BTN_A));
    g.turning = (int)turn;
    g.yawf += turn * g.turn * dt;
    if (g.yawf < 0) g.yawf += 65536.0f;
    if (g.yawf >= 65536.0f) g.yawf -= 65536.0f;
    g.st.yaw = (uint16_t)g.yawf;
    if (fwd == 0 && side == 0) return;
    float th = g.yawf * (6.2831853f / 65536.0f), c = cosf(th), s = sinf(th);
    float k = g.walk * dt * (fwd != 0 && side != 0 ? 0.7071f : 1.0f);
    float x = (float)g.st.x / 65536.0f, y = (float)g.st.y / 65536.0f;
    float dx = (fwd * c - side * s) * k, dy = (-fwd * s - side * c) * k;
    if (spot_at(x + dx, y) >= 0) x += dx;       /* slide along walls */
    if (spot_at(x, y + dy) >= 0) y += dy;
    g.st.x = (int32_t)(x * 65536.0f);
    g.st.y = (int32_t)(y * 65536.0f);
    g.st.want_spot = spot_at(x, y);
}

int wio_init(const void *flash, float x, float y, uint16_t yaw, float walk, float turn_deg)
{
    memset(&g, 0, sizeof g);
    g.ix = flash;
    if (g.ix->magic != WIO_MAGIC) return -1;
    memcpy(g.pal, g.ix->pal, sizeof g.pal);
    g.sector = (const uint32_t *)(g.ix + 1);
    g.size = (const uint16_t *)(g.sector + g.ix->spots);
    g.grid = (const int16_t *)(g.size + (uint32_t)g.ix->spots * TILE_N);
    for (int i = 0; i < SLOTS; i++) g.key[i] = NONE;
    const float R = PANO_W / 6.2831853f;        /* focal length = the panorama's radius */
    for (int i = 0; i < LCD_W; i++) {
        float a = atanf((i + 0.5f - LCD_W / 2) / R);
        g.col_yaw[i] = (uint16_t)(int32_t)floorf(a * (65536.0f / 6.2831853f) + 0.5f);
        g.col_step[i] = (uint32_t)(cosf(a) * 65536.0f);
    }
    g.walk = walk;
    g.turn = turn_deg * (65536.0f / 360.0f);
    g.yawf = yaw;
    g.st.yaw = g.st.shown_yaw = yaw;
    g.st.x = (int32_t)(x * 65536.0f);
    g.st.y = (int32_t)(y * 65536.0f);
    g.st.want_spot = g.st.shown_spot = g.load_spot = spot_at(x, y);
    if (g.st.want_spot < 0) return -2;
    while (!complete(g.st.shown_spot, yaw)) {
        pump();
        if (g.st.errors > 50) return -3;
    }
    g.last_us = hal_us();
    g.dirty = 1;
    return 0;
}

void wio_frame(void)
{
    uint32_t now = hal_us();
    float dt = (float)(now - g.last_us) * 1e-6f;
    g.last_us = now;
    if (dt > 0.1f) dt = 0.1f;
    simulate(dt);

    uint16_t yaw = g.st.yaw;
    int show = -1;
    if (complete(g.st.want_spot, yaw)) show = g.st.want_spot;
    else if (complete(g.load_spot, yaw)) show = g.load_spot;
    else if (complete(g.st.shown_spot, yaw)) show = g.st.shown_spot;
    if (show >= 0) {
        if (show != g.st.shown_spot) { g.st.new_spots++; g.dirty = 1; }
        if (yaw != g.st.shown_yaw) g.dirty = 1;
        g.st.shown_spot = show;
        g.st.shown_yaw = yaw;
    } else {
        g.st.held++;
    }
    /* finish a spot before chasing the next one, or a fast walk shows none */
    if (g.load_spot == g.st.shown_spot || complete(g.load_spot, yaw)) g.load_spot = g.st.want_spot;

    if (g.dirty) { draw(); g.dirty = 0; }
    else { hal_charge(12000); pump(); } /* nothing new: 0.1 ms, keep loading */
}

const wio_stats_t *wio_stats(void) { return &g.st; }
uint32_t wio_ram_bytes(void) { return sizeof g; }
