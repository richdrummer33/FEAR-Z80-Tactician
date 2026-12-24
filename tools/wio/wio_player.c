/* Baked-panorama Doom player for the Wio Terminal (SAMD51, 192 KiB RAM).
 *
 * Every standing spot has one 360-degree picture on the microSD card, cut into
 * 32 tiles. Turning slides a window over the tiles already in RAM; walking
 * streams the 8-9 tiles the next spot's view needs. Between spots the picture
 * is warped by its depth to where the player really stands: walls, floors and
 * ceilings all come down to straight walks through the panorama. There is no
 * framebuffer: columns go from the tile cache through the palette into a small
 * strip and out to the LCD.
 * Portable C99: no heap, no OS, hardware only through wio_hal.h. */
#include "wio_player.h"
#include "wio_hal.h"
#include <math.h>
#include <string.h>

/* Cortex-M4 cycles, fitted to m4_sim.py's count of this file's ARM code (slow
 * case for every instruction). Only the PC simulation uses them. */
#define CYC_PIXEL 15
#define CYC_COLUMN 2800                 /* the warp's sums */
#define CYC_LZ_OUT 8                    /* per byte written */
#define CYC_LZ_SEQ 68                   /* per literal-run + match pair */

#define NONE 0xFFFFFFFFu
#define KEY(spot, tile) (((uint32_t)(spot) << 5) | (uint32_t)(tile))

enum { RB_FREE, RB_READING, RB_READY };

static struct {
    uint8_t slot[SLOTS][SLOT_BYTES] __attribute__((aligned(4)));
    uint8_t rbuf[2][RBUF_BYTES];
    uint16_t strip[2][STRIP_W * LCD_H];
    uint32_t key[SLOTS];                /* what a slot holds, or will once unpacked */
    uint8_t loaded[SLOTS];
    struct { uint8_t state, slot, n; } rb[2];
    uint16_t col_yaw[LCD_W];            /* angle of each screen column from the middle */
    float col_cos[LCD_W];               /* panorama rows per screen row */
    const uint8_t *col[VIEW_TILES * TILE_W];    /* the view's panorama columns, left to right */
    uint16_t owner[VIEW_TILES * TILE_W];
    uint16_t pal[2][2][256];            /* for odd and even screen columns and rows, each rounded its own way: a dither */
    const wio_index_t *ix;
    const uint32_t *sector;
    const uint8_t *len;
    const uint16_t *cell;
    const uint16_t *grid;
    int load_spot, drew;
    uint16_t load_yaw;                  /* the view the next picture will need */
    float lead;                         /* how far ahead to load: seconds from one picture to the next */
    float walk, turn;                   /* world units / s, yaw units / s */
    float spin_up, spin_down, tap;      /* wio_ease() */
    float held, held_way;               /* how long the turn button is down, and which */
    float spin;                         /* yaw units / s now: it eases towards turn */
    float yawf, vx, vy, z;              /* z: eye height, eased over steps */
    uint32_t last_us, turn_us;
    int edge;                           /* black columns at each side: EDGE with scrolling, else 0 */
    int slide, off;                     /* the panel's scrolling: used at all; where it is, always even */
    uint16_t screen_yaw;                /* the yaw the picture on the panel is lined up with */
    int first, count;                   /* the tiles in col: the first, and their columns */
    int32_t shown_x, shown_y, shown_z;  /* where the picture was drawn for */
    int which, dirty, turning, flat;
    int slow;                           /* wio_slow() */
    int dark, eyes;                     /* wio_tune() */
    float bright;
    float seen, eye;                    /* the view's mean level, 0 to 255; how much the eye has opened up */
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
        if (in_view(k, g.load_spot, g.load_yaw) || in_view(k, g.load_spot, g.st.yaw)) { if (urgent) spare = i; continue; }
        return i;
    }
    return spare;
}

