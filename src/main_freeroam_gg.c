/*
 * Free roam round the diorama statue, on a GG-X (64 MiB) Game Gear cart.
 *
 * The camera stands anywhere on a lattice of floor positions
 * (tools/freeroam/lattice.py) and looks any way in 512 steps. Every lattice
 * node has a baked 360 degree panorama, 512 x 144 pixels, column x looking
 * along x / 512 of a turn, at the turntable's render settings. Turning is the
 * VDP's horizontal scroll: one step = one pixel. Walking swaps the panorama
 * for the nearest node's as soon as the player's position nears it.
 *
 * Name table: a ring of 32 map columns holds the 32 panorama columns round
 * the view (panorama column C lives in map column C mod 32); the GG's
 * 160-pixel window shows 21 of them. With scroll s the LCD's pixel x shows
 * map pixel (48 + x - s) mod 256, so a view whose left edge is panorama
 * pixel L uses s = 48 - L.
 *
 * Tiles: VRAM holds a cache of 475 tile slots (the turntable's pool). A
 * node's record lists, per panorama column, 18 tile references into a global
 * store of distinct tiles (each stored once over the whole lattice); the
 * ROM looks each one up in a hash of the references in VRAM and uploads
 * only the ones that are missing, so a node swap streams just the tiles the
 * view did not already have. A slot's reference count is the number of
 * staged name-table cells that use it.
 *
 * Node swap: the window's columns (plus one either side) are restaged for
 * the new node while the old picture stays on screen -- a slot the old
 * picture uses is never overwritten until the swap, because a reference
 * that drops to zero meanwhile is only marked pending -- and then all their
 * names are rewritten below the LCD's window in one go, so the swap is
 * atomic. The other ring columns are then restaged and written one by one,
 * off screen; the scroll never reveals a column whose VRAM names are not the
 * displayed node's.
 *
 * Movement: position and heading are continuous (16.16 lattice units, and
 * 1/128 of a step), and speeds are in world units per second scaled by the
 * lattice spacing at build time, so the walking speed does not depend on
 * how fine the lattice is. UP/DOWN walk forward/back, LEFT/RIGHT turn,
 * button 1/2 strafe left/right. Every motion eases in and out.
 *
 * GG-X: the data banks are above 4 MiB. Slot 2 takes a 16-bit bank: the
 * high byte is staged by a write to 0x3FF8 and the bank committed by the
 * write to 0xFFFF. At boot the ROM reads a signature bank above bank 255
 * and stops with an error screen if the mapper is not GG-X.
 *
 * Frame structure as in the turntable: the display is off from line 168
 * (below the window) to line 22, when names, scroll and tiles are written
 * unthrottled; tiles uploaded while it is on are written at the
 * active-display rate.
 */
#include <stdint.h>
#include <string.h>
#include <gbdk/platform.h>
#include "fr_data.h"

#define VDP_CTRL VDP_CMD
__sfr __at 0x7E VDP_VCOUNT;

#define BLANK_LINE 0xA8u
#define SHOW_LINE 0x14u
#define FAST_LIMIT 0x02u
#define SLOW_LIMIT 0xA6u

#define ROWS 18u
#define NT_ROW0 3u
#define NONE 0xFFFFu
#define RESERVED 0x7FFFu
#define PENDING 0x8000u

/* --- GG-X slot 2 -------------------------------------------------------- */
#define GGX_HI (*(volatile uint8_t *)0x3FF8u)
uint16_t g_map2;
static void map2(uint16_t bank){
    g_map2=bank;
    GGX_HI=(uint8_t)(bank>>8);
    MAP_FRAME2=(uint8_t)bank;
}

/* --- state an emulator reads (fixed order: see tools/freeroam/verify) --- */
volatile uint16_t g_fr_node;     /* node on screen (record number) */
volatile uint16_t g_fr_left;     /* panorama pixel at the window's left edge */
volatile uint16_t g_fr_frames;   /* frames since boot */
volatile uint16_t g_fr_swaps;    /* node swaps */
volatile uint16_t g_fr_uploads;  /* tiles uploaded */
volatile uint8_t g_fr_oos;       /* times the slot pool ran dry */
volatile uint8_t g_fr_vline;     /* V counter when the frame's work ended */
volatile int32_t g_fr_px, g_fr_py;  /* position, 16.16 lattice units */
volatile uint16_t g_fr_yaw;      /* heading, 1/128 step */
volatile uint8_t g_fr_dbg[8];    /* V counter at checkpoints of the last frame */
volatile uint16_t g_fr_cells;    /* cells staged */
/* V counter at checkpoints of the last 16 frames, 8 bytes a frame, at
 * 0xDC80 (above the name shadow, below the stack). */
volatile uint8_t g_fr_dslot;     /* ring slot being written; the one before is complete */
#define DBG(k) (((volatile uint8_t *)0xDC80u)[((g_fr_dslot&15u)<<4)|(k)]=VDP_VCOUNT)
#define DBGV(k,v) (((volatile uint8_t *)0xDC80u)[((g_fr_dslot&15u)<<4)|(k)]=(uint8_t)(v))

/* --- tile cache ---------------------------------------------------------- */
/* At fixed, page-aligned addresses, for the assembly cell loop: a slot's
 * entry in each table is (page + slot high bit, slot low byte). Below the
 * stack (which starts at 0xDFF0) and above the linked RAM variables. */
__at(0xC800) uint8_t g_r0[512];      /* slot -> tile ref, bytes 0..2 */
__at(0xCA00) uint8_t g_r1[512];
__at(0xCC00) uint8_t g_r2[512];      /* 0xFF: slot holds no hashed ref */
__at(0xCE00) uint8_t g_rcl[512];     /* reference count, low / high byte; */
__at(0xD000) uint8_t g_rch[512];     /* 0x8000 = pending, 0x7FFF = reserved */
__at(0xD200) uint8_t g_nxl[512];     /* hash chain, low / high byte */
__at(0xD400) uint8_t g_nxh[512];
__at(0xD600) uint8_t g_hdl[256];     /* hash heads, low / high byte */
__at(0xD700) uint8_t g_hdh[256];
__at(0xD800) uint16_t g_names[ROWS][32];   /* staged name words, map layout */
#define RAM_END 0xC800u
#define RC(s) ((uint16_t)g_rcl[s]|((uint16_t)g_rch[s]<<8))
#define SETRC(s,v) do{uint16_t v_=(v);g_rcl[s]=(uint8_t)v_;g_rch[s]=(uint8_t)(v_>>8);}while(0)
#define NEXT(s) ((uint16_t)g_nxl[s]|((uint16_t)g_nxh[s]<<8))
#define SETNEXT(s,v) do{uint16_t v_=(v);g_nxl[s]=(uint8_t)v_;g_nxh[s]=(uint8_t)(v_>>8);}while(0)
#define HEAD(h) ((uint16_t)g_hdl[h]|((uint16_t)g_hdh[h]<<8))
#define SETHEAD(h,v) do{uint16_t v_=(v);g_hdl[h]=(uint8_t)v_;g_hdh[h]=(uint8_t)(v_>>8);}while(0)
uint16_t g_clock,g_clk_miss;

