/*
 * Panorama-lattice walkthrough: a baked, textured, sun-lit room on a Game
 * Gear (tools/panobake, see tools/panobake/README.md).
 *
 * Every lattice node is one cylindrical 360-degree panorama, 640 x 152
 * pixels: 80 columns of 19 tile rows. Tiles are deduplicated over the whole
 * scene (with flips) into a store of raw banks; each node has a map giving,
 * per cell, the store bank and address of its tile and the high byte of its
 * name-table word (flips, palette).
 *
 * Turning is scrolling. The name table is a 32-column ring (as in a
 * side-scroller): pan column c lives in map column c & 31, and the
 * horizontal scroll register puts pan pixel P at the left of the GG's
 * window. Only the columns in view plus one either side are resident, one
 * "group" of 19 VRAM slots each (23 groups = 437 of the 448 slots below the
 * name table). A column entering the margin is uploaded into the group the
 * column leaving it freed: 19 tiles, while the view keeps moving.
 *
 * Walking is a dissolve. UP walks to the neighbour node nearest the heading,
 * DOWN to the one behind. The view first settles on a column boundary (20
 * columns in view, so 3 groups are spare), then the 20 columns are replaced
 * one at a time, in an interleaved order, each uploaded into a spare group
 * and switched in by rewriting its name-table column below the window.
 *
 * Stepping down is the same dissolve plus the vertical scroll register. A
 * node one step lower is baked with its horizon PANO_STEP_PX lower in the
 * panorama and is shown at vertical scroll PANO_STEP_PX. During the
 * dissolve the scroll ramps from the old node's value to the new one's in
 * proportion to the columns replaced. At any moment an old column, scrolled
 * up by s, approximates the view from part way down; so does a new column,
 * which at scroll s sits PANO_STEP_PX - s below its own rest position. Both
 * kinds of column agree with each other (to the parallax of one step at the
 * depth that shift matches), so the eye sees the room sink by a step with
 * no intermediate heights baked.
 *
 * Frame structure (as tools/turntable's ROM): the GG's LCD shows VDP lines
 * 24-167. From line 168 the display is turned off: name-table columns are
 * switched, the scroll registers set, the input read, and tiles stream
 * unthrottled to line 15. At line 22 the display goes back on and tiles
 * stream at the active-display rate until line 168. Interrupts stay off;
 * lines are found by polling the V counter.
 */
#include <stdint.h>
#include <string.h>
#include <gbdk/platform.h>
#include "pano_data.h"

#define BLANK_LINE 0xA8u
#define SHOW_LINE 0x14u   /* display on at line 20: Gearsystem blanks line 24 if it comes on during 23 */

#define COLS 80u
#define ROWS 19u
#define VISIBLE 20u
#define GROUPS 23u
#define GROUP_BYTES (ROWS * 32u)
#define NT_ROW0 3u
#define PAN_W 640u
#define MAP_BYTES (COLS * ROWS * 4u)
#define NO_GROUP 0xFFu

#define VMAX 64      /* top turning speed, 1/16 px per frame (4 px) */
#define ACCEL 3
#define DECEL 6

__sfr __at 0x7E VDP_VCOUNT;
__sfr __at 0xBF VDP_CTRL;

/* ---- upload cursor, used by the assembly below ---- */
const uint8_t *g_tptr;            /* next 4-byte cell entry (bank, addr, hi) */
uint8_t g_tleft;                  /* tiles left in this column */
uint16_t g_vaddr;                 /* VRAM address of the next tile */
uint8_t g_fast;                   /* display off: no throttle, other deadline */

/* ---- state an emulator reads ---- */
volatile uint8_t g_node;          /* node whose panorama is resting on screen */
volatile uint16_t g_pan;          /* pan pixel at the window's left edge */
volatile uint8_t g_vscroll;       /* vertical scroll register */
volatile uint8_t g_mode;          /* 0 turn, 1 settle, 2 dissolve */
volatile uint16_t g_frames;
volatile uint16_t g_stalls;       /* frames a turn waited for a column */
volatile uint8_t g_colnode[COLS]; /* node whose column the name table shows */
volatile uint8_t g_vline;         /* V counter at the end of the frame's work */
volatile uint8_t g_dbg[8];
volatile uint16_t g_show_pan;     /* pan and scroll the NEXT frame shows, set */
volatile uint8_t g_show_vs;       /* with the registers (g_colnode likewise) */        /* V counter: blank start, after logic, after fast stream, display on */

