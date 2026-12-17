/*
 * Perspective free roam round the diorama statue, on a GG-X Game Gear cart.
 *
 * Every lattice node (tools/freeroam/persp_poses.py) has FR_HEADINGS baked
 * planar views (90 degrees across, true perspective), drawn entirely from
 * ONE fixed set of tiles (tools/freeroam/persp_tiles.py) that is loaded into
 * VRAM at boot and never changes. A view is just its 18 x 20 name table, so
 * changing view uploads no tiles: the ROM decodes the view's compact op
 * stream (tools/freeroam/pack_persp.py) into RAM while the display is on and
 * writes all of it in the next blank.
 *
 * Turning: the heading is continuous (512 steps a turn, one step is about
 * one pixel at this focal length). The nearest baked heading is shown and
 * the hardware scroll moves it by the remainder (up to 8 px), so turning is
 * smooth between baked headings; the map column either side of the window
 * repeats the view's edge column for the few pixels the scroll reveals.
 *
 * Moving: position is continuous and the view swaps to the nearest node
 * whenever it changes, at most once a frame. UP/DOWN walk, LEFT/RIGHT turn,
 * button 1/2 strafe, START toggles sprint (faster walk, strafe and
 * turn: +15% turn). Every speed eases in and out.
 *
 * GG-X: slot 2 takes a 16-bit bank (high byte staged by a write to 0x3FF8,
 * committed by the write to 0xFFFF); the ROM checks a signature bank above
 * 255 at boot and shows an error screen if the mapper is not GG-X.
 *
 * Frame: the display is off from line 0xA8 (below the LCD window) to line
 * 0x10 (above it); that blank carries the name writes and the scroll.
 *
 * Temporal dither (FR_DITHER): every view has two layouts, A and B (B = A
 * with a short patch list), in two name tables -- A at 0x3800, B at 0x3000
 * (so at most 384 tiles) -- and register 2 flips between them every frame;
 * the eye, and the slow LCD, see their average. A new view takes two
 * blanks: A is written (and shown), the RAM copy is patched into B while the
 * display is on, and B is written (and shown) in the next blank.
 *
 * Steps (FR_STEPS, with FR_DITHER): every node has a floor height
 * (fr_zq, 2 world units a count). Moving onto a node at another height
 * stops the player: lateral and turn speed drop to zero and the eye goes
 * up or down instead, through four sub-heights, without any baked view
 * between the two nodes. The content shift of the whole height change is
 * d pixels (FR_STEP_PX_X16 per world unit, a mid-depth average); with
 * the vertical scroll register and the two name tables:
 *   1/4  the old view, scrolled by d/4
 *   1/2  old view in table A scrolled by d/2, new view in table B scrolled
 *        by -d/2, the tables flipping every frame: a 50/50 cross-fade
 *   3/4  the new view (A layout in both tables), scrolled by -d/4
 *   1    the new view, A and B, at rest
 * each held FR_STEP_SUBF frames per 8 world units of height. The scroll
 * shows up to d/2 lines of the map rows above and below the window (the
 * fill tile) at the screen's top or bottom edge during the step.
 *
 * Blend (FR_BLEND, with FR_DITHER): between two spots the two name tables
 * hold the two views (table A one's A layout, table B the other's B layout),
 * flipping every frame, so the screen also stands on the half-spot points:
 * the one nearest the player, a side or a corner neighbour
 * (blend_partner). One table changes at a time; at rest both hold the
 * spot's A and B again.
 *
 * Momentum (FR_MOMENTUM): speed in world space (g_mx, g_my); each frame
 * friction takes 1/2^FR_FRIC_SHIFT of it and thrust pushes where the player
 * faces, so the top speed is the walk speed. Into a wall: slide along it.
 * The thrust itself builds up over a few frames (FR_FWD_TACC), so a tap
 * nudges a few cm; a step keeps the momentum.
 *
 * Frame budget (no blend): a new view is decoded in the frame's spare time,
 * display and blank alike (dec_run stops on the V counter), into one of two
 * buffers while the other goes out to VRAM, so the loop never misses a
 * blank: movement runs every frame and the two name tables alternate every
 * frame (a new view goes into the table that was not on screen). The turn
 * never runs more than the scroll's 8 steps past the heading on screen.
 *
 * Bob (FR_BOB_PX16): a fixed-rate sine on the vertical scroll, its size
 * growing with speed (Doom's). The name writes then also fill map rows 2
 * and 21 with the view's first and last rows, so the bob uncovers the
 * view's own pixels.
 *
 * Enemies (FR_ENEMY, tools/freeroam/pack_enemy.py): a Doom map's monsters
 * (E1M1's on the skill asked for, at their THINGS spots and angles) on the
 * walkable grid, in real hardware sprites (8x16, colour 0 see-through)
 * whose patterns sit in VRAM the screen never shows (see pack_enemy.py).
 * They run Doom's own state tables and A_Look / A_Chase / attack logic at
 * its tic rate (see "the enemies" below): they stand until they see the
 * player through the baked depth table, then chase in Doom's 8 directions,
 * fire (zombieman, sergeant) or claw and throw fireballs (imp). They cannot
 * be shot and do no harm. A frame is picked from a monster's heading
 * against the bearing (8 rotations), its size from a ladder of pre-scaled
 * heights (the top of the ladder doubled by the sprite zoom up close), its
 * place by projecting it from the spot and heading on screen, so it stays
 * put against the background; each 8-pixel column behind a nearer wall is
 * left out. The 21 free pattern pairs make two sets of 10, shared by the
 * monsters on screen (nearest first; farther ones drop to smaller rungs to
 * fit): a new composition uploads into the set not shown, a few pairs a
 * blank with no name write, and the SAT moves to it once it is whole; the
 * SAT is rebuilt every blank (en_sat, in assembly: SDCC's C for it cost a
 * quarter of the blank). The monsters' own work is round-robin in what the
 * display phase leaves after the decode.
 */
#include <stdint.h>
#include <string.h>
#include <gbdk/platform.h>
#include "fr_data.h"
#include "fr_motion.h"
#ifdef FR_ENEMY
#include "fr_enemy.h"     /* tools/freeroam/pack_enemy.py */
#else
#define FR_ENEMY 0
#endif

#define VDP_CTRL VDP_CMD
__sfr __at 0x7E VDP_VCOUNT;

#define BLANK_LINE 0xA8u
#define SHOW_LINE 0x10u
#define WRITE_LAST 0xC0u  /* latest start that still ends before line 0x18 */
#define NT_ROW0 3u
#define NONE 0xFFFFu
#define HEAD_MASK (FR_HEADINGS - 1u)
#ifndef FR_CELLS32
#define FR_CELLS32 0
#endif
#ifndef FR_BLEND
#define FR_BLEND 0
#endif
#ifndef FR_MOMENTUM
#define FR_MOMENTUM 0
#endif
#ifndef FR_BOB_PX16
#define FR_BOB_PX16 0
#endif
#ifndef FR_FWD_TACC
#define FR_FWD_TACC FR_FWD       /* full thrust at once */
#endif
#ifndef FR_STRAFE_TACC
#define FR_STRAFE_TACC FR_STRAFE
#endif
#define FR_EDGE_ROWS (FR_BOB_PX16 > 0)  /* map rows 2 and 21 repeat the view's edge rows */

/* --- GG-X slot 2 -------------------------------------------------------- */
#define GGX_HI (*(volatile uint8_t *)0x3FF8u)
static void map2(uint16_t bank){
    GGX_HI=(uint8_t)(bank>>8);
    MAP_FRAME2=(uint8_t)bank;
}

/* --- state an emulator reads (tools/freeroam/fr_persp_emu.py) ------------- */
volatile uint16_t g_fr_node;     /* node on screen */
volatile uint8_t g_fr_head;      /* baked heading on screen */
volatile uint8_t g_fr_scroll;    /* scroll register on screen */
volatile uint16_t g_fr_frames;   /* frames since boot */
volatile uint16_t g_fr_swaps;    /* views shown */
volatile uint8_t g_fr_vline;     /* V counter when the frame's work ended */
volatile uint8_t g_fr_late;      /* frames whose work ran into the blank */
volatile uint8_t g_fr_dlate;     /* test: frames whose blank ran into the picture */
volatile uint8_t g_bl[2];        /* test: lines at en_blank's start and end */
volatile int32_t g_fr_px, g_fr_py;  /* position, 16.16 lattice units */
volatile uint8_t g_fr_sprint;   /* 1 while sprint is toggled on */
volatile uint16_t g_fr_yaw;      /* heading, 1/128 of a 1/512 turn */
volatile uint8_t g_fr_wend;      /* V counter after the last name write */
#ifdef FR_EN_TEST
volatile uint8_t g_fr_tx[2];
#endif
volatile uint8_t g_fr_t[4];      /* V counter: work start, after move, after decode */
volatile uint8_t g_fr_phase;     /* dither: name table on screen, 0 = A, 1 = B */
volatile uint8_t g_fr_step;      /* step: 0 none, else sub-height 1..4 */
volatile uint8_t g_fr_vscroll;   /* vertical scroll register on screen */

/* --- view decode ---------------------------------------------------------- */
/* Decoded view: 360 name words, row-major 18 x 20, at a fixed address. */
#define LAY 0xD800u
const uint16_t g_short[64]=FR_SHORT;
const uint8_t g_backtab[4]={2u,40u,42u,38u};   /* copy distances, bytes */
const uint8_t *g_dsrc;
const uint8_t *g_bsrc;     /* after the decode: the view's B patch list */
uint16_t g_vbank;          /* the view's bank */
uint8_t g_wtab=0x78u;      /* fr_write's table: VDP write command high byte */

/* Op stream at g_dsrc (slot 2 mapped) -> 720 bytes at LAY, resumable:
 * dec_run() decodes from g_dsrc to g_ddst until the view is done (g_dec_done
 * = 1, g_bsrc = the B patch list) or the V counter says its time is up, and
 * then leaves g_dsrc/g_ddst where it stopped. g_dec_mode: 0 = with the
 * display on (stop near the blank), 1 = in the blank (stop near the window),
 * 2 = no limit. So a view is decoded in the frame's spare time, display and
 * blank alike, and the frame loop never misses a blank: the dither keeps
 * flipping and the player keeps moving while a new view is on its way. */
uint8_t *g_ddst;
uint8_t g_dec_mode;
#if FR_ENEMY
#define DEC_STOP 0x9C   /* the enemies' line check and a few lines of theirs fit after it */
#else
#define DEC_STOP 0xA0
#endif
uint8_t g_dec_stop=DEC_STOP;   /* the display-phase stop line */
uint8_t g_dec_done;
uint8_t g_dend_hi=0xDAu;   /* decode buffer end, high byte (start + 720) */
uint8_t g_wbuf_hi=0xD8u;   /* fr_write / fr_patch buffer, high byte */
/* Two decode buffers, 0xD800 and 0xDB00 (720 bytes each, ending at xxD0):
 * the next view decodes into one while the other goes out to VRAM. */
#define BUF0 0xD8u
#define BUF1 0xDBu
void dec_run(void) __naked {
    __asm
    ld hl,(_g_dsrc)
    ld de,(_g_ddst)
    exx                     ; B (shadow) counts ops to the next check
    ld b,#1                 ; (interrupts are off: the shadow set is ours)
    exx
    jr 00002$
00001$:
    exx
    dec b
    exx
    jr nz,00005$
00002$:
    ; the check, every 8 ops (after each copy, and each op near the end):
    ; the end of the view first, then the clock
    ld a,#0xD0
    sub e
    ld c,a
    ld a,(_g_dend_hi)
    sbc a,d                 ; a:c = bytes left
    ld a,#8
    jr nz,00006$            ; 256 or more
    ld a,c
    or a
    jp z,00099$             ; the view is done
    cp #16                  ; 8 literals are 16 bytes: fewer left, check after each op
    ld a,#8
    jr nc,00006$
    ld a,#1
00006$:
    exx
    ld b,a
    exx
    ld a,(_g_dec_mode)
    or a
    jr z,00003$
    dec a
    jr nz,00005$
    in a,(0x7E)             ; blank: stop once lines 0x0C..0x9F come round
    cp #0x0C
    jr c,00005$
    cp #0xA0
    jr c,00098$
    jr 00005$
00003$:
    in a,(0x7E)             ; display on: stop from line g_dec_stop (blank at 0xA8; a copy runs <= 6 lines)
    ld c,a
    ld a,(_g_dec_stop)
    cp c
    jp c,00098$             ; stop < line
    jp z,00098$             ; stop = line
00005$:
    ld a,(hl)
    inc hl
    add a,a                 ; carry = bit 7, sign = bit 6
    jr c,00010$
    ; copy: 0TTLLLLL, here TTLLLLL0 (up to 64 bytes: check after it)
    exx
    ld b,#1
    exx
    push hl
    ld c,a
    and #0x3E
    add a,#2
    ld b,a                  ; byte count, 2 (L + 1)
    ld a,c
    rlca
    rlca
    and #3
    ld hl,#_g_backtab
    add a,l
    ld l,a
    adc a,h
    sub l
    ld h,a
    ld a,e
    sub (hl)
    ld l,a
    ld a,d
    sbc a,#0
    ld h,a                  ; hl = de - distance
    ld c,b
    ld b,#0
    ldir
    pop hl
    jp 00001$
00010$:
    jp m,00020$
    ; long literal: 10HHHHHH LLLLLLLL, here 0HHHHHH0
    rrca
    ldi                     ; the low byte (bc is free)
    ld (de),a
    inc de
    jp 00001$
00020$:
    ; short literal: 11IIIIII, here 1IIIIII0 = 0x80 + 2 I
    push hl
    ld c,a
    ld b,#0
    ld hl,#_g_short-0x80
    add hl,bc
    ldi
    ldi
    pop hl
    jp 00001$
00098$:
    ld (_g_dsrc),hl
    ld (_g_ddst),de
    ret
00099$:
    ld (_g_bsrc),hl
    ld a,#1
    ld (_g_dec_done),a
    ret
    __endasm;
}
static uint16_t g_dvbank;  /* the bank of the view being decoded */
static void dec_begin_at(uint8_t buf){
    g_ddst=(uint8_t *)((uint16_t)buf<<8);g_dend_hi=(uint8_t)(buf+2u);g_dec_done=0u;g_dvbank=g_vbank;
}
static void dec_begin(void){dec_begin_at(BUF0);g_wbuf_hi=BUF0;}
/* The view pipeline (no blend): a decoder and a writer, one buffer each.
 * q_*: the decoder's view (g_dq 1 decoding, 2 decoded, waiting for the
 * writer); w_*: the writer's (stage 1 A out, 2 patch, 3 B out); l_*: the
 * newest view asked for. */
static uint8_t g_dq,q_buf,w_buf=BUF0,q_head,l_head;
static uint8_t w_in_b;      /* the writer's A layout went into table B */
static uint16_t q_node,l_node,q_vbank,w_vbank;
static const uint8_t *q_bsrc,*w_bsrc;
/* the whole view now (boot, steps) */
static void fr_decode(void){dec_begin();g_dec_mode=2u;dec_run();}
/* some of it, in the time left (mode 0 display on, 1 blank) */
static void dec_some(uint8_t mode){map2(g_dvbank);g_dec_mode=mode;dec_run();}

/* Dither: B's patches (count, then gap / word lo / word hi) onto the
 * decoded view in RAM; the view's bank must be in slot 2. */
void fr_patch(void) __naked {
    __asm
    ld hl,(_g_bsrc)
    ld a,(hl)
    inc hl
    or a
    ret z
    ld b,a
    ld a,(_g_wbuf_hi)
    ld d,a
    ld e,#0
00001$:
    ld a,(hl)               ; gap in words
    inc hl
    ex de,hl
    ld c,a
    ld a,b
    ld b,#0
    add hl,bc
    add hl,bc
    ld b,a
    ex de,hl
    ld a,(hl)
    ld (de),a
    inc hl
    inc de
    ld a,(hl)
    ld (de),a
    inc hl
    dec de
    djnz 00001$
    ret
    __endasm;
}

/* The decoded view to the name table, display off: 18 rows of map columns
 * 5..26, the edge columns repeated into 5 and 26 for the scroll. */
void fr_write(void) __naked {
    __asm
    ld a,(_g_wbuf_hi)
    ld h,a
    ld l,#0
    ld a,(_g_wtab)           ; write | table (0x3800 or 0x3000)
    ld d,a
#if FR_EDGE_ROWS
    ld e,#0x8A               ; + 2 * 64 + 5 * 2: map row 2 takes the first view row too
    ld a,#20
#else
    ld e,#0xCA               ; + 3 * 64 + 5 * 2
    ld a,#18
#endif
00001$:
    push af
    ld c,#0xBF
    out (c),e
    out (c),d
    ld c,#0xBE
    ld a,(hl)
    out (c),a
    inc hl
    ld a,(hl)
    out (c),a
    dec hl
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
    dec hl
    dec hl
    ld a,(hl)
    out (c),a
    inc hl
    ld a,(hl)
    out (c),a
    inc hl
    ld a,e
    add a,#64
    ld e,a
    jr nc,00002$
    inc d
00002$:
    pop af
#if FR_EDGE_ROWS
    cp #20
    jr z,00003$
    cp #2
    jr nz,00004$
00003$:
    ld bc,#-40               ; the first and the last row go out twice
    add hl,bc
00004$:
    dec a
    jp nz,00001$             ; the loop is now past jr reach
#else
    dec a
    jr nz,00001$
#endif
    ret
    __endasm;
}

/* --- VDP helpers ---------------------------------------------------------- */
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
/* One reading of the V counter (two reads can straddle the wrap). */
static uint8_t on_window(uint8_t v){
    return (uint8_t)(v>=SHOW_LINE&&v<BLANK_LINE);
}

#define TAB_A 0x78u        /* name table 0x3800, VDP write command high byte */
#define TAB_B 0x70u        /* name table 0x3000 */
#define R2_A 0xFFu
#define R2_B 0xFDu
static void set_r2(uint8_t v){
    VDP_CTRL=v;
    VDP_CTRL=VDP_R2;
}
#ifndef FR_STEPS
#define FR_STEPS 0
#endif
#if FR_STEPS && !FR_DITHER
#error "steps use the dither's second name table"
#endif
#if FR_DITHER && FR_TILES > 384
#error "dither: the B name table at 0x3000 leaves room for 384 tiles"
#endif

/* --- data ----------------------------------------------------------------- */
static uint16_t node_at(uint16_t gx,uint16_t gy){
#if FR_CELLS32 && defined(FR_EN_ROW_BANK)
    /* the enemies' grid row table (bank, index of the row's start): no
     * 32-bit multiply. The loop below costs ~12 lines, and pushing into a
     * wall calls this three times a frame. */
    const uint16_t *r;
    uint16_t bank,i;
    map2((uint16_t)(FR_EN_ROW_BANK+(gy>>12)));
    r=(const uint16_t *)(0x8000u+((gy&4095u)<<2));
    bank=r[0];i=r[1]+gx;
    bank+=i>>13;
    map2((uint16_t)(FR_TABLE_BANK+bank));
    return *(const uint16_t *)(0x8000u+((i&0x1FFFu)<<1));
#elif FR_CELLS32
    /* a grid over 65535 cells: gy * FR_NX by shift-and-add (GBDK links no
     * 16 x 16 -> 32 multiply) */
    uint32_t i=gx,m=FR_NX;
    while(gy){if(gy&1u)i+=m;m<<=1;gy>>=1;}
    map2((uint16_t)(FR_TABLE_BANK+(uint16_t)(i>>13)));
#else
    uint16_t i=gy*FR_NX+gx;
    map2(FR_TABLE_BANK+(i>>13));
#endif
    return *(const uint16_t *)(0x8000u+((i&0x1FFFu)<<1));
}

/* A node's floor (fr_zq). The enemy pack banks it (the fixed 32 KiB is
 * full): this maps slot 2. */
#ifdef FR_ZQ_BANKED
static uint8_t zq(uint16_t n){
    map2((uint16_t)(FR_ZQ_BANK+(n>>14)));
    return *(const uint8_t *)(0x8000u+(n&0x3FFFu));
}
#else
#define zq(n) fr_zq[n]
#endif

/* Map the view's stream into slot 2 and point g_dsrc at it. */
static void locate(uint16_t node,uint8_t head){
    uint32_t v=(uint32_t)node*FR_HEADINGS+head;
    const uint8_t *e;
    map2((uint16_t)(FR_INDEX_BANK+(uint16_t)(v>>12)));
    e=(const uint8_t *)(0x8000u+(((uint16_t)v&0x0FFFu)<<2));
    g_dsrc=(const uint8_t *)((uint16_t)e[2]|((uint16_t)e[3]<<8));
    g_vbank=(uint16_t)e[0]|((uint16_t)e[1]<<8);
    map2(g_vbank);
}

/* --- movement --------------------------------------------------------------- */

static int32_t g_px,g_py;
#if FR_STEPS
static uint8_t g_step_ok;    /* main loop idle: a step may start */
static uint8_t g_step_req;   /* move() entered a node at another height */
/* No dither while moving (FR_NB_MOVE): a new view's A layout alone, shown on
 * every frame (no patches, no B write, no B monster pass); when the player
 * settles the view is decoded again and gets its B layout. */
#ifndef FR_NB_MOVE
#define FR_NB_MOVE 1
#endif
static uint8_t nb_pend;      /* the tables hold different views: show the newer one only */
static uint8_t nb_sync;      /* its view is being decoded again for the dither */
static uint16_t nb_node;
static uint8_t nb_head;
static uint8_t nb_keys;      /* the last frame's pad (moving: a direction held) */
static uint8_t g_step_busy;  /* step in progress: input ignored */
#endif
#if FR_STEPS || FR_BOB_PX16
static void set_vscroll(int8_t v){
    VDP_CTRL=(uint8_t)(v<0?224+v:v);
    VDP_CTRL=VDP_R9;
    g_fr_vscroll=(uint8_t)(v<0?224+v:v);
}
#endif
static uint16_t g_yaw;
static int16_t g_vf,g_vs,g_vw;      /* forward, strafe, turn speeds */
static uint16_t g_gx,g_gy;         /* 16-bit: a route grid can pass 255 a side */
static uint16_t g_want;             /* node at the player's position */
#if FR_MOMENTUM
/* momentum: half of 16.16 lattice units a frame, world axes. Half, so it
 * fits 16 bits (sprint tops out near 40000 whole) and the Z80 does no
 * 32-bit shifts for the friction: those cost ~50 lines a frame. */
static int16_t g_mx,g_my;
#endif

static int16_t ease(int16_t v,int8_t dir,int16_t vmax,int16_t acc){
    int16_t t=dir>0?vmax:dir<0?-vmax:0;
    if(v<t){v+=acc;if(v>t)v=t;}else if(v>t){v-=acc;if(v<t)v=t;}
    return v;
}
static int16_t round_hi(int32_t v){
    int16_t r=(int16_t)(v>>16);           /* byte moves, no 32-bit add */
    if((uint16_t)v&0x8000u)++r;
    return r;
}
#if FR_ENEMY
/* a x b by quarter squares (|a|, |b| < 128): SDCC's 16-bit multiply costs
 * ~450 cycles, this ~100 */
static int16_t mul8(int8_t a,int8_t b){
    int16_t p=(int16_t)a+b,m=(int16_t)a-b;
    if(p<0)p=-p;
    if(m<0)m=-m;
    return (int16_t)(fr_en_qsq[p]-fr_en_qsq[m]);
}
#else
#define mul8(a,b) ((int16_t)((int16_t)(a)*(b)))
#endif
static uint16_t walkable(int32_t x,int32_t y,uint16_t *gx,uint16_t *gy){
    int16_t rx=round_hi(x),ry=round_hi(y);
    if(rx<0||ry<0||rx>=(int16_t)FR_NX||ry>=(int16_t)FR_NY)return NONE;
    *gx=(uint16_t)rx;*gy=(uint16_t)ry;
    if(*gx==g_gx&&*gy==g_gy)return g_want;
    return node_at(*gx,*gy);
}