/* --- columns ------------------------------------------------------------- */
static uint16_t g_cnode[32]; static uint8_t g_ccol[32];  /* staged node, column */
static uint8_t g_vcol[32];                               /* column in VRAM */
/* Each node staged gets a generation number (1..255); a map column's staged
 * content is generation g_cgen, what its VRAM names show g_vgen (0: none). */
static uint8_t g_cgen[32], g_vgen[32];
static uint8_t g_sgen, g_dgen;       /* generations of g_stage and g_disp */
static uint8_t g_scan;               /* 1: work_once must look for a column */
static uint8_t g_swap_left;          /* window columns still to stage */
static uint8_t g_wq[32], g_wq_n;     /* staged columns to write */

static uint16_t g_disp, g_stage;
static uint16_t g_left;              /* displayed left pixel */
static uint8_t g_colbuf[FR_COL_BYTES];

/* job: column being staged */
uint8_t g_job_m=0xFFu, g_job_c, g_job_row, g_job_valid, g_swapping;
static uint16_t g_job_node;
uint8_t g_ta, g_tb, g_tc, g_tpal;     /* the row's ref and palette byte */
uint16_t g_tnp, g_tos;                /* its name word's address, old slot */
uint8_t g_palrow[18];                 /* per row: 0x08 = palette 1 */
const uint8_t *g_tcp;                 /* the row's ref in g_colbuf */
uint16_t g_ts;                        /* slot being filled */
const uint16_t g_store_bank=FR_STORE_BANK;


uint8_t g_fast, g_nolimit, g_force;
const uint8_t *g_src; uint8_t g_count;
uint16_t g_tsrc, g_tdst;

static void vram_addr(uint16_t a){
    VDP_CTRL=(uint8_t)a;
    VDP_CTRL=(uint8_t)((a>>8)|0x40u);
}

static void display(uint8_t on){
    if(on)shadow_VDP_R1|=R1_DISP_ON;else shadow_VDP_R1&=(uint8_t)~R1_DISP_ON;
    VDP_CTRL=shadow_VDP_R1;
    VDP_CTRL=VDP_R1;
}

static void set_scroll(uint8_t s){
    VDP_CTRL=s;
    VDP_CTRL=VDP_R8;
}

/* One row-coded tile from frame-2 address g_tsrc to VRAM g_tdst, writes at
 * least 26 T apart (safe while the display is on). */
void fr_tile_slow(void) __naked {
    __asm
    ld hl,(_g_tdst)
    ld a,l
    out (0xBF),a
    ld a,h
    or #0x40
    out (0xBF),a
    ld hl,(_g_tsrc)
    ld b,(hl)
    inc hl
    ld c,#8
00001$:
    sla b
    jr c,00002$
    ld a,(hl)
    out (0xBE),a
    inc hl
    nop
    ld a,(hl)
    out (0xBE),a
    inc hl
    nop
    ld a,(hl)
    out (0xBE),a
    inc hl
    nop
    ld a,(hl)
    out (0xBE),a
    inc hl
    jr 00003$
00002$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (0xBE),a
    inc d
    nop
    ld a,(de)
    out (0xBE),a
    inc d
    nop
    ld a,(de)
    out (0xBE),a
    inc d
    nop
    ld a,(de)
    out (0xBE),a
00003$:
    dec c
    jr nz,00001$
    ret
    __endasm;
}

/* The same, unthrottled: display off only. */
void fr_tile_fast(void) __naked {
    __asm
    ld hl,(_g_tdst)
    ld a,l
    out (0xBF),a
    ld a,h
    or #0x40
    out (0xBF),a
    ld hl,(_g_tsrc)
    ld b,(hl)
    inc hl
    ld c,#8
00001$:
    sla b
    jr c,00002$
    ld a,(hl)
    out (0xBE),a
    inc hl
    ld a,(hl)
    out (0xBE),a
    inc hl
    ld a,(hl)
    out (0xBE),a
    inc hl
    ld a,(hl)
    out (0xBE),a
    inc hl
    jr 00003$
00002$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (0xBE),a
    inc d
    ld a,(de)
    out (0xBE),a
    inc d
    ld a,(de)
    out (0xBE),a
    inc d
    ld a,(de)
    out (0xBE),a
00003$:
    dec c
    jr nz,00001$
    ret
    __endasm;
}

/* g_count bytes (1..255) from g_src at OTIR speed. Display off only. */
void fr_out_fast(void) __naked {
    __asm
    ld hl,(_g_src)
    ld a,(_g_count)
    ld b,a
    ld c,#0xBE
    otir
    ret
    __endasm;
}

/* Whether there is time left for one more tile: while the display is off,
 * until FAST_LIMIT at the top of the next frame; while it is on, until
 * SLOW_LIMIT. One reading of the V counter. */
static uint8_t time_left(void){
    uint8_t v=VDP_VCOUNT;
    if(g_nolimit)return 1u;
    if(g_fast)return (uint8_t)(v>=BLANK_LINE||v<FAST_LIMIT);
    return (uint8_t)(v>=SHOW_LINE&&v<SLOW_LIMIT);
}

/* Whether line v is in the display-on part of the frame. One reading of
 * the V counter: testing two separate reads can see 0xFF then 0x00 at the
 * wrap and pass both tests. */
static uint8_t on_window(uint8_t v){
    return (uint8_t)(v>=SHOW_LINE&&v<BLANK_LINE);
}

/* --- hash ---------------------------------------------------------------- */
#define HASH(a,b,c) ((uint8_t)((a)^(b)^(c)))