/* ---- columns and groups ---- */
static uint8_t col_group[COLS];   /* group holding the column, or NO_GROUP */
static uint8_t col_ready[COLS];   /* its name-table column points at it */
static uint8_t group_free[GROUPS];
static uint8_t col_pending[COLS]; /* a job is filling it */
static uint8_t g_kr_first = 0xFFu, g_kr_dirty = 1u;   /* keep_resident's last look */

/* Jobs: one column of one node into one group. Uploaded in order; a done
 * job waits for the next blank to switch its name-table column. */
#define JOBS 4u
typedef struct { uint8_t col, node, group, state, dis; uint8_t ent[ROWS * 4u]; } job_t;
enum { J_FREE, J_QUEUED, J_ACTIVE, J_DONE };
static job_t jobs[JOBS];
static uint8_t job_head;          /* oldest live job */

/* Column a (0..79) plus d (-80..80), wrapped: 8-bit only, no loops. */
static uint8_t col_add(uint8_t a, int8_t d) {
    uint8_t x = (uint8_t)(a + (uint8_t)d);
    if (x >= COLS) x = (d < 0) ? (uint8_t)(x + COLS) : (uint8_t)(x - COLS);
    return x;
}

static uint8_t in_window(uint8_t c, uint8_t first, uint8_t n) {
    return (uint8_t)(col_add(c, (int8_t)-(int8_t)first) < n);
}

static void vram_addr(uint16_t a) {
    VDP_CTRL = (uint8_t)a;
    VDP_CTRL = (uint8_t)((a >> 8) | 0x40u);
}

static void vdp_reg(uint8_t reg, uint8_t v) {
    VDP_CTRL = v;
    VDP_CTRL = (uint8_t)(0x80u | reg);
}

static void display(uint8_t on) {
    if (on) shadow_VDP_R1 |= R1_DISP_ON; else shadow_VDP_R1 &= (uint8_t)~R1_DISP_ON;
    vdp_reg(1u, shadow_VDP_R1);
}

/* Stream tiles of the active job until the deadline: while the display is
 * off (g_fast) from line 168 through VBlank to line 15, 32 unrolled OUTI
 * (16 T a byte); while it
 * is on, from line 22 to 168 at 30 T per byte (OUTI, NOP, JP NZ), inside the
 * VDP's active-display access rate. The address is set per tile, so the
 * register writes between frames never misdirect a tile. */
void upload_tiles(void) __naked {
    __asm
up_loop:
    ld a, (_g_tleft)
    or a
    ret z
    in a, (0x7E)
    ld c, a
    ld a, (_g_fast)
    or a
    jr z, up_slowchk
    ld a, c
    cp #0xA8
    jr nc, up_go
    cp #0x0F
    ret nc
    jp up_go
up_slowchk:
    ld a, c
    cp #0x14
    ret c
    cp #0xA4
    ret nc
up_go:
    ld hl, (_g_vaddr)
    ld a, l
    out (0xBF), a
    ld a, h
    or #0x40
    out (0xBF), a
    ld de, #32
    add hl, de
    ld (_g_vaddr), hl
    ld hl, (_g_tptr)
    ld a, (hl)
    ld (0xFFFF), a
    inc hl
    ld e, (hl)
    inc hl
    ld d, (hl)
    inc hl
    inc hl
    ld (_g_tptr), hl
    ex de, hl
    ld c, #0xBE
    ld b, #32
    ld a, (_g_fast)
    or a
    jr z, up_slow
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    outi
    jr up_next
up_slow:
    outi
    nop
    jp nz, up_slow
up_next:
    ld hl, #_g_tleft
    dec (hl)
    jp up_loop
    __endasm;
}

/* ---- jobs ---- */

