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
 */
#include <stdint.h>
#include <string.h>
#include <gbdk/platform.h>
#include "fr_data.h"
#include "fr_motion.h"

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
static const uint16_t g_cram[32]=FR_CRAM;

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
    while(on_window(VDP_VCOUNT)){}
    while(!on_window(VDP_VCOUNT)){}
    display(1u);
    g_fr_node=ta_node;g_fr_head=ta_head;g_fr_scroll=scroll_for(ta_head);g_fr_phase=0u;

    for(;;){
        uint8_t keys,s,want_head,sh_head;
        uint16_t sh_node;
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
                if(ok){g_wtab=st_need;fr_write();g_fr_wend=VDP_VCOUNT;st_need=0u;}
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
            g_fr_t[3]=s;
            if(phase){g_wtab=TAB_A;fr_write();ta_node=pend_node;ta_head=pend_head;phase=0u;}
            else{g_wtab=TAB_B;fr_write();tb_node=pend_node;tb_head=pend_head;phase=1u;}
            g_fr_wend=VDP_VCOUNT;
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