static uint8_t g_sprint,g_start_was; /* START toggles sprint (on its press) */
#if FR_ENEMY
uint8_t g_fire_req;                  /* START pressed: the shotgun fires when it is ready */
static uint8_t g_start_hold;         /* frames START has been held */
#define FR_SPRINT_HOLD 60u           /* a second */
#endif
/* turning 20% faster than the pack's (Rich, from play on the phone) */
#define FR_TURN_RATE ((int16_t)(FR_TURN+FR_TURN/5))
#define FR_TURN_RACC ((int16_t)(FR_TURN_ACC+FR_TURN_ACC/5))
#define FR_TURN_SPRINT ((int16_t)(FR_TURN_RATE+(FR_TURN_RATE*5)/32))  /* +15.6% */
#ifdef FR_EN_TEST
/* Test builds only: the emulator puts the player somewhere (g_tp = 1 with
 * g_tp_x, g_tp_y in 16.16 lattice units and g_tp_yaw in 1/512 turn). */
volatile uint8_t g_tp;
volatile int32_t g_tp_x,g_tp_y;
volatile uint16_t g_tp_yaw;
static void tp_apply(void){
    uint16_t gx=(uint16_t)((g_tp_x+0x8000)>>16),gy=(uint16_t)((g_tp_y+0x8000)>>16),n=node_at(gx,gy);
    g_tp=0u;
    if(n==NONE)return;
    g_px=g_tp_x;g_py=g_tp_y;g_gx=gx;g_gy=gy;g_want=n;g_yaw=(uint16_t)(g_tp_yaw<<7);
#if FR_MOMENTUM
    g_mx=g_my=0;
#endif
}
#endif
/* 1: the position every other frame (measured: the time went to the AI,
 * more late frames, the views no faster) */
#ifndef FR_MOVE_30
#define FR_MOVE_30 0
#endif
static uint8_t mv_ph;
static void move(uint8_t keys){
    int16_t fmax=FR_FWD,smax=FR_STRAFE,tmax=FR_TURN_RATE;
#if FR_ENEMY
    /* START: a press fires, holding it a second toggles sprint */
    if(keys&J_START){
        if(!g_start_was){g_fire_req=1u;g_start_hold=0u;}
        else if(g_start_hold<255u&&++g_start_hold==FR_SPRINT_HOLD)g_sprint^=1u;
    }
#else
    if((keys&J_START)&&!g_start_was)g_sprint^=1u;
#endif
    g_start_was=(uint8_t)(keys&J_START);
    g_fr_sprint=g_sprint;
    if(g_sprint){
        fmax=(int16_t)((FR_FWD*FR_SPRINT_X16)>>4);
        smax=(int16_t)((FR_STRAFE*FR_SPRINT_X16)>>4);
        tmax=FR_TURN_SPRINT;
    }
#if FR_STEPS
    if(g_step_busy)return;          /* the eye is moving vertically */
#endif
#if FR_MOMENTUM
    if(!(keys&(J_UP|J_DOWN|J_LEFT|J_RIGHT|J_A|J_B))&&!g_mx&&!g_my&&!g_vw&&!g_vf&&!g_vs)return;
#else
    if(!(keys&(J_UP|J_DOWN|J_LEFT|J_RIGHT|J_A|J_B))&&!g_vf&&!g_vs&&!g_vw)return;
#endif
    {
    int8_t c,s;
    int32_t dx,dy,nx,ny,opx=g_px,opy=g_py;
    uint16_t gx,gy;
    uint16_t n,st;
#if FR_MOMENTUM
    /* thrust eases in over FR_*_TACC (a tap gives a nudge, a hold the
     * full push) */
    int16_t tf,ts;
    g_vf=ease(g_vf,(keys&J_UP)?1:(keys&J_DOWN)?-1:0,fmax,FR_FWD_TACC);
    g_vs=ease(g_vs,(keys&J_A)?1:(keys&J_B)?-1:0,smax,FR_STRAFE_TACC);
    tf=g_vf;ts=g_vs;
#else
    g_vf=ease(g_vf,(keys&J_UP)?1:(keys&J_DOWN)?-1:0,fmax,FR_FWD_ACC);
    g_vs=ease(g_vs,(keys&J_A)?1:(keys&J_B)?-1:0,smax,FR_STRAFE_ACC);
#endif
    g_vw=ease(g_vw,(keys&J_RIGHT)?1:(keys&J_LEFT)?-1:0,tmax,FR_TURN_RACC);
    g_yaw+=(uint16_t)g_vw;
    {
        /* Never turn past what the scroll can show from the baked heading
         * on screen (+-8 steps): while a new heading's view is on its way
         * the turn waits for it, instead of the picture lagging and then
         * jumping. */
        uint16_t base=(uint16_t)g_fr_head<<FR_HEADING_SHIFT;
        int16_t d=(int16_t)((((g_yaw>>7)&511u)-base)&511u);
        if(d>=256)d-=512;
        if(d>8)g_yaw=(uint16_t)(((base+8u)&511u)<<7);
        else if(d<-8)g_yaw=(uint16_t)(((base-8u)&511u)<<7);
    }
    st=(uint16_t)(g_yaw>>7)&511u;
    c=fr_sin[(st+128u)&511u];s=fr_sin[st];
    /* forward (cos, sin); right = toward increasing yaw: (-sin, cos).
     * Speeds are Q8 lattice units a frame, sin Q7: products are Q15. */
#if FR_MOMENTUM
    /* Doom-style: momentum lives in world space; friction takes 1/2^F of it
     * a frame, then the thrust (top speed / 2^F) pushes where you face, so
     * the top speed is the walk speed and you slide to a stop in ~2^F
     * frames. Turning doesn't swing the momentum round with the view. */
    g_mx-=g_mx>>FR_FRIC_SHIFT;
    g_my-=g_my>>FR_FRIC_SHIFT;
    {
        /* speeds fit a signed byte (92 sprinting), sin is one: 8 x 8 */
        int8_t f8=(int8_t)tf,s8=(int8_t)ts;
        g_mx+=(int16_t)(mul8(f8,c)-mul8(s8,s))>>FR_FRIC_SHIFT;
        g_my+=(int16_t)(mul8(f8,s)+mul8(s8,c))>>FR_FRIC_SHIFT;
    }
    if(!tf&&!ts){                   /* the last crawl: stop */
        if(g_mx<128&&g_mx>-128)g_mx=0;
        if(g_my<128&&g_my>-128)g_my=0;
    }
#if FR_MOVE_30
    /* the position every other frame, twice the step (the turn every frame) */
    if((mv_ph^=1u)){g_fr_yaw=g_yaw;return;}
    dx=(int32_t)g_mx<<2;dy=(int32_t)g_my<<2;
#else
    dx=(int32_t)g_mx<<1;dy=(int32_t)g_my<<1;
#endif
#else
    dx=(int32_t)(int16_t)(g_vf*c-g_vs*s)<<1;
    dy=(int32_t)(int16_t)(g_vf*s+g_vs*c)<<1;
#endif
    if(dx||dy){
        nx=g_px+dx;ny=g_py+dy;
        if((n=walkable(nx,ny,&gx,&gy))!=NONE){g_px=nx;g_py=ny;}
#if FR_MOMENTUM
        /* against a wall: slide along it, the push into it is lost */
        else if((n=walkable(nx,g_py,&gx,&gy))!=NONE){g_px=nx;g_my=0;}
        else if((n=walkable(g_px,ny,&gx,&gy))!=NONE){g_py=ny;g_mx=0;}
        else{g_mx=g_my=0;}
#else
        else if((n=walkable(nx,g_py,&gx,&gy))!=NONE){g_px=nx;}
        else if((n=walkable(g_px,ny,&gx,&gy))!=NONE){g_py=ny;}
#endif
        if(n!=NONE&&(gx!=g_gx||gy!=g_gy)){
#if FR_STEPS
            if(zq(n)!=zq(g_want)){
                /* a step: only from rest (no swap in flight); the
                 * lateral and turn speed become the vertical move */
#if FR_MOMENTUM
                /* momentum is kept: you carry on at speed after the step */
                if(!g_step_ok){g_px=opx;g_py=opy;goto moved;}
#endif
                if(!g_step_ok){g_px=opx;g_py=opy;g_vf=g_vs=0;goto moved;}
#if FR_MOMENTUM
                g_step_req=1u;g_step_busy=1u;g_vw=0;
#else
                g_step_req=1u;g_step_busy=1u;g_vf=g_vs=g_vw=0;
#endif
            }
#endif
            g_gx=gx;g_gy=gy;g_want=n;
        }
    }
#if FR_STEPS
moved:
#endif
    g_fr_px=g_px;g_fr_py=g_py;g_fr_yaw=g_yaw;
    }
}

/* Baked heading nearest the player's, and the scroll that turns it the rest
 * of the way: one 1/512 step is ~0.98 px; content moves left as yaw grows. */
static uint8_t heading_now(void){
    uint16_t st=(uint16_t)(g_yaw>>7)&511u;
    return (uint8_t)(((st+(1u<<(FR_HEADING_SHIFT-1u)))>>FR_HEADING_SHIFT)&HEAD_MASK);
}
static uint8_t scroll_for(uint8_t head){
    uint16_t st=(uint16_t)(g_yaw>>7)&511u;
    int16_t d=(int16_t)((st-((uint16_t)head<<FR_HEADING_SHIFT))&511u);
    if(d>=256)d-=512;
    if(d>8)d=8;
    if(d<-8)d=-8;
    return (uint8_t)(-d);
}

#if FR_BLEND
#if !FR_DITHER
#error "blend uses the dither's two name tables"
#endif
/* The spot to mix with. Shown 50/50 with the nearest spot (one a frame),
 * two neighbouring views read as the picture half way between them, so the
 * screen can stand on the half-spot grid: here, half way to a side
 * neighbour, or half way to a corner one. The pick is the half-spot point
 * nearest the player: per axis, past a quarter of the way to the next spot
 * means that way. If that spot is no place to stand (or at another floor
 * height), the axis you are further along alone; else none. Real views
 * only: nothing in between is made up. */
static uint16_t g_want2;
static uint16_t blend_try(int8_t sx,int8_t sy){
    uint16_t gx=(uint16_t)(g_gx+sx),gy=(uint16_t)(g_gy+sy),n;
    if(gx>=FR_NX||gy>=FR_NY)return NONE;     /* -1 wraps high */
    n=node_at(gx,gy);
#if FR_STEPS
    if(n!=NONE&&zq(n)!=zq(g_want))return NONE;
#endif
    return n;
}
static void blend_partner(void){
    int32_t dx=g_px-((int32_t)g_gx<<16),dy=g_py-((int32_t)g_gy<<16);
    uint16_t ax=(uint16_t)(dx<0?-dx:dx),ay=(uint16_t)(dy<0?-dy:dy);
    int8_t sx=ax>=0x4000u?(dx<0?-1:1):0,sy=ay>=0x4000u?(dy<0?-1:1):0;
    g_want2=NONE;
    if(!sx&&!sy)return;
    g_want2=blend_try(sx,sy);
    if(g_want2!=NONE||!sx||!sy)return;
    /* the corner spot is out: the side the player is further toward */
    if(ax>=ay){g_want2=blend_try(sx,0);if(g_want2==NONE)g_want2=blend_try(0,sy);}
    else{g_want2=blend_try(0,sy);if(g_want2==NONE)g_want2=blend_try(sx,0);}
}
#endif

#if FR_BOB_PX16
#if !FR_MOMENTUM
#error "the bob follows the momentum"
#endif
/* View bob (Doom's: a fixed-rate sine, its size growing with speed up to
 * full walk) through the vertical scroll; map rows 2 and 21 repeat the
 * view's edges, so the pixels it uncovers are the view's own. */
static uint16_t g_bob_ph;
static int8_t g_bob_v;
static void bob(void){
    uint16_t ax=(uint16_t)(g_mx<0?-g_mx:g_mx),ay=(uint16_t)(g_my<0?-g_my:g_my);
    uint16_t sp=ax>ay?ax+(ay>>1):ay+(ax>>1);           /* ~|momentum|, half 16.16 */
    uint16_t q=sp>>7,amp;                              /* Q8, as FR_FWD */
    /* FR_BOB_PX16 * q / FR_FWD as a multiply (no divide on the Z80) */
    amp=q>=(uint16_t)FR_FWD?(uint16_t)FR_BOB_PX16:(uint16_t)((q*(uint16_t)((FR_BOB_PX16*256L+FR_FWD/2)/FR_FWD))>>8);
    if(!amp){g_bob_ph=0u;g_bob_v=0;return;}
    g_bob_ph=(uint16_t)((g_bob_ph+FR_BOB_RATE)&511u);
    g_bob_v=(int8_t)(((int16_t)amp*fr_sin[g_bob_ph]+1024)>>11);   /* /16 px, /128 sin, rounded */
}
#endif

#if FR_ENEMY
#if !FR_DITHER
#error "the enemies are written for the dither runtime"
#endif
/* --- the enemies -------------------------------------------------------------
 * FR_EN_N monsters (fr_enemy.h: Doom's THINGS of the map on the bake's
 * route), then FR_EN_BALLS imp fireballs. Position in 1/64 of a lattice cell
 * (12 world units: a world unit is 16/3 of these), heading in 1/512 of a turn
 * (the player's convention: forward (cos, sin), lattice y; a Doom angle a is
 * 180 - a here, the lattice being Doom mirrored).
 *
 * The AI is Doom's own (p_enemy.c), at its tic rate (35 a second, counted
 * off the frames): each monster runs Doom's state table for its kind (the
 * frame, the tics, the action at the state's entry, the next state):
 * A_Look in the spawn states (sight, the half of the view in front unless
 * the player is within melee range; an ambush monster only by sight),
 * A_Chase in the run states (8 directions, Doom's P_NewChaseDir with its
 * movecount and turnaround rules, 8 units a step, a 45 degree turn a step
 * toward the way it goes; the reaction time; P_CheckMissileRange's chance;
 * the imp's melee range), A_FaceTarget and the attack (the zombieman's and
 * sergeant's fire frame; the imp's claw up close, else a fireball that flies
 * at 10 units a tic until a wall or the player). Monsters are solid to each
 * other and to the player (Doom's bounding boxes) and step at most 24 units.
 * Nobody is hurt: the player takes no damage and cannot shoot.
 * Approximations: sight is the baked depth table seen from the player's node
 * (no REJECT, no height: a wall at eye height or 24 above blocks), to 2040
 * units; sound, which in Doom comes from the player's gun, is instead "a
 * monster has seen the player": its sound zone (sectors joined by open
 * lines, fr_en_zone) is alerted, which wakes the zone's other monsters as
 * Doom's noise would (an ambush one still needs sight, but all round).
 *
 * The work is round-robin in what the display phase leaves after the view's
 * decode: a monster catches up all the tics since its last turn when its
 * turn comes, so a far, dormant one costs one A_Look every 10 tics.
 */
#define EN_NO (FR_EN_N+FR_EN_BALLS)
#ifndef FR_EN_TILES
#define FR_EN_TILES 0
#endif
#if FR_EN_TILES && (FR_BLEND || FR_AREAS)
#error "enemy tiles: no FR_BLEND or FR_AREAS yet"
#endif
#ifndef EN_ROT_SIGN
#define EN_ROT_SIGN 1   /* flips the rotation sense */
#endif
#define K_POSS 0u
#define K_SPOS 1u
#define K_TROO 2u
#define K_BALL 3u
#define A_NONE 0u
#define A_LOOK 1u
#define A_CHASE 2u
#define A_FACE 3u
#define A_SHOOT 4u
#define A_TROOP 5u
#define S_NULL 0xFFu
#define NOCHG 0xFEu
#define F_AMBUSH 0x01u   /* as the packer writes it */
#define F_JUST 0x02u     /* MF_JUSTATTACKED */
#define F_AWAKE 0x04u
#define F_DEAD 0x08u    /* shot dead: a corpse, not solid, not shot again */
#define F_ACTIVE 0x80u
#define DI_NONE 8u
#define EN_MELEE 341     /* MELEERANGE, 64 units, 1/64 cell */
#define EN_SIGHT 10880u  /* 2040 units: the depth table's reach */
/* Doom's states (info.c) for the zombieman, sergeant, imp and fireball:
 * frame (A=0), tics, action, next. */
/* Then (44..) the pain and death states: zombieman pain G G, death H I J K
 * L; sergeant the same; imp pain H H, death I J K L M. Tics 0: for ever (the
 * corpse). */
#define EN_NST 65
static const uint8_t st_fr[EN_NST]={0,1,0,0,1,1,2,2,3,3,4,5,4, 0,1,0,0,1,1,2,2,3,3,4,5,4,
    0,1,0,0,1,1,2,2,3,3,4,5,6, 0,1,2,3,4,
    6,6,7,8,9,10,11, 6,6,7,8,9,10,11, 7,7,8,9,10,11,12};
static const uint8_t st_tics[EN_NST]={10,10,4,4,4,4,4,4,4,4,10,8,8, 10,10,3,3,3,3,3,3,3,3,10,10,10,
    10,10,3,3,3,3,3,3,3,3,8,8,6, 4,4,6,6,6,
    3,3,5,5,5,5,0, 3,3,5,5,5,5,0, 2,2,8,8,6,6,0};
static const uint8_t st_act[EN_NST]={1,1,2,2,2,2,2,2,2,2,3,4,0, 1,1,2,2,2,2,2,2,2,2,3,4,0,
    1,1,2,2,2,2,2,2,2,2,3,3,5, 0,0,0,0,0,
    0,0,0,0,0,0,0, 0,0,0,0,0,0,0, 0,0,0,0,0,0,0};
static const uint8_t st_next[EN_NST]={1,0,3,4,5,6,7,8,9,2,11,12,2, 14,13,16,17,18,19,20,21,22,15,24,25,15,
    27,26,29,30,31,32,33,34,35,28,37,38,28, 40,39,42,43,S_NULL,
    45,2,47,48,49,50,50, 52,15,54,55,56,57,57, 59,28,61,62,63,64,64};
/* mobjinfo: spawn, see, missile, melee state of each kind */
static const uint8_t k_spawn[4]={0u,13u,26u,39u};
static const uint8_t k_see[4]={2u,15u,28u,39u};
static const uint8_t k_missile[4]={10u,23u,36u,S_NULL};
static const uint8_t k_melee[4]={S_NULL,S_NULL,36u,S_NULL};
static const uint8_t k_pain[4]={44u,51u,58u,S_NULL};
static const uint8_t k_death[4]={46u,53u,60u,S_NULL};
static const uint8_t k_painch[4]={200u,170u,200u,0u};   /* painchance, of 256 */
static const uint8_t k_hp[4]={20u,30u,60u,1u};           /* spawnhealth */
/* a step of 8 units along each of Doom's 8 directions (east, north-east, ...
 * in the lattice's frame), 1/64 cell */
static const int8_t dir_dx[8]={43,31,0,-31,-43,-31,0,31};
static const int8_t dir_dy[8]={0,31,43,31,0,-31,-43,-31};
static const uint8_t dir_opp[9]={4u,5u,6u,7u,0u,1u,2u,3u,DI_NONE};
static const uint8_t dir_diag[4]={3u,1u,5u,7u};   /* NW NE SW SE by (dy < 0) * 2 + (dx > 0) */

typedef struct {
    int16_t x,y;        /* 1/64 cell */
    uint16_t yaw;       /* 1/512 turn */
    uint16_t node;
    uint8_t z;          /* floor, fr_zq's 2 units a count */
    uint8_t type,kind;
    uint8_t st,tics,last;   /* state, tics left in it, the tic it last ran */
    uint8_t flags;
    uint8_t movedir;
    int8_t movecount;
    uint8_t react;      /* reactiontime */
    uint8_t zone;
    int16_t vx,vy,left; /* fireball: speed a tic, flight left (1/64 cell) */
    /* projection from the view last written */
    uint8_t vis,unused,rot,h;   /* h: 56 units' height, px (0..127) */
    int16_t sx,vyf;     /* feet: view x, view y (unscrolled) */
    uint16_t len;       /* distance from the view's spot, 1/64 cell */
    uint8_t cm[20];     /* view column c (8 px) seen: 1 */
    int16_t px;         /* sx at the projection (cm's frame) */
    uint16_t bear;      /* its bearing from the view's spot, 1/512 turn */
    uint8_t pvh;        /* the view heading sx is for */
    uint8_t hp;         /* health */
    uint8_t pad[3];     /* 64 bytes: an index is a shift */
} en_t;
en_t en[EN_NO];                    /* the emulator reads these */
static uint8_t e_dirty[EN_NO];     /* projection out of date */
static uint8_t e_ndirty;           /* how many: with 20-odd monsters the search for the next one cost ~20 lines a frame */
#define EN_DIRTY(i) {if(!e_dirty[i]){e_dirty[i]=1u;++e_ndirty;}}
static uint8_t e_vis[EN_NO];       /* en[i].vis, in a byte array the compose can scan quickly */
/* what the compose last saw of each monster: rotation, state, and the
 * ladder rungs for its height and half of it (the screen's zoom). A
 * projection that changes none of these (or vis) only moved it, which the
 * SAT takes from sx / vyf every blank: no compose, and the task slot goes
 * to the next projection instead */
static uint8_t e_krot[EN_NO],e_kst[EN_NO],e_kl[EN_NO],e_kl2[EN_NO];
#if FR_EN_TILES
static uint8_t e_kx[EN_NO],e_ky[EN_NO];      /* the cell of its anchor, last projection */
#endif
#define EN_TYPES (sizeof fr_en_tbase/sizeof fr_en_tbase[0])
static uint16_t e_lb[EN_TYPES][18]; /* fr_en_tbase + lod * nrot * nfr: no multiply in the compose */
static uint8_t e_ro[EN_TYPES][8];   /* rotation * nfr */
uint8_t g_tic;                     /* Doom tics, mod 256 */
static uint8_t g_tacc;
uint8_t g_en_alert[FR_EN_ZONES];
volatile uint8_t g_en_shown;       /* sprites in the SAT last blank */
volatile uint8_t g_en_ups;         /* frames uploaded */
volatile uint8_t g_en_defer;       /* blanks an upload was put off (name write, late) */
volatile uint8_t g_en_tm[3];
volatile uint8_t g_en_wakes,g_en_shots,g_en_claws,g_en_balls,g_en_tasks;
static int16_t g_ppx,g_ppy;        /* the player, 1/64 cell */
static uint16_t g_rng=0xACE1u;
static uint8_t rnd(void){
    g_rng^=g_rng<<7;g_rng^=g_rng>>9;g_rng^=g_rng<<8;
    return (uint8_t)g_rng;
}
/* atan(i / 32) in 1/512 turn, i = 0..32 */
static const uint8_t g_atn[33]={0,2,3,5,6,8,10,11,13,14,16,17,19,20,22,23,25,26,27,29,30,32,33,34,36,37,38,39,41,42,43,44,45};
/* 32 n / d for n <= d < 32768 (0..32): five restoring-division steps */
static uint8_t q32(uint16_t n,uint16_t d){
    uint8_t q=0u,b=16u;
    if(n>=d)return 32u;
    do{
        n<<=1;
        if(n>=d){n-=d;q|=b;}
        b>>=1;
    }while(b);
    return q;
}
static uint16_t atan2_512(int16_t dx,int16_t dy){
    uint16_t ax=(uint16_t)(dx<0?-dx:dx),ay=(uint16_t)(dy<0?-dy:dy),a;
    if(!ax&&!ay)return 0u;
    if(ax>=ay)a=g_atn[q32(ay,ax)];
    else a=(uint16_t)(128u-g_atn[q32(ax,ay)]);
    if(dx<0)a=(uint16_t)(256u-a);
    if(dy<0)a=(uint16_t)((512u-a)&511u);
    return a;
}
/* |(dx, dy)| to ~4% (max + 3/8 min), unsigned */
static uint16_t alen(int16_t dx,int16_t dy){
    uint16_t ax=(uint16_t)(dx<0?-dx:dx),ay=(uint16_t)(dy<0?-dy:dy);
    if(ax<ay){uint16_t t=ax;ax=ay;ay=t;}
    return (uint16_t)(ax+(ay>>2)+(ay>>3));
}
static int16_t angdiff(uint16_t a,uint16_t b){       /* a - b, -256..255 */
    int16_t d=(int16_t)((a-b)&511u);
    return d>=256?d-512:d;
}
static uint8_t depth_at(uint16_t node,uint8_t dir){
    map2((uint16_t)(FR_EN_DEPTH_BANK+(node>>6)));
    return *(const uint8_t *)(0x8000u+((node&63u)<<8)+dir);
}
static void node_xy(uint16_t n,uint16_t *x,uint16_t *y){
    const uint16_t *p;
    map2((uint16_t)(FR_EN_XY_BANK+(n>>12)));
    p=(const uint16_t *)(0x8000u+((n&4095u)<<2));
    *x=p[0];*y=p[1];
}

