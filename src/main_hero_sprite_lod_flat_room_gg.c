/*
 * Lit-room + transparent FLAT hero LOD runtime proof.
 *
 * Sibling of main_hero_sprite_lod_room_gg.c, which proved the originally
 * proposed small nested core+refinement scheme (16+16 patterns, 1 KiB).
 * Measurement afterward showed a single vocabulary trained jointly on mid
 * and far demands beats two independently-sized dictionaries of the same
 * total budget at every size tested -- the two distance bands share enough
 * structure that splitting the budget between them wastes it. See
 * docs/experiments/HERO_HIERARCHICAL_SPRITE_LOD.md for the sweep.
 *
 * Background: mature coarse-lattice baked room bundle, tile cache capped at
 * 256 so VRAM 0x0000..0x1FFF is never used by room patterns (192 hero
 * patterns reserved at the top of the shared pattern table).
 *
 * Hero sprites (assuming the normal GG/SMS sprite pattern base at 0x2000):
 *   sprite tile 0..191 => VRAM 0x2000..0x37ff, one shared vocabulary
 *
 * Runtime intent:
 *   - the whole vocabulary is loaded once, with the display blanked;
 *   - angle changes AND mid/far distance changes both rewrite sprite
 *     attributes only -- there is no second load stage, because there is
 *     nothing left to load;
 *   - room continues its own name-table/tile-patch playback underneath;
 *   - sprite colour zero is transparent, avoiding hero+room boundary tiles.
 */
#include <stdint.h>
#include <gbdk/platform.h>
#include "tilesector_polar.h"
#include "room_bundle_poc_meta.h"
#include "hero_sprite_lod_pack.h"

#define C_BLACK 0u
#define C_CEILING 1u
#define C_FLOOR 2u
#define ROOM_BUNDLE 0u
#define ROOM_ENTRY 0u
#define ROOM_EXIT 1u
#define AUTO_ANGLE_DIV 6u
#define AUTO_BAND_FRAMES 180u

uint16_t g_map[TSP_MAP_CELLS];
uint8_t g_hero_lod_last_count;
volatile uint16_t g_hero_lod_room_status;
volatile uint16_t g_hero_lod_room_progress;
volatile uint8_t g_hero_lod_angle;
volatile uint8_t g_hero_lod_band;
volatile uint8_t g_hero_lod_sprite_count;

void tsp_polar_nt_init(void);
void tsp_polar_nt_upload_dirty(void);

static uint8_t g_tile[32u];

/*
 * Colour.
 *
 * HERO_COLOUR_PALETTE=1 swaps in the palette solved offline from the source
 * model's own base-colour texture (tools/glb_rmb/gg_palette_design.mjs). It is
 * a palette swap and NOTHING else: not one tile pattern, sprite attribute,
 * name-table word or byte of ROM outside the two palette tables changes, and
 * the compositor emits exactly the same pixel codes it always did. Colour on
 * this machine is an index remapping, which is why it is affordable at all --
 * the scarce resource here is tile-pattern upload bandwidth, and this spends
 * none of it.
 *
 * HERO_COLOUR_INTERLEAVE=1 additionally alternates the palette between two
 * settings every frame. The eye integrates the pair, so entries land between
 * points of the 4-bit-per-channel grid and the ramp stops sit measurably
 * closer to where they were designed to be (70% closer, on this asset). It
 * costs two 32-byte palette writes per vblank -- the bandwidth of ONE tile
 * pattern, for the whole screen -- and the pairs are solved under a luminance
 * split constraint so what alternates is chroma, which does not read as
 * flicker.
 */
#ifndef HERO_COLOUR_PALETTE
#define HERO_COLOUR_PALETTE 0
#endif
#ifndef HERO_COLOUR_INTERLEAVE
#define HERO_COLOUR_INTERLEAVE 0
#endif
#if HERO_COLOUR_PALETTE
#include "generated/hero_colour_palette.inc"
#endif

#if !HERO_COLOUR_PALETTE
/* Same ambient/light semantic palette used by the nested proof, so a
 * side-by-side capture compares codec quality rather than lighting. */
