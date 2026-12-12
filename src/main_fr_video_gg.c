/*
 * A 360-degree video on rails, on a GG-X Game Gear cart: time plays by
 * itself while the d-pad looks round (tools/videobake/videobake.py).
 *
 * Every baked frame of the video is a "spot" with FR_VP pitch levels x
 * FR_HEADINGS yaw headings of 90-degree perspective views, drawn from ONE
 * fixed tile set with the A/B temporal dither -- the same data, decoder,
 * writer and pipeline as the perspective free roam (main_fr_persp_gg.c);
 * only the input differs: node = t * FR_VP + pitch level.
 *
 * Looking (a weighted gimbal: speed eases in and out on an S curve):
 * LEFT/RIGHT turn (continuous; the nearest heading plus the
 * horizontal scroll, +-8 px), UP/DOWN pitch (continuous; the nearest level,
 * ~16 px apart at the centre, plus the vertical scroll, +-8 px: map rows 2
 * and 21 repeat the view's edge rows). Pitch is clamped to the baked levels.
 *
 * Time: one baked frame every FR_TPF frames (60 / fps), looping at the end.
 * START pauses, button 1 holds fast forward, button 2 rewind (x FR_SEEK).
 *
 * Sound (FR_AUDIO): the soundtrack as PSG register values, one tick a frame
 * in step with the video, silent while paused or seeking.
 */
#include <stdint.h>
#include <string.h>
#include <gbdk/platform.h>
#include "fr_data.h"
#include "fr_motion.h"
#include "fr_video.h"

#define VDP_CTRL VDP_CMD
__sfr __at 0x7E VDP_VCOUNT;

#define BLANK_LINE 0xA8u
#define SHOW_LINE 0x10u
#define WRITE_LAST 0xC0u  /* latest start that still ends before line 0x18 */
#define NT_ROW0 3u
#define NONE 0xFFFFu
#define HEAD_MASK (FR_HEADINGS - 1u)
#define FR_EDGE_ROWS 1      /* map rows 2 and 21 repeat the view's edge rows: the pitch scroll */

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
#if FR_DITHER && FR_TILES > 384
#error "dither: the B name table at 0x3000 leaves room for 384 tiles"
#endif

/* --- data ----------------------------------------------------------------- */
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

/* --- looking and time ----------------------------------------------------- */
#if !FR_DITHER
#error "the video cart is built with the A/B dither"
#endif
static void set_vscroll(int8_t v){
    VDP_CTRL=(uint8_t)(v<0?224+v:v);
    VDP_CTRL=VDP_R9;
    g_fr_vscroll=(uint8_t)(v<0?224+v:v);
}
static uint16_t g_yaw;
static int16_t g_pitch;            /* 1/16 px up from the middle level's centre */
static int16_t g_vw,g_vp;          /* turn and pitch speeds, x16 */
static int16_t g_aw,g_ap;          /* the gimbal's drive: speeds the camera is easing toward, x16 */
#ifndef FR_LOOK_TURN
#define FR_LOOK_TURN (FR_TURN*13/16) /* the view pipeline's pace with time running */
#endif
#ifndef FR_LOOK_SHIFT
#define FR_LOOK_SHIFT 3            /* each stage closes 1/8 of the gap a frame */
#endif
static uint16_t g_t;               /* baked frame */
static uint8_t g_tf;               /* GG frames into it */
static uint8_t g_pause,g_start_was;
static uint8_t g_mute=1u;          /* sound off (paused, seeking) */
static uint16_t g_want;            /* node: g_t * FR_VP + pitch level */
volatile uint16_t g_fr_t_now;      /* baked frame wanted */
volatile uint8_t g_fr_level;       /* pitch level on screen */
volatile int16_t g_fr_pitch;
volatile uint8_t g_fr_pause;

#define PITCH_LIM ((int16_t)(((FR_VP-1)/2)*16+8)*16)   /* the last level + the scroll's 8 px */