static int start_read(int rb, int spot, int tile, int urgent)
{
    int s = victim(urgent);
    if (s < 0) return 0;
    const uint8_t *len = g.len + spot * (TILE_N / 2);
    uint32_t sec = g.sector[spot];
    for (int i = 0; i < tile; i++) sec += len[i >> 1] >> (i & 1) * 4 & 15;
    uint32_t n = len[tile >> 1] >> (tile & 1) * 4 & 15;
    g.key[s] = KEY(spot, tile);
    g.loaded[s] = 0;
    g.rb[rb].state = RB_READING;
    g.rb[rb].slot = (uint8_t)s;
    g.rb[rb].n = (uint8_t)n;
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
                   || read_missing(i, g.load_spot, g.load_yaw, 0)
                   || read_missing(i, g.load_spot, g.st.yaw, 0)     /* should the turn stop */
                   || read_ahead(i);
            break;
        }
    for (int i = 0; i < 2; i++)
        if (g.rb[i].state == RB_READY) {
            int s = g.rb[i].slot;
            uint32_t seqs = 0, size = g.rbuf[i][0] | (uint32_t)g.rbuf[i][1] << 8;     /* a tile starts with its size */
            if (size > g.rb[i].n * (uint32_t)SECTOR - 2
                || lz4_unpack(g.rbuf[i] + 2, size, g.slot[s], SLOT_BYTES, &seqs) != (int)SLOT_BYTES) {
                g.st.errors++;
                g.key[s] = NONE;
            }
            uint32_t c = SLOT_BYTES * CYC_LZ_OUT + seqs * CYC_LZ_SEQ;
            g.st.cyc_unpack += c;
            hal_charge(c);
            g.loaded[s] = 1;
            g.rb[i].state = RB_FREE;
            g.st.tiles++;
            break;                      /* one a call, so strips keep flowing */
        }
}

/* ---------------------------------------------------------------- drawing */

/* Down one panorama column, from screen row y; pal: this screen column's two. f: 16.16
 * row, and its step. Returns the next f. */
typedef const uint16_t (*pals_t)[256];
static int32_t draw_wall(uint16_t *d, const uint8_t *src, pals_t pal, int y, int32_t f, int32_t step, int n)
{
    const uint16_t *p0 = pal[y & 1], *p1 = pal[~y & 1];
    for (; n >= 4; n -= 4, d += 4) {
        d[0] = p0[src[f >> 16]]; f += step;
        d[1] = p1[src[f >> 16]]; f += step;
        d[2] = p0[src[f >> 16]]; f += step;
        d[3] = p1[src[f >> 16]]; f += step;
    }
    if (n > 0) { d[0] = p0[src[f >> 16]]; f += step; }
    if (n > 1) { d[1] = p1[src[f >> 16]]; f += step; }
    if (n > 2) { d[2] = p0[src[f >> 16]]; f += step; }
    return f;
}

/* Down and across: floors and ceilings slide sideways, more the nearer. They
 * change column only every few rows, so go from one change to the next. */
static void draw_floor(uint16_t *d, const uint8_t *const *col, pals_t pal, int y,
                       int32_t f, int32_t step, int32_t c, int32_t cstep, int n)
{
    while (n > 0) {
        int m = n, left = cstep > 0 ? 0xFFFF - (c & 0xFFFF) : c & 0xFFFF, by = cstep > 0 ? cstep : -cstep;
        if (left < by * (n - 1)) m = left / by + 1;     /* rows before the column changes */
        f = draw_wall(d, col[c >> 16], pal, y, f, step, m);
        d += m;
        y += m;
        c += cstep * m;
        n -= m;
    }
}

#ifndef SPAN
#define SPAN 32
#endif

static float clampf(float v, float lo, float hi) { return v < lo ? lo : v > hi ? hi : v; }

/* 1 / distance of a run's surface, as seen at a row this far from eye level. */
static float nearness(uint16_t depth, float v)
{
    if (!(depth & 0x8000)) return depth * (1.0f / 524288);
    return (depth & 0x7FFF) * (1.0f / 16777216) * fabsf(v);
}

static const wio_runs_t *runs_of(int q) { return (const wio_runs_t *)(g.col[q - q % TILE_W] + TILE_BYTES); }

/* How much further round the wall at eye level in column q appears. */
static float eye_shift(int q, float right, uint16_t *near)
{
    const wio_runs_t *rn = runs_of(q);
    int k = q % TILE_W, i = rn->first[k + 1] - 1;
    while (i > rn->first[k] && rn->row[i] > LCD_H / 2) i--;
    *near = i < 0 || rn->depth[i] & 0x8000 ? 0 : rn->depth[i];
    float s = right * nearness(*near, 0);
    return PANO_R * (s + s * s * s * (1.0f / 6));
}

/* For every direction, which panorama column's wall the player sees there:
 * send each column where it now appears, the nearest wall wins. Directions no
 * column reaches were hidden from the spot: they get the farther neighbour. */
