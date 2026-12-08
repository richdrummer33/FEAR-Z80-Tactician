/*
 * Fixed-camera turntable: the coloured diorama statue turning in place in the
 * lit room, on a Game Gear.
 *
 * The camera never moves, so only the statue and the floor its shadows sweep
 * change from angle to angle. All tiles share one VRAM pool (built by
 * tools/turntable/pack_turntable.py):
 *
 *   - a tile still needed by the next angle keeps its slot; a new one goes to
 *     a free slot that the angle on screen does not use, so the next angle's
 *     tiles stream in during active display without disturbing the picture;
 *   - when they are all in and the angle has had TT_FRAMES_PER_ANGLE frames,
 *     only the name-table cells that change are rewritten, below the LCD's
 *     window, so the switch is atomic and a half-drawn angle is never shown.
 *
 * Temporal phases: every angle is two pictures, A and B, shown on alternate
 * frames (tools/turntable/tt_shade.py). A half shade is one stop in A and
 * the next in B, and a half-covered silhouette pixel is statue in A and room
 * in B, so the eye sees the blend with no spatial dither. Each frame starts
 * by rewriting only the cells that differ between the phases; the swap to
 * the next angle replaces the flip on a B -> A frame, so it lands in phase A.
 *
 * Tile streaming is paced by the V counter rather than a fixed tile count,
 * unthrottled while the display is off below the window and throttled while
 * it is on (see "Frame structure"), and resumes mid-run if need be.
 *
 * Interrupts stay off and lines are found by polling the V counter: the
 * GBDK frame ISR touches the VDP address register, which would silently
 * redirect a tile stream that it interrupted.
 *
 * Tile data lives once in a store of raw banks after the linked code, read
 * through mapper frame 2; each direction's upload stream lists, per tile,
 * its VRAM run and its address in the store, so the forward and backward
 * streams share one copy of every tile. Tiles are row-coded against a
 * 256-row table at the start of each store bank and decoded as they are
 * written: at 27-29 T per byte while the display is on, inside the VDP's
 * safe rate, and as fast as the decoder goes while it is off. Name spans
 * use OTIR, display off only.
 *
 * Controls: hold RIGHT to turn the statue one way, LEFT the other. Speed
 * eases in over TT_RAMP_FRAMES when a direction is pressed and eases out when
 * it is released (a smoothstep on a ramp position that moves one step per
 * frame toward +RAMP, -RAMP or 0), so reversing passes smoothly through
 * standstill. Top speed is one angle per TT_FRAMES_PER_ANGLE frames. Built
 * with a second ring of views (TT_TWO_RINGS), UP and DOWN switch to the
 * high or the eye-level ring through a fade to black (see enter_ring).
 *
 * The packer emits the tiles and name-table swap for both directions. The
 * ROM always preloads the neighbour in the direction of travel, and swaps
 * only once that preload is complete, from phase B; a preload abandoned
 * because the player reversed is simply restarted the other way (its slots
 * were never on screen).
 */
#include <stdint.h>
#include <gbdk/platform.h>
#include "turntable_data.h"
#ifdef TT_TWO_RINGS
#include "tth_data.h"
#endif

/* Frame structure. The GG's LCD shows lines 24-167 of the VDP's 192. Each
 * frame's work starts at TT_BLANK_LINE (168), the first line below the
 * window: the display is turned off, the name table is rewritten and tiles
 * stream unthrottled until TT_FAST_LIMIT, early in the next frame (~4.6
 * lines a tile, so idle before TT_SHOW_LINE). At TT_SHOW_LINE (22), two
 * lines above the window, the display goes back on and tiles stream at the
 * active-display rate until TT_UPLOAD_LIMIT (168): the last tile (~5.6
 * lines) may run on below the window, where it is harmless, and the frame's
 * work then simply starts a few lines late. */
#define TT_BLANK_LINE 0xA8u
#define TT_SHOW_LINE 0x16u
#define TT_FAST_LIMIT 0x0Fu
#define TT_UPLOAD_LIMIT 0xA8u

