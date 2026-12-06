/*
 * Fixed-camera turntable: the coloured diorama statue turning in place in the
 * lit room, on a Game Gear.
 *
 * The camera never moves, so the room is a static picture loaded once at boot.
 * Each angle only replaces the statue and the floor its shadow sweeps:
 *
 *   - its tiles stream into whichever of the two VRAM buffers is NOT on screen
 *     (angle i always uses buffer i & 1), a fixed number of tiles per frame;
 *   - when an angle's tiles are all resident, its name-table spans are written
 *     at the start of the next VBlank, so the switch is atomic and a half-drawn
 *     angle is never shown.
 *
 * Every angle takes exactly TT_FRAMES_PER_ANGLE frames, so the statue turns
 * at a constant speed whatever each angle's upload size.
 *
 * Interrupts stay off and VBlank is found by polling the V counter: the
 * GBDK frame ISR touches the VDP address register, which would silently
 * redirect a tile stream that it interrupted.
 *
 * Tile streaming runs during active display as well, at 28 T-states per byte
 * (OUTI plus three NOPs), which is inside the VDP's safe access rate outside
 * VBlank. Name-table spans use OTIR and are only ever written inside VBlank.
 *
 * Controls: none needed. START pauses or resumes the turn; holding LEFT or
 * RIGHT while paused steps it a frame at a time.
 */
#include <stdint.h>
#include <gbdk/platform.h>
#include "turntable_data.h"

/* One frame is 59,736 T and a streamed tile costs ~940 T. The first frame of
 * an angle carries the name swap (~9 kT) plus TT_FIRST_CAP tiles; later frames
 * stream TT_UPLOAD_CAP. Both are set by the packer and leave margin before the
 * next VBlank; g_tt_vline records where each frame's work ended. */
#define TT_FRAMES_PER_ANGLE TT_VBLANKS_PER_ANGLE

/* VDP_CMD (0xBF) and VDP_DATA (0xBE) come from <sms/hardware.h>. */
#define VDP_CTRL VDP_CMD

/* Parameters for the two naked routines below. */
const uint8_t *g_src;
uint8_t g_count;

volatile uint8_t g_tt_angle;     /* angle on screen, for an emulator to read */
volatile uint16_t g_tt_frames;   /* frames since boot */
volatile uint8_t g_tt_vline;     /* V counter when this frame's work finished */
__sfr __at 0x7E VDP_VCOUNT;

static void vram_addr(uint16_t a){
    VDP_CTRL=(uint8_t)a;
    VDP_CTRL=(uint8_t)((a>>8)|0x40u);
}

/* g_count tiles from g_src to the current VRAM address, 28 T per byte. */
void tt_stream_tiles(void) __naked {
    __asm
    ld hl,(_g_src)
    ld a,(_g_count)
    or a
    ret z
    ld e,a
    ld c,#0xBE
00001$:
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    outi
    nop
    nop
    nop
    dec e
    jp nz,00001$
    ret
    __endasm;
}

/* g_count bytes (1..255) from g_src at OTIR speed. VBlank only. */
void tt_out_fast(void) __naked {
    __asm
    ld hl,(_g_src)
    ld a,(_g_count)
    ld b,a
    ld c,#0xBE
    otir
    ret
    __endasm;
}

/* Wait for the start of the next VBlank: V counter == 192.
 *
 * The status flag is not used. Polling it races the VDP (a read that lands as
 * the flag is set can clear it unseen, losing a whole frame), and in practice
 * it dropped a frame most of the time. The V counter visits 0xC0 exactly once
 * per frame on NTSC (0x00..0xDA, then 0xD5..0xFF), and a line lasts 228 T,
 * far longer than this loop, so it cannot be stepped over. */
static void wait_vblank(void){
    while(VDP_VCOUNT!=0xC0u){}
    ++g_tt_frames;
}

/* g_count spans from g_src: VRAM address (lo, hi|0x40), byte count, words.
 * ~21 T per byte plus ~70 T per span: well inside VBlank. */