/* node_at for the enemies: the grid row's start from the packer's table
 * (bank, index in it), no 32-bit multiply */
static uint16_t en_node_at(uint16_t gx,uint16_t gy){
    const uint16_t *r;
    uint16_t bank,i;
    map2((uint16_t)(FR_EN_ROW_BANK+(gy>>12)));
    r=(const uint16_t *)(0x8000u+((gy&4095u)<<2));
    bank=r[0];i=r[1]+gx;
    bank+=i>>13;
    map2((uint16_t)(FR_TABLE_BANK+bank));
    return *(const uint16_t *)(0x8000u+((i&0x1FFFu)<<1));
}

/* --- thinking --------------------------------------------------------------- */
/* SDCC is slow through a struct pointer and with locals on the stack: the
 * monster thinking is copied to E (its first EN_THINK_BYTES, the fields
 * the AI uses) and back, and the hot functions keep their locals static. */
#define EN_THINK_BYTES 25u
static en_t E;
static uint8_t e_cur;              /* its index */
/* The monster thinking now, against the player: */
static int16_t t_dx,t_dy;          /* player - monster */
static uint16_t t_dist,t_bear;     /* distance, bearing to the player */
static uint8_t t_los;              /* 2: not looked yet */
/* P_CheckSight: the player's spot looking back along the bearing */
static uint8_t en_sight(void){
    static uint16_t dw;
    static uint8_t dp;
    if(t_los==2u){
        t_los=0u;
        if(t_dist<EN_SIGHT){
            dw=(uint16_t)((t_dist>>3)+(t_dist>>4));             /* world units (3/16) */
            dp=depth_at(g_want,(uint8_t)(((t_bear+256u)&511u)>>1));
            t_los=(uint8_t)(dp==255u||(uint16_t)dp*8u+16u>=dw);
        }
    }
    return t_los;
}
/* P_Move: a step along movedir, if the spot is walkable, at most a step up
 * or down, and clear of the player and the other monsters (Doom's boxes:
 * radii 16 + 20 and 20 + 20). */
/* EN_THINK_BYTES from src to dst (GBDK's memcpy is a byte loop) */
static void ecopy(void *dst,const void *src) __naked {
    (void)dst;(void)src;
    __asm
    ex de,hl                ; dst in hl, src in de (sdcccall 1)
    ld bc,#25
    ldir
    ret
    __endasm;
}
static const uint8_t cell_bit[9]={0x20u,0x40u,0x80u,0x10u,0x00u,0x01u,0x08u,0x04u,0x02u};  /* (dy+1)*3+dx+1 */
/* (v+32)>>6 for 0 <= v+32 < 0x8000, in byte shifts (SDCC loops a 16-bit >>6) */
#define EN_CELL(v) ((uint16_t)((uint16_t)(uint8_t)((uint16_t)(v)>>8)<<2)|(uint8_t)((uint8_t)(v)>>6))
static uint16_t e_ox,e_oy;              /* E's cell */
/* the monsters near the one thinking (others can't be bumped into this
 * turn): with 20-odd monsters a direction search checked them all ~9
 * times, ~150 lines */
static const en_t *e_near[FR_EN_N];
static uint8_t e_nn;
/* where each monster stands, 4 cells a count (0xFF: not solid), so this
 * search reads bytes, not the structs */
static uint8_t e_hx[EN_NO],e_hy[EN_NO];
static void en_mirror(uint8_t i,const en_t *o){
    if(i>=FR_EN_N)return;
    e_hx[i]=(o->flags&(F_ACTIVE|F_DEAD))==F_ACTIVE?(uint8_t)((uint16_t)o->x>>8):0xFFu;
    e_hy[i]=(uint8_t)((uint16_t)o->y>>8);
}
static void en_nearby(uint8_t i){
    static uint8_t j,x,y;
    x=(uint8_t)((uint16_t)en[i].x>>8);y=(uint8_t)((uint16_t)en[i].y>>8);e_nn=0u;
    for(j=0u;j<FR_EN_N;++j){
        if((uint8_t)(e_hx[j]-x+6u)>12u||(uint8_t)(e_hy[j]-y+6u)>12u||j==i)continue;   /* ~300 units */
        e_near[e_nn++]=en+j;
    }
}
static uint8_t en_move(void){
    static uint8_t d,j,nb,b;
    static int16_t nx,ny;
    static uint16_t n,gx,gy;
    static const en_t *q;
    d=E.movedir;
    if(d>=8u)return 0u;
    nx=E.x+dir_dx[d];ny=E.y+dir_dy[d];
    if(nx<0||ny<0)return 0u;
    if((uint16_t)(nx-g_ppx+192)<384u&&(uint16_t)(ny-g_ppy+192)<384u)return 0u;
    /* the cell it steps into: its own or a neighbour the packer found
     * walkable (and within a step up or down) */
    gx=EN_CELL(nx+32);gy=EN_CELL(ny+32);
    b=cell_bit[(uint8_t)((uint8_t)(gy-e_oy+1u)*3u+(uint8_t)(gx-e_ox+1u))];
    if(b){
        map2((uint16_t)(FR_EN_NBR_BANK+(E.node>>14)));
        nb=*(const uint8_t *)(0x8000u+(E.node&0x3FFFu));
        if(!(nb&b))return 0u;
    }
    for(j=0u;j<e_nn;++j){
        q=e_near[j];
        if((uint16_t)(nx-q->x+213)<426u&&(uint16_t)(ny-q->y+213)<426u)return 0u;
    }
    if(b){
        n=en_node_at(gx,gy);
        E.node=n;E.z=zq(n);e_ox=gx;e_oy=gy;
    }
    E.x=nx;E.y=ny;
    return 1u;
}
static uint8_t en_trywalk(uint8_t d){
    E.movedir=d;
    if(!en_move())return 0u;
    E.movecount=(int8_t)(rnd()&15u);
    return 1u;
}
#define EN_THINK_STOP 0x6Cu     /* no new state past this line: the rest waits (a state can take ~50 lines) */
static uint8_t late_line(void){
    uint8_t v=VDP_VCOUNT;
    return (uint8_t)(v>=EN_THINK_STOP&&v<BLANK_LINE);
}
/* P_NewChaseDir */
static void en_newdir(void){
    static uint8_t old,turn,d1,d2,t;
    old=E.movedir;turn=dir_opp[old];
    d1=t_dx>53?0u:t_dx<-53?4u:DI_NONE;             /* 10 units */
    d2=t_dy<-53?6u:t_dy>53?2u:DI_NONE;
    if(d1!=DI_NONE&&d2!=DI_NONE){
        t=dir_diag[(t_dy<0?2u:0u)+(t_dx>0?1u:0u)];
        if(t!=turn&&en_trywalk(t))return;
    }
    if(rnd()>200u||(t_dy<0?-t_dy:t_dy)>(t_dx<0?-t_dx:t_dx)){t=d1;d1=d2;d2=t;}
    if(d1==turn)d1=DI_NONE;
    if(d2==turn)d2=DI_NONE;
    if(d1!=DI_NONE&&en_trywalk(d1))return;
    if(d2!=DI_NONE&&en_trywalk(d2))return;
    if(old!=DI_NONE&&en_trywalk(old))return;
    if(late_line()){E.movedir=DI_NONE;return;}   /* no time for the search: next tic */
    if(rnd()&1u){
        for(t=0u;t<8u;++t)if(t!=turn&&en_trywalk(t))return;
    }else{
        for(t=7u;t!=0xFFu;--t)if(t!=turn&&en_trywalk(t))return;
    }
    if(turn!=DI_NONE&&en_trywalk(turn))return;
    E.movedir=DI_NONE;
}
static uint8_t en_melee(void){                    /* P_CheckMeleeRange: 64 - 20 + 16 units */
    return (uint8_t)(t_dist<320u&&en_sight());
}
static uint8_t en_missile_ok(void){               /* P_CheckMissileRange */
    static int16_t du;
    if(!en_sight()||E.react)return 0u;
    du=(int16_t)((t_dist>>4)*3u)-64;                /* world units, less 64 */
    if(k_melee[E.kind]==S_NULL)du-=128;
    if(du>200)du=200;
    return (uint8_t)!(du>0&&rnd()<(uint8_t)du);
}
static void en_fire(void){                        /* P_SpawnMissile (P_CheckMissileSpawn) */
    static en_t *b;
    static uint8_t j;
    static int8_t c,s;
    for(j=0u,b=en+FR_EN_N;j<FR_EN_BALLS;++j,++b)if(!(b->flags&F_ACTIVE))break;
    if(j>=FR_EN_BALLS)return;
    c=fr_sin[(t_bear+128u)&511u];s=fr_sin[t_bear&511u];
    b->vx=(int16_t)(c*53)>>7;b->vy=(int16_t)(s*53)>>7;   /* 10 units a tic */
    b->x=E.x+(b->vx>>1);b->y=E.y+(b->vy>>1);
    b->left=(int16_t)depth_at(E.node,(uint8_t)(t_bear>>1))*43-26;
    b->z=(uint8_t)(E.z+16u);b->node=E.node;b->yaw=t_bear;
    b->flags=F_ACTIVE;b->st=39u;
    b->tics=(uint8_t)(4u-(rnd()&3u));
    b->last=g_tic;
    EN_DIRTY(FR_EN_N+j)
    ++g_en_balls;
}
static uint8_t en_look(void){                     /* A_Look */
    if(g_en_alert[E.zone]&&(!(E.flags&F_AMBUSH)||en_sight()))goto seeyou;
    if(!en_sight())return NOCHG;
    {
        int16_t d=angdiff(t_bear,E.yaw);
        if((d>128||d<-128)&&t_dist>EN_MELEE)return NOCHG;   /* behind, not close */
    }
seeyou:
    E.flags|=F_AWAKE;g_en_alert[E.zone]=1u;++g_en_wakes;
    return k_see[E.kind];
}
static uint8_t en_chase(void){                    /* A_Chase */
    static uint8_t k;
    k=E.kind;
    if(E.react)--E.react;
    if(E.movedir<8u){
        uint16_t a=E.yaw&0x1C0u;
        int16_t d=angdiff(a,(uint16_t)E.movedir<<6);
        if(d>0)a-=64u;else if(d<0)a+=64u;
        E.yaw=a&511u;
    }
    if(E.flags&F_JUST){E.flags&=(uint8_t)~F_JUST;en_newdir();return NOCHG;}
    if(k_melee[k]!=S_NULL&&en_melee())return k_melee[k];
    if(!E.movecount&&en_missile_ok()){E.flags|=F_JUST;return k_missile[k];}
    --E.movecount;
    if(E.movecount<0||!en_move())en_newdir();
    return NOCHG;
}
static uint8_t en_act(uint8_t a){
    switch(a){
    case A_LOOK:return en_look();
    case A_CHASE:return en_chase();
    case A_FACE:E.flags&=(uint8_t)~F_AMBUSH;E.yaw=t_bear;break;
    case A_SHOOT:E.flags&=(uint8_t)~F_AMBUSH;E.yaw=t_bear;++g_en_shots;break;   /* the hitscan: no harm */
    case A_TROOP:if(en_melee())++g_en_claws;else en_fire();break;
    }
    return NOCHG;
}
/* P_SetMobjState: the state, its tics, its action (which may set another) */
static void en_set(uint8_t s){
    for(;;){
        if(s==S_NULL){E.flags=0u;return;}
        E.st=s;E.tics=st_tics[s];
        s=en_act(st_act[s]);
        if(s==NOCHG)return;
    }
}
static void en_think(uint8_t i){
    static en_t *o;
    static uint8_t el,st,hit;
    static int16_t x,y;
    static uint16_t yaw;
    o=en+i;
    el=(uint8_t)(g_tic-o->last);
    if(!el||!(o->flags&F_ACTIVE))return;
    if(!o->tics&&o->kind!=K_BALL){o->last=g_tic;return;}                 /* a corpse */
    if(o->tics>el&&o->kind!=K_BALL){o->tics-=el;o->last=g_tic;return;}   /* nothing happens */
    ecopy(&E,o);
    e_cur=i;
    e_ox=EN_CELL(E.x+32);e_oy=EN_CELL(E.y+32);
    st=E.st;x=E.x;y=E.y;yaw=E.yaw;
    t_dx=g_ppx-E.x;t_dy=g_ppy-E.y;
    t_dist=alen(t_dx,t_dy);t_bear=atan2_512(t_dx,t_dy);t_los=2u;
    if(E.kind==K_BALL){
        do{
            hit=0u;
            if(E.st<41u){
                E.x+=E.vx;E.y+=E.vy;E.left-=53;
                hit=(uint8_t)(E.left<=0||((uint16_t)(g_ppx-E.x+117)<234u&&(uint16_t)(g_ppy-E.y+117)<234u));
            }
            if(hit)en_set(41u);                                   /* explodes (no harm) */
            else{
                --E.tics;
                if(!E.tics)en_set(st_next[E.st]);
            }
            --el;
        }while(el&&(E.flags&F_ACTIVE)&&!late_line());
        E.last=(uint8_t)(g_tic-el);
        EN_DIRTY(i)
    }else{
        if(el>24u)el=24u;                  /* a dormant monster: its last look is enough */
        en_nearby(i);                      /* 24 tics: 192 units at most */
        while(el){
            if(!E.tics){el=0u;break;}          /* the corpse's last frame: for ever */
            if(E.tics>el){E.tics-=el;el=0u;break;}
            if(late_line())break;          /* out of time: the tics left wait for its next turn */
            el-=E.tics;
            en_set(st_next[E.st]);
        }
        E.last=(uint8_t)(g_tic-el);
        if(E.st!=st||E.x!=x||E.y!=y||E.yaw!=yaw)EN_DIRTY(i)
    }
    ecopy(o,&E);
    en_mirror(i,o);
}

/* --- the player's shotgun ------------------------------------------------
 * Doom's A_FireShotgun: 7 pellets, each off the aim by (P_Random() -
 * P_Random()) << 18 (to +-5.6 degrees, mostly near the middle), each doing
 * 5, 10 or 15. A pellet hits the nearest monster on screen whose width (20
 * units each side) it passes through, in a column of it the wall in front
 * does not hide (its projection's column mask). Doom has no fall-off with
 * distance either: far monsters just catch fewer pellets. P_DamageMobj:
 * the health goes down; at 0 the death states, else the pain state on the
 * painchance, and a sleeping monster wakes (the shot is heard: its sound
 * zone wakes too, as P_NoiseAlert would). */
uint8_t g_gun_t=255u;              /* tics since the last shot (255: long ago) */
#define GUN_COOL 41u               /* S_SGUN2..9: 7+5+5+4+5+5+3+7 tics */
#define EN_SHOOT_LAST 0x50u        /* a shot starts by this line */
volatile uint8_t g_pl_shots,g_pl_hits,g_pl_kills;
uint8_t g_pel_n;                   /* the last shot's pellets that hit no monster */
#ifdef FR_GUN
/* Wall puffs: where pellets that hit no monster meet the wall. They fly
 * level, so the puff sits on the horizon, at its own bearing. */
#define PUFF_N 3u
#define PUFF_LIFE 20u                  /* frames */
static uint16_t pf_a[PUFF_N];          /* bearing, 1/512 turn */
static uint8_t pf_t[PUFF_N];           /* frames left, 0: none */
static void puff_add(uint16_t a){
    static uint8_t i,j,old;
    for(i=0u;i<PUFF_N;++i)if(pf_t[i]==PUFF_LIFE&&(uint16_t)((a-pf_a[i]+2u)&511u)<5u)return;  /* this shot's, nearly there */
    for(i=0u,j=0u,old=255u;i<PUFF_N;++i)if(pf_t[i]<old){old=pf_t[i];j=i;}
    pf_a[j]=a;pf_t[j]=PUFF_LIFE;
}
#endif
static void en_damage(uint8_t i,uint8_t dmg){
    en_t *o=en+i;
    if(o->flags&F_DEAD)return;
    ecopy(&E,o);
    e_cur=i;
    t_dx=g_ppx-E.x;t_dy=g_ppy-E.y;
    t_dist=alen(t_dx,t_dy);t_bear=atan2_512(t_dx,t_dy);t_los=2u;
    E.flags|=F_AWAKE;g_en_alert[E.zone]=1u;
    if(dmg>=o->hp){
        o->hp=0u;
        E.flags=(uint8_t)((E.flags|F_DEAD)&~F_AMBUSH);
        E.movedir=DI_NONE;
        en_set(k_death[E.kind]);
        ++g_pl_kills;
    }else{
        o->hp-=dmg;
        if(rnd()<k_painch[E.kind])en_set(k_pain[E.kind]);
        else if(E.st==k_spawn[E.kind]||E.st==(uint8_t)(k_spawn[E.kind]+1u))en_set(k_see[E.kind]);
    }
    E.last=g_tic;
    ecopy(o,&E);
    en_mirror(i,o);
    EN_DIRTY(i)
}
/* half a monster's width (20 units) seen at len, 1/512 turn: 8693 / len,
 * by len / 64 (no divide) */
static const uint8_t pel_wt[136]={40,40,40,40,34,27,23,19,17,15,14,12,11,10,10,9,8,8,8,7,7,6,6,6,6,5,5,5,5,5,5,4,4,4,4,4,4,4,4,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,3,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1};   /* round(136 / q), 1..40 */
static uint8_t pel_w(uint16_t len){
    uint16_t q=len>>6;
    return q>=136u?1u:pel_wt[(uint8_t)q];
}
static uint8_t e_hit[8],e_hdm[8],e_hn;   /* the last shot's monsters hit and their damage */
static void en_shoot(void){
    /* candidates nearest first, so a pellet takes the first it crosses */
    static uint8_t ci[8],b[8],w2[8],dm[8],nc,i,k,j,p,t8;
    static int8_t d,rel;
    static uint16_t aim,ln[8];
    static int16_t ra,x;
    static en_t *o;
    aim=(uint16_t)(g_yaw>>7)&511u;
    nc=0u;
    for(i=0u;i<FR_EN_N;++i){
        if(!e_vis[i])continue;
        o=en+i;
        if((o->flags&(F_ACTIVE|F_DEAD))!=F_ACTIVE)continue;
        g_en_alert[o->zone]=1u;            /* the noise */
        ra=angdiff(aim,o->bear);
        if(ra>48||ra<-48)continue;
        t8=pel_w(o->len);
        if(ra>(int16_t)(8u+t8)||ra<-(int16_t)(8u+t8))continue;   /* the spread is +-8: no pellet reaches it */
        if(nc==8u){if(o->len>=ln[7])continue;nc=7u;}
        for(j=nc;j&&ln[j-1u]>o->len;--j){ci[j]=ci[j-1u];b[j]=b[j-1u];w2[j]=w2[j-1u];ln[j]=ln[j-1u];}
        ci[j]=i;w2[j]=(uint8_t)(t8<<1);b[j]=(uint8_t)((int8_t)ra+(int8_t)t8);ln[j]=o->len;
        ++nc;
    }
    for(k=0u;k<nc;++k)dm[k]=0u;
    g_pel_n=0u;++g_pl_shots;
    for(p=0u;p<7u;++p){
        k=rnd();
        d=(int8_t)((int8_t)((k&15u)-(k>>4))>>1);   /* Doom's (P_Random() - P_Random()) >> 5: -8..8, mostly near 0 */
        for(k=0u;k<nc;++k){
            if((uint8_t)(b[k]+(uint8_t)d)>w2[k])continue;     /* off its width */
            o=en+ci[k];
            rel=(int8_t)((int8_t)(b[k]+(uint8_t)d)-(int8_t)(w2[k]>>1));
            x=o->px+(rel+(rel>>2));                        /* 1.25 px a unit */
            if((uint16_t)x>=160u||!o->cm[(uint8_t)x>>3])continue;   /* behind a wall there */
            break;
        }
        if(k==nc){
            ++g_pel_n;
#ifdef FR_GUN
            puff_add((uint16_t)(aim+d)&511u);
#endif
            continue;
        }
        t8=rnd();t8=t8<86u?5u:t8<171u?10u:15u;   /* 5 (P_Random() % 3 + 1) */
        if((uint8_t)(dm[k]+t8)<dm[k])dm[k]=255u;else dm[k]+=t8;
    }
    /* the damage goes in as tasks of its own (each one a state change) */
    e_hn=0u;
    for(k=0u;k<nc;++k)if(dm[k]){++g_pl_hits;e_hit[e_hn]=ci[k];e_hdm[e_hn]=dm[k];++e_hn;}
}

/* --- drawing -------------------------------------------------------------- */
/* Project from the view last written: anchor, size, rotation, the columns
 * it is seen in. */
static uint16_t g_en_vnode;          /* the view last written, the projection's frame */
static uint8_t g_en_vhead;
static uint16_t e_pnode=NONE;        /* the view of the last projections */
static uint8_t e_phead;
static int8_t e_cdir[20];            /* view column c's direction off the view, 1/256 turn */
static int16_t qmul(int16_t a,int16_t b){              /* |a| + |b| < 512 */
    int16_t p=a+b,m=a-b;
    if(p<0)p=-p;
    if(m<0)m=-m;
    return (int16_t)(fr_en_qsq[p]-fr_en_qsq[m]);
}
/* 128 r / f for |r| <= 1.5 f, f > 0: eight restoring-division steps */
static int16_t e_f[EN_NO],e_r[EN_NO];   /* each monster's last depth and offset (en_project, en_shift) */
static uint8_t e_sh[EN_NO];              /* ... and their unit */
static int16_t ratio128(int16_t r,int16_t f){
    uint16_t n=(uint16_t)(r<0?-r:r),d=(uint16_t)f;
    uint8_t q=0u,b=64u;
    if(n>=d){n-=d;q=128u;}
    do{
        n<<=1;
        if(n>=d){n-=d;q|=b;}
        b>>=1;
    }while(b);
    return r<0?-(int16_t)q:(int16_t)q;
}
/* view node's spot, read once per view */
static uint16_t e_vgx,e_vgy;
static int8_t e_vcs,e_vsn;
static uint8_t e_vbase;
static uint8_t e_vz;                 /* the view's floor */
static void en_view(void){
    uint16_t th=(uint16_t)g_en_vhead<<FR_HEADING_SHIFT;
    node_xy(g_en_vnode,&e_vgx,&e_vgy);
    e_vcs=fr_sin[(th+128u)&511u];e_vsn=fr_sin[th&511u];
    e_vbase=(uint8_t)(th>>1);
    e_vz=zq(g_en_vnode);
}
/* Where a monster at depth f, across r (units 1 << sh of 1/64 cell) goes
 * on screen: sx / px, its height h, feet vyf, bearing. -> x, or NOPLACE
 * when it has no rung that small. Shared by the projection and the quick
 * update of a new view (en_shift). */
#define NOPLACE (-32768)
static int16_t en_place(en_t *o,int16_t f,int16_t r,uint8_t sh){
    static int16_t q,x,h,ez;
    static uint16_t hw;
    q=ratio128(r,f);
    x=80+((q+(q<<2))>>3);                                  /* 80 r / f = 128 r / f * 5 / 8 */
    /* height: 56 units at focal 80; feet: eye 41 over the view's floor,
     * h ez / 56 below the horizon */
    hw=fr_en_ht[(uint8_t)f]>>(sh-2u);
    h=hw>255u?255:(int16_t)hw;
    ez=(int16_t)41+2*((int16_t)e_vz-(int16_t)o->z);
    if(ez>255)ez=255;else if(ez<-255)ez=-255;
    {
        int16_t p=qmul(h,ez);
        o->vyf=72+(p>>6)+(p>>9);                             /* / 56.9 */
    }
    /* nearer than the ladder reaches (twice its top rung, zoomed), it is
     * drawn smaller than it would be: keep its middle where the real one's
     * is (the feet alone put its head at the middle of the screen) */
    {
#if FR_EN_TILES
        int16_t hm=(int16_t)fr_en_ttop[o->type];      /* drawn at the top rung, dissolving */
#else
        int16_t hm=(int16_t)fr_en_ttop[o->type]<<1;
#endif
        if(h>hm)o->vyf-=(h-hm)>>1;
    }
    if(h>127)h=127;
    o->h=(uint8_t)h;
    if(fr_en_lodsel[((uint16_t)o->type<<7)+(uint8_t)h]==0xFFu)return NOPLACE;
    o->sx=x;o->px=x;o->pvh=g_en_vhead;
    o->bear=(uint16_t)(((uint16_t)g_en_vhead<<FR_HEADING_SHIFT)+(uint16_t)(int16_t)fr_en_atan[x<0?0:x>159?159:(uint8_t)x])&511u;
    return x;
}
/* The view moved to a new spot (same heading): every shown monster's depth
 * and offset change by the same step. en_shift notes it (a few adds a
 * monster); en_shift_apply, the first task, moves them at once with
 * en_place, a view behind no more; the full projections (round robin)
 * then correct them exactly, walls and rotation included. */