/* Turning speed, in 1/4096 of an angle per frame. */
#define TT_RAMP_FRAMES 48
#define TT_VMAX ((4096u+TT_FRAMES_PER_ANGLE-1u)/TT_FRAMES_PER_ANGLE)
#define TT_STEP 4096
#define TT_HALF 2048   /* position is rounded: a step is due half way there */

/* VDP_CMD (0xBF) and VDP_DATA (0xBE) come from <sms/hardware.h>. */
#define VDP_CTRL VDP_CMD

const uint8_t *g_src;
uint8_t g_count;

volatile uint8_t g_tt_angle;     /* angle on screen, for an emulator to read */
volatile uint16_t g_tt_frames;   /* frames since boot */
volatile uint8_t g_tt_phase;     /* phase on screen: 0 = A, 1 = B */
volatile uint8_t g_tt_vline;     /* V counter when this frame's work finished */
volatile uint8_t g_tt_late;      /* frames a due step waited on its tiles */
volatile uint8_t g_tt_swapline;  /* V counter after the last name swap */
volatile uint8_t g_tt_fastline;  /* V counter when the display-off stream ended */
volatile uint8_t g_tt_angle_hi;  /* high byte of the angle on screen (> 256 angles) */

/* Angle index: 8 bits up to 256 angles, 16 beyond. */
#if TT_ANGLES > 256u
typedef uint16_t tt_idx_t;
#else
typedef uint8_t tt_idx_t;
#endif

/* Upload cursor: next byte of the stream, parts and runs not yet started,
 * tiles left in the current run, VRAM address (hi|0x40) of its next tile,
 * the stream's ROM bank (frame 1) and the current part's store bank (frame
 * 2). The stream holds a frame-2 address per tile, so a tile stored once in
 * the store serves both directions. */
const uint8_t *g_up_ptr;
uint8_t g_up_parts;
uint8_t g_up_runs;
uint8_t g_up_left;
uint16_t g_up_addr;
uint8_t g_up_limit;
uint8_t g_up_bank;
uint8_t g_up_tbank;
uint8_t g_store_base;            /* first bank of the current ring's store */
__sfr __at 0x7E VDP_VCOUNT;

static void vram_addr(uint16_t a){
    VDP_CTRL=(uint8_t)a;
    VDP_CTRL=(uint8_t)((a>>8)|0x40u);
}

/* Stream the upload cursor's tiles until it is empty or the V counter
 * reaches g_up_limit (lines 0xC0 and on never stop it). The
 * stream's bank must be in frame 1 and g_up_tbank in frame 2.
 *
 * The cursor lives in the alternate registers while streaming (interrupts
 * are off, and SDCC does not use them): HL' stream, DE' VRAM address, B'
 * tiles left in the run, C' the deadline line. The main set decodes a tile:
 * HL its row-coded data, B the row mask, DE a row-table address, C the data
 * port. A table row costs 27 T per byte (LD A,(DE) / OUT (C),A / INC D /
 * NOP) and a literal row 29 T (LD A,(HL) / OUT (C),A / INC HL / NOP): both
 * keep VRAM writes at least 26 T apart, the safe rate in active display. */