void tt_play_spans(void) __naked {
    __asm
    ld hl,(_g_src)
    ld a,(_g_count)
    ld e,a
    ld c,#0xBE
00001$:
    ld a,(hl)
    inc hl
    out (0xBF),a
    ld a,(hl)
    inc hl
    out (0xBF),a
    ld b,(hl)
    inc hl
    otir
    dec e
    jr nz,00001$
    ret
    __endasm;
}

static void write_spans(uint8_t angle){
    SWITCH_ROM(TT_BANK(angle));
    g_src=tt_names[angle];
    g_count=TT_SPANS;
    tt_play_spans();
}

static void upload_chunk(uint8_t angle,uint8_t first,uint8_t n){
    SWITCH_ROM(TT_BANK(angle));
    vram_addr((uint16_t)((tt_first_slot[angle]+first)*32u));
    g_src=tt_tiles[angle]+(uint16_t)first*32u;
    g_count=n;
    tt_stream_tiles();
}

static void upload_all(uint8_t angle){
    uint8_t done=0u,n=tt_ntiles[angle];
    while(done<n){
        uint8_t k=(uint8_t)(n-done>TT_UPLOAD_CAP?TT_UPLOAD_CAP:n-done);
        upload_chunk(angle,done,k);
        done=(uint8_t)(done+k);
    }
}

void main(void){
    uint8_t row,shown=0u,next,frame=0u,done=0u,paused=0u,prev_keys=0u;

    DISPLAY_OFF;
    __WRITE_VDP_REG(VDP_R2,R2_MAP_0x3800);
    /* No sprites are used, but the VDP still walks a sprite table every
     * line. Pin it to 0x3F00 (terminated below) and pin sprite patterns to
     * the low 256 slots explicitly rather than trusting start-up defaults: the
     * streamed tile buffers live in slots 256+ too. */
    __WRITE_VDP_REG(VDP_R5,R5_SAT_0x3F00);
    __WRITE_VDP_REG(VDP_R6,R6_DATA_0x0000);
    HIDE_SPRITES;
    SET_BORDER_COLOR(0u);
    set_bkg_palette(0u,2u,(const palette_color_t *)tt_cram);
    __critical {
        /* Sprite table terminator, so no stray sprite is ever drawn. */
        vram_addr(0x3F00u);VDP_DATA=0xD0u;
        vram_addr(0u);
        g_src=tt_resident;
        g_count=(uint8_t)TT_RESIDENT_TILES;
        tt_stream_tiles();
        upload_all(0u);
        for(row=0u;row<18u;++row){
            vram_addr((uint16_t)(0x3800u+((uint16_t)(TT_NT_ROW0+row)*32u+TT_NT_COL0)*2u));
            g_src=(const uint8_t *)(tt_boot_names+(uint16_t)row*20u);
            g_count=40u;
            tt_out_fast();
        }
    }
    disable_interrupts();
    DISPLAY_ON;

    next=1u;
    wait_vblank();
    for(;;){
        uint8_t keys;
        wait_vblank();
        /* Name swap first, while VBlank is still young. */
        if(frame==0u&&done){
            write_spans(next);
            shown=next;g_tt_angle=shown;
            next=(uint8_t)(shown+1u==TT_ANGLES?0u:shown+1u);
            done=0u;
        }
        keys=joypad();
        if((keys&J_START)&&!(prev_keys&J_START))paused^=1u;
        prev_keys=keys;
        if(paused&&!(keys&(J_LEFT|J_RIGHT))){continue;}
        if(!done){
            /* Frame 0 also carried the swap, so it streams fewer tiles. */
            uint8_t n=tt_ntiles[next];
            uint8_t first=frame?(uint8_t)(TT_FIRST_CAP+(frame-1u)*TT_UPLOAD_CAP):0u;
            uint8_t cap=frame?TT_UPLOAD_CAP:TT_FIRST_CAP;
            if(first<n)
                upload_chunk(next,first,(uint8_t)(n-first>cap?cap:n-first));
        }
        g_tt_vline=VDP_VCOUNT;
        if(++frame==TT_FRAMES_PER_ANGLE){frame=0u;done=1u;}
    }
}