static void job_load(job_t *j) {
    /* Copy the column's 19 cell entries out of the node's map (frame 1). */
    uint8_t n = j->node;
    const uint8_t *src = (const uint8_t *)(0x4000u + ((n & 1u) ? 0x2000u : 0u) +
                                           (uint16_t)j->col * (ROWS * 4u));
    SWITCH_ROM((uint8_t)(PANO_FIRST_BANK + (n >> 1)));
    memcpy(j->ent, src, ROWS * 4u);            /* LDIR: SDCC's own loop is ~10x slower */
    g_tptr = j->ent;
    g_tleft = ROWS;
    g_vaddr = (uint16_t)j->group * GROUP_BYTES;
    j->state = J_ACTIVE;
}

static job_t *job_add(uint8_t col, uint8_t node, uint8_t group) {
    uint8_t k;
    for (k = 0; k < JOBS; ++k) {
        job_t *j = &jobs[(uint8_t)((job_head + k) & (JOBS - 1u))];
        if (j->state == J_FREE) {
            j->col = col; j->node = node; j->group = group; j->state = J_QUEUED;
            j->dis = (uint8_t)(g_mode == 2u);
            col_pending[col] = 1u;
            return j;
        }
    }
    return 0;
}

static uint8_t jobs_live(void) {
    uint8_t k, n = 0;
    for (k = 0; k < JOBS; ++k) n += jobs[k].state != J_FREE;
    return n;
}

static void finish_jobs(void);
static void dissolve_step(void);

/* Advance the upload pipeline until the deadline. A finished column is
 * switched in at once (name_column is safe with the display on), which
 * frees a group for the next one in the same frame. */
static uint8_t past_deadline(uint8_t fast) {
    uint8_t v = VDP_VCOUNT;
    if (fast) return (uint8_t)(v >= 0x0Bu && v < BLANK_LINE);   /* leave room for C */
    return (uint8_t)(v >= 0xA0u && v < 0xF0u);
}

static void pump(uint8_t fast) {
    g_fast = fast;
    for (;;) {
        job_t *j = &jobs[job_head];
        if (past_deadline(fast)) return;
        if (j->state != J_ACTIVE && j->state != J_QUEUED) {
            uint8_t k;
            for (k = 0; k < JOBS; ++k)
                if (jobs[k].state == J_QUEUED) break;
            if (k == JOBS) return;
            job_head = k;
            j = &jobs[k];
        }
        if (j->state == J_QUEUED) job_load(j);
        upload_tiles();
        if (g_tleft) return;               /* deadline */
        j->state = J_DONE;
        {   /* the bookkeeping is ~35 lines of C: only where it cannot push
             * the display switch or the blank late */
            uint8_t v = VDP_VCOUNT;
            if (fast ? (v < BLANK_LINE || v > 0xEAu) : (v >= 0x90u)) return;
        }
        finish_jobs();
        if (g_mode == 2u) dissolve_step();
    }
}

static uint8_t g_r9_from, g_r9_to, g_dis_done;

/* Lines 22-167 (display on): one read of the V counter, so the 0xFF -> 0x00
 * wrap can never pass two separate tests. */
static uint8_t on_window(void) {
    uint8_t v = VDP_VCOUNT;
    return (uint8_t)(v >= SHOW_LINE && v < BLANK_LINE);
}

/* The ring: 80 pan columns do not divide into the name table's 32, so a
 * column's map column is its position unwrapped about the view, plus a bias
 * that steps by 16 (80 mod 32) each time the view crosses the panorama's
 * seam. The scroll register carries the same bias. */
static uint8_t g_bias;

static uint8_t map_col(uint8_t c) {
    uint8_t c0 = (uint8_t)(g_pan >> 3);
    uint8_t off = (uint8_t)(col_add(c, (int8_t)(2 - (int8_t)c0)) - 2u);   /* -2 .. 77, mod 256 */
    return (uint8_t)((uint8_t)(c0 + off + g_bias) & 31u);
}

static uint8_t hscroll(void) {
    return (uint8_t)(48u - (uint8_t)(g_pan + ((uint16_t)g_bias << 3)));
}

uint16_t g_nt_addr, g_nt_slot;
const uint8_t *g_nt_ent;