void tt_upload(void) __naked {
    __asm
    ld c,#0xBE
    exx
    ld hl,(_g_up_ptr)
    ld de,(_g_up_addr)
    ld a,(_g_up_limit)
    ld c,a
    ld a,(_g_up_left)
    ld b,a
    or a
    jr nz,00004$
00003$:
    ld a,(_g_up_runs)
    or a
    jr nz,00006$
    ld a,(_g_up_parts)
    or a
    jp z,00009$
    dec a
    ld (_g_up_parts),a
    ld a,(_g_store_base)
    add a,(hl)
    inc hl
    ld (_g_up_tbank),a
    ld (0xFFFF),a
    ld a,(hl)
    inc hl
    ld (_g_up_runs),a
    jr 00003$
00006$:
    dec a
    ld (_g_up_runs),a
    ld e,(hl)
    inc hl
    ld d,(hl)
    inc hl
    ld b,(hl)
    inc hl
00004$:
    ld a,e
    out (0xBF),a
    ld a,d
    out (0xBF),a
00001$:
    in a,(0x7E)
    cp #0xC0
    jr nc,00002$
    cp c
    jp nc,00009$
00002$:
    ld a,(hl)
    inc hl
    .db 0x08            ; EX AF,AF (alternate), as a byte: the C preprocessor balks at the quote
    ld a,(hl)
    inc hl
    exx
    ld h,a
    .db 0x08            ; EX AF,AF (alternate), as a byte: the C preprocessor balks at the quote
    ld l,a
    ld b,(hl)
    inc hl
    sla b
    jr c,020$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 021$
020$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
021$:
    sla b
    jr c,022$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 023$
022$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
023$:
    sla b
    jr c,024$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 025$
024$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
025$:
    sla b
    jr c,026$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 027$
026$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
027$:
    sla b
    jr c,028$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 029$
028$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
029$:
    sla b
    jr c,030$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 031$
030$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
031$:
    sla b
    jr c,032$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 033$
032$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
033$:
    sla b
    jr c,034$
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    ld a,(hl)
    out (c),a
    inc hl
    nop
    jr 035$
034$:
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
    inc d
    nop
    ld a,(de)
    out (c),a
035$:
    exx
    ld a,e
    add a,#32
    ld e,a
    jr nc,00005$
    inc d
00005$:
    dec b
    jp nz,00001$
    jp 00003$
00009$:
    ld (_g_up_ptr),hl
    ld (_g_up_addr),de
    ld a,b
    ld (_g_up_left),a
    exx
    ret
    __endasm;
}

/* The same, unthrottled, for while the display is off (lines 168-191,
 * VBlank and lines 0-21, none of them on the GG's LCD): a table row costs
 * 23 T per byte, a literal row 16 (OUTI). OUTI uses B, so the row mask is
 * kept in the alternate accumulator here. Its deadline wraps: it streams
 * on from TT_BLANK_LINE through the bottom of the frame and stops once the
 * V counter reaches g_up_limit at the top of the next. */
void tt_upload_fast(void) __naked {
    __asm
    ld c,#0xBE
    exx
    ld hl,(_g_up_ptr)
    ld de,(_g_up_addr)
    ld a,(_g_up_limit)
    ld c,a
    ld a,(_g_up_left)
    ld b,a
    or a
    jr nz,00004$
00003$:
    ld a,(_g_up_runs)
    or a
    jr nz,00006$
    ld a,(_g_up_parts)
    or a
    jp z,00009$
    dec a
    ld (_g_up_parts),a
    ld a,(_g_store_base)
    add a,(hl)
    inc hl
    ld (_g_up_tbank),a
    ld (0xFFFF),a
    ld a,(hl)
    inc hl
    ld (_g_up_runs),a
    jr 00003$
00006$:
    dec a
    ld (_g_up_runs),a
    ld e,(hl)
    inc hl
    ld d,(hl)
    inc hl
    ld b,(hl)
    inc hl
00004$:
    ld a,e
    out (0xBF),a
    ld a,d
    out (0xBF),a
00001$:
    in a,(0x7E)
    cp #0xA8             ; TT_BLANK_LINE
    jr nc,00002$
    cp c
    jp nc,00009$
00002$:
    ld a,(hl)
    inc hl
    .db 0x08            ; EX AF,AF (alternate), as a byte: the C preprocessor balks at the quote
    ld a,(hl)
    inc hl
    exx
    ld h,a
    .db 0x08            ; EX AF,AF (alternate), as a byte: the C preprocessor balks at the quote
    ld l,a
    ld a,(hl)
    inc hl
    .db 0x08            ; EX AF,AF: the row mask lives in the alternate A (OUTI uses B)
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,020$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 021$
020$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
021$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,022$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 023$
022$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
023$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,024$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 025$
024$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
025$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,026$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 027$
026$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
027$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,028$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 029$
028$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
029$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,030$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 031$
030$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
031$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,032$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 033$
032$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
033$:
    .db 0x08            ; EX AF,AF (alternate)
    add a,a
    jr c,034$
    .db 0x08            ; EX AF,AF (alternate)
    outi
    outi
    outi
    outi
    jr 035$
034$:
    .db 0x08            ; EX AF,AF (alternate)
    ld e,(hl)
    inc hl
    ld d,#0x80
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
    inc d
    ld a,(de)
    out (c),a
035$:
    exx
    ld a,e
    add a,#32
    ld e,a
    jr nc,00005$
    inc d
00005$:
    dec b
    jp nz,00001$
    jp 00003$
00009$:
    ld (_g_up_ptr),hl
    ld (_g_up_addr),de
    ld a,b
    ld (_g_up_left),a
    exx
    ret
    __endasm;
}