/* Free every pending slot (count high byte 0x80 -> 0): CPIR over g_rch. */
void release_pending(void) __naked {
    __asm
    ld hl,#0xD000
    ld bc,#512
    ld a,#0x80
00001$:
    cpir
    ret nz
    dec hl
    ld (hl),#0
    inc hl
    ld e,a
    ld a,b
    or c
    ret z
    ld a,e
    jr 00001$
    __endasm;
}
uint8_t g_rel_req;

/* --- node data ----------------------------------------------------------- */
static uint16_t node_at(uint8_t gx,uint8_t gy){
    uint16_t i=(uint16_t)gy*FR_NX+gx;
    uint16_t off;
    uint16_t bank=FR_TABLE_BANK+(i>>13);
    off=(uint16_t)((i&0x1FFFu)<<1);
    map2(bank);
    return *(const uint16_t *)(0x8000u+off);
}

static const uint16_t g_recoff[FR_REC_PER_BANK]={
#if FR_REC_PER_BANK!=4
#error "g_recoff assumes 4 records a bank"
#endif
    0u,FR_REC_BYTES,2u*FR_REC_BYTES,3u*FR_REC_BYTES};

/* Frame-2 address of node n's column c, with its bank mapped. */
static const uint8_t *map_column(uint16_t node,uint8_t c){
    map2(FR_REC_BANK+(node>>2));
    return (const uint8_t *)(0x8000u+g_recoff[node&3u]+(uint16_t)c*FR_COL_BYTES);
}

/* 57 bytes from frame 2 (g_tsrc) to g_colbuf, or compared with it. */
void fr_copy_col(void) __naked {
    __asm
    ld hl,(_g_tsrc)
    ld de,#_g_colbuf
    ld bc,#57
    ldir
    ret
    __endasm;
}
/* Returns 0 if equal. */
uint8_t fr_cmp_col(void) __naked {
    __asm
    ld hl,(_g_tsrc)
    ld de,#_g_colbuf
    ld b,#57
00001$:
    ld a,(de)
    cp (hl)
    jr nz,00002$
    inc hl
    inc de
    djnz 00001$
    xor a
    ret
00002$:
    ld a,#1
    ret
    __endasm;
}

static void fetch_column(uint16_t node,uint8_t c){
    g_tsrc=(uint16_t)map_column(node,c);
    fr_copy_col();
}

/* --- column staging ------------------------------------------------------ */
/* Start staging map column m as panorama column c of node n. */
static void begin_column(uint8_t m,uint8_t c,uint16_t n){
    uint8_t r,bits;
    g_job_m=m;g_job_c=c;g_job_node=n;g_job_row=0u;
    fetch_column(n,c);
    /* Same panorama column, same record bytes (common between neighbours:
     * columns that see only the far walls): nothing to do. */
    if(g_cgen[m]&&g_ccol[m]==c&&
       (g_tsrc=(uint16_t)map_column(g_cnode[m],c),!fr_cmp_col())){
        if(g_vgen[m]==g_cgen[m]&&g_vcol[m]==c)g_vgen[m]=g_sgen;
        g_job_row=ROWS;
        return;
    }
    bits=g_colbuf[0];
    for(r=0u;r<8u;++r){g_palrow[r]=(uint8_t)((bits&1u)<<3);bits>>=1;}
    bits=g_colbuf[1];
    for(r=8u;r<16u;++r){g_palrow[r]=(uint8_t)((bits&1u)<<3);bits>>=1;}
    bits=g_colbuf[2];
    g_palrow[16]=(uint8_t)((bits&1u)<<3);g_palrow[17]=(uint8_t)((bits&2u)<<2);
    /* Off screen while the displayed node is being staged further: its VRAM
     * names stop being trustworthy as soon as a slot of theirs can go. */
    if(g_stage==g_disp)g_vgen[m]=0u;
}

/* The cell loop, from row g_job_row to the end of the column:
 *   - a cell whose slot already holds its tile keeps it;
 *   - else the ref is looked up in the hash: found, that slot is taken
 *     (count up; a pending slot goes back to 1);
 *   - else the clock finds a slot with no references, its old ref (if any)
 *     is unhashed, the new one hashed, and the tile uploaded from the store;
 *   - the cell's old slot is released (count down; at zero, pending while a
 *     swap is being staged, so the picture on screen keeps its tiles).
 * Returns 1 when the column is done, 2 when the frame's time is up (checked
 * before every row), 3 when the pool is dry. */

/* Unhash slot g_ts and mark it empty. */
void fr_unhash(void) __naked {
    __asm
    ld de,(_g_ts)
    ld a,#0xC8
    add a,d
    ld h,a
    ld l,e
    ld a,(hl)
    inc h
    inc h
    xor (hl)
    inc h
    inc h
    xor (hl)
    ld c,a
    ld l,c
    ld h,#0xD6
    ld a,(hl)
    inc h
    ld b,(hl)
    cp e
    jr nz,00001$
    ld h,a
    ld a,b
    cp d
    ld a,h
    jr nz,00001$
    ld a,#0xD2
    add a,d
    ld h,a
    ld l,e
    ld a,(hl)
    inc h
    inc h
    ld b,(hl)
    ld l,c
    ld h,#0xD6
    ld (hl),a
    inc h
    ld (hl),b
    jr 00009$
00001$:
    ld l,a
    ld a,#0xD2
    add a,b
    ld h,a
    ld a,(hl)
    inc h
    inc h
    ld b,(hl)
    cp e
    jr nz,00001$
    ld c,a
    ld a,b
    cp d
    ld a,c
    jr nz,00001$
    push hl
    ld a,#0xD2
    add a,d
    ld h,a
    ld l,e
    ld a,(hl)
    inc h
    inc h
    ld b,(hl)
    pop hl
    ld (hl),b
    dec h
    dec h
    ld (hl),a
00009$:
    ld a,#0xCC
    add a,d
    ld h,a
    ld l,e
    ld (hl),#0xFF
    ret
    __endasm;
}