/* 19 name words down one map column: address, then low byte of the slot and
 * the cell's high byte (flips, palette) OR the slot's bit 8. At least 26 T
 * between data writes, so it is safe while the display is on: a dissolve
 * column switched mid-frame shows old above the beam and new below for that
 * one frame, which buys a group back at once instead of at the next blank. */
void name_column_asm(void) __naked {
    __asm
    push ix
    ld hl, (_g_nt_addr)
    ld de, (_g_nt_slot)
    ld ix, (_g_nt_ent)
    ld b, #19
nc_loop:
    ld a, l
    out (0xBF), a
    ld a, h
    or #0x40
    out (0xBF), a
    ld a, e
    nop
    nop
    nop
    out (0xBE), a
    ld a, 3 (ix)
    or d
    out (0xBE), a
    inc de
    push bc
    ld bc, #64
    add hl, bc
    ld bc, #4
    add ix, bc
    pop bc
    djnz nc_loop
    pop ix
    ret
    __endasm;
}

static void name_column(job_t *j) {
    g_nt_addr = 0x3800u + ((uint16_t)NT_ROW0 * 32u + map_col(j->col)) * 2u;
    g_nt_slot = (uint16_t)j->group * ROWS;
    g_nt_ent = j->ent;
    name_column_asm();
}

/* Switch in every finished job (oldest first). */
static void finish_jobs(void) {
    uint8_t k;
    for (k = 0; k < JOBS; ++k) {
        job_t *j = &jobs[k];
        if (j->state != J_DONE) continue;
        col_pending[j->col] = 0u;
        g_kr_dirty = 1u;
        if ((g_mode == 2u && !j->dis) ||
            (g_mode != 2u && !in_window(j->col, col_add((uint8_t)(g_pan >> 3), -1), GROUPS))) {
            /* a preload of the old node that finished mid-dissolve */
            group_free[j->group] = 1u;
            j->state = J_FREE;
            continue;
        }
        name_column(j);
        if (col_group[j->col] != NO_GROUP && col_group[j->col] != j->group)
            group_free[col_group[j->col]] = 1u;   /* dissolve: old copy */
        col_group[j->col] = j->group;
        col_ready[j->col] = 1u;
        g_colnode[j->col] = j->node;
        if (g_mode == 2u) ++g_dis_done;
        j->state = J_FREE;
    }
    /* job_head: the oldest still live (or stay) */
    for (k = 0; k < JOBS; ++k) {
        if (jobs[job_head].state != J_FREE) break;
        job_head = (uint8_t)((job_head + 1u) & (JOBS - 1u));
    }
}

static uint8_t take_group(void) {
    uint8_t g;
    for (g = 0; g < GROUPS; ++g)
        if (group_free[g]) { group_free[g] = 0u; return g; }
    return NO_GROUP;
}

/* ---- turning ---- */

static uint8_t view_ready(uint16_t p) {
    uint8_t c = (uint8_t)(p >> 3), n = (p & 7u) ? VISIBLE + 1u : VISIBLE, k;
    for (k = 0; k < n; ++k)
        if (!col_ready[col_add(c, (int8_t)k)]) return 0u;
    return 1u;
}


/* Keep columns first-1 .. first+21 of node `node` resident. Only the 23
 * wanted columns and the two just outside them are looked at, so this fits
 * the blank window whatever the view does (the view moves at most 4 px, so
 * at most one column, a frame). */
static void drop_col(uint8_t c) {
    if (col_group[c] == NO_GROUP || col_pending[c]) return;
    group_free[col_group[c]] = 1u;
    col_group[c] = NO_GROUP;
    col_ready[c] = 0u;
}