static int16_t e_pdf[EN_NO],e_pdr[EN_NO];
static uint8_t e_spend;
static void en_shift(int16_t dgx,int16_t dgy){
    static int16_t df,dr;
    static uint8_t i,sh;
    /* the step in 1/64 cell (|d| < 4 cells), turned into the view: each
     * product fits 16 bits */
    dgx<<=6;dgy<<=6;
    df=((dgx*e_vcs)>>7)+((dgy*e_vsn)>>7);
    dr=((dgy*e_vcs)>>7)-((dgx*e_vsn)>>7);
    for(i=0u;i<EN_NO;++i){
        if(!e_vis[i])continue;
        sh=e_sh[i];
        e_pdf[i]+=df>>sh;e_pdr[i]+=dr>>sh;e_spend=1u;
    }
}
static void en_shift_apply(void){
    static int16_t f,r;
    static uint8_t i,sh;
    e_spend=0u;
    for(i=0u;i<EN_NO;++i){
        if(!e_vis[i]||!(e_pdf[i]|e_pdr[i]))continue;
        {uint8_t v=VDP_VCOUNT;if(!on_window(v)||v>=0x60u){e_spend=1u;return;}}   /* the rest next task */
        sh=e_sh[i];
        f=e_f[i]-e_pdf[i];r=e_r[i]-e_pdr[i];
        e_pdf[i]=e_pdr[i]=0;
        if(f<(sh==2u?3:1)||f>255||r>f+(f>>1)||r<-f-(f>>1))continue;   /* the projection decides */
        e_f[i]=f;e_r[i]=r;
        en_place(en+i,f,r,sh);
    }
}
static void en_project(uint8_t i){
    static en_t *o;
    static uint16_t hw;
    static int16_t rx,ry,f,r,x,h,ez,len,q,dw,c0,c1;
    static uint8_t sh,c,dw8,any,sv,typ;
    static const uint8_t *dp;
    static uint8_t *cm;
    static const int8_t *cd;
    o=en+i;
    o->vis=0u;
    if(!(o->flags&F_ACTIVE))return;
    rx=o->x-(int16_t)(e_vgx<<6);ry=o->y-(int16_t)(e_vgy<<6);
    len=(int16_t)alen(rx,ry);
    o->len=(uint16_t)len;
    /* units 1/16, 1/8, 1/4 or 1/2 cell, so that |rx|, |ry| < 128: the
     * products below go by quarter squares */
    if(len<480){sh=2u;}else if(len<960){sh=3u;}else if(len<1920){sh=4u;}else if(len<3840){sh=5u;}else return;
    typ=o->type;
    /* rotation: its heading against the bearing from it to the view (Doom's) */
    if(fr_en_tnrot[typ]>1u)
        o->rot=(uint8_t)(((uint16_t)(EN_ROT_SIGN*angdiff(o->yaw,atan2_512(-rx,-ry))+32+512)>>6)&7u);
    else o->rot=0u;
    rx>>=sh;ry>>=sh;
    f=(qmul(rx,e_vcs)+qmul(ry,e_vsn))>>7;
    r=(qmul(ry,e_vcs)-qmul(rx,e_vsn))>>7;
    if(f<(sh==2u?3:1))return;                              /* behind, or at the eye */
    if(r>f+(f>>1)||r<-f-(f>>1))return;                     /* well off the side */
    e_f[i]=f;e_r[i]=r;e_sh[i]=sh;e_pdf[i]=e_pdr[i]=0;
    x=en_place(o,f,r,sh);
    if(x==NOPLACE)return;
    h=o->h;
    /* columns: a wall nearer than the enemy hides it there */
    dw=(int16_t)(((uint16_t)len>>3)+((uint16_t)len>>4))-(o->kind==K_BALL?6:24);   /* world units (3/16), less its girth */
    dw8=dw<=0?0u:dw>=2040?255u:(uint8_t)((uint16_t)dw>>3);
    c0=(x-(h>>1)-4)>>3;c1=(x+(h>>1)+4)>>3;
    if(c0<0)c0=0;
    if(c1>19)c1=19;
    if(c0>c1)return;
    map2((uint16_t)(FR_EN_DEPTH_BANK+(g_en_vnode>>6)));
    dp=(const uint8_t *)(0x8000u+((g_en_vnode&63u)<<8));
    cm=o->cm;
    memset(cm,0,20u);
    cm+=c0;cd=e_cdir+c0;any=0u;
    for(c=(uint8_t)(c1-c0+1);c;--c){
        sv=(uint8_t)(dp[(uint8_t)(e_vbase+(uint8_t)*cd++)]>=dw8);
        *cm++=sv;any|=sv;
    }
    if(!any)return;                                        /* all behind walls */
    o->vis=1u;
}

#if FR_EN_TILES
/* --- enemies as background tiles (pack_enemy.py --tiles) -------------------
 * No monster sprites. Each frame of a type at each rung of its ladder is a
 * record of 8x8 cells (colour + mask). On screen a cell becomes a tile the
 * Z80 builds in a slot: (enemy AND mask) OR (scenery AND NOT mask), one per
 * name table (the dither's A and B layouts can differ under it), so the
 * monster stands in the picture: no flicker, no 8-a-line limit, locked to the
 * scenery. Above the top rung it dissolves (an ordered dither of the mask).
 *
 * Lists of cells (row, col, slot, the scenery word under it, the record cell)
 * are shown, one a table, or being built. A new view's cells are built from
 * its decoded buffer before the writer takes it (the A layout), and again for
 * the cells B's patches change; the buffer carries the slots' name words
 * into the table (fr_write), and loses them after. A change with the view
 * standing (a pose, a step, a projection) rebuilds the lists against the
 * tables' own scenery (read back from VRAM) and swaps the names into each
 * table while it is the one not on screen. */
#define ENT_W 24u
typedef struct{uint8_t row,col,slot,lev;uint16_t sw,bank,addr;}ent_e;
#define ENT_CELL(e) ((uint16_t)(((uint16_t)(e)->row<<4)+((uint16_t)(e)->row<<2)+(e)->col))
#define ENT_NA(e) ((uint16_t)(((uint16_t)(3u+(e)->row)<<6)+((uint16_t)(6u+(e)->col)<<1)))
static ent_e ent_l[4][ENT_W];
static uint8_t ent_n[4];
static uint8_t ent_sh[2]={0u,1u};        /* the list table 0 (0x3800) / 1 (0x3000) shows */
static uint8_t ent_ref[FR_ENT_NSLOT];   /* bit k: list k uses the slot */
static uint16_t ent_sword[FR_ENT_NSLOT]; /* a slot's name word: its tile, palette of the scenery it was blended on */
static uint8_t ent_rel;                  /* lists to release (bits) */
static uint8_t ent_cmap[360];
static uint8_t ent_map[2][360];          /* at rest: cell -> index + 1 in the list table t shows */
static uint8_t ent_kept[ENT_W];
static uint8_t ent_a0;                   /* where the next slot search starts */
static uint8_t w_n;
static ent_e w_e[ENT_W];                 /* the compose's cells (sw to be filled) */
uint8_t ent_dirty=1u;                    /* the monsters changed: rebuild at rest */
/* the job: 0 none; 1 a new view's A layout (from the buffer); 2 its B
 * layout (after the patches); 3 rebuild both tables at rest; 4 its names */
static uint8_t ej,ej_k,ej_la=0xFFu,ej_lb=0xFFu,ej_buf,ej_nm,ej_ov,ej_rs,ej_bw,ej_np;
/* the next view's compose, beside the writer's jobs: 0 none, 5 placing the
 * monsters, 8 placed (waits for its buffer and for the writer's jobs) */
static uint8_t cj,cj_buf;
#ifdef FR_EN_TEST
volatile uint8_t g_ent_cut;               /* test: views sent with their far monsters later */
volatile uint16_t g_ent_built;           /* test: tiles built */
volatile uint8_t g_ent_tmax;             /* most lines a cell step took */
volatile uint8_t g_ent_wn;               /* cells wanted, last compose */
volatile uint16_t g_ent_jobs[4];         /* jobs started: A, B, rest */
volatile uint8_t g_ent_drop;             /* cells left out for want of a slot */
#endif
#ifdef FR_EN_TEST
volatile uint8_t g_ent_tt[16];
volatile uint8_t g_ent_lt[8];      /* test: this frame: job and line before ent_work, after it */       /* test: most lines: scenery copy, set-up, blend, compose */
#ifdef FR_EN_TT
#define ENT_TT(k) {uint8_t t1=VDP_VCOUNT,d=(uint8_t)(t1-t0);if(t1>=t0&&t1<0xD0u&&d>g_ent_tt[k])g_ent_tt[k]=d;t0=t1;}
#else
#define ENT_TT(k)              /* the per-step timings: FR_EN_TT (code room) */
#endif
#else
#define ENT_TT(k)
#endif
static en_t T;                           /* a monster placed for another spot */
static uint16_t ent_rbank;
static const uint8_t *ent_rec(uint16_t r){
    const uint16_t *e;
    uint16_t addr;
    map2((uint16_t)(FR_EN_IDX_BANK+(r>>12)));
    e=(const uint16_t *)(0x8000u+((r&0x0FFFu)<<2));
    ent_rbank=e[0];addr=e[1];
    map2(ent_rbank);
    return (const uint8_t *)addr;
}
/* the cells wanted in view (node, head): nearest monster first, a cell
 * taken by a nearer one is its. From the round robin's projections (the
 * view last written): another spot moves them as en_shift does, another
 * heading by their bearing, and the wall columns go with them. */
#ifndef ENT_B_OWN
#define ENT_B_OWN 0           /* 1: B's own blends in motion too (twice the work a view) */
#endif
#define ENT_FOG_HALF 8u       /* the far fade's first step: half the pixels (A only: a quarter) */
#define ENT_SLACK 12u         /* lines kept back from every estimate */
#define ENT_DEC_ROOM 14u      /* more while a decode waits behind the jobs */
#define ENT_TAKE_ROOM 14u     /* more while a decoded view waits: its take, locate, the decode's start */
#define ENT_ONE_LINES 44u     /* a monster placed for another view */
#define ENT_PLACE_LINES 16u   /* a monster placed for the projections' own view */
#define ENT_DELTA_LINES 26u   /* the step between the two views, once a view */
#define ENT_REST_LINES 60u    /* the rest job's lists from the compose */
/* a compose's list for A: its copy and scenery read (measured: 65 lines at 24 cells) */
#define ENT_FIN_ROOM() ent_fin_room()
#define ENT_RESTORE_LINES 24u /* A's cells out of the buffer */
#define ENT_STARTB_LINES 12u  /* B's job set up after its patches (measured: 2 + a release, at most 11) */
#define ENT_BCOPY_LINES 40u   /* B's list from A's, in motion */
#define ENT_NAMES_LINES 64u   /* a half of one table's names queued */
#define ENT_FLUSH_LINES 64u   /* one table's queued names out */
#define ENT_TILE_LINES 18u    /* one cell's tile, at most (asm: ~12-15) */
#define ENT_PAIR_LINES 76u    /* a rest cell: its tile for each table */
#ifndef ENT_B_OWN_REST
#define ENT_B_OWN_REST 0      /* 1: at rest B gets its own blends (exact dither, half the rate) */
#endif
#if ENT_B_OWN_REST
#define ENT_REST_ITEM_LINES ENT_PAIR_LINES
#else
#define ENT_REST_ITEM_LINES 44u
#endif
static uint8_t ent_bl;                    /* the blank's spare lines are the jobs' too */
static uint8_t ent_tail;                 /* ent_work after the frame's other work */
static uint8_t ent_room(uint8_t lines){
    uint8_t v=VDP_VCOUNT;
    if(ent_bl){
        /* lines to SHOW_LINE; the counter runs 0..0xDA then 0xD5..0xFF (the
         * first 0xD5..0xDA read as the second: less room, never more) */
        uint8_t left=v<SHOW_LINE?(uint8_t)(SHOW_LINE-v):v>=0xD5u?(uint8_t)(0u-v+SHOW_LINE):v>=BLANK_LINE?(uint8_t)(0xDAu-v+0x2Bu+SHOW_LINE):0u;
        return (uint8_t)(left>(uint8_t)(ENT_SLACK+lines));
    }
    if(!ent_tail){                     /* the frame's last pass: nothing after it */
        if(g_dq==1u)lines+=ENT_DEC_ROOM;   /* the decode after the jobs: room to stop at its line */
        /* the writer may take the view and start the next decode: only after A's last cell */
        else if(g_dq==2u&&!(ej==1u&&(uint8_t)(ej_k+1u)<ent_n[ej_la]))lines+=ENT_TAKE_ROOM;
    }
    return (uint8_t)(on_window(v)&&v<(uint8_t)(g_dec_stop-ENT_SLACK-lines));
}
static uint8_t ent_fin_room(void){return ent_room((uint8_t)(10u+(w_n<<1)+(w_n>>2)));}
/* asm helpers over a list (entries of 10 bytes: row col slot lev sw bank addr) */
static const ent_e *nm_l;               /* the list */
static uint8_t nm_n;                    /* its length */
static uint8_t *nm_map;                 /* a cell map */
static uint8_t nm_on;                   /* map: 1 index + 1, 0 clear */
/* map[cell] = index + 1 (nm_on) or 0 for every entry */
static void ent_mapw(void) __naked {
    __asm
    push ix
    ld ix,(_nm_l)
    ld a,(_nm_n)
    or a
    jr z,00009$
    ld b,a
    ld c,#1
00001$:
    ld l,0 (ix)
    ld h,#0
    add hl,hl
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de               ; row*20
    ld e,1 (ix)
    ld d,#0
    add hl,de
    ld de,(_nm_map)
    add hl,de
    ld a,(_nm_on)
    or a
    jr z,00002$
    ld a,c
00002$:
    ld (hl),a
    ld de,#10
    add ix,de
    inc c
    djnz 00001$
00009$:
    pop ix
    ret
    __endasm;
}
/* the cells of one record (asm): cs_n cells, offsets at cs_p, colour+mask
 * blocks of 40 at cs_cl, anchored at (cs_ac, cs_ar); the ones on screen, in
 * front of the walls (cs_cm at col - cs_dcol) and not taken go to w_e */
static int8_t cs_ac,cs_ar,cs_dcol;
static uint8_t cs_n,cs_lev,cs_r,cs_full;
static const uint8_t *cs_p,*cs_cl,*cs_cm;
#define ENT_C8(v) ((int8_t)((v)<-64?-64:(v)>84?84:(v)))
static void ent_cells(void) __naked {
    __asm
    xor a
    ld (_cs_full),a
    ld a,(_cs_n)
    or a
    ret z
    ld b,a
00001$:
    ld hl,(_cs_p)
    ld a,(_cs_ac)
    add a,(hl)
    ld c,a                  ; col
    inc hl
    ld a,(_cs_ar)
    add a,(hl)
    ld e,a                  ; row
    inc hl
    ld (_cs_p),hl
    ld a,c
    cp #20
    jp nc,00008$
    ld a,e
    cp #18
    jp nc,00008$
    ld (_cs_r),a
    ld a,(_cs_dcol)
    ld d,a
    ld a,c
    sub d
    cp #20
    jp nc,00008$            ; behind a wall column off the projection
    ld hl,(_cs_cm)
    add a,l
    ld l,a
    jr nc,00002$
    inc h
00002$:
    ld a,(hl)
    or a
    jp z,00008$
    ld l,e
    ld h,#0
    add hl,hl
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de               ; row*20
    ld e,c
    ld d,#0
    add hl,de
    ld de,#_ent_cmap
    add hl,de
    ld a,(hl)
    or a
    jp nz,00008$            ; a nearer one has it
    ld a,(_w_n)
    cp #24
    jp nc,00009$
    ld (hl),#1
    ld l,a
    ld h,#0
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de               ; w_n*10
    ld de,#_w_e
    add hl,de
    ld a,(_cs_r)
    ld (hl),a
    inc hl
    ld (hl),c
    inc hl
    ld (hl),#0xFF
    inc hl
    ld a,(_cs_lev)
    ld (hl),a
    inc hl
    inc hl
    inc hl
    ld a,(_ent_rbank)
    ld (hl),a
    inc hl
    ld a,(_ent_rbank+1)
    ld (hl),a
    inc hl
    ld de,(_cs_cl)
    ld (hl),e
    inc hl
    ld (hl),d
    ld hl,#_w_n
    inc (hl)
00008$:
    ld hl,(_cs_cl)
    ld de,#40
    add hl,de
    ld (_cs_cl),hl
    dec b
    jp nz,00001$
    ret
00009$:
    ld a,#1
    ld (_cs_full),a
    ret
    __endasm;
}
static uint8_t c_ord[EN_NO],c_no,c_j,c_ph,c_jump;
#ifndef FR_NEAR_23
#define FR_NEAR_23 0          /* 1: moving, a near monster drawn on 2 views in 3 */
#endif
#define FR_NEAR_LEN (10u*64u) /* near: within 10 cells (at 9 an imp is ~14 cells of tiles) */
#if FR_NEAR_23
static uint8_t c_vn;          /* views with a near monster, mod 3 */
#endif
#define ENT_NB 4u
static uint8_t c_bnd[ENT_NB],c_nb;   /* w_n after each of the first monsters: where a list may be cut */
static uint16_t c_dv;                    /* the projections' view df, dr were found for */
#ifdef FR_EN_TEST
static uint8_t c_t0;
#ifndef FR_EN_TT
#define ENT_ONE_T() {}
#else
#define ENT_ONE_T() {uint8_t v=VDP_VCOUNT;if(c_t0&&v>=c_t0&&v<0xD0u&&(uint8_t)(v-c_t0)>g_ent_tt[7])g_ent_tt[7]=(uint8_t)(v-c_t0);c_t0=v;}
#endif
#endif
static uint16_t c_node;
static uint8_t c_head;
/* n list entries from b to a (ldir) */
static ent_e *cp_d;
static const ent_e *cp_s;
static uint16_t cp_n;
static void ent_cpy_a(void) __naked {
    __asm
    ld bc,(_cp_n)
    ld a,b
    or c
    ret z
    ld de,(_cp_d)
    ld hl,(_cp_s)
    ldir
    ret
    __endasm;
}
static void ent_cpy(ent_e *a,const ent_e *b,uint8_t n){
    cp_d=a;cp_s=b;cp_n=(uint16_t)(((uint16_t)n<<3)+((uint16_t)n<<1));
    ent_cpy_a();
}
static void ent_cbegin(uint16_t node,uint8_t head){
    static uint8_t i,j;
    static uint16_t ol;
    c_node=node;c_head=head;c_j=0u;c_ph=0u;w_n=0u;c_dv=0xFFFFu;c_nb=0u;
    c_no=0u;
    {
    const uint8_t *vp=e_vis;
    const en_t *op=en;
    for(i=0u;i<EN_NO;++i,++vp,++op){
        if(!*vp)continue;
        ol=op->len;
        for(j=c_no;j&&en[c_ord[j-1u]].len>ol;--j)c_ord[j]=c_ord[j-1u];
        c_ord[j]=i;++c_no;
    }
    }
#if FR_NEAR_23
    /* moving: every third view with a near monster goes out without the
     * nearest one (its cells are most of a view's work): shown 2 views in 3 */
    if((nb_keys&0x0Fu)&&c_no&&en[c_ord[0]].len<FR_NEAR_LEN&&++c_vn>=3u){
        c_vn=0u;--c_no;
        for(j=0u;j<c_no;++j)c_ord[j]=c_ord[j+1u];
    }
#endif
}
/* some of the compose, a monster at a time while there is room: 1 when done */
static uint8_t ent_cstep(void){
    static uint8_t i,k,n,yph,ls,lev,fr,t,lod,sh,hh;
    static int16_t ac,ar,x,vyf,dcol,f,rr,df,dr,rel;
    static uint16_t rec,nx,ny,bear,node;
    static uint8_t head;
    static const uint8_t *p,*cd,*cl;
    static const en_t *o;
#ifdef FR_EN_TT
    uint8_t t0=VDP_VCOUNT;
#endif
    node=c_node;head=c_head;
#ifdef FR_EN_TT
    c_t0=0u;
#endif
    for(;c_j<c_no;++c_j){
#ifdef FR_EN_TT
        ENT_ONE_T();
#endif
        if(c_ph){
            /* the cells of the monster placed last time */
            if(!ent_room((uint8_t)(8u+cs_n+cs_n+(cs_n>>1))))return 0u;
            c_ph=0u;
            map2(ent_rbank);
#ifdef FR_EN_TT
            t0=VDP_VCOUNT;
#endif
            ent_cells();
            if(c_nb<ENT_NB&&w_n&&(!c_nb||w_n>c_bnd[c_nb-1u]))c_bnd[c_nb++]=w_n;
            ENT_TT(10)
            if(cs_full)goto full;
            continue;
        }
        if(!ent_room(node==g_en_vnode?ENT_PLACE_LINES:c_dv!=g_en_vnode?(uint8_t)(ENT_ONE_LINES+ENT_DELTA_LINES):ENT_ONE_LINES))return 0u;
#ifdef FR_EN_TT
        t0=VDP_VCOUNT;
#endif
        if(node!=g_en_vnode&&c_dv!=g_en_vnode){
            /* the step from the projections' view to this one, once a view */
            int16_t dgx,dgy;
            c_dv=g_en_vnode;
            node_xy(node,&nx,&ny);
            dgx=(int16_t)(nx-e_vgx);dgy=(int16_t)(ny-e_vgy);
            if(dgx<=-4||dgx>=4||dgy<=-4||dgy>=4){c_jump=1u;goto full;}   /* a jump: the projections will place them */
            c_jump=0u;
            dgx<<=6;dgy<<=6;
            df=((dgx*e_vcs)>>7)+((dgy*e_vsn)>>7);
            dr=((dgy*e_vcs)>>7)-((dgx*e_vsn)>>7);
        }
        if(node!=g_en_vnode&&c_jump)goto full;
        ENT_TT(12)
        i=c_ord[c_j];o=en+i;
        if(!o->vis)continue;
        if(node==g_en_vnode){x=o->sx;vyf=o->vyf;hh=o->h;bear=o->bear;}
        else{
            sh=e_sh[i];
            f=e_f[i]-(df>>sh);rr=e_r[i]-(dr>>sh);
            if(f<(sh==2u?3:1)||f>255||rr>f+(f>>1)||rr<-f-(f>>1))continue;
            T.type=o->type;T.z=o->z;
            if(en_place(&T,f,rr,sh)==NOPLACE)continue;
            ENT_TT(14)
            x=T.sx;vyf=T.vyf;hh=T.h;bear=T.bear;
        }
        if(head!=g_en_vhead){
            rel=(int16_t)((bear-((uint16_t)head<<FR_HEADING_SHIFT))&511u);
            if(rel>=256)rel-=512;
            if(rel<-FR_EN_TANX_HALF||rel>FR_EN_TANX_HALF)continue;
            x=fr_en_tanx[(uint8_t)(rel+FR_EN_TANX_HALF)];
        }
        ENT_TT(8)
        dcol=(x-o->px+4+64)>>3;dcol-=8;          /* view columns it moved since its projection */
        t=o->type;
        ls=fr_en_lodsel[((uint16_t)t<<7)+hh];
        if(ls==0xFFu)continue;
        lev=(ls&0x80u)?fr_en_dis[hh]:16u;
        if(!lev)continue;
        {
            /* the far fade: A frame only (bit 7) at half its pixels, then whole */
            uint8_t g=fr_en_fog[hh];
            if(!g)continue;
            if(g==1u)lev=(uint8_t)(ENT_FOG_HALF|0x80u);
            else if(g==2u)lev|=0x80u;
#if FR_NB_MOVE
            /* moving, A shows on both frames: half the pixels again, still a ghost */
            if((lev&0x80u)&&(nb_keys&0x0Fu)){uint8_t l=(uint8_t)((lev&0x1Fu)>>1);lev=(uint8_t)((l?l:1u)|0x80u);}
#endif
        }
        lod=(uint8_t)(ls&0x7Fu);
        fr=st_fr[o->st];if(fr>=fr_en_tnfr[t])fr=0u;
        rec=e_lb[t][lod]+e_ro[t][o->rot]+fr;
        p=ent_rec(rec);
        n=p[0];yph=p[1];cd=p+2;cl=p+2+((uint16_t)n<<1);
        ENT_TT(9)
        ac=(x+4)>>3;
        ar=(vyf-(int16_t)yph+4+64)>>3;ar-=8;
        cs_ac=ENT_C8(ac);cs_ar=ENT_C8(ar);cs_dcol=ENT_C8(dcol);
        cs_cm=o->cm;cs_lev=lev;cs_n=n;cs_p=cd;cs_cl=cl;
        ENT_TT(11)
        c_ph=1u;--c_j;                         /* its cells next (the loop steps c_j back) */
    }
full:
#ifdef FR_EN_TT
    ENT_ONE_T();
#endif
    nm_l=w_e;nm_n=w_n;nm_map=ent_cmap;nm_on=0u;ent_mapw();   /* the taken-cell map cleared */
    c_j=c_no;
#ifdef FR_EN_TT
    g_ent_wn=w_n;
    ENT_TT(3)
#endif
    return 1u;
}
/* One cell's tile (asm): the scenery tile its name word shows (bank
 * FR_ENT_SCN_BANK + word bits 9-11, pre-flipped, in its own palette) to ent_s,
 * then each row: m = the record's mask & the dither row; s ^ ((s ^ e) & m) to
 * the slot's VRAM. Rows with m 0 or 0xFF go out as the scenery or the enemy. */