uint8_t fr_cells(void) __naked {
    __asm
    ld a,(_g_job_row)
    ld c,a
    add a,a
    add a,c
    add a,#3
    ld e,a
    ld d,#0
    ld hl,#_g_colbuf
    add hl,de
    ld (_g_tcp),hl
    ld a,(_g_job_row)
    ld l,a
    ld h,#0
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    ld a,(_g_job_m)
    add a,a
    ld e,a
    ld d,#0xD8
    add hl,de
    ld (_g_tnp),hl
00100$:
    ld a,(_g_job_row)
    cp #18
    jp nc,00199$
    ld a,(_g_nolimit)
    or a
    jr nz,00105$
    in a,(0x7E)
    ld b,a
    ld a,(_g_fast)
    or a
    ld a,b
    jr z,00102$
    cp #0xA8
    jr nc,00105$
    cp #0x02     ; FAST_LIMIT
    jr c,00105$
    ld a,#2
    ret
00102$:
    cp #0x14     ; SHOW_LINE
    jr c,00103$
    cp #0xA6
    jr c,00105$
00103$:
    ld a,#2
    ret
00105$:
    ld hl,(_g_tcp)
    ld a,(hl)
    ld (_g_ta),a
    inc hl
    ld a,(hl)
    ld (_g_tb),a
    inc hl
    ld a,(hl)
    ld (_g_tc),a
    inc hl
    ld (_g_tcp),hl
    ld a,(_g_job_row)
    ld e,a
    ld d,#0
    ld hl,#_g_palrow
    add hl,de
    ld a,(hl)
    ld (_g_tpal),a
    ld hl,(_g_tnp)
    ld e,(hl)
    inc hl
    ld a,(hl)
    and #1
    ld d,a
    ld (_g_tos),de
    ld a,(_g_job_valid)
    or a
    jr z,00110$
    ld a,#0xC8
    add a,d
    ld h,a
    ld l,e
    ld a,(_g_ta)
    cp (hl)
    jr nz,00110$
    inc h
    inc h
    ld a,(_g_tb)
    cp (hl)
    jr nz,00110$
    inc h
    inc h
    ld a,(_g_tc)
    cp (hl)
    jp z,00180$
00110$:
    ld a,(_g_ta)
    ld hl,#_g_tb
    xor (hl)
    ld hl,#_g_tc
    xor (hl)
    ld l,a
    ld h,#0xD6
    ld e,(hl)
    inc h
    ld d,(hl)
00111$:
    ld a,d
    inc a
    jr z,00150$
    ld a,#0xC8
    add a,d
    ld h,a
    ld l,e
    ld a,(_g_ta)
    cp (hl)
    jr nz,00112$
    inc h
    inc h
    ld a,(_g_tb)
    cp (hl)
    jr nz,00112$
    inc h
    inc h
    ld a,(_g_tc)
    cp (hl)
    jr z,00130$
00112$:
    ld a,#0xD2
    add a,d
    ld h,a
    ld l,e
    ld b,(hl)
    inc h
    inc h
    ld d,(hl)
    ld e,b
    jr 00111$
00130$:
    ld a,#0xD0
    add a,d
    ld h,a
    ld l,e
    ld a,(hl)
    bit 7,a
    jr z,00131$
    ld (hl),#0
    dec h
    dec h
    ld (hl),#1
    jp 00170$
00131$:
    dec h
    dec h
    inc (hl)
    jp nz,00170$
    inc h
    inc h
    inc (hl)
    jp 00170$
00150$:
    ; clock: look at up to 64 slots, then go back to the time check of the row
    ; (a full sweep would take ~110 lines); out of slots after 512 misses
    ld hl,(_g_clock)
    ld b,#64
00151$:
    ld a,#0xCE
    add a,h
    ld d,a
    ld e,l
    ld a,(de)
    or a
    jr nz,00152$
    inc d
    inc d
    ld a,(de)
    or a
    jr z,00155$
00152$:
    inc hl
    res 1,h
    djnz 00151$
    ld (_g_clock),hl
    ld hl,(_g_clk_miss)
    ld de,#64
    add hl,de
    ld (_g_clk_miss),hl
    ld a,h
    cp #2
    jp c,00100$
    ld hl,#0
    ld (_g_clk_miss),hl
    ld hl,#_g_fr_oos
    inc (hl)
    ld a,#1
    ld (_g_force),a
    ld a,#3
    ret
00155$:
    ld (_g_ts),hl
    ld de,#0
    ld (_g_clk_miss),de
    inc hl
    res 1,h
    ld (_g_clock),hl
    ld hl,(_g_ts)
    ld a,#0xCC
    add a,h
    ld h,a
    ld a,(hl)
    inc a
    call nz,_fr_unhash
    ld de,(_g_ts)
    ld a,#0xC8
    add a,d
    ld h,a
    ld l,e
    ld a,(_g_ta)
    ld (hl),a
    inc h
    inc h
    ld a,(_g_tb)
    ld (hl),a
    inc h
    inc h
    ld a,(_g_tc)
    ld (hl),a
    inc h
    inc h
    ld (hl),#1
    inc h
    inc h
    ld (hl),#0
    ld a,(_g_ta)
    ld hl,#_g_tb
    xor (hl)
    ld hl,#_g_tc
    xor (hl)
    ld c,a
    ld l,a
    ld h,#0xD6
    ld b,(hl)
    inc h
    ld a,(hl)
    ld (hl),d
    dec h
    ld (hl),e
    ld h,a
    ld a,#0xD2
    add a,d
    ld l,e
    ld e,h
    ld h,a
    ld (hl),b
    inc h
    inc h
    ld (hl),e
    ld a,(_g_tc)
    ld l,a
    ld h,#0
    add hl,hl
    add hl,hl
    add hl,hl
    ld a,(_g_tb)
    rlca
    rlca
    rlca
    and #7
    or l
    ld l,a
    ld de,(_g_store_bank)
    add hl,de
    ld (_g_map2),hl
    ld a,h
    ld (0x3FF8),a
    ld a,l
    ld (0xFFFF),a
    ld a,(_g_ta)
    ld l,a
    ld a,(_g_tb)
    and #0x1F
    ld h,a
    add hl,hl
    set 7,h
    ld (_g_tsrc),hl
    ld hl,(_g_ts)
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    ld (_g_tdst),hl
    ld a,(_g_fast)
    or a
    jr z,00161$
    call _fr_tile_fast
    jr 00162$
00161$:
    call _fr_tile_slow
00162$:
    ld hl,(_g_fr_uploads)
    inc hl
    ld (_g_fr_uploads),hl
    ld de,(_g_ts)
00170$:
    ld hl,(_g_tnp)
    ld (hl),e
    inc hl
    ld a,(_g_tpal)
    or d
    ld (hl),a
    ld a,(_g_job_valid)
    or a
    jr z,00190$
    ld de,(_g_tos)
    ld a,#0xCE
    add a,d
    ld h,a
    ld l,e
    ld a,(hl)
    sub #1
    ld (hl),a
    jr nc,00140$
    inc h
    inc h
    dec (hl)
    jr 00190$
00140$:
    or a
    jr nz,00190$
    inc h
    inc h
    ld a,(hl)
    or a
    jr nz,00190$
    ld a,(_g_swapping)
    or a
    jr z,00190$
    ld (hl),#0x80
    jr 00190$
00180$:
    ld hl,(_g_tnp)
    ld (hl),e
    inc hl
    ld a,(_g_tpal)
    or d
    ld (hl),a
00190$:
    ld hl,#_g_job_row
    inc (hl)
    ld hl,(_g_tnp)
    ld de,#64
    add hl,de
    ld (_g_tnp),hl
    jp 00100$
00199$:
    ld a,#1
    ret
    __endasm;
}