#define GAP 0x8000
static void find_owners(int count, float c, float s, float dx, float dy, float at0)
{
    uint16_t near[VIEW_TILES * TILE_W], none = 0xFFFF;
    int prev = 0, before = 0;
    for (int i = 0; i < count; i++) g.owner[i] = none;
    for (int q = 0; q < count; q++) {
        /* its direction: turn the tile edge's by q columns, in place */
        uint16_t w;
        float t = (q - at0) * (1.0f / PANO_R), t2 = t * t;
        float ct = 1 - t2 * (0.5f - t2 * (1.0f / 24)), st = t * (1 - t2 * ((1.0f / 6) - t2 * (1.0f / 120)));
        float ca = c * ct - s * st, sa = s * ct + c * st;
        int p = (int)floorf(q - eye_shift(q, dy * ca - dx * sa, &w) + 0.5f);
        int a = p, b = p;
        if (q && p > prev + 1 && w * 4 > before * 3 && before * 4 > w * 3) a = prev + 1;     /* same wall, grown: no holes */
        for (a = a < 0 ? 0 : a; a <= b && a < count; a++)
            if (g.owner[a] == none || w > near[a]) { g.owner[a] = (uint16_t)q; near[a] = w; }
        prev = p;
        before = w;
    }
    for (int i = 0; i < count; ) {
        if (g.owner[i] != none) { i++; continue; }
        int e = i;
        while (e < count && g.owner[e] == none) e++;
        int l = i ? i - 1 : e, r = e < count ? e : l;
        if (l >= count) l = r = 0;
        uint16_t o = near[r] < near[l] ? g.owner[r] : g.owner[l];
        while (i < e) g.owner[i++] = o == none ? GAP : o | GAP;
    }
}

/* One screen column, seen from `ahead` units along its ray, `right` units
 * beside and `up` above the spot. at: its panorama column in g.col if the player stood on the
 * spot. For a point at distance r from the spot, on a row v from eye level:
 *   the player sees it on row    (v + up * PANO_R / r) / (1 - ahead / r)
 *   and in the panorama it is    asin(right / r) further round. */
static void draw_column(uint16_t *d, pals_t pal, float at, float cosa, float ahead, float right, float up, float last)
{
    int q = g.owner[(int)(clampf(at, 0, last) + 0.5f)];
    if (q & GAP) {                              /* stretch what is behind it */
        uint16_t near;
        q &= ~GAP;
        at = q - eye_shift(q, right, &near);
    }
    int k = q % TILE_W;
    const wio_runs_t *rn = runs_of(q);
    float inv = 1.0f / cosa, r0 = 0, lift = up * PANO_R;
    int y = 0, i = rn->first[k], end = rn->first[k + 1];
    do {
        uint16_t depth = rn->depth[i];
        float r1 = LCD_H;
        int y1 = LCD_H;
        if (i + 1 < end) {                      /* an edge moves with the nearer of its two surfaces */
            r1 = rn->row[i + 1];
            float v = r1 - LCD_H / 2, a = nearness(depth, v), b = nearness(rn->depth[i + 1], v);
            if (b > a) a = b;
            float e = 1.0f - ahead * a;
            y1 = (int)(clampf((v + lift * a) * inv / (e < 0.1f ? 0.1f : e), -120, 120) + LCD_H / 2 + 0.5f);
        }
        float lo = r0, hi = r1 - 0.01f;
        if (y1 > y && !(depth & 0x8000)) {
            float n = nearness(depth, 0), s = right * n, step = cosa * (1.0f - ahead * n);
            float f = LCD_H / 2 - lift * n + (y - (LCD_H / 2 - 0.5f)) * step;
            const uint8_t *src = g.col[(int)(clampf(at + PANO_R * (s + s * s * s * (1.0f / 6)), 0, last) + 0.5f)];
            /* rows that were hidden, or above or below the panorama: repeat its last */
            for (int p = src[(int)lo]; f < lo && y < y1; f += step, y++) d[y] = pal[y & 1][p];
            int m = y1 - y;
            if (m > 0 && f + (m - 1) * step > hi) {
                m = f > hi ? 0 : (int)((hi - f) / step) + 1;
                if (m > y1 - y) m = y1 - y;
                int p = src[(int)hi];
                for (int j = y + m; j < y1; j++) d[j] = pal[j & 1][p];
            }
            draw_wall(d + y, src, pal, y, (int32_t)(f * 65536), (int32_t)(step * 65536), m);
            y = y1;
        } else if (y1 > y) {
            float n = (depth & 0x7FFF) * (1.0f / 16777216), f = 0, cf = 0;
            /* the surface's height from the player's eye, over that from the spot's */
            float tall = r0 + r1 > LCD_H ? 1.0f + lift * n : 1.0f - lift * n;
            if (tall < 0.1f) tall = 0.1f;
            for (int p = y, m = 0;; p += m) {   /* exact every SPAN rows, straight between */
                float v = (p - (LCD_H / 2 - 0.5f)) * cosa, a = fabsf(v) * n;
                float w = tall + ahead * a, s;
                w = 1.0f / (w < 0.1f ? 0.1f : w);
                s = right * a * w;
                float e = clampf(LCD_H / 2 + v * w * (1.0f - 0.5f * s * s), lo, hi);
                float ce = clampf(at + PANO_R * (s - s * s * s * (1.0f / 3)), 0, last) + 0.5f;
                if (m) {
                    float z = 65536.0f / m;
                    draw_floor(d + p - m, g.col, pal, p - m, (int32_t)(f * 65536), (int32_t)((e - f) * z),
                               (int32_t)(cf * 65536), (int32_t)((ce - cf) * z), m);
                }
                f = e;
                cf = ce;
                if (p >= y1 - 1) { if (p < y1) d[p] = pal[p & 1][g.col[(int)cf][(int)f]]; break; }
                m = y1 - 1 - p < SPAN ? y1 - 1 - p : SPAN;
            }
            y = y1;
        }
        r0 = r1;
    } while (++i < end);
}