/* g_count bytes (1..255) from g_src at OTIR speed. Display off only. */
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

/* g_count (>0) spans from g_src: VRAM address (lo, hi|0x40), byte count,
 * words. ~21 T per byte plus ~70 T per span. Display off only. */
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

/* Whether line v is in the display-on part of the frame (TT_SHOW_LINE up
 * to TT_BLANK_LINE). Takes one reading: testing two separate reads of the V
 * counter can see 0xFF then 0x00 at the wrap and pass both tests. */
static uint8_t on_window(uint8_t v){
    return (uint8_t)(v>=TT_SHOW_LINE&&v<TT_BLANK_LINE);
}

/* Tables of the ring of views on screen. One ring: the pack's tables. Two
 * rings (TT_TWO_RINGS: a second pack, prefix tth, at another camera height,
 * with entry points): through a descriptor, switched by UP/DOWN. */
#ifdef TT_TWO_RINGS
#if TTH_ANGLES != TT_ANGLES || TTH_ENTRY_STEP != TT_ENTRY_STEP
#error "the two rings need the same angle count and entry step"
#endif
typedef struct {
    const void * const *bank_ref, * const *bbank_ref;
    const uint8_t * const *names, * const *flipa, * const *flipb, * const *bnames;
    const tt_stream_t *fstream, *bstream, *entry;
    const uint16_t * const *entry_names;
    const uint8_t *store_base;
} tt_ring_t;
static const tt_ring_t g_rings[2]={
    {tt_bank_ref,tt_bbank_ref,tt_names,tt_flipa,tt_flipb,tt_bnames,
     tt_fstream,tt_bstream,tt_entry,tt_entry_names,&tt_store_base},
    {tth_bank_ref,tth_bbank_ref,tth_names,tth_flipa,tth_flipb,tth_bnames,
     tth_fstream,tth_bstream,tth_entry,tth_entry_names,&tth_store_base}};
static const tt_ring_t *g_ring=&g_rings[0];
volatile uint8_t g_tt_ring;      /* ring on screen: 0 = eye level, 1 = high */
#define R_BANK(i) ((uint8_t)(uint16_t)g_ring->bank_ref[i])
#define R_BBANK(i) ((uint8_t)(uint16_t)g_ring->bbank_ref[i])
#define R_NAMES(i) (g_ring->names[i])
#define R_FLIPA(i) (g_ring->flipa[i])
#define R_FLIPB(i) (g_ring->flipb[i])
#define R_BNAMES(i) (g_ring->bnames[i])
#define R_FSTREAM(i) (&g_ring->fstream[i])
#define R_BSTREAM(i) (&g_ring->bstream[i])
#else
#define R_BANK(i) TT_BANK(i)
#define R_BBANK(i) TT_BBANK(i)
#define R_NAMES(i) (tt_names[i])
#define R_FLIPA(i) (tt_flipa[i])
#define R_FLIPB(i) (tt_flipb[i])
#define R_BNAMES(i) (tt_bnames[i])
#define R_FSTREAM(i) (&tt_fstream[i])
#define R_BSTREAM(i) (&tt_bstream[i])
#endif

/* Point the upload cursor at a stream (part count, then parts). */
static void load_stream(const tt_stream_t *st){
    const uint8_t *p=st->data;
    g_up_bank=(uint8_t)(uint16_t)st->bank;
    SWITCH_ROM(g_up_bank);
    g_up_parts=*p;
    g_up_ptr=p+1;
    g_up_runs=0u;
    g_up_left=0u;
}

/* Preload the neighbour of `shown` in direction dir (+1 / -1). */
static void start_upload(tt_idx_t shown,int8_t dir){
    if(dir>0)load_stream(R_FSTREAM(shown+1u==TT_ANGLES?0u:shown+1u));
    else load_stream(R_BSTREAM(shown?shown-1u:TT_ANGLES-1u));
}