static void keep_resident(uint8_t node) {
    uint8_t first = col_add((uint8_t)(g_pan >> 3), -1), k;
    if (first == g_kr_first && !g_kr_dirty) return;
    g_kr_first = first;
    g_kr_dirty = 0u;
    drop_col(col_add(first, -1));
    drop_col(col_add(first, (int8_t)GROUPS));
    for (k = 0; k < GROUPS; ++k) {
        /* nearest the view first: the two edges, alternating inward */
        uint8_t off = (k & 1u) ? (uint8_t)(GROUPS - 1u - (k >> 1)) : (uint8_t)(k >> 1);
        uint8_t c = col_add(first, (int8_t)off), g;
        if (col_group[c] != NO_GROUP || col_pending[c]) continue;
        g = take_group();
        if (g == NO_GROUP) { g_kr_dirty = 1u; return; }
        if (!job_add(c, node, g)) { group_free[g] = 1u; g_kr_dirty = 1u; return; }
    }
}

/* ---- walking ---- */

static const uint8_t g_order[VISIBLE] = {0, 10, 5, 15, 2, 12, 7, 17, 1, 11, 6, 16, 3, 13, 8, 18, 4, 14, 9, 19};
static uint8_t g_target, g_dis_next;

static void start_dissolve(void) {
    uint8_t c0 = (uint8_t)(g_pan >> 3), c, k;
    /* Drop every queued preload and every resident column out of view. */
    for (k = 0; k < JOBS; ++k)
        if (jobs[k].state == J_QUEUED) {
            group_free[jobs[k].group] = 1u;
            col_pending[jobs[k].col] = 0u;
            jobs[k].state = J_FREE;
        }
    /* the margins: c0-2, c0-1, c0+20, c0+21 (an active one is dropped when
     * it finishes) */
    for (k = 0; k < 4u; ++k) {
        c = col_add(c0, (int8_t)(k < 2u ? (int8_t)k - 2 : (int8_t)(VISIBLE + k - 2u)));
        drop_col(c);
    }
    g_r9_from = (uint8_t)(pano_level[g_node] * PANO_STEP_PX);
    g_r9_to = (uint8_t)(pano_level[g_target] * PANO_STEP_PX);
    g_dis_next = 0u;
    g_dis_done = 0u;
    g_mode = 2u;
}

static void dissolve_step(void) {
    uint8_t c0 = (uint8_t)(g_pan >> 3);
    while (g_dis_next < VISIBLE) {
        uint8_t g = take_group();
        if (g == NO_GROUP) break;
        if (!job_add(col_add(c0, (int8_t)g_order[g_dis_next]), g_target, g)) {
            group_free[g] = 1u;
            break;
        }
        ++g_dis_next;
    }
}

/* ---- boot ---- */

static void boot_view(void) {
    uint8_t k;
    for (k = 0; k < COLS; ++k) { col_group[k] = NO_GROUP; col_ready[k] = 0u; col_pending[k] = 0u; g_colnode[k] = 0xFFu; }
    for (k = 0; k < GROUPS; ++k) group_free[k] = 1u;
    for (k = 0; k < JOBS; ++k) jobs[k].state = J_FREE;
    job_head = 0u;
    keep_resident(g_node);
    while (jobs_live()) {
        g_fast = 1u;
        for (k = 0; k < JOBS; ++k) {
            job_t *j = &jobs[job_head];
            if (j->state == J_QUEUED) job_load(j);
            if (j->state == J_ACTIVE) {
                /* display is off: no deadline at all */
                while (g_tleft) { upload_tiles(); }
                j->state = J_DONE;
            }
            job_head = (uint8_t)((job_head + 1u) & (JOBS - 1u));
        }
        finish_jobs();
        keep_resident(g_node);
    }
}