/* The palette for a brightness. Black and white stay, what is between moves up or
 * down: v -> v e / (1 + v (e - 1)). Whole numbers, so PC and chip agree. */
static void expose(uint32_t e)
{
    uint8_t t[256];
    g.st.expo = e;
    if (g.bright != 1) e = (uint32_t)((float)e * g.bright + 0.5f);
    for (uint32_t i = 0; i < 256; i++) {
        int s = (int)i - g.dark;        /* take off rather than bend: steps between colours hardly grow */
        uint32_t v = s <= 0 ? 0 : (uint32_t)(s * 255 / (255 - g.dark));
        t[i] = (uint8_t)(v * e * 255 / (255 * 256 + v * e - v * 256));
    }
    /* the screen has 32 levels of red and blue: too few for a dark wall's shading, unless
     * neighbouring pixels round at different points */
    static const uint8_t at[4] = {31, 159, 223, 95};     /* of 255 */
    for (int k = 0; k < 4; k++) {
        uint32_t r = at[k];
        uint16_t *o = g.pal[k & 1][k >> 1];
        for (int i = 0; i < 256; i++) {
            const uint8_t *p = g.ix->pal[i];
            uint32_t c = (t[p[0]] * 31u + r) / 255 << 11 | (t[p[1]] * 63u + r) / 255 << 5 | (t[p[2]] * 31u + r) / 255;
            o[i] = (uint16_t)(c >> 8 | c << 8);
        }
    }
    hal_charge(35000);
}

/* How bright is the view, as baked? A few hundred of its pixels tell. */
static void look_around(int count)
{
    uint32_t sum = 0, n = 0;
    for (int q = 4; q < count; q += 8)
        for (int y = 12; y < LCD_H; y += 24, n++) {
            const uint8_t *p = g.ix->pal[g.col[q][y]];
            sum += p[0] * 5u + p[1] * 9u + p[2] * 2u;
        }
    g.seen = (float)sum / (float)(n * 16);
}

/* The eye opens up in the dark slowly, and closes in the light fast; never all
 * the way, so dark places stay darker than light ones. */
#define EYE_OPEN 0.7f                   /* a second */
#define EYE_CLOSE 2.5f
static void adjust(float dt)
{
    if (!g.ix->eye_strength || g.seen <= 0) return;
    float want = powf(g.ix->eye_key / g.seen, g.ix->eye_strength * (1.0f / 100)), most = g.ix->eye_most * (1.0f / 16);
    want = g.eyes ? clampf(want, 0.6f, most) : 1.0f;
    float k = dt * (want > g.eye ? EYE_OPEN : EYE_CLOSE);
    if (g.eye == 0) g.eye = want;       /* the first picture: used to it already */
    else g.eye += (want - g.eye) * (k < 1 ? k : 1);
    int e = (int)(g.eye * 256.0f + 0.5f), was = (int)g.st.expo;
    if ((e - was) * 64 > was || (was - e) * 64 > was) { expose((uint32_t)e); g.dirty = 1; }
}

static void gather(void)
{
    int spot = g.st.shown_spot, n, a = view_range(g.st.shown_yaw, &n);
    g.first = a;
    g.count = n * TILE_W;
    for (int i = 0; i < n; i++) {
        const uint8_t *t = g.slot[find(KEY(spot, (a + i) & (TILE_N - 1)))];
        for (int k = 0; k < TILE_W; k++) g.col[i * TILE_W + k] = t + k * LCD_H;
    }
}