/* Stage rows of the job until it is done (returns 1) or time runs out. */
static uint8_t run_column(void){
    g_swapping=(uint8_t)(g_stage!=g_disp);
    g_job_valid=(uint8_t)(g_cgen[g_job_m]!=0u);
    if(fr_cells()!=1u)return 0u;
    g_cnode[g_job_m]=g_job_node;g_ccol[g_job_m]=g_job_c;g_cgen[g_job_m]=g_sgen;
    if(g_swapping)--g_swap_left;
    else if(g_vgen[g_job_m]!=g_sgen||g_vcol[g_job_m]!=g_job_c){
        if(g_wq_n<32u)g_wq[g_wq_n++]=g_job_m;
    }
    g_job_m=0xFFu;
    return 1u;
}

/* Drop a column: release its cells (it is off screen). */
/* Count down the slots of map column m's 18 staged names (A = m). */
void fr_drop_col(uint8_t m) __naked {
    (void)m;
    __asm
    add a,a
    ld l,a
    ld h,#0xD8
    ld b,#18
00001$:
    ld e,(hl)
    inc hl
    ld a,(hl)
    and #1
    add a,#0xCE
    ld d,a
    ld a,(de)
    sub #1
    ld (de),a
    jr nc,00002$
    inc d
    inc d
    ld a,(de)
    dec a
    ld (de),a
00002$:
    ld de,#63
    add hl,de
    djnz 00001$
    ret
    __endasm;
}

static void drop_column(uint8_t m){
    if(!g_cgen[m])return;
    fr_drop_col(m);
    g_cgen[m]=0u;
    g_vgen[m]=0u;
}

/* --- view geometry --------------------------------------------------------- */
static uint8_t first_col(uint16_t left){return (uint8_t)(left>>3);}

/* Column bookkeeping in bytes, so the per-frame checks stay cheap: each node
 * staged gets a generation number (1..255); a map column's staged content is
 * (g_cgen, g_ccol), what its VRAM names show (g_vgen, g_vcol). */

static uint8_t vram_ok(uint8_t cc){
    uint8_t m=cc&31u;
    return (uint8_t)(g_vgen[m]==g_dgen&&g_vcol[m]==cc);
}

/* Whether moving the window to `left` (one pixel from where it is, which
 * is all shown correctly) reveals only correct columns. */
static uint8_t can_step(uint16_t left,uint8_t right){
    uint8_t c=first_col(left);
    return vram_ok(right?(uint8_t)((c+20u)&63u):c);
}

/* Write one map column's 18 names (display off). */
void fr_write_col(uint8_t m) __naked {
    (void)m;
    __asm
    add a,a
    ld e,a
    ld d,#0xD8
    add a,#0xC0
    ld l,a
    ld h,#0x38
    ld b,#18
00001$:
    ld a,l
    out (0xBF),a
    ld a,h
    or #0x40
    out (0xBF),a
    ld a,(de)
    out (0xBE),a
    inc de
    ld a,(de)
    out (0xBE),a
    ld a,e
    add a,#63
    ld e,a
    jr nc,00002$
    inc d
00002$:
    ld a,l
    add a,#64
    ld l,a
    jr nc,00003$
    inc h
00003$:
    djnz 00001$
    ret
    __endasm;
}

static void write_column(uint8_t m){
    fr_write_col(m);
    g_vgen[m]=g_cgen[m];g_vcol[m]=g_ccol[m];
}

/* One pass of a span write: g_ws_n bytes (even, <= 64) from offset
 * g_ws_off of each of the 18 staged name rows to the same place in the
 * name table. Display off. Per row: the address, a jump into an unrolled
 * OUTI chain (16 cycles a byte), back through IY. */
uint8_t g_ws_off,g_ws_n,g_ws_skip,g_ws_rows;
void fr_span_pass(void) __naked {
    __asm
    push ix
    push iy
    ld a,(_g_ws_n)
    add a,a
    ld e,a
    ld d,#0
    ld hl,#00090$
    or a
    sbc hl,de
    push hl
    pop ix
    ld a,(_g_ws_n)
    neg
    add a,#64
    ld (_g_ws_skip),a
    ld a,#18
    ld (_g_ws_rows),a
    ld a,(_g_ws_off)
    ld l,a
    ld h,#0xD8
    add a,#0xC0
    ld e,a
    ld d,#0x78
    ld c,#0xBE
    ld iy,#00080$
00070$:
    ld a,e
    out (0xBF),a
    ld a,d
    out (0xBF),a
    jp (ix)
00080$:
    ld a,(_g_ws_skip)
    add a,l
    ld l,a
    jr nc,00081$
    inc h
00081$:
    ld a,e
    add a,#64
    ld e,a
    jr nc,00082$
    inc d
00082$:
    ld a,(_g_ws_rows)
    dec a
    ld (_g_ws_rows),a
    jr nz,00070$
    pop iy
    pop ix
    ret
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
00090$:
    jp (iy)
    __endasm;
}