static uint8_t upload_done(void){
    return (uint8_t)(g_up_parts==0u&&g_up_runs==0u&&g_up_left==0u);
}

/* Stream until the deadline line: unthrottled while the display is off,
 * at the active-display rate while it is on. */
static void upload_step(uint8_t fast){
    SWITCH_ROM(g_up_bank);
    SWITCH_ROM2(g_up_tbank);
    if(fast){g_up_limit=TT_FAST_LIMIT;tt_upload_fast();}
    else{g_up_limit=TT_UPLOAD_LIMIT;tt_upload();}
}

/* Display on/off without GBDK's DISPLAY_ON (whose register write ends with
 * EI). The VDP's address register is clobbered by a register write; the
 * upload cursor sets it again when it resumes. */
static void display(uint8_t on){
    if(on)shadow_VDP_R1|=R1_DISP_ON;else shadow_VDP_R1&=(uint8_t)~R1_DISP_ON;
    VDP_CTRL=shadow_VDP_R1;
    VDP_CTRL=VDP_R1;
}

/* Play a span stream: count byte, then spans. Its bank must be mapped. */
static void play_stream(const uint8_t *p){
    if(*p){
        g_src=p+1;
        g_count=*p;
        tt_play_spans();
    }
}

#ifdef TT_TWO_RINGS
/* Switching rings: the picture fades to black through TT_FADE palette
 * levels (one a frame, written below the window), cuts to the other ring at
 * the nearest entry point -- all of that angle's tiles and its full name
 * table, loaded with the display off -- and fades back in. */
#define TT_FADE 8u
static uint16_t g_fade[TT_FADE+1u][32];

static void make_fades(void){
    uint8_t k,i;
    for(k=0u;k<=TT_FADE;++k)for(i=0u;i<32u;++i){
        uint16_t w=tt_cram[i];
        g_fade[k][i]=(uint16_t)(((w&15u)*k/TT_FADE)|((((w>>4)&15u)*k/TT_FADE)<<4)|
                                ((((w>>8)&15u)*k/TT_FADE)<<8));
    }
}

/* Display off only. */
static void write_cram(uint8_t level){
    VDP_CTRL=0x00u;
    VDP_CTRL=0xC0u;
    g_src=(const uint8_t *)g_fade[level];
    g_count=64u;
    tt_out_fast();
}

/* Show ring r at entry point k (its angle k * TT_ENTRY_STEP), in phase A.
 * Display off; takes a few frames. */
static void enter_ring(uint8_t r,uint8_t k){
    const tt_stream_t *e;
    uint8_t row;
    g_ring=&g_rings[r];
    g_tt_ring=r;
    g_store_base=*g_ring->store_base;
    e=&g_ring->entry[k];
    load_stream(e);
    g_up_limit=0xFFu;                        /* display is off: no deadline */
    tt_upload_fast();
    SWITCH_ROM(g_up_bank);
    for(row=0u;row<18u;++row){
        vram_addr((uint16_t)(0x3800u+((uint16_t)(TT_NT_ROW0+row)*32u+TT_NT_COL0)*2u));
        g_src=(const uint8_t *)(g_ring->entry_names[k]+(uint16_t)row*20u);
        g_count=40u;
        tt_out_fast();
    }
}
#endif

/* Speed by ramp position k: smoothstep, VMAX * x^2 (3 - 2x) with
 * x = k / TT_RAMP_FRAMES. The arguments are x^2 (3 - 2x) in 1/65536,
 * generated for TT_RAMP_FRAMES = 48; regenerate them if that changes. */
