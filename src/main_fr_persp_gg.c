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
 * Enemy (FR_ENEMY, tools/freeroam/pack_enemy.py): one Zombie Sergeant on
 * the walkable grid, in real hardware sprites (8x16, colour 0 see-through)
 * whose patterns sit in VRAM the screen never shows (see pack_enemy.py).
 * It wanders, sees the player through the baked depth table, turns toward
 * them at a limited rate after a reaction delay, aims, fires and recovers
 * at about Doom's tic timings, then chases. It cannot be shot and does no
 * harm. Its frame is picked from its heading against the player's bearing
 * (8 rotations), its size from a ladder of pre-scaled heights (the top of
 * the ladder doubled by the sprite zoom up close), its place by projecting
 * it from the spot and heading on screen, so it stays put against the
 * background; each 8-pixel column behind a nearer wall is left out. The
 * 21 free pattern pairs make two sets of 10: a new frame uploads into the
 * set not shown, a few pairs a blank with no name write, and the SAT moves
 * to it once it is whole; the SAT is rebuilt every blank (en_sat, in
 * assembly: SDCC's C for it cost a quarter of the blank). The enemy's own
 * work runs in what the display phase leaves after the decode.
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
volatile int32_t g_fr_px, g_fr_py;  /* position, 16.16 lattice units */
volatile uint8_t g_fr_sprint;   /* 1 while sprint is toggled on */
volatile uint16_t g_fr_yaw;      /* heading, 1/128 of a 1/512 turn */
volatile uint8_t g_fr_wend;      /* V counter after the last name write */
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
    exx                     ; B (shadow) counts ops to the next clock check
    ld b,#1                 ; (interrupts are off: the shadow set is ours)
    exx
00001$:
    ld a,e
    cp #0xD0
    jr nz,00002$
    ld a,(_g_dend_hi)
    cp d
    jr z,00099$
00002$:
    exx
    dec b
    exx
    jr nz,00005$
    exx
    ld b,#8                 ; the clock every 8 literals, and after each copy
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
    in a,(0x7E)             ; display on: stop from line 0xA0 (blank at 0xA8; a copy runs <= 6 lines)
    cp #0xA0
    jr nc,00098$
00005$:
    ld a,(hl)
    inc hl
    bit 7,a
    jr nz,00010$
    ; copy: 0TTLLLLL (up to 64 bytes: check the clock after it)
    exx
    ld b,#1
    exx
    push hl
    ld c,a
    and #31
    inc a
    add a,a
    ld b,a                  ; byte count
    ld a,c
    rlca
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
    jr 00001$
00010$:
    bit 6,a
    jr nz,00020$
    ; long literal: 10HHHHHH LLLLLLLL
    and #0x3F
    ld c,a
    ld a,(hl)
    inc hl
    ld (de),a
    inc de
    ld a,c
    ld (de),a
    inc de
    jr 00001$
00020$:
    ; short literal: 11IIIIII
    and #0x3F
    push hl
    add a,a
    ld l,a
    ld h,#0
    ld bc,#_g_short
    add hl,bc
    ldi
    ldi
    pop hl
    jr 00001$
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
#if FR_CELLS32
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
static int32_t g_mx,g_my;           /* momentum: 16.16 lattice units a frame, world axes */
#endif

static int16_t ease(int16_t v,int8_t dir,int16_t vmax,int16_t acc){
    int16_t t=dir>0?vmax:dir<0?-vmax:0;
    if(v<t){v+=acc;if(v>t)v=t;}else if(v>t){v-=acc;if(v<t)v=t;}
    return v;
}
static int16_t round_hi(int32_t v){
    v+=0x8000;
    return ((int16_t *)&v)[1];
}
static uint16_t walkable(int32_t x,int32_t y,uint16_t *gx,uint16_t *gy){
    int16_t rx=round_hi(x),ry=round_hi(y);
    if(rx<0||ry<0||rx>=(int16_t)FR_NX||ry>=(int16_t)FR_NY)return NONE;
    *gx=(uint16_t)rx;*gy=(uint16_t)ry;
    if(*gx==g_gx&&*gy==g_gy)return g_want;
    return node_at(*gx,*gy);
}

static uint8_t g_sprint,g_start_was; /* START toggles sprint (on its press) */
#define FR_TURN_SPRINT ((int16_t)(FR_TURN+(FR_TURN*5)/32))  /* +15.6% */
static void move(uint8_t keys){
    int16_t fmax=FR_FWD,smax=FR_STRAFE,tmax=FR_TURN;
    if((keys&J_START)&&!g_start_was)g_sprint^=1u;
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
    g_vw=ease(g_vw,(keys&J_RIGHT)?1:(keys&J_LEFT)?-1:0,tmax,FR_TURN_ACC);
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
    g_mx+=((int32_t)(int16_t)(tf*c-ts*s)<<1)>>FR_FRIC_SHIFT;
    g_my+=((int32_t)(int16_t)(tf*s+ts*c)<<1)>>FR_FRIC_SHIFT;
    if(!tf&&!ts){                   /* the last crawl: stop */
        if(g_mx<256&&g_mx>-256)g_mx=0;
        if(g_my<256&&g_my>-256)g_my=0;
    }
    dx=g_mx;dy=g_my;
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
            if(fr_zq[n]!=fr_zq[g_want]){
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
    if(n!=NONE&&fr_zq[n]!=fr_zq[g_want])return NONE;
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
    uint32_t ax=(uint32_t)(g_mx<0?-g_mx:g_mx),ay=(uint32_t)(g_my<0?-g_my:g_my);
    uint32_t sp=ax>ay?ax+(ay>>1):ay+(ax>>1);           /* ~|momentum|, 16.16 */
    uint16_t q=(uint16_t)(sp>>8),amp;                  /* Q8, as FR_FWD */
    amp=q>=(uint16_t)FR_FWD?(uint16_t)FR_BOB_PX16:(uint16_t)((uint16_t)(FR_BOB_PX16*q)/(uint16_t)FR_FWD);
    if(!amp){g_bob_ph=0u;g_bob_v=0;return;}
    g_bob_ph=(uint16_t)((g_bob_ph+FR_BOB_RATE)&511u);
    g_bob_v=(int8_t)(((int16_t)amp*fr_sin[g_bob_ph]+1024)>>11);   /* /16 px, /128 sin, rounded */
}
#endif

#if FR_ENEMY
#if !FR_DITHER
#error "the enemy is written for the dither runtime"
#endif
/* --- the enemy -------------------------------------------------------------
 * Position in 1/64 of a lattice cell (12 world units), heading in 1/512 of
 * a turn (the player's convention: forward (cos, sin), lattice y). Timings
 * are Doom's tics (35 a second) at 60 frames a second. */
#define EN_WANDER 0u
#define EN_IDLE 1u
#define EN_REACT 2u     /* has seen the player: the reaction time, frozen */
#define EN_TURN 3u      /* turning toward the player */
#define EN_AIM 4u       /* E, 10 tics */
#define EN_FIRE 5u      /* F, 10 tics */
#define EN_AIM2 6u      /* E, 10 tics */
#define EN_CHASE 7u
#define TIC10 9u        /* 10 tics in thinks (30 a second) */
#define EN_WALK_FR 5u   /* thinks a walk frame (A..D, 6 tics each) */
#define EN_WANDER_SH 4  /* speed sin >> this, 1/64 cell a think: 8, ~45 world units a second */
#define EN_CHASE_SH 3   /* 16: ~90 units a second (Doom's 8 units a 3-tic step: 93) */
#define EN_TURN_SPD 6   /* 1/512 turn a think (~127 degrees a second) */
#define EN_NEAR 448     /* chase no closer: 7 cells, 84 world units */
#define EN_SIGHT 5461u  /* sees no farther: 85 cells, 1024 world units */
#ifndef EN_ROT_SIGN
#define EN_ROT_SIGN 1   /* flips the rotation sense if the sheet runs the other way */
#endif

volatile uint8_t g_en_state;     /* state (emulator reads these) */
volatile int16_t g_en_x,g_en_y;  /* 1/64 cell */
volatile uint16_t g_en_yaw;      /* 1/512 turn */
volatile uint8_t g_en_rot,g_en_frame,g_en_lsel;   /* rotation 0..7, frame 0..5, lod | zoom << 7 */
volatile uint8_t g_en_seen;      /* 1 while it has the player in sight */
volatile uint8_t g_en_shown;     /* sprites in the SAT last blank */
volatile uint8_t g_en_ups;       /* pattern uploads */
volatile uint8_t g_en_defer;     /* blanks an upload was put off (name write, late) */
volatile uint8_t g_en_tm[3];
static uint8_t g_en_t,g_en_ac,g_en_af; /* state timer; animation clock and frame count */
static void en_step(uint8_t per){if(++g_en_ac>=per){g_en_ac=0u;++g_en_af;}}
static uint16_t g_en_node,g_en_want_yaw,g_en_gx,g_en_gy;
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
/* Can it stand at (x, y), 1/64 cell: a node at most a Doom step (24 units)
 * from where it is, and not on top of the player. */
static uint16_t en_try(int16_t x,int16_t y,int16_t px,int16_t py){
    uint16_t gx=(uint16_t)((x+32)>>6),gy=(uint16_t)((y+32)>>6),n;
    int16_t dz;
    if(x<0||y<0||gx>=FR_NX||gy>=FR_NY)return NONE;
    if(alen(x-px,y-py)<EN_NEAR/2)return NONE;
    if(gx==g_en_gx&&gy==g_en_gy)return g_en_node;
    n=node_at(gx,gy);
    if(n==NONE)return NONE;
    dz=(int16_t)fr_zq[n]-(int16_t)fr_zq[g_en_node];
    if(dz>12||dz<-12)return NONE;
    return n;
}
/* Step along the heading; 0 if blocked. */
static uint8_t en_walk(uint8_t sh,int16_t px,int16_t py){
    uint16_t st=g_en_yaw&511u,n;
    int16_t nx=g_en_x+(fr_sin[(st+128u)&511u]>>sh);
    int16_t ny=g_en_y+(fr_sin[st]>>sh);
    if((n=en_try(nx,ny,px,py))==NONE){
        /* slide along a wall, as the player does */
        if((n=en_try(nx,g_en_y,px,py))!=NONE)ny=g_en_y;
        else if((n=en_try(g_en_x,ny,px,py))!=NONE)nx=g_en_x;
        else return 0u;
    }
    g_en_x=nx;g_en_y=ny;g_en_node=n;
    g_en_gx=(uint16_t)((nx+32)>>6);g_en_gy=(uint16_t)((ny+32)>>6);
    en_step(EN_WALK_FR);
    return 1u;
}
static void en_turn_to(uint16_t want,uint8_t spd){
    int16_t d=angdiff(want,g_en_yaw);
    if(d>(int16_t)spd)d=spd;else if(d<-(int16_t)spd)d=-(int16_t)spd;
    g_en_yaw=(uint16_t)((g_en_yaw+d)&511u);
}
static void en_new_heading(void){
    g_en_want_yaw=(uint16_t)(((uint16_t)(rnd()&7u)<<6)+(rnd()&31u)-16u)&511u;
}

/* What the next blank shows: wanted frame record, anchor, columns seen */
static uint8_t e_vis;                /* 1: on screen */
static uint16_t e_rec;               /* record index */
static uint8_t e_zoom;
static int16_t e_ax,e_ay;            /* anchor (feet), SMS pixels, in the blank */
static int16_t e_vx;                 /* anchor x in the unscrolled view, px */
static uint8_t e_c0,e_c1;
static uint8_t e_cur_ok;             /* patterns of e_cur are in VRAM */
static uint16_t e_cur;
static uint8_t e_cur_zoom;
static uint16_t g_en_vnode;          /* the view last written, the projection's frame */
static uint16_t e_pnode=NONE;        /* the view of the last projection */
static uint8_t e_phead,g_en_tog;     /* ... ; 1: think next */
static uint8_t e_set;                /* first pair of the set on screen: 0 or EN_SET */
static uint16_t e_up_rec=0xFFFFu;    /* the frame uploading into the other set */
static uint8_t e_up_i,e_up_zoom;     /* its pairs uploaded; its zoom */
static uint16_t e_up_off;            /* their bytes */
static uint8_t e_flip;               /* 1: it is whole, to be shown */
static int8_t e_ls[40];              /* the shown frame's sprites, 4 bytes each: x, y - 1
                                      * from the feet (zoomed), pattern, x of its middle */
static uint8_t e_ln,e_lh;            /* their count; their height, 16 or 32 */
static uint8_t e_cm[20];             /* view column c (8 px) seen: 1 (0 outside c0..c1) */
static int8_t e_cdir[20];            /* view column c's direction off the view, 1/256 turn */
#define EN_SET 10u                   /* pairs a set (the packer's sprite limit) */
#define EN_UP_CHUNK 2u               /* pairs a blank while the view decodes (~9 lines each) */
#define EN_LAST_LINE 0x60u           /* think / project start no later (~40 lines each) */
static uint8_t g_en_vhead;

static void en_think(void){
    int16_t px=(int16_t)((((uint16_t *)&g_px)[1]<<6)|(((uint8_t *)&g_px)[1]>>2));   /* 1/64 cell */
    int16_t py=(int16_t)((((uint16_t *)&g_py)[1]<<6)|(((uint8_t *)&g_py)[1]>>2));
    int16_t dx=px-g_en_x,dy=py-g_en_y;
    uint16_t dist=alen(dx,dy),bear=atan2_512(dx,dy);
    uint8_t los=0u,fr=0u;

    /* sight: the player's spot looking back along the bearing */
    if(dist<EN_SIGHT){
        uint16_t dw=(uint16_t)((dist>>3)+(dist>>4));                 /* world units (3/16) */
        uint8_t dp=depth_at(g_want,(uint8_t)(((bear+256u)&511u)>>1));
        los=(uint8_t)((uint16_t)dp*8u+16u>=dw);
    }
    switch(g_en_state){
    case EN_WANDER:
    case EN_IDLE:
        /* sees the player in front (a half turn of view) */
        if(los&&(angdiff(bear,g_en_yaw)<96&&angdiff(bear,g_en_yaw)>-96)){
            g_en_state=EN_REACT;g_en_t=7u;break;            /* 8 tics */
        }
        if(g_en_state==EN_IDLE){
            fr=(uint8_t)(g_en_af&1u);en_step(TIC10);        /* A, B: 10 tics each */
            if(!--g_en_t){g_en_state=EN_WANDER;g_en_t=(uint8_t)(45u+(rnd()&63u));en_new_heading();}
            break;
        }
        en_turn_to(g_en_want_yaw,8u);
        if(!en_walk(EN_WANDER_SH,px,py))en_new_heading();
        fr=(uint8_t)(g_en_af&3u);
        if(!--g_en_t){
            if(rnd()<96u){g_en_state=EN_IDLE;g_en_t=(uint8_t)(30u+(rnd()&31u));}
            else{g_en_t=(uint8_t)(45u+(rnd()&63u));en_new_heading();}
        }
        break;
    case EN_REACT:
        if(!--g_en_t){g_en_state=EN_TURN;g_en_t=0u;}
        break;
    case EN_TURN:
    case EN_CHASE:
        en_turn_to(bear,EN_TURN_SPD);
        if(g_en_state==EN_CHASE&&dist>EN_NEAR)en_walk(EN_CHASE_SH,px,py);
        else en_step(EN_WALK_FR);                           /* turning on the spot: walk frames */
        fr=(uint8_t)(g_en_af&3u);
        if(los)g_en_t=0u;
        else if(++g_en_t>=120u){g_en_state=EN_WANDER;g_en_t=60u;en_new_heading();break;}
        {
            /* facing the player in sight: aim (from the chase, at a chance
             * a frame, about Doom's missile check) */
            int16_t d=angdiff(bear,g_en_yaw);
            if(los&&d<12&&d>-12&&(g_en_state==EN_TURN||rnd()<12u)){g_en_state=EN_AIM;g_en_t=TIC10;}
        }
        break;
    case EN_AIM:
    case EN_FIRE:
    case EN_AIM2:
        en_turn_to(bear,EN_TURN_SPD);                      /* tracks, with the same lag */
        fr=(uint8_t)(g_en_state==EN_FIRE?5u:4u);
        if(!--g_en_t){
            if(g_en_state==EN_AIM2){g_en_state=EN_CHASE;g_en_t=0u;}
            else{++g_en_state;g_en_t=TIC10;}
        }
        break;
    }
    if(g_en_state==EN_REACT)fr=0u;
    g_en_frame=fr;
    g_en_seen=los;
    /* rotation: its heading against the bearing to the player (Doom's) */
    g_en_rot=(uint8_t)(((uint16_t)(EN_ROT_SIGN*angdiff(g_en_yaw,bear)+32+512)>>6)&7u);
}

/* Project from the view last written: anchor, size, the columns it is
 * seen in. Each view column's wall distance is read once per view. */
static int16_t e_vyf;                /* feet, view px (unscrolled) */
static int16_t qmul(int16_t a,int16_t b){              /* |a| + |b| < 512 */
    int16_t p=a+b,m=a-b;
    if(p<0)p=-p;
    if(m<0)m=-m;
    return (int16_t)(fr_en_qsq[p]-fr_en_qsq[m]);
}
/* 128 r / f for |r| <= 1.5 f, f > 0: eight restoring-division steps */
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
static void en_project(void){
    uint16_t gx,gy,hw;
    int16_t rx,ry,f,r,x,h,ez,len,q;
    uint8_t sh,c,lsel,th8;
    int8_t cs,sn;
    e_vis=0u;

    node_xy(g_en_vnode,&gx,&gy);
    rx=g_en_x-(int16_t)(gx<<6);ry=g_en_y-(int16_t)(gy<<6);
    len=(int16_t)alen(rx,ry);
    /* units 1/16, 1/8, 1/4 or 1/2 cell, so that |rx|, |ry| < 128: the
     * products below go by quarter squares */
    if(len<480){sh=2u;}else if(len<960){sh=3u;}else if(len<1920){sh=4u;}else if(len<3840){sh=5u;}else return;
    rx>>=sh;ry>>=sh;
    th8=g_en_vhead;
    {
        uint16_t th=(uint16_t)th8<<FR_HEADING_SHIFT;
        cs=fr_sin[(th+128u)&511u];sn=fr_sin[th&511u];
    }
    f=(qmul(rx,cs)+qmul(ry,sn))>>7;
    r=(qmul(ry,cs)-qmul(rx,sn))>>7;
    if(f<(sh==2u?3:1))return;                              /* behind, or at the eye */
    if(r>f+(f>>1)||r<-f-(f>>1))return;                     /* well off the side */
    q=ratio128(r,f);
    x=80+((q+(q<<2))>>3);                                  /* 80 r / f = 128 r / f * 5 / 8 */
    /* height: 56 units at focal 80; feet: eye 41 over the view's floor,
     * h ez / 56 below the horizon */
    hw=fr_en_ht[(uint8_t)f]>>(sh-2u);
    h=hw>255u?255:(int16_t)hw;
    ez=(int16_t)41+2*((int16_t)fr_zq[g_en_vnode]-(int16_t)fr_zq[g_en_node]);
    if(ez>255)ez=255;else if(ez<-255)ez=-255;
    {
        int16_t p=qmul(h,ez);
        e_vyf=72+(p>>6)+(p>>9);                              /* / 56.9 */
    }
    if(h>127)h=127;
    lsel=fr_en_lodsel[h];
    if(lsel==0xFFu)return;
    g_en_lsel=lsel;
    e_zoom=(uint8_t)(lsel>>7);
    {
        uint16_t v=((uint16_t)(lsel&127u)<<3)+g_en_rot;
        e_rec=(uint16_t)((v<<2)+(v<<1)+g_en_frame);         /* v * 6 + frame */
    }
    e_vx=x;
    /* columns: a wall nearer than the enemy hides it there */
    {
        int16_t dw=(int16_t)(((uint16_t)len>>3)+((uint16_t)len>>4))-24,c0,c1;   /* world units (3/16), less its girth */
        uint8_t dw8=dw<=0?0u:dw>=2040?255u:(uint8_t)((uint16_t)dw>>3),base=(uint8_t)(((uint16_t)th8<<FR_HEADING_SHIFT)>>1);
        const uint8_t *dp;
        c0=(x-(h>>1)-4)>>3;c1=(x+(h>>1)+4)>>3;
        if(c0<0)c0=0;
        if(c1>19)c1=19;
        if(c0>c1)return;
        e_c0=(uint8_t)c0;e_c1=(uint8_t)c1;
        map2((uint16_t)(FR_EN_DEPTH_BANK+(g_en_vnode>>6)));
        dp=(const uint8_t *)(0x8000u+((g_en_vnode&63u)<<8));
        memset(e_cm,0,sizeof e_cm);
        for(c=e_c0;c<=e_c1;++c)e_cm[c]=(uint8_t)(dp[(uint8_t)(base+(uint8_t)e_cdir[c])]>=dw8);
    }
    e_vis=1u;
}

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

/* The SAT entries of the shown frame (e_ls) at the anchor in g_sat_*: a
 * sprite whose middle's view column is behind a wall (e_cm), off the
 * 0..255 x range or above or below the window is left out, as is a Y of
 * 0xD0 (the list's end). In: g_sat_vx (view x of the feet), g_sat_ax (SAT
 * x of the feet), g_sat_ay (y of the feet less the window's top cut-off),
 * g_sat_r (the y range kept), g_sat_off (back to SAT y). Out: g_sat_ys,
 * g_sat_xs, g_sat_k. C does this at ~600 cycles a sprite; this, ~200. */
static int16_t g_sat_vx,g_sat_ax,g_sat_ay;
static uint8_t g_sat_r,g_sat_off,g_sat_k;
static uint8_t g_sat_ys[11],g_sat_xs[20];
static uint8_t *g_sat_yp,*g_sat_xp;
static void en_sat(void) __naked {
    __asm
    ld hl,#_g_sat_ys
    ld (_g_sat_yp),hl
    ld hl,#_g_sat_xs
    ld (_g_sat_xp),hl
    xor a
    ld (_g_sat_k),a
    ld a,(_e_ln)
    or a
    ret z
    ld b,a
    ld hl,#_e_ls
00001$:
    push bc
    push hl
    ; the middle's view column, clamped to 0..159, seen?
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
    ld hl,#_e_cm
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

/* In the blank: the patterns (when they changed and the blank has room),
 * then the SAT. may_upload: no name write in this blank. */
static void en_blank(uint8_t may_upload,uint8_t scroll,int8_t vscroll){
    const uint8_t *p;
    uint8_t n,i,k,z,v;
    if(!e_vis){
        if(g_en_shown){vram_addr(0x3F00u);VDP_DATA=0xD0u;g_en_shown=0u;}
        return;
    }
    if((!e_cur_ok||e_cur!=e_rec)&&!e_flip){
        /* the frame goes into the set not on screen, EN_UP_CHUNK pairs a
         * blank while the view decodes (all at once when it is idle); the
         * next display phase moves the SAT to it once it is whole. A frame
         * started is finished first, then the latest one is taken. */
        if(e_up_rec==0xFFFFu){e_up_rec=e_rec;e_up_zoom=e_zoom;e_up_i=0u;e_up_off=0u;}
        v=VDP_VCOUNT;
        if(may_upload&&v>=BLANK_LINE&&v<0xC0u){
            p=en_rec(e_up_rec);
            n=*p;
            if(n>EN_SET)n=EN_SET;
            p+=e_up_off+1u+(uint8_t)(n<<1);
            k=g_dq?(uint8_t)(e_up_i+EN_UP_CHUNK):n;
            if(k>n)k=n;
            z=(uint8_t)(e_set^EN_SET);                  /* the set not shown */
            for(i=e_up_i;i<k;++i){
                vram_addr((uint16_t)(0x2000u+((uint16_t)fr_en_pair[z+i]<<5)));
                g_vo_n=64u;vdp_out(p);p+=64;
            }
            e_up_off+=(uint16_t)(k-e_up_i)<<6;
            e_up_i=k;
            if(k==n)e_flip=1u;
        }else ++g_en_defer;
    }
    if(!e_cur_ok)return;
    /* the SAT: the shown frame's sprites at this blank's anchor (en_sat) */
    g_sat_vx=e_vx;
    g_sat_ax=48+e_vx+(int8_t)scroll;
    g_sat_ay=e_vyf-vscroll+(int16_t)e_lh;
    g_sat_r=(uint8_t)(143u+e_lh);
    g_sat_off=(uint8_t)(24u-e_lh);
    en_sat();
    k=g_sat_k;
    g_sat_ys[k]=0xD0u;
    vram_addr(0x3F00u);
    g_vo_n=(uint8_t)(k+1u);vdp_out(g_sat_ys);
    if(k){vram_addr(0x3F80u);g_vo_n=(uint8_t)(2u*k);vdp_out(g_sat_xs);}
    if(e_cur_zoom)shadow_VDP_R1|=0x01u;else shadow_VDP_R1&=(uint8_t)~0x01u;
    g_en_shown=k;
}
/* The uploaded frame goes on screen: its sprites' offsets for en_sat. */
static void en_flip(void){
    const uint8_t *p,*pp;
    int8_t *q=e_ls,dx,dy;
    uint8_t n,half;
    e_set^=EN_SET;e_cur=e_up_rec;e_cur_ok=1u;e_cur_zoom=e_up_zoom;
    e_up_rec=0xFFFFu;e_flip=0u;++g_en_ups;
    p=en_rec(e_cur);
    n=*p++;
    if(n>EN_SET)n=EN_SET;
    e_ln=n;
    e_lh=e_cur_zoom?32u:16u;
    half=e_cur_zoom?8u:4u;
    pp=fr_en_pair+e_set;
    for(;n;--n,p+=2,q+=4){
        dx=(int8_t)p[0];dy=(int8_t)p[1];
        if(e_cur_zoom){dx<<=1;dy<<=1;}
        q[0]=dx;q[1]=(int8_t)(dy-1);q[2]=(int8_t)*pp++;q[3]=(int8_t)(dx+half);
    }
}
static void en_init(void){
    uint8_t c;
    for(c=0u;c<20u;++c)e_cdir[c]=(int8_t)((fr_en_atan[(uint8_t)(c<<3)+4u]+1)>>1);
    g_en_x=FR_EN_START_X;g_en_y=FR_EN_START_Y;
    g_en_yaw=FR_EN_START_YAW;g_en_want_yaw=g_en_yaw;
    g_en_gx=(uint16_t)((g_en_x+32)>>6);g_en_gy=(uint16_t)((g_en_y+32)>>6);
    g_en_node=node_at(g_en_gx,g_en_gy);
    g_en_state=EN_IDLE;g_en_t=60u;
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
                if(ok){g_wtab=st_need;fr_write();g_fr_wend=VDP_VCOUNT;st_need=0u;
#if FR_ENEMY
                    en_wr=1u;g_en_vnode=pend_node;g_en_vhead=pend_head;
#endif
                }
            }
            if(!st_need){
                if(st_k==4u){                 /* at rest on the new node */
                    ta_node=tb_node=pend_node;ta_head=tb_head=pend_head;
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
        if((stage==1u||stage==3u)&&s>=BLANK_LINE&&s<WRITE_LAST){
            /* the A layout into the table that was not on screen; the B
             * layout into the other one, even when a late frame came
             * between them and flipped the tables (else both layouts went
             * into one table, and a step, which waits for the two tables to
             * agree, waited for ever) */
            uint8_t to_a=(uint8_t)(stage==1u?phase:w_in_b);
            g_fr_t[3]=s;
            if(to_a){g_wtab=TAB_A;fr_write();ta_node=pend_node;ta_head=pend_head;phase=0u;}
            else{g_wtab=TAB_B;fr_write();tb_node=pend_node;tb_head=pend_head;phase=1u;}
            if(stage==1u)w_in_b=(uint8_t)!to_a;
            g_fr_wend=VDP_VCOUNT;
#if FR_ENEMY
            en_wr=1u;g_en_vnode=pend_node;g_en_vhead=pend_head;
#endif
            if(stage==1u){stage=2u;++g_fr_swaps;}else stage=0u;
        }else phase^=1u;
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
#if FR_BOB_PX16
        en_blank((uint8_t)!en_wr,s,(int8_t)(g_fr_vscroll<112u?g_fr_vscroll:g_fr_vscroll-224));
#else
        en_blank((uint8_t)!en_wr,s,0);
#endif
#endif
#if !FR_BLEND
        /* the rest of the blank: decode */
#if FR_STEPS
        if(st_k){if(!g_dec_done)dec_some(1u);}else
#endif
        if(g_dq==1u){dec_some(1u);if(g_dec_done){g_dq=2u;q_bsrc=g_bsrc;}}
        if(stage==0u&&g_dq==2u){
            pend_node=q_node;pend_head=q_head;w_buf=q_buf;w_vbank=q_vbank;w_bsrc=q_bsrc;
            g_wbuf_hi=w_buf;g_dq=0u;stage=1u;
        }
#endif
        while(!on_window(VDP_VCOUNT)){}
        display(1u);
        g_fr_node=sh_node;g_fr_head=sh_head;g_fr_scroll=s;g_fr_phase=phase;
        /* display on: input, movement; B's patches, or the next decode */
        g_fr_t[0]=VDP_VCOUNT;
        keys=joypad();
        move(keys);
#if FR_BLEND
        blend_partner();
#endif
#if FR_BOB_PX16
        bob();
#endif
        g_fr_t[1]=VDP_VCOUNT;
        want_head=heading_now();
#if FR_STEPS
        if(st_k){
            /* the new view: decoded in sub-height 1, patched into B once
             * table A holds it (sub-height 3) */
            if(!g_dec_done)dec_some(0u);
            else if(st_k==3u&&!st_need&&!st_patched){map2(g_vbank);fr_patch();st_patched=1u;}
            goto work_done;
        }
        if(g_step_req&&stage==0u&&ta_node==tb_node&&ta_head==tb_head){
            int16_t dz=(int16_t)fr_zq[g_want]-(int16_t)fr_zq[ta_node];   /* 2 units a count */
            uint8_t az=(uint8_t)(dz<0?-dz:dz);
            g_step_req=0u;
            pend_node=g_want;pend_head=ta_head;
            /* eye goes down (dz < 0): the content moves up, + scroll */
            st_d=(int8_t)(((int16_t)-dz*2*FR_STEP_PX_X16+(dz<0?8:-8))/16);
            st_len=(uint8_t)((az*2u*FR_STEP_SUBF+7u)/8u);if(st_len<2u)st_len=2u;
            st_k=1u;st_f=0u;st_need=0u;st_patched=0u;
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
            map2(w_vbank);g_bsrc=w_bsrc;g_wbuf_hi=w_buf;
            fr_patch();
            stage=3u;
        }
        if(stage==0u&&g_dq==2u){            /* the writer takes the decoded view */
            pend_node=q_node;pend_head=q_head;w_buf=q_buf;w_vbank=q_vbank;w_bsrc=q_bsrc;
            g_wbuf_hi=w_buf;g_dq=0u;stage=1u;
        }
        if(g_dq==0u&&(g_want!=l_node||want_head!=l_head)
#if FR_STEPS
           &&!g_step_req
#endif
           ){
            q_node=l_node=g_want;q_head=l_head=want_head;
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
        /* The enemy takes what the view leaves: it runs only with time left
         * before the blank (the decode above had first call), one of think
         * or project a frame, a changed view's projection first. Doom
         * thinks at 35 Hz and moves in 3-tic steps; this is ~20-30 Hz. */
        g_en_tm[0]=VDP_VCOUNT;
        if(on_window(g_en_tm[0])&&g_en_tm[0]<EN_LAST_LINE){
            if(e_flip)en_flip();
            else if(g_en_vnode!=e_pnode||g_en_vhead!=e_phead||!g_en_tog){
                en_project();e_pnode=g_en_vnode;e_phead=g_en_vhead;g_en_tog=1u;
            }else{en_think();g_en_tog=0u;}
        }
        g_en_tm[1]=VDP_VCOUNT;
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