/* Write map columns m0.. (count, wrapping) for all rows (display off). */
static void write_span(uint8_t m0,uint8_t count){
    uint8_t n1=(uint8_t)(32u-m0);
    if(n1>count)n1=count;
    g_ws_off=(uint8_t)(m0*2u);g_ws_n=(uint8_t)(n1*2u);
    fr_span_pass();
    memcpy(&g_vgen[m0],&g_cgen[m0],n1);memcpy(&g_vcol[m0],&g_ccol[m0],n1);
    if(count>n1){
        uint8_t n2=(uint8_t)(count-n1);
        g_ws_off=0u;g_ws_n=(uint8_t)(n2*2u);
        fr_span_pass();
        memcpy(g_vgen,g_cgen,n2);memcpy(g_vcol,g_ccol,n2);
    }
}

/* Window columns of a node swap: the 21 shown plus one either side. */
#define SWAP_COLS 23u

static uint8_t next_gen(uint8_t g){
    uint8_t m;
    if(++g)return g;
    /* wrapped: forget every old generation */
    for(m=0u;m<32u;++m){
        if(g_cgen[m]!=g_sgen)g_cgen[m]=0u;
        if(g_vgen[m]!=g_sgen&&g_vgen[m]!=g_dgen)g_vgen[m]=0u;
    }
    return g_sgen==1u||g_dgen==1u?(g_sgen==2u||g_dgen==2u?3u:2u):1u;
}

/* Begin staging node n: drop the ring columns well off screen, so the
 * pool holds the old window plus the new one. */
static void start_swap(uint16_t n){
    uint8_t c=first_col(g_left),k;
    for(k=0u;k<32u;++k){
        /* keep columns c-2 .. c+22 */
        uint8_t rel=(uint8_t)((k-((c-2u)&31u))&31u);
        if(rel>24u)drop_column(k);
    }
    g_stage=n;
    g_sgen=next_gen(g_sgen);
    g_swap_left=SWAP_COLS;
    g_scan=1u;
    g_wq_n=0u;
}

/* Whether the columns three either side of the window show the
 * displayed node (the window itself always does). */
static uint8_t g_since;
static uint8_t margin_ready(void){
    uint8_t c=first_col(g_left);
    return (uint8_t)(vram_ok((uint8_t)((c-3u)&63u))&&vram_ok((uint8_t)((c-2u)&63u))&&
                     vram_ok((uint8_t)((c-1u)&63u))&&vram_ok((uint8_t)((c+21u)&63u))&&
                     vram_ok((uint8_t)((c+22u)&63u))&&vram_ok((uint8_t)((c+23u)&63u)));
}

/* Pick the next column to stage and work on it. Returns 0 when there is
 * nothing to do or time ran out. */
static const int8_t g_order[32]={10,11,9,12,8,13,7,14,6,15,5,16,4,17,3,18,2,19,1,20,0,
                                 21,-1,22,-2,23,-3,24,-4,25,-5,-6};
static uint8_t g_scan_c,g_scan_k;
/* From entry g_scan_k of g_order (up to g_scan_n), find the first map
 * column not staged for the current generation; returns its entry (and
 * moves g_scan_k past it) or 0xFF. */
uint8_t g_scan_n,g_scan_cc0;
uint8_t fr_scan(void) __naked {
    __asm
    ld a,(_g_scan_k)
    ld c,a
00001$:
    ld a,(_g_scan_n)
    cp c
    jr z,00009$
    jr c,00009$
    ld hl,#_g_order
    ld e,c
    ld d,#0
    add hl,de
    ld a,(_g_scan_cc0)
    add a,(hl)
    and #63
    ld b,a
    and #31
    ld e,a
    ld hl,#_g_cgen
    add hl,de
    ld a,(_g_sgen)
    cp (hl)
    jr nz,00005$
    ld hl,#_g_ccol
    add hl,de
    ld a,b
    cp (hl)
    jr nz,00005$
    inc c
    jr 00001$
00005$:
    ld a,c
    inc a
    ld (_g_scan_k),a
    ld a,c
    ret
00009$:
    ld a,c
    ld (_g_scan_k),a
    ld a,#0xFF
    ret
    __endasm;
}

static uint8_t work_once(void){
    uint8_t c=first_col(g_left),k,n,swapping;
    if(g_job_m!=0xFFu)return run_column();
    /* The scan resumes where it stopped (entries before it are staged),
     * and restarts when anything may have unstaged a column or the window
     * moved. */
    if(g_scan||g_scan_c!=c){g_scan=0u;g_scan_c=c;g_scan_k=0u;}
    swapping=(uint8_t)(g_stage!=g_disp);
    n=swapping?SWAP_COLS:32u;
    /* while swapping, only the window: offsets -1..21 are entries 0..22 */
    g_scan_n=n;g_scan_cc0=c;
    k=fr_scan();
    if(k==0xFFu)return 0u;
    {
        uint8_t cc=(uint8_t)((c+(uint8_t)g_order[k])&63u);
        begin_column(cc&31u,cc,g_stage);
    }
    return run_column();
}

/* Whether there is time to start another column: its set-up (~5000
 * cycles, ~22 lines) and first row must fit before the deadline. */
static uint8_t time_to_start(void){
    uint8_t v=VDP_VCOUNT;
    if(g_nolimit)return 1u;
    if(g_fast)return (uint8_t)(v>=BLANK_LINE&&v<0xDEu);
    return (uint8_t)(v>=SHOW_LINE&&v<SLOW_LIMIT-40u);
}

static void work(void){
    while(g_job_m!=0xFFu?time_left():time_to_start()){
        if(!work_once())break;
    }
}

/* --- movement --------------------------------------------------------------- */
#include "fr_motion.h"

static int32_t g_px,g_py;
static uint16_t g_yaw;
static int16_t g_vf,g_vs,g_vw;      /* forward, strafe, turn speeds */
static uint8_t g_gx,g_gy;
static uint16_t g_want;

static int16_t ease(int16_t v,int8_t dir,int16_t vmax,int16_t acc){
    int16_t t=dir>0?vmax:dir<0?-vmax:0;
    if(v<t){v+=acc;if(v>t)v=t;}else if(v>t){v-=acc;if(v<t)v=t;}
    return v;
}

/* High word of v + 0.5: the nearest lattice line. */
static int16_t round_hi(int32_t v){
    v+=0x8000;
    return ((int16_t *)&v)[1];
}

static uint16_t walkable(int32_t x,int32_t y,uint8_t *gx,uint8_t *gy){
    int16_t rx=round_hi(x),ry=round_hi(y);
    if(rx<0||ry<0||rx>=(int16_t)FR_NX||ry>=(int16_t)FR_NY)return NONE;
    *gx=(uint8_t)rx;*gy=(uint8_t)ry;
    if(*gx==g_gx&&*gy==g_gy)return g_want;
    return node_at(*gx,*gy);
}