#define TT_EASE(f) ((uint16_t)(((uint32_t)TT_VMAX*(f##u))>>16))
static const uint16_t g_vtab[TT_RAMP_FRAMES+1]={
    TT_EASE(0),
    TT_EASE(84),
    TT_EASE(332),
    TT_EASE(736),
    TT_EASE(1289),
    TT_EASE(1985),
    TT_EASE(2816),
    TT_EASE(3775),
    TT_EASE(4855),
    TT_EASE(6048),
    TT_EASE(7348),
    TT_EASE(8748),
    TT_EASE(10240),
    TT_EASE(11817),
    TT_EASE(13473),
    TT_EASE(15200),
    TT_EASE(16991),
    TT_EASE(18839),
    TT_EASE(20736),
    TT_EASE(22676),
    TT_EASE(24652),
    TT_EASE(26656),
    TT_EASE(28681),
    TT_EASE(30721),
    TT_EASE(32768),
    TT_EASE(34815),
    TT_EASE(36855),
    TT_EASE(38880),
    TT_EASE(40884),
    TT_EASE(42860),
    TT_EASE(44800),
    TT_EASE(46697),
    TT_EASE(48545),
    TT_EASE(50336),
    TT_EASE(52063),
    TT_EASE(53719),
    TT_EASE(55296),
    TT_EASE(56788),
    TT_EASE(58188),
    TT_EASE(59488),
    TT_EASE(60681),
    TT_EASE(61761),
    TT_EASE(62720),
    TT_EASE(63551),
    TT_EASE(64247),
    TT_EASE(64800),
    TT_EASE(65204),
    TT_EASE(65452),
    TT_EASE(65535)
};

