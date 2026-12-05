/*
 * A Game Gear ROM that exercises the two VDP faults the lint describes, so
 * they can be observed in a running emulator rather than argued about.
 *
 * The screen is split: the left half of the background selects palette 0, the
 * right half selects palette 1. Both halves draw the same tile, whose pixels
 * are all colour index 1, so each half simply shows whatever index 1 of its
 * palette currently holds. A single sprite sits over the left half.
 *
 *   palette 0 index 1  GREEN   the background's own colour
 *   palette 1 index 1  BLUE    what the background loaded for its lit tiles
 *   sprite   index 1  RED      what set_sprite_palette would write there
 *
 * So the captured frame answers both questions directly:
 *
 *   right half BLUE  -> palette 1 survived
 *   right half RED   -> set_sprite_palette overwrote it, and every background
 *                       tile selecting palette 1 is now drawn in the sprite's
 *                       colours
 *   sprite visible   -> SHOW_SPRITES was reached
 *   sprite missing   -> _sprites_OFF is still set and the ISR terminates the
 *                       sprite table every frame
 *
 * Build variants select the behaviour under test:
 *   -DTEST_SHOW_SPRITES=0/1    whether SHOW_SPRITES is called
 *   -DTEST_SPRITE_PALETTE=0/1  whether set_sprite_palette is called
 *
 * The sprite is deliberately BLUE, not red: a sprite can only use palette 1,
 * so when palette 1 is left to the background the sprite necessarily takes
 * the background's colour there. That is the hardware conflict itself, made
 * visible -- the sprite and the lit background tiles cannot have different
 * colours at the same time.
 *
 * WHAT THIS ROM CURRENTLY PROVES, AND WHAT IT DOES NOT.
 *
 * The sprite half works and is asserted: built without SHOW_SPRITES the
 * capture contains no sprite pixels at all, and with it exactly 64, which is
 * the 8x8 sprite. That is the reported empty room, reproduced and fixed.
 *
 * The background half does NOT yet behave as described above and is
 * deliberately not asserted. Cells carrying ATTR_PAL1 come back black rather
 * than in palette 1's colours, and black is neither of that palette's first
 * two entries -- setting palette 1 entry 0 to red as a probe produced no red
 * pixels either. Meanwhile the sprite, which can only use palette 1, renders
 * in that palette's entry 1 correctly, so the palette itself is loaded. The
 * remaining explanation is something about this ROM's own name-table write,
 * not about the hardware or the real ROMs, whose TSP_ATTR_PALETTE path is the
 * same 0x0800 bit and does work. Until that is understood, the clobber is
 * evidenced by reading GBDK's macro and diffing the palette arrays, which is
 * in the commit history, and not by this capture.
 */
#include <sms/sms.h>
#include <stdint.h>

#ifndef TEST_SHOW_SPRITES
#define TEST_SHOW_SPRITES 1
#endif
#ifndef TEST_SPRITE_PALETTE
#define TEST_SPRITE_PALETTE 0
#endif

#define NT_BASE   0x3800u
#define NT_COLS   32u
#define NT_ROWS   28u
#define ATTR_PAL1 0x08u          /* bit 11 of the name-table word */

/* 4bpp planar: four bitplanes per row. Every pixel colour index 1 means
 * plane 0 set and the other three clear. */
static const uint8_t k_tile_index1[32] = {
    0xffu,0x00u,0x00u,0x00u, 0xffu,0x00u,0x00u,0x00u,
    0xffu,0x00u,0x00u,0x00u, 0xffu,0x00u,0x00u,0x00u,
    0xffu,0x00u,0x00u,0x00u, 0xffu,0x00u,0x00u,0x00u,
    0xffu,0x00u,0x00u,0x00u, 0xffu,0x00u,0x00u,0x00u
};

static const palette_color_t k_bg[32] = {
    RGB(0,0,0), RGB(0,15,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,15), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0)
};

static const palette_color_t k_spr[16] = {
    RGB(0,0,0), RGB(15,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0),
    RGB(0,0,0), RGB(0,0,0), RGB(0,0,0), RGB(0,0,0)
};

static uint8_t g_row[NT_COLS * 2u];

void main(void){
    uint8_t x, y;

    DISPLAY_OFF;
    __WRITE_VDP_REG(VDP_R2, R2_MAP_0x3800);
    SPRITES_8x8;
    HIDE_SPRITES;
    SET_BORDER_COLOR(0u);

    set_bkg_palette(0u, 2u, k_bg);
#if TEST_SPRITE_PALETTE
    set_sprite_palette(0u, 1u, k_spr);
#endif

    /* set_bkg_data / set_sprite_data are the Game Boy compatibility entry
     * points: they treat the source as 2bpp and expand it through
     * _current_2bpp_palette. These tiles are native 4bpp planar, so they go
     * through the 4bpp calls or they come out as a striped pattern. */
    set_bkg_4bpp_data(1u, 1u, k_tile_index1);
    set_sprite_4bpp_data(0u, 1u, k_tile_index1);

    /* Left half on palette 0, right half on palette 1. The whole 32x28 map is
     * written, not just the visible window, so the split is seen wherever the
     * Game Gear viewport happens to sit. */
    for(x = 0u; x < NT_COLS; ++x){
        g_row[x * 2u] = 1u;
        g_row[x * 2u + 1u] = (uint8_t)(x < (NT_COLS / 2u) ? 0u : ATTR_PAL1);
    }
    for(y = 0u; y < NT_ROWS; ++y)
        vmemcpy((uint16_t)(NT_BASE + (uint16_t)y * NT_COLS * 2u),
                g_row, sizeof g_row);

    set_sprite_tile(0u, 0u);
    move_sprite(0u, 70u, 80u);

#if TEST_SHOW_SPRITES
    SHOW_SPRITES;
#endif
    DISPLAY_ON;

    for(;;) vsync();
}