static struct { float c, s, dx, dy, ahead, right, up; } from;      /* where the player stands, from the spot */

/* Turn the view to shown_yaw, the player staying put. */
static void face(void)
{
    float th = g.st.shown_yaw * (6.2831853f / 65536.0f);
    from.c = cosf(th);
    from.s = sinf(th);
    from.ahead = from.dx * from.c + from.dy * from.s;
    from.right = from.dy * from.c - from.dx * from.s;
}
static void own(void)
{
    find_owners(g.count, from.c, from.s, from.dx, from.dy,
                (uint16_t)(g.st.shown_yaw - g.first * (65536 / TILE_N)) * (1.0f / 64) - 0.5f);
}

/* Screen columns x to x + n. */
static void render(uint16_t *d, int x, int n)
{
    float last = (float)(g.count - 1);
    for (int i = x; i < x + n; i++, d += LCD_H) {
        float ca = g.col_cos[i], sa = ca * ((i + 0.5f - LCD_W / 2) * (1.0f / PANO_R));
        float at = (uint16_t)(g.st.shown_yaw + g.col_yaw[i] - g.first * (65536 / TILE_N)) * (1.0f / 64) - 0.5f;
        draw_column(d, g.pal[i & 1], at, ca, from.ahead * ca + from.right * sa, from.right * ca - from.ahead * sa, from.up, last);
    }
    uint32_t cy = (uint32_t)n * (LCD_H * CYC_PIXEL + CYC_COLUMN);
    g.st.cyc_draw += cy;
    hal_charge(cy);
}

/* Send them to where the panel shows column x now. Its memory wraps. Waits for the wire first. */
static void send(const uint16_t *d, int x, int n)
{
    int at = (x + g.off + LCD_W) % LCD_W, m = n < LCD_W - at ? n : LCD_W - at;
    while (!hal_lcd_done()) ;
    hal_lcd_start(d, at, m);
    if (m == n) return;
    while (!hal_lcd_done()) ;
    hal_lcd_start(d + m * LCD_H, 0, n - m);
}

static void paint(int x, int n)
{
    uint16_t *d = g.strip[g.which];
    render(d, x, n);
    do pump(); while (!hal_lcd_done());
    send(d, x, n);
    g.which ^= 1;
}

/* Slide what is on the panel by px columns, to the left if px > 0. The columns that come in
 * wrap round from the other side: black margins there, and no more at a time than a margin, so
 * that nothing of the picture ever shows on the wrong side. The new ones are ready before the
 * slide, to follow at once. */
static void scroll(int px)
{
    while (px) {
        int by = px > EDGE ? EDGE : px < -EDGE ? -EDGE : px, n = by < 0 ? -by : by;
        int x = by > 0 ? LCD_W - EDGE - n : EDGE;
        uint16_t *d = g.strip[g.which];
        px -= by;
        render(d, x - px, n);           /* where they will be when it is all done */
        do pump(); while (!hal_lcd_done());
        g.off = (g.off + by + LCD_W) % LCD_W;
        hal_lcd_scroll(g.off);
        send(d, x, n);
        d = g.strip[g.which ^ 1];
        memset(d, 0, (uint32_t)n * LCD_H * 2);
        send(d, by > 0 ? EDGE - n : LCD_W - EDGE, n);
        while (!hal_lcd_done()) ;       /* both strips are free again */
        g.st.slides++;
    }
}

static void steer(void);

#define SLIDE_US 9000                   /* the panel scans every 10 ms: no use sliding more often */

/* A picture takes about 50 ms to send. Turning, the panel slides what it has every 10 ms
 * meanwhile, which is right in the middle of the screen and a little off near its sides; the
 * columns that come in are drawn at once and the rest as the picture gets to them. */