/* A weighted gimbal: two first-order lags in a row. The drive eases toward
 * the stick's speed, the camera's speed eases toward the drive, so a turn
 * starts and stops on an S curve (no jerk), settling in ~0.6 s. */
static int16_t lag(int16_t v,int16_t t){
    int16_t d=(int16_t)((t-v)>>FR_LOOK_SHIFT);
    if(!d&&t!=v)d=t>v?1:-1;
    return (int16_t)(v+d);
}
/* Pitch level for a pitch, and the vertical scroll that moves it the rest
 * of the way (looking further up moves the content down: a negative
 * scroll). */
static uint8_t level_for(int16_t pitch){
    int16_t l=(int16_t)((pitch+(int16_t)(FR_VP/2)*256+128)>>8);   /* 16 px = 256 */
    if(l<0)l=0;
    if(l>(int16_t)(FR_VP-1))l=FR_VP-1;
    return (uint8_t)l;
}
static int8_t vscroll_for(uint8_t level){
    int16_t d=(int16_t)((g_pitch-((int16_t)level-(int16_t)(FR_VP/2))*256)>>4);
    if(d>8)d=8;
    if(d<-8)d=-8;
    return (int8_t)-d;
}
static uint8_t g_sh_level;         /* pitch level on screen */
/* The newest view written (its A layout): the turn and pitch may run up to
 * the scroll's 8 px past it. (The table on screen alternates between it and
 * the one before for a frame, so a limit from that one jerked back and
 * forth.) */
static uint8_t g_lk_head,g_lk_level;
static int16_t lead(int16_t v,int16_t lim);
static void look(uint8_t keys){
    /* time on rails: one baked frame every FR_TPF GG frames; START pauses,
     * button 1 (J_B) holds fast forward, button 2 (J_A) rewind */
    uint8_t rate=1u;
    int8_t dir=1;
    if((keys&J_START)&&!g_start_was)g_pause^=1u;
    g_start_was=(uint8_t)(keys&J_START);
    if(keys&J_B){rate=FR_SEEK;}
    else if(keys&J_A){rate=FR_SEEK;dir=-1;}
    else if(g_pause)rate=0u;
    g_tf+=rate;
    while(g_tf>=FR_TPF){
        g_tf-=FR_TPF;
        if(dir>0){if(++g_t>=FR_VT)g_t=0u;}
        else{if(g_t==0u)g_t=FR_VT-1u;else --g_t;}
    }
    g_fr_pause=g_pause;
    g_mute=(uint8_t)(rate!=1u||dir<0);   /* paused or seeking: silence */
    /* look: left/right yaw, up/down pitch; both ease in and out */
    g_aw=lag(g_aw,(keys&J_RIGHT)?FR_LOOK_TURN*16:(keys&J_LEFT)?-FR_LOOK_TURN*16:0);
    g_ap=lag(g_ap,(keys&J_UP)?FR_PITCH*16:(keys&J_DOWN)?-FR_PITCH*16:0);
    g_vw=lag(g_vw,g_aw);
    g_vp=lag(g_vp,g_ap);
    {
        /* never past what the scroll can show from the newest view, and
         * never pulled back: out of reach, the camera holds still (its
         * speed kept) until the view it needs is on screen */
        uint16_t base=(uint16_t)g_lk_head<<FR_HEADING_SHIFT;
        uint16_t ny=(uint16_t)(g_yaw+(uint16_t)(int16_t)(g_vw>>4));
        int16_t d=(int16_t)((((ny>>7)&511u)-base)&511u),d0;
        if(d>=256)d-=512;
        if(d>8||d<-8){
            d0=(int16_t)((((g_yaw>>7)&511u)-base)&511u);
            if(d0>=256)d0-=512;
            if(d0<=8&&d0>=-8)ny=(uint16_t)((((d>0?base+8u:base-8u)&511u)<<7));
            else if((d<0?-d:d)>=(d0<0?-d0:d0))ny=g_yaw;
        }
        g_yaw=ny;
    }
    {
        int16_t c=(int16_t)(((int16_t)g_lk_level-(int16_t)(FR_VP/2))*256);
        /* levels are 16 px apart and the scroll reaches 8: a pitch just
         * past half way asks for the next level (the scroll is 1 px short
         * until it is on screen) */
        int16_t np=(int16_t)(g_pitch+(g_vp>>4));
        if(np>c+144)np=g_pitch>c+144?(np<g_pitch?np:g_pitch):c+144;
        if(np<c-144)np=g_pitch<c-144?(np>g_pitch?np:g_pitch):c-144;
        g_pitch=np;
        if(g_pitch>PITCH_LIM){g_pitch=PITCH_LIM;if(g_vp>0)g_vp=g_ap=0;}
        if(g_pitch<-PITCH_LIM){g_pitch=-PITCH_LIM;if(g_vp<0)g_vp=g_ap=0;}
    }
    g_want=(uint16_t)(g_t*FR_VP+level_for((int16_t)(g_pitch+lead(g_vp,128))));
    g_fr_t_now=g_t;g_fr_yaw=g_yaw;g_fr_pitch=g_pitch;
}