static void move(uint8_t keys){
    uint16_t st;
    if(!(keys&(J_UP|J_DOWN|J_LEFT|J_RIGHT|J_A|J_B))&&!g_vf&&!g_vs&&!g_vw)return;
    {
    int8_t c,s;
    int32_t dx,dy,nx,ny;
    uint8_t gx,gy;
    uint16_t n;
    g_vf=ease(g_vf,(keys&J_UP)?1:(keys&J_DOWN)?-1:0,FR_FWD,FR_FWD_ACC);
    g_vs=ease(g_vs,(keys&J_A)?1:(keys&J_B)?-1:0,FR_STRAFE,FR_STRAFE_ACC);
    g_vw=ease(g_vw,(keys&J_RIGHT)?1:(keys&J_LEFT)?-1:0,FR_TURN,FR_TURN_ACC);
    g_yaw+=(uint16_t)g_vw;
    st=(uint16_t)(g_yaw>>7)&511u;
    c=fr_sin[(st+128u)&511u];s=fr_sin[st];
    /* forward (cos, sin); right = toward increasing yaw: (-sin, cos).
     * Speeds are Q8 lattice units a frame, sin Q7: products are Q15. */
    dx=(int32_t)(int16_t)(g_vf*c-g_vs*s)<<1;
    dy=(int32_t)(int16_t)(g_vf*s+g_vs*c)<<1;
    if(dx||dy){
        nx=g_px+dx;ny=g_py+dy;
        if((n=walkable(nx,ny,&gx,&gy))!=NONE){g_px=nx;g_py=ny;}
        else if((n=walkable(nx,g_py,&gx,&gy))!=NONE){g_px=nx;}
        else if((n=walkable(g_px,ny,&gx,&gy))!=NONE){g_py=ny;}
        if(n!=NONE&&(gx!=g_gx||gy!=g_gy)){g_gx=gx;g_gy=gy;g_want=n;}
    }
    g_fr_px=g_px;g_fr_py=g_py;g_fr_yaw=g_yaw;
    }
}

/* --- boot check ------------------------------------------------------------- */
static const uint8_t g_sig[16]={'G','G','X','1','-','F','R','E','E','R','O','A','M','-','O','K'};

static uint8_t ggx_ok(void){
    map2(FR_SIG_BANK);
    if(memcmp((const void *)0x8000u,g_sig,16u))return 0u;
    if(*(const uint16_t *)0x8010u!=FR_SIG_BANK)return 0u;
    map2(FR_SIG_BANK&0xFFu);
    return (uint8_t)(memcmp((const void *)0x8000u,g_sig,16u)!=0);
}

/* 3x5 font for the error screen. */
static const uint8_t g_font[][5]={
    {7,5,7,5,5},{6,5,6,5,6},{7,4,4,4,7},{6,5,5,5,6},{7,4,6,4,7},{7,4,6,4,4},
    {7,4,5,5,7},{5,5,7,5,5},{7,2,2,2,7},{1,1,1,5,7},{5,5,6,5,5},{4,4,4,4,7},
    {5,7,7,5,5},{6,5,5,5,5},{7,5,5,5,7},{7,5,7,4,4},{7,5,5,7,1},{7,5,6,5,5},
    {7,4,7,1,7},{7,2,2,2,2},{5,5,5,5,7},{5,5,5,5,2},{5,5,7,7,5},{5,5,2,5,5},
    {5,5,7,2,2},{7,1,2,4,7},{0,0,0,0,0},{0,0,7,0,0},{2,2,2,0,2},{7,1,3,0,2},
    {2,6,2,2,7},{6,1,2,4,7},{6,1,2,1,6},{5,5,7,1,1},{7,4,6,1,6},{3,4,7,5,7},
    {7,1,1,2,2},{7,5,7,5,7},{7,5,7,1,6},{7,5,5,5,7}};
static uint8_t glyph(char ch){
    if(ch>='A'&&ch<='Z')return (uint8_t)(ch-'A');
    if(ch=='-')return 27u;if(ch=='!')return 28u;if(ch=='?')return 29u;
    if(ch>='1'&&ch<='9')return (uint8_t)(30u+ch-'1');
    if(ch=='0')return 39u;
    return 26u;
}

static void error_screen(void){
    static const char * const lines[]={
        "GG-X CART",
        "",
        "THIS 64 MIB ROM",
        "NEEDS THE GG-X",
        "MAPPER  ENUM 3",
        "",
        "EMULATOR HAS NO",
        "GG-X SUPPORT",
        "",
        "USE MESENCE GG-X"};
    uint8_t i,k,y,t;
    uint16_t a;
    static const uint16_t pal[4]={0x0003u,0x0FFFu,0x0003u,0x0FFFu};
    DISPLAY_OFF;
    map2(0u);
    set_bkg_palette(0u,1u,(const palette_color_t *)pal);
    /* tiles 0..39: glyphs (colour 1 on colour 0), 8x8 with the 3x5 glyph
     * doubled horizontally at x 1..6, rows 1..5 */
    vram_addr(0u);
    for(i=0u;i<40u;++i)for(y=0u;y<8u;++y){
        uint8_t row=0u,bits=(y>=1u&&y<=5u)?g_font[i][y-1u]:0u;
        for(k=0u;k<3u;++k)if(bits&(4u>>k))row|=(uint8_t)(0xC0u>>(1u+2u*k));
        VDP_DATA=row;VDP_DATA=0u;VDP_DATA=0u;VDP_DATA=0u;
    }
    for(t=0u;t<28u;++t){
        vram_addr((uint16_t)(0x3800u+(uint16_t)t*64u));
        for(k=0u;k<32u;++k){VDP_DATA=26u;VDP_DATA=0u;}
    }
    for(i=0u;i<10u;++i){
        const char *s=lines[i];
        a=(uint16_t)(0x3800u+(uint16_t)(NT_ROW0+3u+i)*64u+(6u+1u)*2u);
        vram_addr(a);
        for(;*s;++s){VDP_DATA=glyph(*s);VDP_DATA=0u;}
    }
    set_scroll(0u);
    DISPLAY_ON;
    for(;;){}
}

/* --- main --------------------------------------------------------------------- */
static const uint16_t g_cram[32]=FR_CRAM;