static void draw(void)
{
    int spot = g.st.shown_spot, right = 0;
    gather();
    look_around(g.count);
    if (g.eye == 0) adjust(0);
    from.dx = g.st.x * (1.0f / 65536) - (float)(g.cell[spot * 3] * g.ix->spacing);
    from.dy = (float)(g.cell[spot * 3 + 1] * g.ix->spacing) - g.st.y * (1.0f / 65536);
    from.up = g.st.z * (1.0f / 65536) - g.cell[spot * 3 + 2];
    if (g.flat) from.dx = from.dy = from.up = 0;
    face();
    own();
    g.st.mixed = 0;
    if (g.slide) {
        int d = (int16_t)(g.st.shown_yaw - g.screen_yaw), px = (d + (d > 0 ? 64 : -64)) / 128 * 2;     /* a column is 64 */
        if (px >= -2 * EDGE && px <= 2 * EDGE) scroll(px);
        right = g.spin > 0;             /* begin on the side that comes in */
    }
    g.screen_yaw = g.st.shown_yaw;
    uint32_t slid = hal_us();
    const int lo = g.edge, hi = LCD_W - g.edge;
    for (int x = right ? hi : lo; right ? x > lo : x < hi; ) {
        int w = right ? x - lo : hi - x;
        if (w > STRIP_W) w = STRIP_W;
        if (right) x -= w;
        paint(x, w);
        if (!right) x += w;
        if (!g.slide || hal_us() - slid < SLIDE_US) continue;
        slid = hal_us();
        steer();
        int px = (int16_t)(g.st.yaw - g.st.shown_yaw) / 128 * 2;
        px = px > 2 * EDGE ? 2 * EDGE : px < -2 * EDGE ? -2 * EDGE : px;
        uint16_t yaw = (uint16_t)(g.st.shown_yaw + px * 64);
        if (!px || !complete(spot, yaw)) continue;
        int n, a = view_range(yaw, &n);
        g.st.shown_yaw = g.screen_yaw = yaw;
        g.st.mixed = 1;
        face();
        if (a != g.first || n * TILE_W != g.count) { gather(); own(); }
        scroll(px);
        x = x - px < lo ? lo : x - px > hi ? hi : x - px;
    }
    g.st.frames++;
}

/* ---------------------------------------------------------------- the game */

#define FRICTION 3.445f                  /* a second: Doom keeps 0.90625 of the speed each 1/35 s */
#define STOP_SPEED 3.0f
#define RUN 2.0f                        /* times the walk, as in Doom */
#define SLOW 0.5f                       /* wio_slow(): times the walk, and the turn */
#define SLOW_TURN (2.0f / 3)
#define TAP 0.0f                        /* seconds a turn begins slowly for, at once but at this share of its speed */
#define TAP_SPEED 0.42f                 /* Doom: 0.17 s at half speed */
#define SPIN_UP 0.0f                    /* a second: how fast a turn gathers speed. 0: at once; easing in felt laggy */
#define SPIN_DOWN 0.0f                  /* and stops. 0: dead; 35 glides on 4 degrees, 20 felt heavy */
#define STEP_EASE 10.0f

static int spot_at(float x, float y)
{
    float s = g.ix->spacing;
    int i = (int)floorf(x / s + 0.5f), j = (int)floorf(y / s + 0.5f);
    if (i < 0 || j < 0 || i >= g.ix->nx || j >= g.ix->ny) return -1;
    int k = g.grid[j * g.ix->nx + i];
    return k == 0xFFFF ? -1 : k;
}

/* Turn, up to now. */
static void steer(void)
{
    uint32_t b = hal_buttons(), now = hal_us();
    float turn = (float)(!!(b & BTN_RIGHT) - !!(b & BTN_LEFT)), dt = (float)(now - g.turn_us) * 1e-6f;
    g.turn_us = now;
    if (dt > 0.1f) dt = 0.1f;
    /* with g.tap, time stands in for a stick's travel: a tap nudges, a hold turns fast */
    if (turn != g.held_way) { g.held_way = turn; g.held = 0; }
    float slow = g.tap - g.held, full = turn * g.turn * (g.slow && !(b & BTN_B) ? SLOW_TURN : 1.0f), aim = slow > dt ? full * TAP_SPEED : full;
    slow = slow < 0 ? 0 : slow > dt ? dt : slow;
    g.held += dt;
    /* and the speed may close on that by the same share every moment, as walking does */
    float k = turn != 0 ? g.spin_up : g.spin_down, was = g.spin, keep = k == 0 ? 0 : expf(-k * dt);
    g.spin = aim + (was - aim) * keep;
    if (turn == 0 && fabsf(g.spin) < 500) g.spin = 0;       /* under 3 degrees a second */
    g.turning = turn != 0 ? (int)turn : (g.spin > 0) - (g.spin < 0);
    g.yawf += full * (dt - slow) + full * TAP_SPEED * slow + (k == 0 ? 0 : (was - aim) * (1 - keep) / k);
    if (g.yawf < 0) g.yawf += 65536.0f;
    if (g.yawf >= 65536.0f) g.yawf -= 65536.0f;
    g.st.yaw = (uint16_t)g.yawf;
}