static const palette_color_t k_bg_palettes[32] = {
    RGB(0,0,0),RGB(1,1,3),RGB(2,2,3),RGB(3,4,6),RGB(6,7,9),RGB(10,11,13),
    RGB(4,5,7),RGB(8,9,11),
    RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),
    RGB(0,0,0),RGB(2,2,3),RGB(3,4,6),RGB(6,7,9),RGB(10,11,13),RGB(10,11,13),
    RGB(8,9,11),RGB(10,11,13),
    RGB(1,1,3),RGB(2,2,3),RGB(3,4,6),RGB(6,7,9),RGB(10,11,13),RGB(4,5,7),RGB(8,9,11),RGB(0,0,0)
};

static const palette_color_t k_sprite_palette[16] = {
    RGB(0,0,0),RGB(1,1,3),RGB(2,2,3),RGB(3,4,6),RGB(6,7,9),RGB(10,11,13),
    RGB(4,5,7),RGB(8,9,11),
    RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0),RGB(0,0,0)
};
#endif

static void clear_tile(void){
    uint8_t i;
    for(i=0u;i<32u;++i)g_tile[i]=0u;
}
static void paint_pixel(uint8_t x,uint8_t y,uint8_t color){
    uint8_t p,bit=(uint8_t)(0x80u>>x);
    uint8_t *row=g_tile+(uint16_t)y*4u;
    for(p=0u;p<4u;++p)
        if(color&(uint8_t)(1u<<p))row[p]|=bit;
}
static void emit_solid(uint16_t id,uint8_t color){
    uint8_t x,y;
    clear_tile();
    for(y=0u;y<8u;++y)for(x=0u;x<8u;++x)paint_pixel(x,y,color);
    set_bkg_4bpp_data(id,1u,g_tile);
}
static void emit_horizon(void){
    uint8_t x,y;
    clear_tile();
    for(y=0u;y<8u;++y)for(x=0u;x<8u;++x)
        paint_pixel(x,y,y==0u?C_BLACK:C_FLOOR);
    set_bkg_4bpp_data(TSP_TILE_HORIZON,1u,g_tile);
}
static void init_base_tiles(void){
    emit_solid(TSP_TILE_CEILING,C_CEILING);
    emit_solid(TSP_TILE_FLOOR,C_FLOOR);
    emit_horizon();
}

static void apply_hero(void){
    hero_lod_apply_view(g_hero_lod_band,g_hero_lod_angle);
    g_hero_lod_sprite_count=hero_lod_view_sprite_count(
        g_hero_lod_band,g_hero_lod_angle);
}