static const uint16_t ent_scnb=FR_ENT_SCN_BANK;
static const uint16_t ent_p0off=FR_ENT_P0_OFF;
static const uint8_t *ent_src;
static const uint8_t *ent_dp;
static uint8_t ent_s[32];
static void ent_tile(const ent_e *e) __naked {
    (void)e;
    __asm
    inc hl
    inc hl
    ld a,(hl)               ; slot -> its VRAM address
    push hl
    ld l,a
    ld h,#0
    add hl,hl
    ld de,#_fr_ent_slot
    add hl,de
    ld a,(hl)
    inc hl
    ld h,(hl)
    ld l,a
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    set 6,h
    ld c,#0xBF
    out (c),l
    out (c),h
    pop hl
    inc hl
    ld a,(hl)               ; lev -> the dither rows
    and #0x1F
    add a,a
    add a,a
    add a,a
    push hl
    ld e,a
    ld d,#0
    ld hl,#_fr_ent_dith
    add hl,de
    ld (_ent_dp),hl
    pop hl
    inc hl
    ld e,(hl)               ; sw
    inc hl
    ld d,(hl)
    inc hl
    ld c,(hl)               ; bank
    inc hl
    ld b,(hl)
    inc hl
    ld a,(hl)               ; addr
    inc hl
    ld h,(hl)
    ld l,a
    ld (_ent_src),hl
    bit 3,d                 ; first-palette scenery: the record's copy in those colours
    jr nz,00010$
    ld hl,(_ent_p0off)
    add hl,bc
    ld b,h
    ld c,l
00010$:
    push bc
    ld a,d                  ; the scenery's variant bank
    rrca
    and #7
    ld l,a
    ld h,#0
    ld bc,(_ent_scnb)
    add hl,bc
    ld a,h
    ld (#0x3FF8),a
    ld a,l
    ld (_MAP_FRAME2),a
    ld a,d                  ; its tile at 0x8000 + 32 t
    and #1
    ld h,a
    ld l,e
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    set 7,h
    ld de,#_ent_s
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    ldi
    pop bc
    ld a,b
    ld (#0x3FF8),a
    ld a,c
    ld (_MAP_FRAME2),a
    exx
    ld hl,(_ent_src)
    ld bc,#32
    add hl,bc               ; the mask rows
    ld de,(_ent_dp)         ; the dither rows
    exx
    ld de,(_ent_src)
    ld hl,#_ent_s
    ld b,#8
00001$:
    exx
    ld a,(de)
    and (hl)
    inc hl
    inc de
    exx
    or a
    jr z,00002$
    inc a
    jr z,00003$
    dec a
    ld c,a
    ld a,(de)
    xor (hl)
    and c
    xor (hl)
    out (0xBE),a
    inc hl
    inc de
    ld a,(de)
    xor (hl)
    and c
    xor (hl)
    out (0xBE),a
    inc hl
    inc de
    ld a,(de)
    xor (hl)
    and c
    xor (hl)
    out (0xBE),a
    inc hl
    inc de
    ld a,(de)
    xor (hl)
    and c
    xor (hl)
    out (0xBE),a
    inc hl
    inc de
    djnz 00001$
    ret
00002$:
    ld a,(hl)               ; the scenery's byte (30 cycles apart: the VDP keeps up)
    out (0xBE),a
    inc hl
    inc de
    ld a,(hl)               ; the scenery's byte (30 cycles apart: the VDP keeps up)
    out (0xBE),a
    inc hl
    inc de
    ld a,(hl)               ; the scenery's byte (30 cycles apart: the VDP keeps up)
    out (0xBE),a
    inc hl
    inc de
    ld a,(hl)               ; the scenery's byte (30 cycles apart: the VDP keeps up)
    out (0xBE),a
    inc hl
    inc de
    djnz 00001$
    ret
00003$:
    ld a,(de)               ; the enemy's byte
    out (0xBE),a
    inc de
    inc hl
    ld a,(de)               ; the enemy's byte
    out (0xBE),a
    inc de
    inc hl
    ld a,(de)               ; the enemy's byte
    out (0xBE),a
    inc de
    inc hl
    ld a,(de)               ; the enemy's byte
    out (0xBE),a
    inc de
    inc hl
    djnz 00001$
    ret
    __endasm;
}
static void ent_release(void) __naked {
    __asm
    ld a,(_ent_rel)
    or a
    ret z
    ld e,a
    cpl
    ld c,a
    ld hl,#_ent_ref
    ld a,(_ent_nslot)
    ld b,a
00001$:
    ld a,(hl)
    and c
    ld (hl),a
    inc hl
    djnz 00001$
    ld hl,#_ent_n
    ld b,#4
00002$:
    srl e
    jr nc,00003$
    ld (hl),#0
00003$:
    inc hl
    djnz 00002$
    xor a
    ld (_ent_rel),a
    ret
    __endasm;
}
static uint8_t ent_free_list(void){
    uint8_t k;
    for(k=0u;k<4u;++k)if(k!=ent_sh[0]&&k!=ent_sh[1]&&k!=ej_la&&k!=ej_lb)return k;
    return 0xFFu;
}
static const uint8_t ent_nslot=FR_ENT_NSLOT;
static uint8_t ent_f0;          /* ent_find0: a free slot after ent_a0, or 0xFF */
static void ent_find0(void) __naked {
    __asm
    ld a,(_ent_a0)
    inc a
    ld e,a
    ld a,(_ent_nslot)
    sub e
    jr z,00002$             ; a0 was the last: from 0
    jr c,00002$
    ld c,a
    ld b,#0
    ld d,#0
    ld hl,#_ent_ref
    add hl,de
    xor a
    cpir
    jr z,00005$
00002$:
    ld hl,#_ent_ref         ; from 0 to a0 (inclusive)
    ld a,(_ent_a0)
    inc a
    ld c,a
    ld b,#0
    xor a
    cpir
    jr z,00005$
    ld a,#0xFF
    ld (_ent_f0),a
    ret
00005$:
    dec hl                  ; the zero found
    ld de,#_ent_ref
    or a
    sbc hl,de
    ld a,l
    ld (_ent_f0),a
    ret
    __endasm;
}
static uint8_t ent_alloc(uint8_t list){
    uint8_t s;
    ent_find0();s=ent_f0;
    if(s!=0xFFu){ent_ref[s]=(uint8_t)(1u<<list);ent_a0=s;return s;}
#ifdef FR_EN_TEST
    ++g_ent_drop;
#endif
    return 0xFFu;
}
#define ENT_SAME(a,b) ((a)->sw==(b)->sw&&(a)->addr==(b)->addr&&(a)->bank==(b)->bank&&(a)->lev==(b)->lev)
/* list k's cell e, built or shared: a cell of list o with the same key
 * (o 0xFF none) gives its slot */
/* The shown cells (asm, ent_lk): sh_op 0: sh_q = the cell table sh_t shows
 * at sh_e's place, or 0; 1: sh_e takes sh_q's slot when sh_q shows the same
 * (q may be 0); 2: both tables' cells at its place, table 0's first. "The
 * same": bytes 3..9 (lev sw bank addr) equal. 1, 2: sh_r 1 if it took one,
 * the slot referenced by the list of bit sh_bit too. 2 while moving: sh_r 0. */
static ent_e *sh_e;
static const ent_e *sh_q;
static uint8_t sh_op,sh_t,sh_bit,sh_r;
static void ent_lk(void) __naked {
    __asm
    push ix
    ld ix,(_sh_e)
    ld a,(_sh_op)
    or a
    jr nz,00001$
    ld a,(_sh_t)
    ld c,a
    call 00020$
    ld (_sh_q),hl
    jr 00009$
00001$:
    dec a
    jr nz,00002$
    ld hl,(_sh_q)
    call 00030$
    jr 00008$
00002$:
#if FR_NB_MOVE
    ld a,(_nb_keys)         ; moving, every cell is new (1 shared in 270): no lookup
    and #0x0F
    jr nz,00008$
#endif
    ld c,#0
    call 00020$
    call 00030$
    jr z,00007$
    ld c,#1
    call 00020$
    call 00030$
00008$:
    ld a,#0
    jr nz,00006$
00007$:
    ld a,#1
00006$:
    ld (_sh_r),a
00009$:
    pop ix
    ret
00020$:                     ; c = table: hl = its cell at ix's place, or 0
    ld l,0 (ix)
    ld h,#0
    add hl,hl
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de               ; row*20
    ld e,1 (ix)
    ld d,#0
    add hl,de
    ld de,#_ent_map
    add hl,de
    ld a,c
    or a
    jr z,00021$
    ld de,#360
    add hl,de
00021$:
    ld a,(hl)
    or a
    jr nz,00022$
    ld h,a
    ld l,a
    ret
00022$:
    dec a
    ld b,a
    add a,a
    add a,a
    add a,b
    add a,a                 ; index*10
    ld e,a
    ld d,#0
    ld hl,#_ent_sh
    ld b,#0
    add hl,bc
    ld a,(hl)               ; the shown list
    ld h,a
    ld l,#0
    add a,a
    add a,a
    add a,a
    add a,a
    ld c,a
    or a
    sbc hl,bc               ; list*240
    add hl,de
    ld de,#_ent_l
    add hl,de
    ret
00030$:                     ; hl = q or 0: Z if ix takes its slot
    ld a,h
    or l
    jr nz,00031$
    inc a
    ret
00031$:
    inc hl
    inc hl
    ld a,(hl)               ; q slot
    cp #0xFF
    jr nz,00032$
    or a
    ret
00032$:
    ld b,a
    inc hl
    ld a,(hl)
    cp 3 (ix)
    ret nz
    inc hl
    ld a,(hl)
    cp 4 (ix)
    ret nz
    inc hl
    ld a,(hl)
    cp 5 (ix)
    ret nz
    inc hl
    ld a,(hl)
    cp 6 (ix)
    ret nz
    inc hl
    ld a,(hl)
    cp 7 (ix)
    ret nz
    inc hl
    ld a,(hl)
    cp 8 (ix)
    ret nz
    inc hl
    ld a,(hl)
    cp 9 (ix)
    ret nz
    ld 2 (ix),b             ; the same: its slot, this list's too
    ld hl,#_ent_ref
    ld c,b
    ld b,#0
    add hl,bc
    ld a,(_sh_bit)
    or (hl)
    ld (hl),a
    xor a
    ret
    __endasm;
}
/* list k's cell e takes q's slot when q shows the same (q may be 0) */
static uint8_t ent_share(uint8_t k,ent_e *e,const ent_e *q){
    sh_e=e;sh_q=q;sh_bit=(uint8_t)(1u<<k);sh_op=1u;ent_lk();return sh_r;
}
static void ent_new(uint8_t k,ent_e *e);
static void ent_fill(uint8_t k,ent_e *e,const ent_e *q1,const ent_e *q2){
    if(ent_share(k,e,q1)||ent_share(k,e,q2))return;
    ent_new(k,e);
}
/* a cell no shown cell gives: a slot and its tile */
static void ent_new(uint8_t k,ent_e *e){
    e->slot=ent_alloc(k);
    if(e->slot!=0xFFu){
        ent_sword[e->slot]=(uint16_t)(fr_ent_slot[e->slot]|(e->sw&0x0800u));   /* the scenery's palette */
        ent_tile(e);
#ifdef FR_EN_TEST
        ++g_ent_built;
#endif
    }
}
/* the shown entry of table t at e's cell, or 0 */
static const ent_e *ent_at(uint8_t t,const ent_e *e){
    sh_e=(ent_e *)e;sh_t=t;sh_op=0u;ent_lk();return sh_q;
}
static void ent_map_set(uint8_t t,uint8_t on){
    nm_l=ent_l[ent_sh[t]];nm_n=ent_n[ent_sh[t]];nm_map=ent_map[t];nm_on=on;
    ent_mapw();
}
/* the name table address of view cell (row, col) */
static uint16_t nt_at(uint8_t tab,uint8_t row,uint8_t col){
    return (uint16_t)(((uint16_t)tab<<8)&0x3F00u)+((uint16_t)(3u+row)<<6)+((uint16_t)(6u+col)<<1);
}
static uint16_t nt_get(uint16_t a){
    uint8_t lo;
    VDP_CTRL=(uint8_t)a;VDP_CTRL=(uint8_t)(a>>8);
    __asm__("nop\n nop\n nop\n nop");
    lo=VDP_DATA;
    __asm__("nop\n nop\n nop\n nop");
    return (uint16_t)lo|((uint16_t)VDP_DATA<<8);
}
static void nt_put1(uint16_t a,uint16_t w){
    VDP_CTRL=(uint8_t)a;VDP_CTRL=(uint8_t)((a>>8)|0x40u);
    VDP_DATA=(uint8_t)w;VDP_DATA=(uint8_t)(w>>8);
}
/* a name word into the table at view cell (row, col), and into the map's
 * repeated edges (fr_write's columns 5 and 26, rows 2 and 21) */
static void nt_put(uint8_t tab,uint8_t row,uint8_t col,uint16_t w){
    uint16_t a=nt_at(tab,row,col);
    nt_put1(a,w);
    if(col==0u)nt_put1(a-2u,w);else if(col==19u)nt_put1(a+2u,w);
#if FR_EDGE_ROWS
    if(row==0u||row==17u){
        a=row?a+64u:a-64u;
        nt_put1(a,w);
        if(col==0u)nt_put1(a-2u,w);else if(col==19u)nt_put1(a+2u,w);
    }
#endif
}
#define ENT_WORD(s) (ent_sword[s])
/* the buffer's words at list k's cells: the slots (on) or the scenery */
static uint8_t nm_buf;                  /* a decode buffer's high byte */
static uint8_t nm_mask;                 /* mode 3: the list's reference bit */
/* list nm_l/nm_n against buffer nm_buf: nm_on 0 scenery back, 1 the slots
 * in (both only where a slot), 2 the scenery read into sw, slots cleared,
 * 3 the scenery read into sw and the slot (kept, referenced) in, except on
 * A-only cells (lev bit 7: the far fade), which are as 2 */
static void ent_bufw(void) __naked {
    __asm
    push ix
    ld ix,(_nm_l)
    ld a,(_nm_n)
    or a
    jp z,00009$
    ld b,a
00001$:
    ld a,(_nm_on)
    ld c,a                  ; c: this entry's mode
    cp #3
    jr nz,00010$
    bit 7,3 (ix)
    jr z,00010$
    ld c,#2                 ; 3 on an A-only cell: B keeps its scenery
00010$:
    ld a,c
    cp #2
    jp z,00002$
    ld a,2 (ix)
    inc a
    jp z,00008$             ; 0, 1, 3 only where a slot
    ld a,c
    cp #3
    jp nz,00002$
    ld e,2 (ix)             ; 3: the slot referenced by this list too
    ld d,#0
    ld hl,#_ent_ref
    add hl,de
    ld a,(_nm_mask)
    or (hl)
    ld (hl),a
00002$:
    ld l,0 (ix)
    ld h,#0
    add hl,hl
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de
    ld e,1 (ix)
    ld d,#0
    add hl,de
    add hl,hl               ; cell*2
    ld a,(_nm_buf)
    add a,h
    ld h,a
    ld a,c
    or a
    jp nz,00003$
    ld a,4 (ix)             ; 0: scenery back
    ld (hl),a
    inc hl
    ld a,5 (ix)
    ld (hl),a
    jp 00008$
00003$:
    cp #2
    jp z,00004$
    cp #3
    jp nz,00005$
    ld a,(hl)               ; 3: the scenery read, then as 1
    ld 4 (ix),a
    inc hl
    ld a,(hl)
    ld 5 (ix),a
    dec hl
00005$:
    push hl                 ; 1: the slot word
    ld l,2 (ix)
    ld h,#0
    add hl,hl
    ld de,#_ent_sword
    add hl,de
    ld e,(hl)
    inc hl
    ld a,(hl)
    pop hl
    ld (hl),e
    inc hl
    ld (hl),a
    jp 00008$
00004$:
    ld a,(hl)               ; 2: read the scenery
    ld 4 (ix),a
    inc hl
    ld a,(hl)
    ld 5 (ix),a
    ld 2 (ix),#0xFF
00008$:
    ld de,#10
    add ix,de
    dec b
    jp nz,00001$
00009$:
    pop ix
    ret
    __endasm;
}
static void ent_overlay(uint8_t buf,uint8_t k,uint8_t on){
    nm_l=ent_l[k];nm_n=ent_n[k];nm_buf=buf;nm_on=on;
    ent_bufw();
}
static void ent_abort(void){
    if(ej==3u||ej==4u){
        if(!(ej_nm&1u))ent_map_set(0u,0u);
        if(!(ej_nm&2u))ent_map_set(1u,0u);
    }
    if(ej_la!=0xFFu&&ej_la!=ent_sh[0]&&ej_la!=ent_sh[1])ent_rel|=(uint8_t)(1u<<ej_la);
    if(ej_lb!=0xFFu&&ej_lb!=ent_sh[0]&&ej_lb!=ent_sh[1])ent_rel|=(uint8_t)(1u<<ej_lb);
    if(ej==3u||ej==4u||ej==6u||ej==7u)ent_dirty=1u;
    ej=0u;ej_la=ej_lb=0xFFu;cj=0u;
}
/* a new view decoding into buffer buf: its monsters placed (the compose),
 * while the writer may still be on the last view (its jobs 1, 2 go on) */
static void ent_start_a(uint8_t buf,uint16_t node,uint8_t head){
    if(ej>=3u)ent_abort();               /* a rest job: the new view wins */
    ent_release();
    ent_cbegin(node,head);
    cj=5u;cj_buf=buf;
}
static uint8_t ej_bnd[ENT_NB],ej_nb;
/* The view first: a decoded view whose monsters are late goes out with the
 * nearest ones done (whole monsters, at least the nearest); the others come
 * with the next view, or the rest job. */
static uint8_t ent_wait;
#ifndef ENT_DEADLINE
#define ENT_DEADLINE 1u       /* frames a decoded view waits for all its monsters */
#endif
#ifndef ENT_VIEW_FIRST
#define ENT_VIEW_FIRST 1      /* 0: a decoded view waits for all its monsters */
#endif
#if ENT_VIEW_FIRST
static void ent_cut(void){
    uint8_t k,b;
    if(cj==5u){
        if(!c_nb)return;                     /* not even the nearest yet */
        nm_l=w_e;nm_n=w_n;nm_map=ent_cmap;nm_on=0u;ent_mapw();
        c_j=c_no;c_ph=0u;cj=8u;ent_dirty=1u;
#ifdef FR_EN_TEST
        ++g_ent_cut;
#endif
        return;
    }
    if(ej==1u&&!ej_ov&&ej_k<ent_n[ej_la]){
        for(b=0u,k=0u;k<ej_nb&&ej_bnd[k]<=ej_k;++k)b=ej_bnd[k];
        if(!b)return;
        ent_n[ej_la]=b;ent_dirty=1u;
#ifdef FR_EN_TEST
        ++g_ent_cut;
#endif
    }
}
#endif
static void ent_finish_a(void){
    static uint8_t i,buf;
    static ent_e *e;
    buf=cj_buf;cj=0u;
    ej_la=ent_free_list();
    ent_cpy(ent_l[ej_la],w_e,w_n);
    ent_n[ej_la]=w_n;
    ent_overlay(buf,ej_la,2u);
    ent_n[ej_la]=w_n;
    ej=1u;ej_k=0u;ej_buf=buf;ej_ov=0u;ej_rs=0u;ent_dirty=0u;
    for(i=0u;i<ENT_NB;++i)ej_bnd[i]=c_bnd[i];
    ej_nb=c_nb;
#ifdef FR_EN_TEST
    ++g_ent_jobs[0];
#endif
}
/* after the patches: the B layout's, the A cells' slots where B left the scenery */
static void ent_start_b(void){
    if(ej!=1u){ej=0u;return;}
    ent_release();
    ej_lb=ent_free_list();
#if ENT_B_OWN
    ent_cpy(ent_l[ej_lb],ent_l[ej_la],ent_n[ej_la]);
    ent_n[ej_lb]=ent_n[ej_la];
    ent_overlay(ej_buf,ej_lb,2u);
    ej=2u;ej_k=0u;ej_ov=0u;
#else
    /* in motion B shows A's blends (its own scenery differs a little under
     * the monsters' edges): no second build; the rest job makes B's own */
    ej=2u;ej_k=ENT_W;ej_ov=0u;ent_dirty=1u;      /* the copy in ent_work, with room */
#endif
#ifdef FR_EN_TEST
    ++g_ent_jobs[1];
#endif
}
/* at rest (both tables one view): the cells against each table's scenery */
static void ent_start_rest(uint16_t node,uint8_t head){
    ent_release();
    ent_cbegin(node,head);
    ej=6u;ent_dirty=0u;
}
static void ent_finish_rest(void){
    static uint8_t t;
    ej_la=ent_free_list();ej_lb=0xFFu;ej_lb=ent_free_list();
    for(t=0u;t<2u;++t){
        uint8_t k=t?ej_lb:ej_la;
        ent_map_set(t,1u);
        ent_cpy(ent_l[k],w_e,w_n);
        ent_n[k]=w_n;
    }
    ej=3u;ej_k=0u;ej_nm=0u;ej_np=0u;ent_dirty=0u;
#ifdef FR_EN_TEST
    ++g_ent_jobs[2];
#endif
}
static const ent_e *nm_o;               /* the list the table shows */
static uint8_t nm_no;
static uint8_t nm_tb;                   /* the table's write command high byte (0x78/0x70) */
/* ix: the entry, de: the word: (address, word) onto the queue nm_q (in
 * w_e: no compose runs while names go out). Keeps ix, bc. */
static uint8_t *nm_q;
static uint8_t nm_qn;
static void ent_nput_a(void) __naked {
    __asm
    push bc
    ld a,0 (ix)
    add a,#3
    ld l,a
    ld h,#0
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl
    add hl,hl               ; (3+row)*64
    ld a,1 (ix)
    add a,#6
    add a,a
    ld c,a
    ld b,#0
    add hl,bc
    ld a,(_nm_tb)
    add a,h
    ld b,a
    ld c,l                  ; bc: the write address
    ld hl,(_nm_q)
    ld (hl),c
    inc hl
    ld (hl),b
    inc hl
    ld (hl),e
    inc hl
    ld (hl),d
    inc hl
    ld (_nm_q),hl
    ld hl,#_nm_qn
    inc (hl)
    pop bc
    ret
    __endasm;
}
/* the queue to VRAM, each name with its edge copies (view col 0 -> map
 * col 5, 19 -> 26; row 0 -> map row 2, 17 -> 21) */
static void ent_flush(void) __naked {
    __asm
    ld a,(_nm_qn)
    or a
    ret z
    push ix
    ld b,a
    ld ix,#_w_e
00001$:
    ld l,0 (ix)
    ld h,1 (ix)
    ld e,2 (ix)
    ld d,3 (ix)
    call 00050$
    ld a,l
    and #63
    cp #12
    jr nz,00002$
    dec hl
    dec hl
    call 00050$
    inc hl
    inc hl
    jr 00003$
00002$:
    cp #50
    jr nz,00003$
    inc hl
    inc hl
    call 00050$
    dec hl
    dec hl
00003$:
    ld a,h                  ; the row: ((hl >> 6) & 31)
    ld c,l
    sla c
    rla
    sla c
    rla
    and #31
    cp #3
    jr nz,00004$
    push bc
    ld bc,#-64
    jr 00005$
00004$:
    cp #20
    jr nz,00009$
    push bc
    ld bc,#64
00005$:
    add hl,bc
    pop bc
    call 00050$
    ld a,l
    and #63
    cp #12
    jr nz,00006$
    dec hl
    dec hl
    call 00050$
    jr 00009$
00006$:
    cp #50
    jr nz,00009$
    inc hl
    inc hl
    call 00050$
00009$:
    ld de,#4
    add ix,de
    dec b
    jp nz,00001$
    pop ix
    ret
00050$:                     ; hl: address, de: word
    ld a,l
    out (#0xBF),a
    ld a,h
    out (#0xBF),a
    ld a,e
    nop
    out (#0xBE),a
    ld a,d
    nop
    nop
    nop
    out (#0xBE),a
    ret
    __endasm;
}
/* the names out: new list nm_l/nm_n over shown list nm_o/nm_no, map nm_map */
static void ent_names_new(void) __naked {
    __asm
    push ix
    ; kept[] = 0
    ld hl,#_ent_kept
    ld b,#24
    xor a
00001$:
    ld (hl),a
    inc hl
    djnz 00001$
    ; the new cells
    ld ix,(_nm_l)
    ld a,(_nm_n)
    or a
    jr z,00039$
    ld b,a
00002$:
    ld a,2 (ix)
    inc a
    jr z,00009$             ; no slot
    ld l,0 (ix)
    ld h,#0
    add hl,hl
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de
    ld e,1 (ix)
    ld d,#0
    add hl,de
    ld de,(_nm_map)
    add hl,de
    ld a,(hl)
    or a
    jr z,00005$             ; nothing shown there
    dec a
    ld c,a
    ld hl,#_ent_kept
    ld e,a
    ld d,#0
    add hl,de
    ld (hl),#1
    ld l,c
    ld h,#0
    add hl,hl
    ld d,h
    ld e,l
    add hl,hl
    add hl,hl
    add hl,de               ; j*10
    ld de,(_nm_o)
    add hl,de
    inc hl
    inc hl
    ld a,(hl)
    cp 2 (ix)
    jr z,00009$             ; the same tile already there
00005$:
    ld l,2 (ix)
    ld h,#0
    add hl,hl
    ld de,#_ent_sword
    add hl,de
    ld e,(hl)
    inc hl
    ld d,(hl)
    call _ent_nput_a
00009$:
    ld de,#10
    add ix,de
    djnz 00002$
00039$:
    pop ix
    ret
    __endasm;
}
static void ent_names_old(void) __naked {
    __asm
    push ix
    ; the shown cells no longer wanted: their scenery back
    ld ix,(_nm_o)
    ld a,(_nm_no)
    or a
    jr z,00039$
    ld b,a
    ld hl,#_ent_kept
00030$:
    ld a,2 (ix)
    inc a
    jr z,00031$
    ld a,(hl)
    or a
    jr nz,00031$
    ld e,4 (ix)
    ld d,5 (ix)
    push hl
    call _ent_nput_a
    pop hl
00031$:
    inc hl
    ld de,#10
    add ix,de
    djnz 00030$
00039$:
    pop ix
    ret
    __endasm;
}
/* table t takes list k, in steps: the new cells' names queued (1), the
 * cells left behind queued (2), then all out while t is not on screen (3) */
static void ent_names_q(uint8_t t,uint8_t k,uint8_t part){
    uint8_t o=ent_sh[t];
    nm_l=ent_l[k];nm_n=ent_n[k];nm_o=ent_l[o];nm_no=ent_n[o];nm_map=ent_map[t];
    nm_tb=t?0x70u:0x78u;
    if(part==1u){nm_q=(uint8_t *)w_e;nm_qn=0u;ent_names_new();}
    else{
        ent_names_old();
        nm_l=nm_o;nm_n=nm_no;nm_on=0u;ent_mapw();     /* the map cleared */
    }
}
static void ent_names_out(uint8_t t,uint8_t k){
    uint8_t o=ent_sh[t];
    ent_flush();
    ent_rel|=(uint8_t)(1u<<o);
    ent_sh[t]=k;
}
/* table t was written from the buffer: it shows list k (0xFF: none) */
static void ent_wrote(uint8_t t,uint8_t k){
    uint8_t o=ent_sh[t];
    if(k==0xFFu){ent_n[o]=0u;ent_rel|=(uint8_t)(1u<<o);ent_dirty=1u;return;}
    if(o!=k&&o!=ent_sh[t^1u])ent_rel|=(uint8_t)(1u<<o);
    ent_sh[t]=k;
}
/* the display phase's share: cells while the lines allow */
static void ent_work(uint8_t hidden){
    static uint8_t v;
    if(ej_bw){
        if(!ent_room(ENT_STARTB_LINES))return;
        ej_bw=0u;ent_start_b();
    }
    ent_release();
    /* its buffer decoded, and the writer's jobs for the last view done */
    if(cj==8u&&!ej&&(g_dq!=1u||cj_buf!=q_buf)&&ENT_FIN_ROOM())ent_finish_a();
    if(ej==6u&&ent_cstep()){ej=7u;return;}
    if(ej==7u&&ent_room(ENT_REST_LINES))ent_finish_rest();
    while(ej&&ej<4u&&ej_k<ent_n[ej_la]&&ent_room(ej==3u?ENT_REST_ITEM_LINES:ENT_TILE_LINES)){
#ifdef FR_EN_TEST
        v=VDP_VCOUNT;
#endif
        if(ej==1u){
            /* the shown tables' cell, when it is this very blend: kept */
            sh_e=ent_l[ej_la]+ej_k;sh_bit=(uint8_t)(1u<<ej_la);
            sh_op=2u;ent_lk();
            if(!sh_r)ent_new(ej_la,sh_e);
        }
        else if(ej==2u){
            if(ent_l[ej_la][ej_k].lev&0x80u)ent_l[ej_lb][ej_k].slot=0xFFu;   /* A only */
            else ent_fill(ej_lb,ent_l[ej_lb]+ej_k,ent_l[ej_la]+ej_k,0);
        }
        else{
            ent_e *a=ent_l[ej_la]+ej_k,*b=ent_l[ej_lb]+ej_k;
            const ent_e *q0=ent_at(0u,a),*q1=ent_at(1u,a);
            a->sw=q0?q0->sw:nt_get(0x3800u+ENT_NA(a));
            b->sw=q1?q1->sw:nt_get(0x3000u+ENT_NA(a));
            ent_fill(ej_la,a,q0,0);
            if(a->lev&0x80u)b->slot=0xFFu;      /* the far fade: A only */
#if ENT_B_OWN_REST
            else ent_fill(ej_lb,b,q1,a);
#else
            else{                               /* B shows A's blend: half the work, twice the rate */
                b->slot=a->slot;
                if(b->slot!=0xFFu)ent_ref[b->slot]|=(uint8_t)(1u<<ej_lb);
            }
#endif
        }
        ++ej_k;
#ifdef FR_EN_TEST
        v=(uint8_t)(VDP_VCOUNT-v);if(v>g_ent_tmax)g_ent_tmax=v;
        if(ej==1u&&v>g_ent_tt[15])g_ent_tt[15]=v;
        if(ej==3u&&v>g_ent_tt[13])g_ent_tt[13]=v;
#endif
    }
#if !ENT_B_OWN
    if(ej==2u&&!ej_ov){
        if(!ent_room(ENT_BCOPY_LINES))return;
        ent_cpy(ent_l[ej_lb],ent_l[ej_la],ent_n[ej_la]);
        ent_n[ej_lb]=ent_n[ej_la];
        nm_mask=(uint8_t)(1u<<ej_lb);
        ent_overlay(ej_buf,ej_lb,3u);
        ej_ov=1u;
    }
#endif
    if((ej==1u||ej==2u)&&ej_k>=ent_n[ej_la]&&!ej_ov){
        ent_overlay(ej_buf,ej==1u?ej_la:ej_lb,1u);ej_ov=1u;
    }
    if(ej==3u&&ej_k>=ent_n[ej_la])ej=4u;
    if(ej==4u){
        uint8_t tq=(uint8_t)(ej_nm&1u),kq=tq?ej_lb:ej_la;
#ifdef FR_EN_TT
        uint8_t t0=VDP_VCOUNT;
#endif
        if(ej_np==0u&&ent_room(ENT_NAMES_LINES)){ent_names_q(tq,kq,1u);ej_np=1u;ENT_TT(4)}
        if(ej_np==1u&&ent_room(ENT_NAMES_LINES)){ent_names_q(tq,kq,2u);ej_np=2u;ENT_TT(4)}
        if(ej_np==2u&&tq==hidden&&ent_room(ENT_FLUSH_LINES)){
            ent_names_out(tq,kq);ej_np=0u;
            ENT_TT(4)
            ej_nm|=(uint8_t)(1u<<tq);
        }
        if(ej_nm==3u){ej=0u;ej_la=ej_lb=0xFFu;}
    }
    /* the next view's compose: after the writer's jobs (they hold a view up) */
    if(cj==5u&&ent_cstep()){
        cj=8u;
        if(!ej&&(g_dq!=1u||cj_buf!=q_buf)&&ENT_FIN_ROOM())ent_finish_a();
    }
}
#define ENT_A_READY() (ej==1u&&ej_ov)
#define ENT_B_READY() (!ej_bw&&(ej!=2u||ej_ov))
#define ENT_B_PEND() (ej_bw||(ej==2u&&!ej_ov))
#endif

/* g_vo_n bytes from src to the VDP data port (display off: full speed) */
static uint8_t g_vo_n;
static void vdp_out(const uint8_t *src) __naked {
    (void)src;
    __asm
    ld a,(_g_vo_n)          ; src in hl (sdcccall 1)
    ld b,a
    ld c,#0xBE
    otir
    ret
    __endasm;
}

/* A frame record, mapped into slot 2: count, offsets, patterns. */
static const uint8_t *en_rec(uint16_t r){
    const uint16_t *e;
    uint16_t bank,addr;
    map2((uint16_t)(FR_EN_IDX_BANK+(r>>12)));
    e=(const uint16_t *)(0x8000u+((r&0x0FFFu)<<2));
    bank=e[0];addr=e[1];                 /* both before the remap */
    map2(bank);
    return (const uint8_t *)addr;
}

/* What is drawn: up to EN_DRAW monsters, nearest first, their frames'
 * sprites together no more than a set (EN_SET = the packer's limit); a
 * farther one takes a smaller rung of its ladder to fit, or is left out.
 * The sprite zoom is the whole screen's: when the nearest one is zoomed,
 * the others take rungs for half their height. A composition goes up into
 * the set not on screen, then the SAT moves to it. */
#define EN_SET 10u                   /* pairs a set (the packer's sprite limit) */
#define EN_DRAW 5u
#define EN_UP_CHUNK 2u               /* pairs a blank while the view decodes (~9 lines each) */
#define EN_THINK_LAST 0x50u          /* ... and a think no later than this */
#define EN_LAST_LINE 0x60u           /* a task starts no later (~40 lines each at most) */
static uint8_t c_ns,c_zoom,c_obj[EN_DRAW],c_n[EN_DRAW];   /* the one wanted */
static uint16_t c_rec[EN_DRAW];
static uint8_t u_ns,u_zoom,u_obj[EN_DRAW];                 /* the one uploading */
static uint16_t u_rec[EN_DRAW];
static uint8_t u_on,u_s,u_i,u_k;     /* uploading: slot, its pair, pairs done */
static uint8_t s_ns,s_zoom,s_obj[EN_DRAW],s_n[EN_DRAW],s_first[EN_DRAW];   /* the one shown */
static en_t *s_op[EN_DRAW];          /* ... en + s_obj (the blank has no time to multiply) */
static uint16_t s_rec[EN_DRAW];
static uint8_t e_set;                /* first pair of the set on screen: 0 or EN_SET */
static uint8_t e_flip;               /* 1: the upload is whole, to be shown */
static uint8_t e_cdirty;             /* a projection changed: compose again */
static int8_t e_ls[4*EN_SET];        /* the shown sprites, 4 bytes each: x, y - 1
                                      * from the feet (zoomed), pattern, x of its middle */
static uint8_t e_lh;                 /* their height, 16 or 32 */
#if !FR_EN_TILES
static void en_compose(void){
    static uint8_t ord[EN_NO],no,i,j,used,t,ls,lod,n,z;
    static uint16_t rec,ol,stride;
    static const en_t *o;
    no=0u;used=0u;z=0u;rec=0u;
    for(i=0u;i<EN_NO;++i){
        if(!e_vis[i])continue;
        ol=en[i].len;
        for(j=no;j&&en[ord[j-1u]].len>ol;--j)ord[j]=ord[j-1u];
        ord[j]=i;++no;
    }
    if(no){o=en+ord[0];z=(uint8_t)(fr_en_lodsel[((uint16_t)o->type<<7)+o->h]>>7);}
    c_ns=0u;
    for(j=0u;j<no&&c_ns<EN_DRAW&&used<EN_SET;++j){
        o=en+ord[j];t=o->type;
        ls=fr_en_lodsel[((uint16_t)t<<7)+(z?(uint8_t)(o->h>>1):o->h)];
        if(ls==0xFFu)continue;
        lod=(ls&0x80u)?(uint8_t)(fr_en_tlods[t]-1u):ls;
        /* one rung down is one stride back: a multiply once, not a rung
         * (with many monsters on screen the set fills and the far ones
         * walked down every rung, ~150 lines) */
        ls=st_fr[o->st];if(ls>=fr_en_tnfr[t])ls=0u;   /* a sheet type has no pain or death frames */
        rec=e_lb[t][lod]+e_ro[t][o->rot]+ls;
        stride=e_lb[t][1]-e_lb[t][0];
        for(i=4u;;){                       /* 4 rungs down at most, then it is left out */
            n=*en_rec(rec);
            if(n>EN_SET)n=EN_SET;
            if((uint8_t)(used+n)<=EN_SET)break;
            if(!lod||!--i){n=0u;break;}
            --lod;rec-=stride;
        }
        if(!n)continue;
        c_obj[c_ns]=ord[j];c_rec[c_ns]=rec;c_n[c_ns]=n;used+=n;++c_ns;
    }
    c_zoom=z;
    /* the same frames as on screen: nothing to upload */
    if(c_ns==s_ns&&(c_zoom==s_zoom||!c_ns)){
        for(i=0u;i<c_ns;++i)if(c_obj[i]!=s_obj[i]||c_rec[i]!=s_rec[i])break;
        if(i==c_ns)return;
    }
    if(!c_ns){s_ns=0u;return;}
    u_ns=c_ns;u_zoom=c_zoom;
    for(i=0u;i<c_ns;++i){u_obj[i]=c_obj[i];u_rec[i]=c_rec[i];}
    u_on=1u;u_s=u_i=u_k=0u;
}
/* The uploaded composition goes on screen: its sprites' offsets for en_sat. */
static void en_flip(void){
    static const uint8_t *p,*pp;
    static int8_t *q,dx,dy;
    static uint8_t n,s,half;
    q=e_ls;
    e_set^=EN_SET;
    s_ns=u_ns;s_zoom=u_zoom;
    e_lh=s_zoom?32u:16u;
    half=s_zoom?8u:4u;
    pp=fr_en_pair+e_set;
    for(s=0u;s<s_ns;++s){
        s_obj[s]=u_obj[s];s_rec[s]=u_rec[s];s_op[s]=en+u_obj[s];
        s_first[s]=(uint8_t)((uint8_t)(q-e_ls)>>2);
        p=en_rec(s_rec[s]);
        n=*p++;
        if(n>EN_SET)n=EN_SET;
        s_n[s]=n;
        for(;n;--n,p+=2,q+=4){
            dx=(int8_t)p[0];dy=(int8_t)p[1];
            if(s_zoom){dx<<=1;dy<<=1;}
            q[0]=dx;q[1]=(int8_t)(dy-1);q[2]=(int8_t)*pp++;q[3]=(int8_t)(dx+half);
        }
    }
    u_on=0u;e_flip=0u;++g_en_ups;
}

#endif
/* The SAT entries of one shown monster (g_sat_n sprites at g_sat_ls) at
 * its anchor, appended at g_sat_yp / g_sat_xp: a sprite whose middle's
 * view column is behind a wall (g_sat_cm), off the 0..255 x range or above
 * or below the window is left out, as is a Y of 0xD0 (the list's end). In:
 * g_sat_vx (view x of the feet), g_sat_ax (SAT x of the feet), g_sat_ay (y
 * of the feet less the window's top cut-off), g_sat_r (the y range kept),
 * g_sat_off (back to SAT y). Counts in g_sat_k. C does this at ~600 cycles
 * a sprite; this, ~200. */
static int16_t g_sat_vx,g_sat_ax,g_sat_ay;
static uint8_t g_sat_r,g_sat_off,g_sat_k,g_sat_n;
#ifdef FR_GUN
#define HUD_MAX (FR_GUN_N+FR_FLASH_N+PUFF_N)
#else
#define HUD_MAX 0u
#endif
static uint8_t g_sat_ys[EN_SET+1u+HUD_MAX],g_sat_xs[2u*(EN_SET+HUD_MAX)];
static uint8_t *g_sat_yp,*g_sat_xp;
static const uint8_t *g_sat_cm;
static const int8_t *g_sat_ls;
#if !FR_EN_TILES
static void en_sat(void) __naked {
    __asm
    ld a,(_g_sat_n)
    or a
    ret z
    ld b,a
    ld hl,(_g_sat_ls)
00001$:
    push bc
    push hl
    ; the view column of the middle, clamped to 0..159, seen?
    inc hl
    inc hl
    inc hl
    ld a,(hl)
    ld e,a
    add a,a
    sbc a,a
    ld d,a
    ld hl,(_g_sat_vx)
    add hl,de
    bit 7,h
    jr z,00010$
    ld l,#0
    jr 00011$
00010$:
    ld a,h
    or a
    jr nz,00012$
    ld a,l
    cp #160
    jr c,00011$
00012$:
    ld l,#159
00011$:
    ld a,l
    rrca
    rrca
    rrca
    and #0x1F
    ld e,a
    ld d,#0
    ld hl,(_g_sat_cm)
    add hl,de
    ld a,(hl)
    or a
    jp z,00090$
    ; x: 0..255
    pop hl
    push hl
    ld a,(hl)
    ld e,a
    add a,a
    sbc a,a
    ld d,a
    ld hl,(_g_sat_ax)
    add hl,de
    ld a,h
    or a
    jp nz,00090$
    ld c,l
    ; y: in the window, not 0xD0
    pop hl
    push hl
    inc hl
    ld a,(hl)
    ld e,a
    add a,a
    sbc a,a
    ld d,a
    ld hl,(_g_sat_ay)
    add hl,de
    ld a,h
    or a
    jp nz,00090$
    ld a,(_g_sat_r)
    ld d,a
    ld a,l
    cp d
    jp nc,00090$
    ld hl,#_g_sat_off
    add a,(hl)
    cp #0xD0
    jp z,00090$
    ld hl,(_g_sat_yp)
    ld (hl),a
    inc hl
    ld (_g_sat_yp),hl
    pop hl
    push hl
    inc hl
    inc hl
    ld b,(hl)
    ld hl,(_g_sat_xp)
    ld (hl),c
    inc hl
    ld (hl),b
    inc hl
    ld (_g_sat_xp),hl
    ld hl,#_g_sat_k
    inc (hl)
00090$:
    pop hl
    ld de,#4
    add hl,de
    pop bc
    dec b
    jp nz,00001$
    ret
    __endasm;
}

/* In the blank: the patterns (when an upload is on and the blank has room),
 * then the SAT. may_upload: no name write in this blank. */
#endif
static uint8_t e_bvh=0xFFu,e_sat0,e_fc;
/* Fog in time: the scenery darkens with distance, so a far monster is
 * left out of some frames (3 in 4 shown, then 1 in 2), each on its own
 * phase; the eye averages it to a dimmer monster. EN_FOG 0: off. */
#ifndef EN_FOG
#define EN_FOG 1
#endif
#define EN_FOG_NEAR 1600u            /* 1/64 cell: ~300 units, always shown */
#define EN_FOG_FAR 2800u             /* ~525 units: from here, every other frame */
#ifdef FR_GUN
/* The shotgun's drop below its rest by tics since the shot (Doom: the
 * flash 7 tics, then the pump, S_SGUN2..9, 41 tics): a kick, then a dip
 * that stands in for the pump frames (too big for the sprites) */
static const uint8_t gun_dy[GUN_COOL+1u]={
    4,4,3,3,2,2,2, 2,3,4,5,6,7,8,8,9,9,9,9,9,9,9,9,9,9,9,8,8,7,6,5,4,4,3,3,2,2,1,1,1,0,0};
/* The HUD's SAT entries, ahead of the monsters': the gun (half size when
 * the sprite zoom is on, which doubles it), its flash, the wall puffs. */
static void hud_piece(const uint8_t *p,uint8_t n,uint8_t dy){
    for(;n;--n,p+=3){
        *g_sat_yp++=(uint8_t)(23u+p[1]+dy);
        *g_sat_xp++=(uint8_t)(48u+p[0]);*g_sat_xp++=p[2];
        ++g_sat_k;
    }
}
static uint8_t hud_k,hud_t=254u,hud_zm,hud_pf;   /* the entries made, and what they show */
static void hud_sat(uint8_t scroll,int8_t vscroll){
    static uint8_t dy,i,zm;
    static int16_t rel;
#if FR_EN_TILES
    zm=1u;                             /* the gun is the only sprite: half size, zoomed */
#else
    zm=(uint8_t)(s_zoom&&s_ns);
#endif
    /* the same as last blank: its entries are still in the SAT's first
     * slots (the monsters' go after them) */
    if(g_gun_t==hud_t&&zm==hud_zm&&!hud_pf)return;
    hud_t=g_gun_t;hud_zm=zm;hud_pf=0u;
    g_sat_yp=g_sat_ys;g_sat_xp=g_sat_xs;g_sat_k=0u;
    dy=g_gun_t<=GUN_COOL?gun_dy[g_gun_t]:0u;
    if(g_gun_t<7u){                    /* the flash over the muzzle: ahead of the gun */
        if(zm)hud_piece(fr_hflash_spr,FR_HFLASH_N,dy);else hud_piece(fr_flash_spr,FR_FLASH_N,dy);
    }
    if(zm)hud_piece(fr_hgun_spr,FR_HGUN_N,dy);else hud_piece(fr_gun_spr,FR_GUN_N,dy);
    for(i=0u;i<PUFF_N;++i){
        if(!pf_t[i])continue;
        --pf_t[i];
        hud_pf=1u;                     /* a puff moves with the view: redo next blank */
        rel=(int16_t)((pf_a[i]-((uint16_t)g_en_vhead<<FR_HEADING_SHIFT))&511u);
        if(rel>=256)rel-=512;
        if(rel<-FR_EN_TANX_HALF||rel>FR_EN_TANX_HALF)continue;
        /* the horizon: view y 72; it rises a little as it fades */
        *g_sat_yp++=(uint8_t)(72+24-1-3-vscroll-(int8_t)((PUFF_LIFE-pf_t[i])>>2));
        *g_sat_xp++=(uint8_t)(48+fr_en_tanx[(uint8_t)(rel+FR_EN_TANX_HALF)]-3+(int8_t)scroll);
        *g_sat_xp++=FR_PUFF_PAIR;
        ++g_sat_k;
    }
    hud_k=g_sat_k;
    vram_addr(0x3F00u);g_vo_n=hud_k;vdp_out(g_sat_ys);
    vram_addr(0x3F80u);g_vo_n=(uint8_t)(hud_k<<1);vdp_out(g_sat_xs);
}
#endif
#if !FR_EN_TILES
/* every shown monster's SAT entries (statics: en_blank's locals live on
 * the stack, which SDCC makes ~4x slower) */
static en_t *e_so;
static int16_t b_ax,b_ay;            /* SAT x of view x 0; y offset */
static void en_sat_all(void){
    static uint8_t k,s;
    for(k=0u,s=e_sat0;k<s_ns;++k){
        e_so=s_op[s];
        if(e_so->vis){
#if EN_FOG
            if(e_so->len>=EN_FOG_NEAR){
                uint8_t ph=(uint8_t)(e_fc+s_obj[s]);
                if(e_so->len>=EN_FOG_FAR?(ph&1u):!(ph&3u))goto next;
            }
#endif
            g_sat_vx=e_so->px;
            g_sat_ax=b_ax+e_so->sx;
            g_sat_ay=b_ay+e_so->vyf;
            g_sat_cm=e_so->cm;
            g_sat_ls=e_ls+((uint8_t)(s_first[s]<<2));
            g_sat_n=s_n[s];
            en_sat();
        }
next:
        if(++s>=s_ns)s=0u;
    }
}
static void en_blank(uint8_t may_upload,uint8_t scroll,int8_t vscroll){
    const uint8_t *p;
    uint8_t n,k,z,v,s;
    const en_t *o;
    if(u_on&&!e_flip){
        /* the composition goes into the set not on screen, EN_UP_CHUNK
         * pairs a blank while the view decodes (all at once when it is
         * idle); the next display phase moves the SAT to it once it is
         * whole. One started is finished first, then the latest is taken. */
        v=VDP_VCOUNT;
        if(may_upload&&v>=BLANK_LINE&&v<0xC0u){
            k=g_dq?EN_UP_CHUNK:EN_SET;
            z=(uint8_t)(e_set^EN_SET);
            while(k&&u_s<u_ns){
                p=en_rec(u_rec[u_s]);
                n=*p;
                if(n>EN_SET)n=EN_SET;
                p+=1u+(uint8_t)(n<<1)+((uint16_t)u_i<<6);
                vram_addr((uint16_t)(0x2000u+((uint16_t)fr_en_pair[z+u_k]<<5)));
                g_vo_n=64u;vdp_out(p);
                ++u_k;--k;
                ++u_i;
                if(u_i>=n){u_i=0u;++u_s;}
                /* ~9 lines a pair: a whole set (the view idle) stops short of
                 * the window, the rest next blank */
                v=VDP_VCOUNT;
                if(v<BLANK_LINE||v>=0xD4u)break;
            }
            if(u_s>=u_ns)e_flip=1u;
        }else ++g_en_defer;
    }
#ifndef FR_GUN
    if(!s_ns){
        if(g_en_shown){vram_addr(0x3F00u);VDP_DATA=0xD0u;g_en_shown=0u;}
        return;
    }
#endif
    /* the SAT: the shown sprites at this blank's anchors (en_sat), nearest
     * first, so the 8-a-line limit drops a farther one's */
    /* the view turned since a monster's projection: move it across by
     * its bearing (the full projection, round robin, catches up on the
     * rest); the wall columns stay with it */
    v=VDP_VCOUNT;
    if(g_en_vhead!=e_bvh&&v>=BLANK_LINE&&v<0xE0u){   /* not after a name write: next blank */
        uint8_t vh=g_en_vhead;
        en_t *w;
        int16_t rel;
        e_bvh=vh;
        for(s=0u;s<s_ns;++s){
            w=s_op[s];
            if(!w->vis||w->pvh==vh)continue;
            rel=(int16_t)((w->bear-((uint16_t)vh<<FR_HEADING_SHIFT))&511u);
            if(rel>=256)rel-=512;
            if(rel<-FR_EN_TANX_HALF)rel=-FR_EN_TANX_HALF;else if(rel>FR_EN_TANX_HALF)rel=FR_EN_TANX_HALF;
            w->sx=fr_en_tanx[(uint8_t)(rel+FR_EN_TANX_HALF)];
            w->pvh=vh;
        }
    }
#ifdef FR_GUN
    hud_sat(scroll,vscroll);           /* first: the 8-a-line limit drops a monster's, not the gun's */
#define HUD_K hud_k
#else
#define HUD_K 0u
#endif
    g_sat_yp=g_sat_ys;g_sat_xp=g_sat_xs;g_sat_k=0u;
    g_sat_r=(uint8_t)(143u+e_lh);
    g_sat_off=(uint8_t)(24u-e_lh);
    /* the order turns each frame, so on a line of more than 8 sprites the
     * hardware leaves out a different one each frame (a flicker, not a
     * hole) */
    if(++e_sat0>=s_ns)e_sat0=0u;
    if(!s_ns)goto done;
    ++e_fc;
    /* after a name write the blank is nearly gone, and this takes up to
     * ~8 lines a monster: the SAT stays as it was for this frame (the
     * monsters a view behind for a frame, not black lines at the top) */
    v=VDP_VCOUNT;
    if(v<BLANK_LINE||v>=0xE8u)goto done_old;
    b_ax=(int16_t)(48+(int8_t)scroll);b_ay=(int16_t)e_lh-vscroll;
    en_sat_all();
done:
    k=g_sat_k;
    g_sat_ys[k]=0xD0u;
    vram_addr((uint16_t)(0x3F00u+HUD_K));
    g_vo_n=(uint8_t)(k+1u);vdp_out(g_sat_ys);
    if(k){vram_addr((uint16_t)(0x3F80u+(uint8_t)(HUD_K<<1)));g_vo_n=(uint8_t)(2u*k);vdp_out(g_sat_xs);}
#if FR_EN_TILES
    shadow_VDP_R1|=0x01u;
#else
    if(s_zoom&&s_ns)shadow_VDP_R1|=0x01u;else shadow_VDP_R1&=(uint8_t)~0x01u;
#endif
    g_en_shown=k;
done_old:;
}

#else
/* the blank's share with the monsters in the picture: the HUD's sprites only */
static void en_blank(uint8_t may_upload,uint8_t scroll,int8_t vscroll){
    (void)may_upload;(void)scroll;(void)vscroll;
#ifdef FR_GUN
    hud_sat(scroll,vscroll);
    vram_addr((uint16_t)(0x3F00u+hud_k));
#else
    vram_addr(0x3F00u);
#endif
    VDP_DATA=0xD0u;
    shadow_VDP_R1|=0x01u;
}
#endif
/* The display phase's leftover: tasks while the line counter allows, at
 * most 4 a frame: fireballs in flight (every frame), then alternately a
 * monster's think (round robin) and the drawing's work (show an upload,
 * project a changed monster, compose). */
static uint8_t e_ti,e_pi,e_alt,e_pstreak,e_starve,en_early;
#ifndef EN_STARVE
#define EN_STARVE 1u                 /* frames with no task before the tasks go first */
#endif
#ifdef FR_EN_TEST
volatile uint8_t g_en_tmax[5];       /* longest task, lines: ball, flip, project, compose, think */
volatile uint8_t g_en_lk[3];        /* last task to end past the window: kind, start, end */
#define TASK_END(k) {uint8_t e=VDP_VCOUNT,d=(uint8_t)(e-v);if(d>g_en_tmax[k])g_en_tmax[k]=d;if(!on_window(e)){g_en_lk[0]=k;g_en_lk[1]=v;g_en_lk[2]=e;}}
#else
#define TASK_END(k)
#endif
static void en_tasks(void){
    static uint8_t n,v,i,was;
    g_tacc+=35u;                       /* 35 tics in 60 frames */
    if(g_tacc>=60u){g_tacc-=60u;++g_tic;if(g_gun_t<255u)++g_gun_t;}
    v=VDP_VCOUNT;
    /* the view had it all: while you move it nearly always does (a new
     * view every few frames, each a few frames to decode), so after
     * EN_STARVE such frames the main loop calls this before the decode */
    if(!on_window(v)||v>=EN_LAST_LINE){if(e_starve<255u)++e_starve;return;}
    g_ppx=(int16_t)((((uint16_t *)&g_px)[1]<<6)|(((uint8_t *)&g_px)[1]>>2));   /* 1/64 cell */
    g_ppy=(int16_t)((((uint16_t *)&g_py)[1]<<6)|(((uint8_t *)&g_py)[1]>>2));
    /* a new view: the shown monsters move with it, first task (en_shift) */
    if(g_en_vnode!=e_pnode||g_en_vhead!=e_phead){
        uint16_t ox=e_vgx,oy=e_vgy;
        uint8_t same=(uint8_t)(g_en_vhead==e_phead&&e_pnode!=NONE);
        e_pnode=g_en_vnode;e_phead=g_en_vhead;
        en_view();
#ifndef EN_SHIFT
#define EN_SHIFT 1
#endif
        if(EN_SHIFT&&same){
            int16_t dx=(int16_t)(e_vgx-ox),dy=(int16_t)(e_vgy-oy);
            if(dx>-4&&dx<4&&dy>-4&&dy<4)en_shift(dx,dy);
        }
        memset(e_dirty,1,sizeof e_dirty);e_ndirty=EN_NO;
    }
    /* ahead of the decode: one task, the view's turn comes next */
    for(n=0u;n<(en_early?1u:4u);++n){
        v=VDP_VCOUNT;
        if(!on_window(v)||v>=EN_LAST_LINE)break;
        e_starve=0u;
        ++g_en_tasks;
        /* the shot first: it should feel instant (it waits for an early
         * enough line) */
        if(g_fire_req&&v<EN_SHOOT_LAST){
            g_fire_req=0u;
            if(g_gun_t>=GUN_COOL){g_gun_t=0u;en_shoot();TASK_END(0)continue;}
        }
        if(e_spend){en_shift_apply();TASK_END(2)continue;}
        if(e_hn&&v<EN_THINK_LAST){--e_hn;en_damage(e_hit[e_hn],e_hdm[e_hn]);TASK_END(0)continue;}
        if(!n&&FR_EN_BALLS){
            was=0u;
            for(i=FR_EN_N;i<EN_NO;++i)if(en[i].flags&F_ACTIVE){en_think(i);was=1u;}
            if(was){TASK_END(0)continue;}
        }
        if(!e_alt){
#if !FR_EN_TILES
            if(e_flip){en_flip();e_cdirty=1u;e_alt=1u;TASK_END(1)continue;}
#endif
            for(i=e_ndirty?EN_NO:0u;i;--i){
                if(e_dirty[e_pi])break;
                ++e_pi;
                if(e_pi>=EN_NO)e_pi=0u;
            }
            /* compose after every two projections even while more wait,
             * so poses and new monsters keep coming */
#if FR_EN_TILES
            if(e_cdirty){e_cdirty=0u;ent_dirty=1u;}
#endif
#if !FR_EN_TILES
            if(e_cdirty&&!u_on&&(!i||e_pstreak>=2u)&&v<EN_THINK_LAST){   /* a compose can take ~90 lines too */e_cdirty=0u;e_pstreak=0u;en_compose();e_alt=1u;TASK_END(3)continue;}
#endif
            if(i){
                was=en[e_pi].vis;
                e_dirty[e_pi]=0u;--e_ndirty;en_project(e_pi);
                e_vis[e_pi]=en[e_pi].vis;
                {
                    const en_t *w=en+e_pi;
                    uint8_t l1=0xFFu,l2=0xFFu;
                    if(w->vis){
                        const uint8_t *ls=fr_en_lodsel+((uint16_t)w->type<<7);
                        l1=ls[w->h];l2=ls[(uint8_t)(w->h>>1)];
                    }
#if FR_EN_TILES
                    if(w->vis&&(e_kx[e_pi]!=(uint8_t)((w->sx+4)>>3)||e_ky[e_pi]!=(uint8_t)(w->vyf>>3))){
                        e_kx[e_pi]=(uint8_t)((w->sx+4)>>3);e_ky[e_pi]=(uint8_t)(w->vyf>>3);e_cdirty=1u;
                    }
#endif
                    if(was!=w->vis||(w->vis&&(e_krot[e_pi]!=w->rot||e_kst[e_pi]!=w->st||e_kl[e_pi]!=l1||e_kl2[e_pi]!=l2))){
                        e_cdirty=1u;
                        e_krot[e_pi]=w->rot;e_kst[e_pi]=w->st;e_kl[e_pi]=l1;e_kl2[e_pi]=l2;
                    }
                }
                if(++e_pi>=EN_NO)e_pi=0u;  /* the next one gets the next turn */
                ++e_pstreak;
                if(e_pstreak&1u)continue;  /* projections first: they keep the sprites on the scenery */
                e_alt=1u;                  /* but a think every second one */
                TASK_END(2)
                continue;
            }
        }
        if(v>=EN_THINK_LAST)break;  /* a think can take ~90 lines */
        e_alt=0u;
        i=e_ti;
        ++e_ti;
        if(e_ti>=FR_EN_N)e_ti=0u;
        en_think(i);
        TASK_END(4)
    }
    if(!n&&e_starve<255u)++e_starve;
}
static void en_init(void){
    uint8_t c,i,k;
    en_t *o;
    for(i=0u;i<EN_TYPES;++i){
        for(k=0u;k<18u;++k)e_lb[i][k]=fr_en_tbase[i]+(uint16_t)k*fr_en_tnrot[i]*fr_en_tnfr[i];
        for(k=0u;k<8u;++k)e_ro[i][k]=(uint8_t)(k*fr_en_tnfr[i]);
    }
    for(c=0u;c<20u;++c)e_cdir[c]=(int8_t)((fr_en_atan[(uint8_t)(c<<3)+4u]+1)>>1);
    for(i=0u,o=en;i<EN_NO;++i,++o){
        memset(o,0,sizeof *o);
        o->movedir=DI_NONE;
        EN_DIRTY(i)
        if(i>=FR_EN_N){o->type=FR_EN_BALL_TYPE;o->kind=K_BALL;continue;}
        o->type=fr_en_type[i];o->kind=fr_en_tkind[o->type];
        o->x=fr_en_x0[i];o->y=fr_en_y0[i];o->yaw=fr_en_yaw0[i];
        o->node=node_at((uint16_t)((o->x+32)>>6),(uint16_t)((o->y+32)>>6));
        o->z=zq(o->node);
        o->flags=(uint8_t)(F_ACTIVE|fr_en_flags0[i]);
        o->zone=fr_en_zone[i];
        o->st=k_spawn[o->kind];
        o->tics=(uint8_t)(1u+rnd()%st_tics[o->st]);   /* P_SpawnMapThing */
        o->react=8u;                                     /* mobjinfo reactiontime */
        o->hp=k_hp[o->kind];
        en_mirror(i,o);
    }
}
#endif

/* --- boot check / error screen --------------------------------------------- */
static const uint8_t g_sig[16]={'G','G','X','1','-','F','R','E','E','R','O','A','M','-','O','K'};
static uint8_t ggx_ok(void){
    map2(FR_SIG_BANK);
    if(memcmp((const void *)0x8000u,g_sig,16u))return 0u;
    if(*(const uint16_t *)0x8010u!=FR_SIG_BANK)return 0u;
    map2(FR_SIG_BANK&0xFFu);
    return (uint8_t)(memcmp((const void *)0x8000u,g_sig,16u)!=0);
}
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
        "GG-X CART","","THIS ROM","NEEDS THE GG-X","MAPPER  ENUM 3","",
        "EMULATOR HAS NO","GG-X SUPPORT","","USE MESENCE GG-X"};
    uint8_t i,k,y,t;
    static const uint16_t pal[4]={0x0003u,0x0FFFu,0x0003u,0x0FFFu};
    DISPLAY_OFF;
    map2(0u);
    set_bkg_palette(0u,1u,(const palette_color_t *)pal);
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
        vram_addr((uint16_t)(0x3800u+(uint16_t)(NT_ROW0+3u+i)*64u+(6u+1u)*2u));
        for(;*s;++s){VDP_DATA=glyph(*s);VDP_DATA=0u;}
    }
    set_scroll(0u);
    DISPLAY_ON;
    for(;;){}
}

/* --- areas (tools/meshbake/areas.py) ---------------------------------------- */
/* Each area has its own first palette and tiles FR_AREA_SHARED..359 (its
 * own); tiles below are shared. A spot in a buffer (bit 7 of its area byte)
 * shows a view on the shared tiles only, so while both name tables hold
 * buffer views the next area's tiles stream into VRAM unseen, a few a blank.
 * A view outside the buffer waits until its area's tiles are whole. The
 * palette changes in the blank that writes the first view of its area. */
#ifndef FR_AREAS
#define FR_AREAS 0
#endif
#if FR_AREAS
uint8_t ar_pal;          /* area whose palette is in CRAM */
uint8_t ar_tiles;        /* area whose own tiles are whole in VRAM, 0xFF none */
uint8_t ar_str=0xFFu;    /* area streaming, 0xFF none */
uint8_t ar_k;            /* its tiles written */
uint8_t ar_ta,ar_tb;     /* area bytes of the views in tables A and B */
uint8_t ar_q,ar_w;       /* of the decoded view, of the writer's */
static uint8_t ar_want=0xFFu;   /* of the player's spot */
static uint16_t ar_wnode=0xFFFFu;
volatile uint8_t g_ar_wait;     /* test: frames a view waited for its tiles */
static uint8_t ar_ws;           /* frames the decoded view has waited */
static uint8_t area_of(uint16_t node){
    map2(FR_AREA_BANK);
    return *(const uint8_t *)(0x8000u+node);
}
static uint8_t ar_ready(uint8_t b){
    return (uint8_t)((b&0x80u)||b==ar_tiles);
}
static uint8_t g_ar_n;
static void ar_out(const uint8_t *src) __naked {
    (void)src;
    __asm
    ld a,(_g_ar_n)          ; src in hl (sdcccall 1)
    ld b,a
    ld c,#0xBE
    otir
    ret
    __endasm;
}
/* The area's first palette into CRAM 0-15 (in a blank). */
static void ar_palette(uint8_t a){
    map2((uint16_t)(FR_AREA_BANK+1u+a));
    VDP_CTRL=0x00u;VDP_CTRL=0xC0u;
    g_ar_n=32u;ar_out((const uint8_t *)(0x8000u+FR_AREA_OWN*32u));
    ar_pal=a;
}
/* Up to n of the streaming area's tiles, while the blank lasts. */
static void ar_stream(uint8_t n){
    uint8_t v;
    if(ar_str==0xFFu)return;
    /* a table shows the old area's own tiles: wait, unless a view has been
     * waiting long (a jump past the buffer: a moment of wrong tiles, not a hang) */
    if(!(ar_ta&ar_tb&0x80u)&&ar_ws<20u)return;
    map2((uint16_t)(FR_AREA_BANK+1u+ar_str));
    while(n){
        v=VDP_VCOUNT;
        if(v<BLANK_LINE||v>=0xE8u)break;
        if(!ar_k)ar_tiles=0xFFu;
        vram_addr((uint16_t)((FR_AREA_SHARED+(uint16_t)ar_k)<<5));
        g_ar_n=32u;ar_out((const uint8_t *)(0x8000u+((uint16_t)ar_k<<5)));
        ++ar_k;--n;
        if(ar_k>=FR_AREA_OWN){ar_tiles=ar_str;ar_str=0xFFu;break;}
    }
}
/* The area's palette animation (pack_persp.py anim_block), in the blank:
 * every 4 frames the lamps take the next of 30 breath steps (2 s); every 32
 * the poison's 4 entries turn their colours round one place, so the
 * ripples baked into it flow. */
static uint8_t an_t,an_ph,an_l;
static void cram_word(uint8_t idx,const uint8_t *w){
    VDP_CTRL=(uint8_t)(idx<<1);VDP_CTRL=0xC0u;
    VDP_DATA=w[0];VDP_DATA=w[1];
}
static void ar_anim(void){
    const uint8_t *b;
    uint8_t k,f;
    if((++an_t)&3u)return;
    map2((uint16_t)(FR_AREA_BANK+1u+ar_pal));
    b=(const uint8_t *)(0x8000u+FR_AREA_OWN*32u+32u);
    f=b[0];
    if(!f)return;
    if(!(an_t&31u))an_ph=(uint8_t)((an_ph+1u)&3u);
    if(f&1u)for(k=0u;k<4u;++k)cram_word(b[1u+k],b+7u+(uint8_t)(((k+an_ph)&3u)<<1));
    if(f&2u){
        if(++an_l>=30u)an_l=0u;
        cram_word(b[5],b+15u+(uint8_t)(an_l<<2));
        cram_word(b[6],b+17u+(uint8_t)(an_l<<2));
    }
}
/* Display phase: stream the area of the player's spot. */
static void ar_track(uint16_t node){
    uint8_t a;
    if(node!=ar_wnode){ar_wnode=node;ar_want=area_of(node);}
    a=(uint8_t)(ar_want&0x7Fu);
    if(a!=ar_tiles&&a!=ar_str){ar_str=a;ar_k=0u;}
    else if(a==ar_tiles&&ar_str!=0xFFu&&!ar_k)ar_str=0xFFu;   /* back before a tile went out */
}
#endif

/* --- main --------------------------------------------------------------------- */
#if FR_ENEMY
static const uint16_t g_cram[32]=FR_EN_CRAM;   /* a few second-palette entries are the enemy's */
#else
static const uint16_t g_cram[32]=FR_CRAM;
#endif

void main(void){
    uint16_t i,disp_node,pend_node;
    uint8_t disp_head,pend_head,ready;
    disable_interrupts();
    /* No VDP interrupts: GBDK's register writes end with EI, and a VBlank
     * handler in the middle of a name OTIR would move the VDP address. */
    shadow_VDP_R0&=(uint8_t)~R0_IE1;
    shadow_VDP_R1&=(uint8_t)~(R1_IE|R1_DISP_ON);
    VDP_CTRL=shadow_VDP_R0;VDP_CTRL=VDP_R0;
    VDP_CTRL=shadow_VDP_R1;VDP_CTRL=VDP_R1;
    __WRITE_VDP_REG(VDP_R2,R2_MAP_0x3800);
    __WRITE_VDP_REG(VDP_R5,R5_SAT_0x3F00);
    __WRITE_VDP_REG(VDP_R6,R6_DATA_0x0000);
    HIDE_SPRITES;
    SET_BORDER_COLOR(0u);
#if FR_ENEMY
    __WRITE_VDP_REG(VDP_R6,0xFFu);              /* sprite patterns at 0x2000 */
    shadow_VDP_R1|=0x02u;                       /* 8x16 sprites */
#endif
    disable_interrupts();
    if(!ggx_ok())error_screen();
    set_bkg_palette(0u,2u,(const palette_color_t *)g_cram);
    vram_addr(0x3F00u);VDP_DATA=0xD0u;
    /* the fixed tile set, once */
    map2(FR_TILE_BANK);
    vram_addr(0u);
    for(i=0u;i<FR_TILES*32u;++i)VDP_DATA=((const uint8_t *)0x8000u)[i];
    vram_addr(0x3800u);
    for(i=0u;i<32u*28u;++i){VDP_DATA=0u;VDP_DATA=0u;}
#if FR_AREAS
    ar_pal=ar_tiles=FR_AREA_START;
#endif
#ifdef FR_GUN
    /* the shotgun's patterns past the scenery's tiles, the puff in the spare pair */
    vram_addr((uint16_t)(0x2000u+((uint16_t)FR_GUN_PAT<<5)));
    for(i=0u;i<sizeof(fr_gun_tiles);++i)VDP_DATA=fr_gun_tiles[i];
    vram_addr((uint16_t)(0x2000u+((uint16_t)FR_PUFF_PAIR<<5)));
    for(i=0u;i<64u;++i)VDP_DATA=fr_puff_tile[i];
#endif
#if FR_DITHER
    vram_addr(0x3000u);
    for(i=0u;i<0x400u;++i){VDP_DATA=0u;VDP_DATA=0u;}
    g_px=FR_START_X;g_py=FR_START_Y;g_yaw=FR_START_YAW;
    g_gx=(uint16_t)((g_px+0x8000)>>16);g_gy=(uint16_t)((g_py+0x8000)>>16);
    g_want=node_at(g_gx,g_gy);
    g_fr_px=g_px;g_fr_py=g_py;g_fr_yaw=g_yaw;
    {
    uint16_t ta_node,tb_node,pend_node;
    uint8_t ta_head,tb_head,pend_head,stage,phase;
#if FR_BLEND
    uint16_t ram_node=NONE;   /* RAM holds this view's A layout, unpatched (ram_ok) */
    uint8_t ram_head=0u,ram_ok=0u;
    g_want2=NONE;
#endif
#if FR_STEPS
    uint8_t st_k=0u,st_f=0u,st_len=1u,st_need=0u,st_patched=0u;
    int8_t st_d=0;
    g_step_ok=1u;
#endif
    ta_node=tb_node=pend_node=g_want;ta_head=tb_head=pend_head=heading_now();
    l_node=ta_node;l_head=ta_head;
#if FR_AREAS
    ar_ta=ar_tb=area_of(pend_node);
    if((uint8_t)(ar_ta&0x7Fu)!=ar_pal)ar_palette((uint8_t)(ar_ta&0x7Fu));   /* a buffer spot of another area */
#endif
    locate(pend_node,pend_head);fr_decode();
    g_wtab=TAB_A;fr_write();
    map2(g_vbank);fr_patch();
    g_wtab=TAB_B;fr_write();
    phase=0u;set_r2(R2_A);
    set_scroll(scroll_for(ta_head));
    stage=0u;
#if FR_ENEMY
    en_init();
    g_en_vnode=ta_node;g_en_vhead=ta_head;
#endif
    while(on_window(VDP_VCOUNT)){}
    while(!on_window(VDP_VCOUNT)){}
    display(1u);
    g_fr_node=ta_node;g_fr_head=ta_head;g_fr_scroll=scroll_for(ta_head);g_fr_phase=0u;

    for(;;){
        uint8_t keys,s,want_head,sh_head;
        uint16_t sh_node;
#if FR_ENEMY
        uint8_t en_wr=0u;
#endif
        while(on_window(VDP_VCOUNT)){}
        display(0u);
        /* blank: a pending table write (A, then B a blank later), else the
         * other table; then the register flip and the scroll */
        s=VDP_VCOUNT;
#if FR_STEPS
        if(st_k){
            /* a step: sub-height st_k (1..4), its first blank writes */
            uint8_t ok=(uint8_t)(s>=BLANK_LINE&&s<WRITE_LAST);
            if(st_need){
                if(ok){g_wtab=st_need;fr_write();g_fr_wend=VDP_VCOUNT;
#if FR_EN_TILES
                    ent_wrote((uint8_t)(st_need==TAB_B),0xFFu);
#endif
                    st_need=0u;
#if FR_AREAS
                    if((uint8_t)(ar_w&0x7Fu)!=ar_pal)ar_palette((uint8_t)(ar_w&0x7Fu));
#endif
#if FR_ENEMY
                    en_wr=1u;g_en_vnode=pend_node;g_en_vhead=pend_head;
#endif
                }
            }
            if(!st_need){
                if(st_k==4u){                 /* at rest on the new node */
                    ta_node=tb_node=pend_node;ta_head=tb_head=pend_head;
#if FR_AREAS
                    ar_ta=ar_tb=ar_w;
#endif
                    st_k=0u;phase^=1u;g_step_busy=0u;g_fr_step=0u;set_vscroll(0);   /* both tables hold it: keep alternating */
                    ++g_fr_swaps;
                    goto step_shown;
                }
                phase^=1u;
                if(st_k==1u)set_vscroll((int8_t)(st_d/4));
                else if(st_k==2u)set_vscroll((int8_t)(phase?-(st_d/2):st_d/2));
                else set_vscroll((int8_t)-(st_d/4));
                if(st_k==1u&&!g_dec_done&&st_f+1u>=st_len){}   /* new view still decoding */
                else if(++st_f>=st_len){
                    st_f=0u;++st_k;
                    st_need=st_k==3u?TAB_A:TAB_B;   /* 2: new A -> B; 3: -> A; 4: new B -> B */
                }
            }
            set_r2(phase?R2_B:R2_A);
            if(st_k==2u&&phase){sh_node=pend_node;}else if(st_k>=3u){sh_node=pend_node;}else sh_node=ta_node;
            sh_head=ta_head;
            g_fr_step=st_k;
            goto step_blank_done;
        }
#endif
#if FR_BLEND
        if(stage==1u&&s>=BLANK_LINE&&s<WRITE_LAST){
            g_wtab=TAB_A;g_fr_t[3]=s;fr_write();g_fr_wend=VDP_VCOUNT;
            ta_node=pend_node;ta_head=pend_head;phase=0u;
            stage=0u;                 /* B only if the scheduler wants it there */
            ++g_fr_swaps;
        }else if(stage==3u&&s>=BLANK_LINE&&s<WRITE_LAST){
            g_wtab=TAB_B;g_fr_t[3]=s;fr_write();g_fr_wend=VDP_VCOUNT;
            tb_node=pend_node;tb_head=pend_head;phase=1u;stage=0u;
        }else phase^=1u;
#else
        /* A new view goes into the table that was not on screen last frame
         * (the A layout, then the B layout into the other one a blank
         * later), so the tables keep alternating every frame: the dither
         * never shows one layout twice in a row. */
        if((stage==1u||(stage==3u
#if FR_EN_TILES
            &&ENT_B_READY()
#endif
            ))&&s>=BLANK_LINE&&s<WRITE_LAST){
            /* the A layout into the table that was not on screen; the B
             * layout into the other one, even when a late frame came
             * between them and flipped the tables (else both layouts went
             * into one table, and a step, which waits for the two tables to
             * agree, waited for ever) */
            uint8_t to_a=(uint8_t)(stage==1u?phase:w_in_b);
            g_fr_t[3]=s;
            if(to_a){g_wtab=TAB_A;fr_write();ta_node=pend_node;ta_head=pend_head;phase=0u;
#if FR_AREAS
                ar_ta=ar_w;
#endif
            }else{g_wtab=TAB_B;fr_write();tb_node=pend_node;tb_head=pend_head;phase=1u;
#if FR_AREAS
                ar_tb=ar_w;
#endif
            }
#if FR_AREAS
            if((uint8_t)(ar_w&0x7Fu)!=ar_pal)ar_palette((uint8_t)(ar_w&0x7Fu));
#endif
            if(stage==1u)w_in_b=(uint8_t)!to_a;
            g_fr_wend=VDP_VCOUNT;
#if FR_EN_TILES
            if(stage==1u)ent_wrote((uint8_t)!to_a,ENT_A_READY()?ej_la:0xFFu);
            else{ent_wrote((uint8_t)!to_a,(ej==2u&&ej_ov)?ej_lb:0xFFu);ej=0u;ej_la=ej_lb=0xFFu;}
#endif
#if FR_ENEMY
            en_wr=1u;g_en_vnode=pend_node;g_en_vhead=pend_head;
#endif
#if FR_NB_MOVE
            if(stage==1u&&(g_dq||(nb_keys&0x0Fu))
#if FR_STEPS
               &&!g_step_req
#endif
               ){
                /* moving: this view stays A only, the B work is skipped */
                nb_pend=1u;nb_sync=0u;nb_node=pend_node;nb_head=pend_head;
#if FR_EN_TILES
                ej=0u;ej_la=ej_lb=0xFFu;ej_bw=0u;
#endif
                stage=0u;++g_fr_swaps;
            }else
#endif
            if(stage==1u){stage=2u;++g_fr_swaps;nb_pend=nb_sync=0u;}else stage=0u;
        }else if(!nb_pend)phase^=1u;
#endif
#if FR_STEPS
step_shown:
#endif
        set_r2(phase?R2_B:R2_A);
        if(phase){sh_node=tb_node;sh_head=tb_head;}else{sh_node=ta_node;sh_head=ta_head;}
#if FR_STEPS
step_blank_done:
#endif
        s=scroll_for(sh_head);
        set_scroll(s);
#if FR_BOB_PX16
#if FR_STEPS
        if(!st_k)
#endif
        set_vscroll(g_bob_v);
#endif
        ++g_fr_frames;
#if FR_ENEMY
#ifdef FR_EN_TT
        g_bl[0]=VDP_VCOUNT;
#endif
#if FR_BOB_PX16
        en_blank((uint8_t)!en_wr,s,(int8_t)(g_fr_vscroll<112u?g_fr_vscroll:g_fr_vscroll-224));
#else
        en_blank((uint8_t)!en_wr,s,0);
#endif
#ifdef FR_EN_TT
        g_bl[1]=VDP_VCOUNT;
#endif
#endif
#if FR_AREAS
        /* the next area's tiles: a few a blank, the whole blank while a view waits for them */
        ar_stream((uint8_t)(g_dq==2u&&!ar_ready(ar_q)?255u:(stage==0u&&g_dq==0u?16u:8u)));
        {uint8_t v=VDP_VCOUNT;if(v>=BLANK_LINE&&v<0xF0u)ar_anim();}
#endif
#if !FR_BLEND
#if FR_EN_TILES
        /* B's cells waiting: before the next decode (they hold a view up) */
        if(ENT_B_PEND()){uint8_t v=VDP_VCOUNT;if(v>=BLANK_LINE||v<SHOW_LINE){ent_bl=1u;ent_work((uint8_t)(phase?0u:1u));ent_bl=0u;}}
#endif
        /* the rest of the blank: decode */
#if FR_STEPS
        if(st_k){if(!g_dec_done)dec_some(1u);}else
#endif
        if(g_dq==1u){dec_some(1u);if(g_dec_done){g_dq=2u;q_bsrc=g_bsrc;}}
#if FR_EN_TILES
        /* the blank's spare lines: the monsters' jobs (VRAM is free now) */
        {uint8_t v=VDP_VCOUNT;if(v>=BLANK_LINE||v<SHOW_LINE){ent_bl=1u;ent_work((uint8_t)(phase?0u:1u));ent_bl=0u;}}
#endif
        if(stage==0u&&g_dq==2u
#if FR_AREAS
           &&ar_ready(ar_q)
#endif
#if FR_EN_TILES
           &&ENT_A_READY()&&ej_buf==q_buf
#endif
           ){
            pend_node=q_node;pend_head=q_head;w_buf=q_buf;w_vbank=q_vbank;w_bsrc=q_bsrc;
            g_wbuf_hi=w_buf;g_dq=0u;stage=1u;
#if FR_AREAS
            ar_w=ar_q;
#endif
        }
#endif
        while(!on_window(VDP_VCOUNT)){}
        display(1u);
        g_fr_node=sh_node;g_fr_head=sh_head;g_fr_scroll=s;g_fr_phase=phase;
        /* display on: input, movement; B's patches, or the next decode */
        g_fr_t[0]=VDP_VCOUNT;
#ifdef FR_EN_TEST
        if(g_tp)tp_apply();
        if(g_fr_t[0]>0x18u&&g_fr_t[0]<BLANK_LINE)++g_fr_dlate;   /* the blank ran into the picture (the GG shows from line 24) */
#endif
        keys=joypad();nb_keys=keys;
#ifdef FR_EN_TT
        g_fr_tx[0]=VDP_VCOUNT;
#endif
        move(keys);
#ifdef FR_EN_TT
        g_fr_tx[1]=VDP_VCOUNT;
#endif
#if FR_BLEND
        blend_partner();
#endif
#if FR_BOB_PX16
        bob();
#endif
        g_fr_t[1]=VDP_VCOUNT;
        want_head=heading_now();
#if FR_EN_TILES
#ifdef FR_EN_TT
        g_ent_lt[4]=g_ent_lt[5]=g_ent_lt[6]=g_ent_lt[7]=0u;
#endif
        /* a decoding view's enemy cells, first thing (a compose is ~100 lines):
         * the compose needs only the spot, so it runs beside the decode; the
         * cells' scenery is read once the decode is done */
        if(g_dq!=2u)ent_wait=0u;
        if(g_dq){
            /* the decoding view's monsters: they come first, beside the
             * writer's last view (a decoded view waits for them) */
            if(!((ej==1u&&ej_buf==q_buf)||(cj&&cj_buf==q_buf)))ent_start_a(q_buf,q_node,q_head);
#if ENT_VIEW_FIRST
            if(stage==0u&&g_dq==2u){if(ent_wait<255u)++ent_wait;if(ent_wait>ENT_DEADLINE)ent_cut();}
#endif
#ifdef FR_EN_TT
            g_ent_lt[4]=ej;g_ent_lt[5]=VDP_VCOUNT;
#endif
            if(stage==0u)ent_work((uint8_t)(phase?0u:1u));   /* else the writer's restore, patches first */
#ifdef FR_EN_TT
            g_ent_lt[6]=VDP_VCOUNT;g_ent_lt[7]=ej;
#endif
        }
#endif
#if FR_ENEMY
        /* monsters starved by the view's decode go first this frame */
        en_early=(uint8_t)(e_starve>=EN_STARVE||g_fire_req);
        if(en_early){g_en_tm[0]=VDP_VCOUNT;en_tasks();g_en_tm[1]=VDP_VCOUNT;}
#endif
#if FR_STEPS
        if(st_k){
            /* the new view: decoded in sub-height 1, patched into B once
             * table A holds it (sub-height 3) */
            if(!g_dec_done)dec_some(0u);
            else if(st_k==3u&&!st_need&&!st_patched){map2(g_vbank);fr_patch();st_patched=1u;}
            goto work_done;
        }
#if FR_AREAS
        if(g_step_req&&stage==0u&&ta_node==tb_node&&ta_head==tb_head&&!ar_ready(area_of(g_want))){
            ar_track(g_want);goto work_done;                         /* a step into an area not loaded: later */
        }
#endif
        if(g_step_req&&stage==0u&&ta_node==tb_node&&ta_head==tb_head){
            int16_t dz=(int16_t)zq(g_want)-(int16_t)zq(ta_node);   /* 2 units a count */
            uint8_t az=(uint8_t)(dz<0?-dz:dz);
            g_step_req=0u;
            pend_node=g_want;pend_head=ta_head;
            /* eye goes down (dz < 0): the content moves up, + scroll */
            st_d=(int8_t)(((int16_t)-dz*2*FR_STEP_PX_X16+(dz<0?8:-8))/16);
            st_len=(uint8_t)((az*2u*FR_STEP_SUBF+7u)/8u);if(st_len<2u)st_len=2u;
            st_k=1u;st_f=0u;st_need=0u;st_patched=0u;
#if FR_EN_TILES
            ent_abort();
#endif
#if FR_AREAS
            ar_w=area_of(pend_node);ar_ta=ar_tb=0u;   /* mixed tables: no streaming during the step */
#endif
            locate(pend_node,pend_head);dec_begin();w_buf=BUF0;l_node=pend_node;l_head=pend_head;
#if FR_BLEND
            ram_ok=0u;
#endif
            goto work_done;
        }
#endif
#if FR_BLEND
        /* What the two tables should hold: at rest, the spot's A and B
         * (dither); between two spots, one in each (table A an A layout,
         * table B a B layout, so the mix still dithers). One table changes
         * at a time: decode (+ patch for B) on screen, write in the blank. */
        if(stage==2u){
            map2(g_vbank);
            fr_patch();
            stage=3u;
        }else if(stage==0u){
            uint16_t p=g_want,q=g_want2,v=NONE;
            uint8_t h=want_head,tab=0u;
#if FR_STEPS
            if(g_step_req){p=ta_node;h=ta_head;q=NONE;}   /* settle, then the step */
#endif
            if(q==NONE){
                if(ta_node!=p||ta_head!=h){v=p;tab=1u;}
                else if(tb_node!=p||tb_head!=h){v=p;tab=2u;}
            }else{
                uint8_t aok=(uint8_t)(ta_head==h&&(ta_node==p||ta_node==q));
                uint8_t bok=(uint8_t)(tb_head==h&&(tb_node==p||tb_node==q));
                if(aok&&bok&&ta_node!=tb_node){}
                else if(aok){v=ta_node==p?q:p;tab=2u;}
                else if(bok){v=tb_node==p?q:p;tab=1u;}
                else{v=p;tab=1u;}
            }
            if(tab){
                pend_node=v;pend_head=h;
                if(tab==2u&&ram_ok&&ram_node==v&&ram_head==h){
                    map2(g_vbank);fr_patch();ram_ok=0u;stage=3u;   /* A just went out: patch it */
                }else{
                    locate(v,h);fr_decode();
                    if(tab==1u){ram_ok=1u;ram_node=v;ram_head=h;stage=1u;}
                    else{ram_ok=0u;stage=2u;}
                }
            }
        }
#else
        if(stage==2u){
#if FR_EN_TILES
            /* A's monster cells out of the buffer first (a frame of its own
             * when short of time), then B's patches; B's cells in ent_work */
            if(ENT_A_READY()&&!ej_rs){
                if(ent_room(ENT_RESTORE_LINES)){ent_overlay(w_buf,ej_la,0u);ej_rs=1u;}
            }
            if(!ENT_A_READY()||ej_rs)   /* the patches in the same frame when the restore made it */
#endif
            {
                map2(w_vbank);g_bsrc=w_bsrc;g_wbuf_hi=w_buf;
                fr_patch();
#if FR_EN_TILES
                ej_bw=1u;
#endif
                stage=3u;
            }
        }
#if FR_AREAS
        ar_track(g_want);
        if(g_dq==2u&&!ar_ready(ar_q)){
            ++g_ar_wait;if(ar_ws<255u)++ar_ws;
            /* waiting for tiles that will not come: the player turned back */
            if((uint8_t)(ar_q&0x7Fu)!=ar_str){g_dq=0u;l_node=0xFFFFu;}
        }else ar_ws=0u;
#endif
#if FR_EN_TILES
#if FR_STEPS
        if(!ej&&!cj&&stage==0u&&!g_dq&&ent_dirty&&ta_node==tb_node&&ta_head==tb_head&&g_want==ta_node&&want_head==ta_head&&!st_k&&!g_step_req)
#else
        if(!ej&&!cj&&stage==0u&&g_dq!=2u&&ent_dirty&&ta_node==tb_node&&ta_head==tb_head)
#endif
        {
#ifdef FR_EN_TT
            uint8_t t0=VDP_VCOUNT;
#endif
            ent_start_rest(ta_node,ta_head);
            ENT_TT(6)
        }
#ifdef FR_EN_TT
        {uint8_t t0=VDP_VCOUNT;g_ent_lt[0]=ej;g_ent_lt[1]=t0;
#endif
        if(ent_room(0u))ent_work((uint8_t)(phase?0u:1u));   /* none after the decode's stop line */
#ifdef FR_EN_TT
        g_ent_lt[2]=VDP_VCOUNT;g_ent_lt[3]=ej;
        ENT_TT(5)}
#endif
#endif
        if(stage==0u&&g_dq==2u
#if FR_AREAS
           &&ar_ready(ar_q)
#endif
#if FR_EN_TILES
           &&ENT_A_READY()&&ej_buf==q_buf
#endif
           ){            /* the writer takes the decoded view */
            pend_node=q_node;pend_head=q_head;w_buf=q_buf;w_vbank=q_vbank;w_bsrc=q_bsrc;
            g_wbuf_hi=w_buf;g_dq=0u;stage=1u;
#if FR_AREAS
            ar_w=ar_q;
#endif
        }
#if FR_NB_MOVE
        /* settled (or a step waits for the tables to agree): the A-only view again, for its B */
        if(nb_pend&&!nb_sync&&stage==0u&&g_dq==0u&&((g_want==nb_node&&want_head==nb_head&&!(nb_keys&0x0Fu))
#if FR_STEPS
           ||g_step_req
#endif
           )){
            nb_sync=1u;
            q_node=l_node=nb_node;q_head=l_head=nb_head;
            q_buf=(uint8_t)(w_buf^(BUF0^BUF1));
            locate(q_node,q_head);
            dec_begin_at(q_buf);q_vbank=g_dvbank;
            g_dq=1u;
        }
#endif
        if(g_dq==0u&&(g_want!=l_node||want_head!=l_head)
#if FR_STEPS
           &&!g_step_req
#endif
           ){
            q_node=l_node=g_want;q_head=l_head=want_head;
#if FR_AREAS
            ar_q=area_of(q_node);
#endif
            q_buf=(uint8_t)(w_buf^(BUF0^BUF1));   /* not the writer's */
            locate(q_node,q_head);
            dec_begin_at(q_buf);q_vbank=g_dvbank;
            g_dq=1u;
        }
        if(g_dq==1u){
            dec_some(0u);
            if(g_dec_done){g_dq=2u;q_bsrc=g_bsrc;}
        }
#endif
#if FR_STEPS
work_done:
#if FR_BLEND
        g_step_ok=(uint8_t)(stage==0u&&!st_k&&!g_step_req&&ta_node==tb_node&&ta_head==tb_head);
#else
        g_step_ok=(uint8_t)(stage==0u&&!st_k&&!g_step_req&&!g_dq);
#endif
#endif
#if FR_ENEMY
        /* The enemies take what the view leaves: they run only with time
         * left before the blank (the decode above had first call). */
        if(!en_early){g_en_tm[0]=VDP_VCOUNT;en_tasks();g_en_tm[1]=VDP_VCOUNT;}
#endif
#if FR_EN_TILES
        /* the monster jobs again in what the decode and the AI left of the window */
        if(stage==0u&&(ej||cj)){ent_tail=1u;if(ent_room(0u))ent_work((uint8_t)(phase?0u:1u));ent_tail=0u;}
#endif
        g_fr_t[2]=VDP_VCOUNT;
        g_fr_vline=VDP_VCOUNT;
        if(!on_window(g_fr_vline))++g_fr_late;
    }
    }
#else
    /* start */
    g_px=FR_START_X;g_py=FR_START_Y;g_yaw=FR_START_YAW;
    g_gx=(uint16_t)((g_px+0x8000)>>16);g_gy=(uint16_t)((g_py+0x8000)>>16);
    g_want=node_at(g_gx,g_gy);
    g_fr_px=g_px;g_fr_py=g_py;g_fr_yaw=g_yaw;
    disp_node=g_want;disp_head=heading_now();
    locate(disp_node,disp_head);fr_decode();fr_write();
    set_scroll(scroll_for(disp_head));
    ready=0u;pend_node=disp_node;pend_head=disp_head;
    while(on_window(VDP_VCOUNT)){}
    while(!on_window(VDP_VCOUNT)){}
    display(1u);
    g_fr_node=disp_node;g_fr_head=disp_head;g_fr_scroll=scroll_for(disp_head);

    for(;;){
        uint8_t keys,s,want_head;
        while(on_window(VDP_VCOUNT)){}
        display(0u);
        /* blank: the decoded view (if any) and the scroll */
        /* Only with room for the whole write (~55 lines) before the LCD
         * window: a frame whose work ran late keeps it for the next blank. */
        s=VDP_VCOUNT;
        if(ready&&s>=BLANK_LINE&&s<WRITE_LAST){
            g_fr_t[3]=s;
            fr_write();
            g_fr_wend=VDP_VCOUNT;
            disp_node=pend_node;disp_head=pend_head;ready=0u;
            ++g_fr_swaps;
        }
        s=scroll_for(disp_head);
        set_scroll(s);
        ++g_fr_frames;
        while(!on_window(VDP_VCOUNT)){}
        display(1u);
        g_fr_node=disp_node;g_fr_head=disp_head;g_fr_scroll=s;
        /* display on: input, movement, and the next view's decode */
        g_fr_t[0]=VDP_VCOUNT;
        keys=joypad();
        move(keys);
        g_fr_t[1]=VDP_VCOUNT;
        want_head=heading_now();
        if(ready?(g_want!=pend_node||want_head!=pend_head)
                :(g_want!=disp_node||want_head!=disp_head)){
            pend_node=g_want;pend_head=want_head;
            locate(pend_node,pend_head);
            fr_decode();
            ready=1u;
        }
        g_fr_t[2]=VDP_VCOUNT;
        g_fr_vline=VDP_VCOUNT;
        if(!on_window(g_fr_vline))++g_fr_late;
    }
#endif
}