static void simulate(float dt)
{
    uint32_t b = hal_buttons();
    float fwd = (float)(!!(b & BTN_UP) - !!(b & BTN_DOWN));
    float side = (float)(!!(b & BTN_C) - !!(b & BTN_A));
    /* ease the eye up and down steps */
    float dz = g.cell[g.st.want_spot * 3 + 2] - g.z, ease = dt * STEP_EASE;
    if (dz) {
        g.z += dz > -0.1f && dz < 0.1f ? dz : dz * (ease < 1 ? ease : 1);
        g.st.z = (int32_t)(g.z * 65536.0f);
    }
    /* Doom's friction: speed closes on what the buttons ask for by the same
     * share every moment, so letting go glides to a stop */
    float wx = 0, wy = 0;
    if (fwd != 0 || side != 0) {
        float th = g.yawf * (6.2831853f / 65536.0f), c = cosf(th), s = sinf(th);
        float k = g.walk * (b & BTN_B ? RUN : g.slow ? SLOW : 1.0f) * (fwd != 0 && side != 0 ? 0.7071f : 1.0f);
        wx = (fwd * c - side * s) * k;
        wy = (-fwd * s - side * c) * k;
    } else if (g.vx * g.vx + g.vy * g.vy < STOP_SPEED * STOP_SPEED) {
        g.vx = g.vy = 0;
        return;
    }
    float k = FRICTION * dt, keep = 1 / (1 + k * (1 + k * (0.5f + k * (1.0f / 6))));      /* e^-k */
    float gone = (1 - keep) * (1 / FRICTION);
    float dx = wx * dt + (g.vx - wx) * gone, dy = wy * dt + (g.vy - wy) * gone;
    g.vx = wx + (g.vx - wx) * keep;
    g.vy = wy + (g.vy - wy) * keep;
    float x = (float)g.st.x / 65536.0f, y = (float)g.st.y / 65536.0f;
    if (spot_at(x + dx, y) >= 0) x += dx; else g.vx = 0;        /* slide along walls */
    if (spot_at(x, y + dy) >= 0) y += dy; else g.vy = 0;
    g.st.x = (int32_t)(x * 65536.0f);
    g.st.y = (int32_t)(y * 65536.0f);
    g.st.want_spot = spot_at(x, y);
}

/* What to load now is what the next picture will show: where the player is about
 * to be by then, not where they are. */
static int spot_ahead(void)
{
    float x = (float)g.st.x / 65536.0f, y = (float)g.st.y / 65536.0f;
    float nx = x + g.vx * g.lead, ny = y + g.vy * g.lead;
    int k = spot_at(nx, ny);
    if (k < 0) k = spot_at(nx, y);
    if (k < 0) k = spot_at(x, ny);
    return k < 0 ? g.st.want_spot : k;
}

/* How far, squared, the player stands from a spot. */
static float off_spot(int spot)
{
    float dx = g.st.x * (1.0f / 65536) - (float)(g.cell[spot * 3] * g.ix->spacing);
    float dy = g.st.y * (1.0f / 65536) - (float)(g.cell[spot * 3 + 1] * g.ix->spacing);
    return dx * dx + dy * dy;
}

int wio_init(const void *flash, float x, float y, uint16_t yaw, float walk, float turn_deg)
{
    memset(&g, 0, sizeof g);
    g.ix = flash;
    if (g.ix->magic != WIO_MAGIC) return -1;
    g.bright = 1;
    g.eyes = 1;
    g.spin_up = SPIN_UP;
    g.spin_down = SPIN_DOWN;
    g.tap = TAP;
    hal_lcd_scroll(0);
    expose(256);
    g.sector = (const uint32_t *)(g.ix + 1);
    g.len = (const uint8_t *)(g.sector + g.ix->spots);
    g.cell = (const uint16_t *)(g.len + (uint32_t)g.ix->spots * (TILE_N / 2));
    g.grid = g.cell + (uint32_t)g.ix->spots * 3;
    for (int i = 0; i < SLOTS; i++) g.key[i] = NONE;
    for (int i = 0; i < LCD_W; i++) {
        float a = atanf((i + 0.5f - LCD_W / 2) / PANO_R);
        g.col_yaw[i] = (uint16_t)(int32_t)floorf(a * (65536.0f / 6.2831853f) + 0.5f);
        g.col_cos[i] = cosf(a);
    }
    g.walk = walk;
    g.turn = turn_deg * (65536.0f / 360.0f);
    g.yawf = yaw;
    g.st.yaw = g.st.shown_yaw = g.load_yaw = yaw;
    g.st.x = (int32_t)(x * 65536.0f);
    g.st.y = (int32_t)(y * 65536.0f);
    g.st.want_spot = g.st.shown_spot = g.load_spot = spot_at(x, y);
    if (g.st.want_spot < 0) return -2;
    g.z = g.cell[g.st.want_spot * 3 + 2];
    g.st.z = (int32_t)(g.z * 65536.0f);
    while (!complete(g.st.shown_spot, yaw)) {
        pump();
        if (g.st.errors > 50) return -3;
    }
    g.last_us = g.turn_us = hal_us();
    g.screen_yaw = yaw;
    wio_slide(1);
    return 0;
}