void main(void){
    uint16_t room_frame=0u,room_frames;
    uint16_t auto_counter=0u,band_counter=0u;
    uint8_t prev_pad=0u;
    uint8_t room_tick=0u;

    g_hero_lod_last_count=0u;
    g_hero_lod_room_status=0u;
    g_hero_lod_room_progress=0u;
    g_hero_lod_angle=0u;
    g_hero_lod_band=HERO_LOD_FAR_BAND;
    g_hero_lod_sprite_count=0u;

    DISPLAY_OFF;
    __WRITE_VDP_REG(VDP_R2,R2_MAP_0x3800);
    SPRITES_8x8;
    HIDE_SPRITES;
    SET_BORDER_COLOR(C_BLACK);
#if HERO_COLOUR_PALETTE
    set_bkg_palette(0u,2u,k_hero_colour_bg);
    set_sprite_palette(0u,1u,k_hero_colour_sprite);
#else
    set_bkg_palette(0u,2u,k_bg_palettes);
    set_sprite_palette(0u,1u,k_sprite_palette);
#endif
    init_base_tiles();
    tsp_polar_nt_init();

    room_frames=tsp_room_bundle_generated_frames(
        ROOM_BUNDLE,ROOM_ENTRY,ROOM_EXIT);
    if(!room_frames){
        g_hero_lod_room_status=0xee01u;
        for(;;)vsync();
    }

    /* Cold room frame and the whole shared hero vocabulary are loaded with
     * the display blanked, so neither costs visible-time bandwidth. Unlike
     * the nested proof there is no second load stage: the same 192 patterns
     * already cover both distance bands. */
    tsp_room_bundle_generated_apply_tile(
        ROOM_BUNDLE,ROOM_ENTRY,ROOM_EXIT,0u);
    tsp_room_bundle_generated_load_canonical();
    tsp_polar_nt_upload_dirty();
    hero_lod_load_vocabulary();
    apply_hero();

    /* HIDE_SPRITES during setup sets _sprites_OFF, and the ISR then
     * writes the 0xD0 sprite-table terminator every frame. DISPLAY_ON
     * only touches VDP R1 and does not clear it, so without this the
     * hero is never drawn at all and the room looks empty. */
    SHOW_SPRITES;
    DISPLAY_ON;
    g_hero_lod_room_status=1u;

    for(;;){
        uint8_t pad=joypad();
        uint8_t pressed=(uint8_t)(pad & (uint8_t)~prev_pad);
        uint8_t room_advance=0u;
        prev_pad=pad;

        /* Manual inspection controls. Crossing bands is a sprite-attribute
         * rewrite exactly like an angle change -- no load call at all. */
        if(pressed&J_LEFT){
            g_hero_lod_angle=(uint8_t)((g_hero_lod_angle+HERO_LOD_ANGLE_COUNT-1u)%HERO_LOD_ANGLE_COUNT);
            apply_hero();
        }
        if(pressed&J_RIGHT){
            g_hero_lod_angle=(uint8_t)((g_hero_lod_angle+1u)%HERO_LOD_ANGLE_COUNT);
            apply_hero();
        }
        if(pressed&J_UP){g_hero_lod_band=HERO_LOD_MID_BAND;apply_hero();}
        if(pressed&J_DOWN){g_hero_lod_band=HERO_LOD_FAR_BAND;apply_hero();}

        /* No input is needed for CI or browser inspection: orbit the object
         * continuously and periodically cross the mid/far boundary. */
        if(!(pad&(J_LEFT|J_RIGHT))){
            if(++auto_counter>=AUTO_ANGLE_DIV){
                auto_counter=0u;
                g_hero_lod_angle=(uint8_t)((g_hero_lod_angle+1u)%HERO_LOD_ANGLE_COUNT);
                apply_hero();
            }
        }
        if(++band_counter>=AUTO_BAND_FRAMES){
            band_counter=0u;
            g_hero_lod_band=(g_hero_lod_band==HERO_LOD_FAR_BAND)?
                HERO_LOD_MID_BAND:HERO_LOD_FAR_BAND;
            apply_hero();
        }

        /* Run the independently baked lit room at half rate so the proof
         * visibly exercises room tile/name churn while leaving comfortable
         * time for inspection and input. */
        if(++room_tick>=2u){
            room_tick=0u;
            ++room_frame;
            if(room_frame>=room_frames)room_frame=0u;
            tsp_room_bundle_generated_apply_name(
                ROOM_BUNDLE,ROOM_ENTRY,ROOM_EXIT,room_frame);
            room_advance=1u;
        }

        vsync();

#if HERO_COLOUR_PALETTE && HERO_COLOUR_INTERLEAVE
        /* Immediately after vsync, before the room's tile patch: palette RAM
         * is the cheapest thing in the vblank and must not be the thing that
         * overruns it. Toggling on the frame parity the room playback already
         * counts avoids a second counter. */
        if(room_tick&1u){
            set_bkg_palette(0u,2u,k_hero_colour_bg_a);
            set_sprite_palette(0u,1u,k_hero_colour_sprite_a);
        }else{
            set_bkg_palette(0u,2u,k_hero_colour_bg_b);
            set_sprite_palette(0u,1u,k_hero_colour_sprite_b);
        }
#endif

        if(room_advance){
            tsp_room_bundle_generated_apply_tile(
                ROOM_BUNDLE,ROOM_ENTRY,ROOM_EXIT,room_frame);
            tsp_polar_nt_upload_dirty();
        }

        ++g_hero_lod_room_progress;
        g_hero_lod_room_status=(uint16_t)(
            0x100u | ((uint16_t)g_hero_lod_band<<4));
    }
}