void main(void){
    uint8_t row;
    tt_idx_t shown=0u;
    int8_t ramp=0,dir=1;
    int16_t pos=0,vel;
#ifdef TT_TWO_RINGS
    uint8_t fade=TT_FADE,want_ring=0u;
    int8_t fading=0;
    make_fades();
#endif

    DISPLAY_OFF;
    __WRITE_VDP_REG(VDP_R2,R2_MAP_0x3800);
    /* No sprites are used, but the VDP still walks a sprite table every
     * line. Pin it to 0x3F00 (terminated below) and pin sprite patterns to
     * the low 256 slots explicitly rather than trusting start-up defaults. */
    __WRITE_VDP_REG(VDP_R5,R5_SAT_0x3F00);
    __WRITE_VDP_REG(VDP_R6,R6_DATA_0x0000);
    HIDE_SPRITES;
    SET_BORDER_COLOR(0u);
    set_bkg_palette(0u,2u,(const palette_color_t *)tt_cram);
    g_store_base=tt_store_base;
    __critical {
        vram_addr(0x3F00u);VDP_DATA=0xD0u;   /* empty sprite table */
        SWITCH_ROM(BANK(tt_boot));
        g_up_parts=tt_boot_stream[0];
        g_up_ptr=tt_boot_stream+1;
        g_up_runs=0u;
        g_up_left=0u;
        g_up_limit=0xFFu;                    /* display is off: no deadline */
        tt_upload_fast();
        SWITCH_ROM(BANK(tt_boot));
        for(row=0u;row<18u;++row){
            vram_addr((uint16_t)(0x3800u+((uint16_t)(TT_NT_ROW0+row)*32u+TT_NT_COL0)*2u));
            g_src=(const uint8_t *)(tt_boot_names+(uint16_t)row*20u);
            g_count=40u;
            tt_out_fast();
        }
    }
    disable_interrupts();
#ifdef TT_DEBUG_LINES
    *(volatile uint16_t *)0xD0F2u=0xD100u;
#endif
    start_upload(shown,dir);
    DISPLAY_ON;
    /* __WRITE_VDP_REG (so DISPLAY_ON) ends with an unconditional EI: turn
     * interrupts off again, or GBDK's VBlank handler runs every frame and,
     * if a tile is in flight at VBlank, redirects it to the sprite table. */
    disable_interrupts();

    for(;;){
        uint8_t keys;
        int8_t want=0,target;
        /* Every line from TT_BLANK_LINE to TT_SHOW_LINE is off the LCD, so
         * a stream that overran the line is simply late, not wrong. */
        while(on_window(VDP_VCOUNT)){}
        display(0u);
#ifdef TT_DEBUG_LINES
        {uint8_t *r=*(uint8_t **)0xD0F2u;r[0]=VDP_VCOUNT;}
#endif
        ++g_tt_frames;
        keys=joypad();
        target=(keys&J_RIGHT)?TT_RAMP_FRAMES:(keys&J_LEFT)?-TT_RAMP_FRAMES:0;
        if(ramp<target)++ramp;else if(ramp>target)--ramp;
        vel=ramp>=0?(int16_t)g_vtab[ramp]:-(int16_t)g_vtab[-ramp];
        pos+=vel;
        if(pos>=TT_HALF)want=1;else if(pos<=-TT_HALF)want=-1;
#ifdef TT_TWO_RINGS
        if(keys&J_UP)want_ring=1u;else if(keys&J_DOWN)want_ring=0u;
        if(!fading&&want_ring!=g_tt_ring)fading=-1;
        if(fading){
            fade=(uint8_t)(fade+fading);
            write_cram(fade);
            if(!fade){
                /* Black: cut to the nearest entry point of the other ring. */
                uint16_t k=((uint16_t)shown+TT_ENTRY_STEP/2u)/TT_ENTRY_STEP;
                if(k==TT_ENTRIES)k=0u;
                shown=(tt_idx_t)(k*TT_ENTRY_STEP);
                g_tt_angle=(uint8_t)shown;
                g_tt_angle_hi=(uint8_t)((uint16_t)shown>>8);
                g_tt_phase=0u;
                pos=0;
                enter_ring(want_ring,(uint8_t)k);
                start_upload(shown,dir);
                fading=1;
                goto frame_end;
            }
            if(fade==TT_FADE)fading=0;
        }
#endif
        {   /* Preload toward travel: the way it is moving, else the way it
             * is being pushed, else wherever it last went. */
            int8_t d=ramp>0?1:ramp<0?-1:target>0?1:target<0?-1:dir;
            if(d!=dir){dir=d;start_upload(shown,dir);}
        }
        /* Name-table work first, below the window: either a step (only
         * from phase B, so it lands in A) or the phase flip. */
        /* g_tt_angle and g_tt_phase name the picture the next frame shows,
         * so they are set before the name writes, which can run on past an
         * emulator's frame boundary. */
        if(want&&want==dir&&g_tt_phase&&upload_done()){
            if(dir>0){
                shown=(tt_idx_t)(shown+1u==TT_ANGLES?0u:shown+1u);
                g_tt_angle=(uint8_t)shown;
                g_tt_angle_hi=(uint8_t)((uint16_t)shown>>8);
                g_tt_phase=0u;
                SWITCH_ROM(R_BANK(shown));
                play_stream(R_NAMES(shown));
                pos-=TT_STEP;
            }else{
                shown=(tt_idx_t)(shown?shown-1u:TT_ANGLES-1u);
                g_tt_angle=(uint8_t)shown;
                g_tt_angle_hi=(uint8_t)((uint16_t)shown>>8);
                g_tt_phase=0u;
                SWITCH_ROM(R_BBANK(shown));
                play_stream(R_BNAMES(shown));
                pos+=TT_STEP;
            }
            g_tt_swapline=VDP_VCOUNT;
            start_upload(shown,dir);
        }else{
            if(want){
                /* Due but not ready: hold at the step rather than bank the
                 * debt, so a late step is never followed by a lurch. */
                pos=want>0?TT_HALF:-TT_HALF;
                if(g_tt_phase&&want==dir)++g_tt_late;
            }
            SWITCH_ROM(R_BANK(shown));
            if(g_tt_phase){g_tt_phase=0u;play_stream(R_FLIPA(shown));}
            else{g_tt_phase=1u;play_stream(R_FLIPB(shown));}
        }
        if(!upload_done())upload_step(1u);
#ifdef TT_TWO_RINGS
    frame_end:
#endif
        g_tt_fastline=VDP_VCOUNT;
        while(!on_window(VDP_VCOUNT)){}
        display(1u);
#ifdef TT_DEBUG_LINES
        {uint8_t *r=*(uint8_t **)0xD0F2u;r[1]=VDP_VCOUNT;r+=2;if(r==(uint8_t *)0xD900u)r=(uint8_t *)0xD100u;*(uint8_t **)0xD0F2u=r;}
#endif
        if(!upload_done())upload_step(0u);
        g_tt_vline=VDP_VCOUNT;
    }
}