void main(void) {
    int16_t vel = 0;
    uint16_t sub = 0;                 /* pan position in 1/16 px */
    uint8_t keys, prev = 0;

    DISPLAY_OFF;
    disable_interrupts();
    __WRITE_VDP_REG(VDP_R2, R2_MAP_0x3800);
    __WRITE_VDP_REG(VDP_R5, R5_SAT_0x3F00);
    __WRITE_VDP_REG(VDP_R6, R6_DATA_0x0000);
    disable_interrupts();
    vdp_reg(0u, 0x06u);               /* mode 4, no scroll locks, no line IRQ */
    vram_addr(0x3F00u);
    VDP_DATA = 0xD0u;                 /* empty sprite table */
    set_bkg_palette(0u, 2u, (const palette_color_t *)pano_cram);
    disable_interrupts();

    g_node = PANO_SPAWN;
    g_pan = PANO_SPAWN_PAN;
    sub = (uint16_t)(g_pan << 4);
    g_vscroll = (uint8_t)(pano_level[g_node] * PANO_STEP_PX);
    boot_view();
    vdp_reg(8u, hscroll());
    vdp_reg(9u, g_vscroll);
    display(1u);
    disable_interrupts();

    for (;;) {
        /* ---- below the window, display off: what the next frame shows ---- */
        while (on_window()) {}
        g_dbg[0] = VDP_VCOUNT;
        display(0u);
        ++g_frames;
        finish_jobs();
        if (g_mode == 2u) {
            g_vscroll = (uint8_t)(g_r9_from + (int8_t)((int16_t)((int16_t)g_r9_to - g_r9_from) *
                                                       g_dis_done / (int16_t)VISIBLE));
            if (g_dis_done == VISIBLE) {
                g_node = g_target;
                g_vscroll = g_r9_to;
                g_mode = 0u;
                g_kr_dirty = 1u;
            }
        }
        vdp_reg(8u, hscroll());
        vdp_reg(9u, g_vscroll);
        g_show_pan = g_pan;
        g_show_vs = g_vscroll;
        g_dbg[1] = VDP_VCOUNT;
        g_dbg[5] = g_dbg[6] = 0u;
        pump(1u);
        g_dbg[2] = VDP_VCOUNT;
        while (!on_window()) {}
        display(1u);
        g_dbg[3] = VDP_VCOUNT;

        /* ---- display on: input and bookkeeping, then the throttled stream.
         * Nothing here touches a column on screen: a column only leaves the
         * resident set once it is out of the view the registers show. ---- */
        keys = joypad();
        if (g_mode == 0u) {
            int16_t want = (keys & J_RIGHT) ? VMAX : (keys & J_LEFT) ? -VMAX : 0;
            {
                int16_t a = (want == 0) ? DECEL : ACCEL;
                if (vel < want) { vel += a; if (vel > want) vel = want; }
                else if (vel > want) { vel -= a; if (vel < want) vel = want; }
            }
            if ((keys & (J_UP | J_DOWN)) && !(prev & (J_UP | J_DOWN))) {
                /* heading: 80 px of pan per compass direction */
                uint8_t d = (uint8_t)(((g_pan + 80u + 40u) / 80u) & 7u);
                if (keys & J_DOWN) d = (uint8_t)((d + 4u) & 7u);
                g_target = pano_nb[g_node][d];
                if (g_target != 0xFFu) { g_mode = 1u; vel = 0; }
            }
            if (vel) {
                uint16_t ns = (uint16_t)(sub + (uint16_t)vel);
                if (vel < 0 && ns > sub) ns += PAN_W * 16u;       /* wrapped below 0 */
                if (ns >= PAN_W * 16u) ns -= PAN_W * 16u;
                if (view_ready(ns >> 4)) {
                    uint16_t np = ns >> 4;
                    if (vel > 0 && np < g_pan) g_bias = (uint8_t)((g_bias + 16u) & 31u);
                    if (vel < 0 && np > g_pan) g_bias = (uint8_t)((g_bias + 16u) & 31u);
                    sub = ns; g_pan = np;
                }
                else ++g_stalls;
            }
            keep_resident(g_node);
        } else if (g_mode == 1u) {
            /* settle on a column boundary, 2 px a frame */
            uint8_t f = (uint8_t)(g_pan & 7u);
            if (!f) { start_dissolve(); dissolve_step(); }
            else {
                uint16_t np = (f < 4u) ? g_pan - (f < 2u ? f : 2u) : g_pan + ((8u - f) < 2u ? 8u - f : 2u);
                if (np >= PAN_W) { np -= PAN_W; g_bias = (uint8_t)((g_bias + 16u) & 31u); }
                if (view_ready(np)) { g_pan = np; sub = (uint16_t)(g_pan << 4); }
            }
        } else dissolve_step();
        prev = keys;
        g_dbg[4] = VDP_VCOUNT;
        pump(0u);
        g_vline = VDP_VCOUNT;
    }
}