void main(void){
    uint16_t s;
    uint8_t m;
    disable_interrupts();
    /* The VDP never raises an interrupt: GBDK's register writes end with an
     * unconditional EI, and its VBlank handler, run in the middle of an
     * upload or a name-row OTIR, moves the VDP address and the rest of the
     * bytes land in the wrong place. With both VDP interrupt sources off a
     * stray EI is harmless. */
    shadow_VDP_R0&=(uint8_t)~R0_IE1;
    shadow_VDP_R1&=(uint8_t)~(R1_IE|R1_DISP_ON);
    VDP_CTRL=shadow_VDP_R0;VDP_CTRL=VDP_R0;
    VDP_CTRL=shadow_VDP_R1;VDP_CTRL=VDP_R1;
    __WRITE_VDP_REG(VDP_R2,R2_MAP_0x3800);
    __WRITE_VDP_REG(VDP_R5,R5_SAT_0x3F00);
    __WRITE_VDP_REG(VDP_R6,R6_DATA_0x0000);
    HIDE_SPRITES;
    SET_BORDER_COLOR(0u);
    disable_interrupts();
    if(!ggx_ok())error_screen();
    set_bkg_palette(0u,2u,(const palette_color_t *)g_cram);
    vram_addr(0x3F00u);VDP_DATA=0xD0u;
    for(s=0u;s<512u;++s){g_rcl[s]=0u;g_rch[s]=0u;g_r2[s]=0xFFu;}
    for(s=454u;s<490u;++s)SETRC(s,RESERVED);
    SETRC(504u,RESERVED);
    for(s=0u;s<256u;++s)SETHEAD(s,NONE);
    for(m=0u;m<32u;++m){g_cgen[m]=0u;g_vgen[m]=0u;}
    g_clock=0u;g_clk_miss=0u;
    /* start */
    g_px=FR_START_X;g_py=FR_START_Y;g_yaw=FR_START_YAW;
    g_gx=(uint8_t)((g_px+0x8000)>>16);g_gy=(uint8_t)((g_py+0x8000)>>16);
    g_want=node_at(g_gx,g_gy);
    g_left=(uint16_t)(((g_yaw>>7)-80u)&511u);
    g_disp=NONE;g_stage=g_want;
    g_fast=1u;g_nolimit=1u;                  /* display is off: no deadline */
    g_sgen=1u;g_dgen=0u;g_swap_left=SWAP_COLS;g_scan=1u;
    while(g_swap_left)work_once();
    g_nolimit=0u;
    write_span((uint8_t)((first_col(g_left)-1u)&31u),SWAP_COLS);
    g_disp=g_stage;g_dgen=g_sgen;g_scan=1u;release_pending();
    set_scroll((uint8_t)(48u-g_left));
    /* first picture: turn the display on at the top of a frame */
    while(on_window(VDP_VCOUNT)){}
    while(!on_window(VDP_VCOUNT)){}
    display(1u);
    g_fr_node=g_disp;g_fr_left=g_left;

    for(;;){
        uint8_t keys,committed=0u;
        uint16_t want_left;
        while(on_window(VDP_VCOUNT)){}
        display(0u);
        DBG(0);
        /* Name-table work first, while the blank is young. */
        if(g_stage!=g_disp){
            if(!g_swap_left){
                write_span((uint8_t)((first_col(g_left)-1u)&31u),SWAP_COLS);
                g_disp=g_stage;g_dgen=g_sgen;g_scan=1u;
                g_rel_req=1u;committed=1u;
                ++g_fr_swaps;
                g_since=0u;
            }else if(g_force){
                /* The pool ran dry mid-swap: show what is staged (old and
                 * new columns side by side for a moment) so the old
                 * picture's slots can go. */
                write_span((uint8_t)((first_col(g_left)-1u)&31u),SWAP_COLS);
                g_rel_req=1u;committed=1u;
                g_force=0u;
            }
        }else{
            uint8_t done=0u;
            DBG(13);
            /* write staged off-screen columns */
            while(g_wq_n&&done<6u){
                uint8_t mm=g_wq[--g_wq_n];
                if(g_cgen[mm]==g_dgen&&g_job_m!=mm){write_column(mm);++done;}
            }
            DBG(14);DBGV(12,done);
        }
        DBG(1);
        ++g_fr_frames;
        DBG(7);
        DBG(2);
        want_left=(uint16_t)(((g_yaw>>7)-80u)&511u);
        if(g_stage==g_disp){
            /* scroll toward the heading as far as the columns allow: up to
             * 8 px a frame (turning is 2), none on a commit frame, whose
             * name writes take most of the blank */
            uint8_t steps=committed?0u:8u;
            while(g_left!=want_left&&steps--){
                uint16_t d=(want_left-g_left)&511u;
                uint16_t cand=d<256u?(g_left+1u)&511u:(g_left-1u)&511u;
                if(!can_step(cand,(uint8_t)(d<256u)))break;
                g_left=cand;
            }
            if(g_since<255u)++g_since;
        }
        set_scroll((uint8_t)(48u-g_left));
        DBG(3);
        g_fast=1u;
        DBGV(8,g_fr_uploads);DBGV(10,g_job_m);
        work();
        DBG(4);
        DBGV(9,g_fr_uploads);DBGV(11,g_job_row);DBGV(15,g_job_m);
        while(!on_window(VDP_VCOUNT)){}
        display(1u);
        g_fr_node=g_disp;g_fr_left=g_left;   /* what this frame shows */
        DBG(5);
        g_fast=0u;
        /* Input, movement and the swap decision run with the display on:
         * the blank is kept for name-table writes, the scroll and uploads.
         * A swap starts here too, as dropping the columns it no longer
         * needs costs more than the blank can spare. The scroll catches up
         * with this frame's turn in the next blank. */
        if(g_rel_req){g_rel_req=0u;release_pending();}
        keys=joypad();
        move(keys);
        /* Swap once the columns either side of the window are ready for
         * turning, or the walk has waited long enough. */
        if(g_stage==g_disp&&g_want!=g_disp&&g_job_m==0xFFu&&(margin_ready()||g_since>=8u))
            start_swap(g_want);
#ifndef FR_NO_SLOW
        work();
#endif
        g_fr_vline=VDP_VCOUNT;
        DBG(6);
        ++g_fr_dslot;
    }
}