void wio_frame(void)
{
    uint32_t now = hal_us();
    float dt = (float)(now - g.last_us) * 1e-6f;
    g.last_us = now;
    if (dt > 0.1f) dt = 0.1f;
    steer();
    simulate(dt);
    if (g.drew) g.lead += (dt - g.lead) * 0.5f;

    /* of the spots at hand, the nearest */
    uint16_t yaw = g.st.yaw;
    int show = -1;
    if (complete(g.st.want_spot, yaw)) show = g.st.want_spot;
    else {
        if (complete(g.load_spot, yaw)) show = g.load_spot;
        if (complete(g.st.shown_spot, yaw) && (show < 0 || off_spot(g.st.shown_spot) < off_spot(show))) show = g.st.shown_spot;
    }
    if (show >= 0) {
        if (show != g.st.shown_spot) { g.st.new_spots++; g.dirty = 1; }
        if (yaw != g.st.shown_yaw) g.dirty = 1;
        g.st.shown_spot = show;
        g.st.shown_yaw = yaw;
        if (g.st.x != g.shown_x || g.st.y != g.shown_y || g.st.z != g.shown_z) g.dirty = 1;
    } else {
        g.st.held++;
    }
    /* finish a spot before chasing the next one, or a fast walk shows none */
    if (g.load_spot == g.st.shown_spot || complete(g.load_spot, g.load_yaw)) g.load_spot = spot_ahead();
    g.load_yaw = (uint16_t)(int32_t)(g.yawf + g.spin * g.lead);

    adjust(dt);
    g.drew = g.dirty;
    if (g.dirty) { draw(); g.shown_x = g.st.x; g.shown_y = g.st.y; g.shown_z = g.st.z; g.dirty = (int)g.st.mixed; }
    else { hal_charge(12000); pump(); } /* nothing new: 0.1 ms, keep loading */
}

void wio_tune(int dark, float bright, int eyes)
{
    g.dark = dark < -64 ? -64 : dark > 64 ? 64 : dark;
    g.bright = clampf(bright, 0.25f, 4.0f);
    g.eyes = eyes;
    expose(g.st.expo);
    g.dirty = 1;
}

void wio_ease(float turn_deg, float up, float down, float tap)
{
    g.turn = turn_deg * (65536.0f / 360.0f);
    g.spin_up = up;
    g.spin_down = down;
    g.tap = tap;
}
void wio_slow(int on) { g.slow = on; }
void wio_slide(int on)
{
    g.slide = on;
    g.edge = on ? EDGE : 0;
    g.dirty = 1;
    if (!on) return;
    while (!hal_lcd_done()) ;
    memset(g.strip[0], 0, sizeof g.strip[0]);
    send(g.strip[0], 0, EDGE);
    send(g.strip[0], LCD_W - EDGE, EDGE);
    while (!hal_lcd_done()) ;
}

const wio_stats_t *wio_stats(void) { return &g.st; }
uint32_t wio_ram_bytes(void) { return sizeof g; }
void *wio_ram(void) { return &g; }

#ifdef WIO_HOST
int wio_look(int spot, float x, float y, float z, uint16_t yaw)
{
    g.st.x = (int32_t)(x * 65536.0f);
    g.st.y = (int32_t)(y * 65536.0f);
    g.st.z = (int32_t)(z * 65536.0f);
    g.yawf = g.st.yaw = g.st.shown_yaw = yaw;
    g.st.want_spot = g.st.shown_spot = g.load_spot = spot;
    g.load_yaw = yaw;
    while (!complete(spot, yaw)) {
        pump();
        if (g.st.errors > 50) return -3;
    }
    int on = g.slide;
    g.slide = 0;                        /* draws just this */
    draw();
    g.slide = on;
    return 0;
}
void wio_warp(int on) { g.flat = !on; }
void wio_expose(uint32_t expo) { g.eye = expo * (1.0f / 256); if (expo != g.st.expo) expose(expo); }
#endif