/* The view asked for leads the camera by ~3 frames of its turn (at most
 * half a heading, so the scroll still reaches it): the next heading is on
 * its way before the camera gets there, instead of the turn waiting for it. */
static int16_t lead(int16_t v,int16_t lim){
    int16_t l=(int16_t)((v>>4)*3);
    return l>lim?lim:l<-lim?-lim:l;
}
static uint8_t heading_now(void){
    uint16_t st=(uint16_t)((uint16_t)(g_yaw+(uint16_t)lead(g_vw,512))>>7)&511u;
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

/* --- sound ---------------------------------------------------------------------- */
#ifndef FR_AUDIO
#define FR_AUDIO 0
#endif
#if FR_AUDIO
/* The soundtrack, resynthesised for the PSG (tools/videobake/psg_audio.py):
 * one tick of register values a frame, in step with the video (tick =
 * t * FR_TPF + frames into it), written in the blank. 8 bytes a tick: three
 * tones (divider | attenuation << 10) and the noise (control | attenuation
 * << 4). The noise control is written only when it changes: a write
 * restarts the noise shift register. */
__sfr __at 0x7F PSG_PORT;
static uint8_t g_nctl=0xFFu;
static void psg_tick(void){
    const uint8_t *p;
    uint16_t a;
    uint8_t c,lo,hi;
    if(g_mute){
        PSG_PORT=0x9Fu;PSG_PORT=0xBFu;PSG_PORT=0xDFu;PSG_PORT=0xFFu;
        return;
    }
    a=(uint16_t)(g_t*FR_TPF+g_tf);
    map2((uint16_t)(FR_AUDIO_BANK+(a>>11)));
    p=(const uint8_t *)(0x8000u+((a&2047u)<<3));
    for(c=0u;c<0x60u;c+=0x20u){
        lo=p[0];hi=p[1];p+=2;
        PSG_PORT=(uint8_t)(0x80u|c|(lo&15u));
        PSG_PORT=(uint8_t)((lo>>4)|((hi&3u)<<4));
        PSG_PORT=(uint8_t)(0x90u|c|(hi>>2));
    }
    c=p[0];
    if((c&7u)!=g_nctl){g_nctl=(uint8_t)(c&7u);PSG_PORT=(uint8_t)(0xE0u|g_nctl);}
    PSG_PORT=(uint8_t)(0xF0u|(c>>4));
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
    uint16_t i;
    uint16_t ta_node,tb_node,pend_node,sh_node;
    uint8_t ta_head,tb_head,pend_head,stage,phase;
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
    vram_addr(0x3000u);
    for(i=0u;i<0x400u;++i){VDP_DATA=0u;VDP_DATA=0u;}
    g_yaw=FR_START_YAW;g_pitch=0;g_t=0u;g_tf=0u;
    g_sh_level=g_lk_level=FR_VP/2;
    g_want=(uint16_t)(FR_VP/2);
    ta_node=tb_node=pend_node=g_want;ta_head=tb_head=pend_head=heading_now();
    g_lk_head=ta_head;
    l_node=ta_node;l_head=ta_head;
    locate(pend_node,pend_head);fr_decode();
    g_wtab=TAB_A;fr_write();
    map2(g_vbank);fr_patch();
    g_wtab=TAB_B;fr_write();
    phase=0u;set_r2(R2_A);
    set_scroll(scroll_for(ta_head));
    set_vscroll(0);
    stage=0u;
    while(on_window(VDP_VCOUNT)){}
    while(!on_window(VDP_VCOUNT)){}
    display(1u);
    g_fr_node=ta_node;g_fr_head=ta_head;g_fr_scroll=scroll_for(ta_head);g_fr_phase=0u;

    for(;;){
        uint8_t keys,s,want_head,sh_head;
        while(on_window(VDP_VCOUNT)){}
        display(0u);
        /* blank: a new view goes into the table that was not on screen last
         * frame (the A layout, then the B layout into the other one a blank
         * later), so the tables keep alternating every frame */
        s=VDP_VCOUNT;
        if((stage==1u||stage==3u)&&s>=BLANK_LINE&&s<WRITE_LAST){
            g_fr_t[3]=s;
            if(phase){g_wtab=TAB_A;fr_write();ta_node=pend_node;ta_head=pend_head;phase=0u;}
            else{g_wtab=TAB_B;fr_write();tb_node=pend_node;tb_head=pend_head;phase=1u;}
            g_fr_wend=VDP_VCOUNT;
            if(stage==1u){stage=2u;++g_fr_swaps;g_lk_head=pend_head;g_lk_level=(uint8_t)(pend_node%FR_VP);}else stage=0u;
        }else phase^=1u;
        set_r2(phase?R2_B:R2_A);
        if(phase){sh_node=tb_node;sh_head=tb_head;}else{sh_node=ta_node;sh_head=ta_head;}
        /* the level on screen: node % FR_VP (the two tables can hold two
         * frames of time, never two levels for long: both get the newest) */
        g_sh_level=(uint8_t)(sh_node%FR_VP);
        s=scroll_for(sh_head);
        set_scroll(s);
        set_vscroll(vscroll_for(g_sh_level));
#if FR_AUDIO
        psg_tick();
#endif
        ++g_fr_frames;
        /* the rest of the blank: decode */
        if(g_dq==1u){dec_some(1u);if(g_dec_done){g_dq=2u;q_bsrc=g_bsrc;}}
        if(stage==0u&&g_dq==2u){
            pend_node=q_node;pend_head=q_head;w_buf=q_buf;w_vbank=q_vbank;w_bsrc=q_bsrc;
            g_wbuf_hi=w_buf;g_dq=0u;stage=1u;
        }
        while(!on_window(VDP_VCOUNT)){}
        display(1u);
        g_fr_node=sh_node;g_fr_head=sh_head;g_fr_scroll=s;g_fr_phase=phase;g_fr_level=g_sh_level;
        /* display on: input, time; B's patches, or the next decode */
        g_fr_t[0]=VDP_VCOUNT;
        keys=joypad();
        look(keys);
        g_fr_t[1]=VDP_VCOUNT;
        want_head=heading_now();
        if(stage==2u){
            map2(w_vbank);g_bsrc=w_bsrc;g_wbuf_hi=w_buf;
            fr_patch();
            stage=3u;
        }
        if(stage==0u&&g_dq==2u){            /* the writer takes the decoded view */
            pend_node=q_node;pend_head=q_head;w_buf=q_buf;w_vbank=q_vbank;w_bsrc=q_bsrc;
            g_wbuf_hi=w_buf;g_dq=0u;stage=1u;
        }
        if(g_dq==0u&&(g_want!=l_node||want_head!=l_head)){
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
        g_fr_t[2]=VDP_VCOUNT;
        g_fr_vline=VDP_VCOUNT;
        if(!on_window(g_fr_vline))++g_fr_late;
    }
}
