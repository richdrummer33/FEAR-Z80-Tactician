#ifndef POLAR_BAKED_COMPOSITE_H
#define POLAR_BAKED_COMPOSITE_H

#include <stdint.h>
#include "tilesector_polar.h"

#define TSP_HOST_TILE_BYTES 32u
#define TSP_HOST_MAX_FRAME_LOADS TSP_MAP_CELLS

typedef struct TSPHostTileLoad {
    uint16_t slot;
    uint8_t bytes[TSP_HOST_TILE_BYTES];
} TSPHostTileLoad;

typedef struct TSPHostSceneVertex {
    /* Whole-unit fallback preserves the original static lighting scene. */
    int16_t x;
    int16_t y;
    /* Room-bundle overrides may retain exact 1/16-world-unit coordinates. */
    int16_t x_q4;
    int16_t y_q4;
    uint8_t has_exact_q4;
} TSPHostSceneVertex;

typedef struct TSPHostSceneSegment {
    uint8_t v0;
    uint8_t v1;
    uint8_t profile;
    uint8_t blocks_light;
    int8_t light_front_sign;
    int8_t visual_front_sign;
    /* Optional exact host-bake vertical interval. Static legacy scenes leave
     * this disabled and continue using the coarse profile-derived height. */
    int16_t z0_q4;
    int16_t z1_q4;
    uint8_t has_exact_z;
} TSPHostSceneSegment;

typedef struct TSPHostSceneLight {
    int16_t x_q4;
    int16_t y_q4;
    int16_t height_q4;
    uint8_t radius_world;
    uint8_t intensity;
} TSPHostSceneLight;

/* Horizontal receiver volume. x/y bounds are inclusive for host ray tests.
 * The floor/ceiling pair lets room-local bakes retain raised/sunken spaces
 * without hard-coding one global world polygon into the compositor. */
typedef struct TSPHostSceneRect {
    int16_t x0;
    int16_t y0;
    int16_t x1;
    int16_t y1;
    int16_t floor_z;
    int16_t ceiling_z;
} TSPHostSceneRect;

typedef int (*TSPHostExtraOccluderFn)(const void *user,
                                      double lx,double ly,double lz,
                                      double wx,double wy,double wz);
/* Partial visibility of the source, 0 (fully shadowed) .. 255 (fully lit). */
typedef uint8_t (*TSPHostExtraCoverageFn)(const void *user,
                                          double lx,double ly,double lz,
                                          double wx,double wy,double wz,
                                          double source_radius);
/* Fraction of the ambient hemisphere the mesh leaves open at a floor point,
 * 0 (fully enclosed) .. 255 (fully open). */
typedef uint8_t (*TSPHostContactFn)(const void *user,
                                    double wx,double wy,double wz,
                                    double radius);

typedef struct TSPHostCompositeScene {
    const TSPHostSceneVertex *vertices;
    uint8_t vertex_count;
    const TSPHostSceneSegment *segments;
    uint8_t segment_count;
    const TSPHostSceneLight *lights;
    uint8_t light_count;
    const TSPHostSceneRect *rects;
    uint8_t rect_count;
    /* Optional host-only arbitrary 3D occluder. Used by imported/static mesh
     * props so the existing floor/wall light bake can see mesh-cast shadows.
     * Nothing here exists in the GG runtime representation. */
    TSPHostExtraOccluderFn extra_occluder;
    const void *extra_occluder_user;
    /* Optional partial-visibility form of the same query: 0 fully shadowed,
     * 255 fully lit. When present the floor bake asks this once per cell
     * instead of firing a fan of rays at extra_occluder, which is what lets
     * the soft shadow be both finer and cheaper than the hard one it
     * replaces. NULL keeps the historical ray-fan behaviour exactly. */
    TSPHostExtraCoverageFn extra_coverage;
    const void *extra_coverage_user;
    /* Radius, in world units, over which the mesh occludes ambient light on
     * the floor around itself. Zero disables the contact term. This is a
     * different question from the cast shadow -- it does not depend on where
     * the light is -- and it is the half of "standing on the floor" that
     * survives even where the cast shadow points away from the viewer. */
    double contact_radius;
    /* How dark a fully-occluded floor cell gets, 0..1 as a fraction of the
     * light coverage that would otherwise reach it. */
    double contact_strength;
    TSPHostContactFn extra_contact;
    const void *extra_contact_user;
    /* Angular size of the light source, in world units. Zero keeps the exact
     * point-light cast. Non-zero bakes a soft floor shadow instead: a point
     * source resolves every gap in an occluder perfectly, which for foliage
     * means each gap in the proxy prints as its own hard-edged polygon. A
     * real source has width, and penumbra scales with how far the occluder
     * sits above the receiver, so a high canopy's gaps blur wider than the
     * gaps themselves and merge into one mottled mass. */
    double source_radius;
} TSPHostCompositeScene;

enum {
    TSP_HOST_LIGHT_BASELINE = 0u,
    TSP_HOST_LIGHT_AO = 1u,
    /* Correct world/portal hard cast, no soft edge. */
    TSP_HOST_LIGHT_HARD = 2u,
    /* Same hard cast plus one-sided ordered-dither penumbra. */
    TSP_HOST_LIGHT_POINT = 3u
};

/* Select one host-bake presentation layer and provide the exact camera state.
 * This API is host-only; the Game Gear runtime never sees a light record. */
void tsp_host_composite_set_lighting(uint8_t stage,const TSPState *camera);

/* Optional room-local host scene. NULL restores the original static Polar
 * lighting scene. This never exists on the Game Gear runtime path. */
void tsp_host_composite_set_scene(const TSPHostCompositeScene *scene);

/*
 * Host-only sub-tile compositor + persistent 512-slot VRAM cache model.
 *
 * The host resolves partial edge coverage at 8x8 pixel granularity. Final
 * patterns are canonicalized under H/V flips, then assigned to a simulated
 * Game Gear tile cache. Patterns retained between frames keep their slot;
 * newly needed patterns generate explicit pre-baked tile-pattern uploads.
 */
/* Reset the simulated VRAM cache to the canonical permanent base tiles.
 * Room-bundle bakes call this before each independent bundle so no route
 * inherits dynamic slot state from a previous room. */
void tsp_host_composite_reset_cache(void);
void tsp_host_composite_begin_frame(void);
void tsp_host_composite_write(uint8_t row,uint8_t col,uint16_t word);
void tsp_host_composite_surface(uint8_t col,uint8_t clip_x0,uint8_t clip_x1,
                                int16_t tl,int16_t tr,int16_t bl,int16_t br,
                                uint8_t sid,uint8_t shade,uint8_t border,
                                uint8_t ao_left,uint8_t ao_right);

/* Room-bundle host baker only: depth-tested equivalents used when several
 * vertical/horizontal surfaces can occupy one screen ray. Depth is camera-
 * forward world distance. These APIs do not exist on the GG runtime path. */
void tsp_host_composite_surface_depth(uint8_t col,uint8_t clip_x0,uint8_t clip_x1,
                                      int16_t tl,int16_t tr,int16_t bl,int16_t br,
                                      uint8_t sid,uint8_t shade,uint8_t border,
                                      uint8_t ao_left,uint8_t ao_right,
                                      double depth);
void tsp_host_composite_pixel_depth(uint8_t sx,uint8_t sy,uint8_t sid,
                                    uint8_t shade,uint8_t black,double depth);
/* Number of stops in the ambient surface-brightness ramp. Walls address it in
 * steps of two (three-stop compatible); meshes may address every stop. */
#define TSP_HOST_SHADE_RAMP_LEN 5u
/* Mesh pixel addressed by ramp position (quantized incident angle) with the
 * separate binary cast-shadow visibility on the point-light channel. */
void tsp_host_composite_pixel_ramp(uint8_t sx,uint8_t sy,uint8_t sid,
                                   uint8_t ramp_level,uint8_t black,
                                   uint8_t lit,uint8_t recess,double depth);

/* Number of stops in the ambient surface-brightness ramp. Walls address it in
 * steps of two (three-stop compatible); meshes may address every stop. */
#define TSP_HOST_SHADE_RAMP_LEN 5u
/* Mesh pixel addressed by ramp position (quantized incident angle) with the
 * separate binary cast-shadow visibility on the point-light channel. */
void tsp_host_composite_pixel_ramp(uint8_t sx,uint8_t sy,uint8_t sid,
                                   uint8_t ramp_level,uint8_t black,
                                   uint8_t lit,uint8_t recess,double depth);
/* Ordered-dither crease emphasis over one object, darkening by ramp stops in
 * proportion to the per-pixel recess written by the mesh raster. Never darkens
 * past ramp position floor_pos, so a crease can never reach the SEM_BLACK
 * edge-boundary value and read as ink rather than as shade. */
void tsp_host_composite_crease_owner(uint8_t sid,uint8_t threshold,
                                     uint8_t max_steps,uint8_t floor_pos);
/* Depth-tested mesh pixel whose lighting is carried as a binary lit bit on the
 * existing point-light channel rather than as a per-pixel shade semantic. The
 * object keeps one uniform ambient shade, so mixed cells are resolved by the
 * shared straight-edge vocabulary and uniform cells cost no tile upload. */
void tsp_host_composite_pixel_depth_lit(uint8_t sx,uint8_t sy,uint8_t sid,
                                        uint8_t shade,uint8_t black,
                                        uint8_t lit,double depth);
/* Host-only clipped lighting overlay. Writes only where target_sid is already
 * the visible owner, and independently depth-tests multiple overlay facets.
 * The base owner's geometric depth/identity are preserved. */
void tsp_host_composite_pixel_overlay_depth(uint8_t sx,uint8_t sy,
                                            uint8_t target_sid,
                                            uint8_t shade,uint8_t black,
                                            double depth);
/* Host-only screen-space shade consolidation for a single mesh object.
 * Majority-votes each shade pixel against the eight neighbours that share the
 * same owner, so the object silhouette and its SEM_BLACK outline are never
 * crossed. This reduces tile vocabulary where the cost actually comes from --
 * unsupported single-pixel shade flips -- without moving the lit/unlit
 * boundary off the source geometry the way mesh decimation does.
 * min_support: same-shade same-owner neighbours required to keep a pixel. */
void tsp_host_composite_consolidate_owner(uint8_t sid,uint8_t min_support,
                                          uint8_t passes);

/*
 * Optional host-only enclosed-cell codec.
 *
 * Training sees exact final 8x8 patterns only where every pixel belongs to the
 * selected owner and no boundary-black pixel is present.  The committed
 * dictionary is then pinned into resident VRAM slots and only those fully
 * enclosed cells may be approximated; silhouette, holes, boundary crossings,
 * background interaction and cast shadows stay on the exact ordinary path.
 *
 * Call train_begin(), render/export representative views, then train_commit().
 * The dictionary remains active across cache resets until codec_disable().
 */
void tsp_host_composite_codec_train_begin(uint8_t owner_sid,uint8_t patterns);
void tsp_host_composite_codec_train_commit(void);
void tsp_host_composite_codec_disable(void);
/* Restrict the usable background-pattern address space before codec training.
 * The playable proof uses 384 patterns so VRAM can hold name tables at both
 * 0x3000 and 0x3800. Ordinary bakes retain the 448-pattern default. */
void tsp_host_composite_set_tile_limit(uint16_t patterns);
/* Clear the atomic copy-on-write visible-slot set before a route's frame-zero
 * oracle. Frame zero is a bootstrap/reference frame and is never published as
 * a transition from the preceding independently baked route. */
void tsp_host_composite_codec_begin_route(void);
uint8_t tsp_host_composite_codec_pattern_count(void);
/* Copy one resident dictionary pattern in native GG 4bpp byte layout. */
void tsp_host_composite_codec_pattern_4bpp(uint8_t index,
                                           uint8_t out[TSP_HOST_TILE_BYTES]);
uint32_t tsp_host_composite_codec_sample_count(void);
uint32_t tsp_host_composite_codec_cell_count(void);
uint32_t tsp_host_composite_codec_error_sum(void);
uint8_t tsp_host_composite_codec_error_max(void);
void tsp_host_composite_codec_reset_metrics(void);

void tsp_host_composite_export(uint16_t out[TSP_MAP_CELLS]);

uint16_t tsp_host_composite_frame_load_count(void);
const TSPHostTileLoad *tsp_host_composite_frame_loads(void);
uint16_t tsp_host_composite_frame_unique_count(void);
uint16_t tsp_host_composite_peak_unique_count(void);
uint16_t tsp_host_composite_peak_load_count(void);
uint32_t tsp_host_composite_total_load_count(void);
/* Host-only semantic probes used to validate portal sidedness. */
uint16_t tsp_host_composite_owner_pixel_count(uint8_t sid);

/*
 * Palette-feasibility probe.
 *
 * Measures the question a coloured statue in the BACKGROUND plane actually
 * turns on: the VDP picks a palette per 8x8 CELL, not per pixel, so every
 * distinct colour a cell needs has to come out of one 16-entry palette. The
 * host preview (tools/recolour_semantic_frames.py) picks per PIXEL from the
 * owner mask, so it cannot see this constraint at all.
 *
 * Per cell it records, under a hypothetical F-material hero alphabet:
 *   - how many distinct HERO entries the cell needs (1 + family*5 + ramp pos)
 *   - how many distinct ROOM entries it needs, measured AFTER the existing
 *     lit/ambient encode so the v+7 shadow aliases are counted the way the
 *     hardware would have to carry them
 *   - whether the cell is hero-only, room-only, or MIXED (the interesting one)
 * and counts distinct canonicalised patterns so vocabulary growth can be
 * compared against the shared-alphabet baseline at F=1.
 */
/* Exclude one owner from the room's lit palette bit; 0xff disables. */
void tsp_host_composite_set_owner_unlit(uint8_t sid);
void tsp_host_composite_palette_probe_set_shades(uint8_t shades);
void tsp_host_composite_palette_probe_begin(uint8_t hero_sid, uint8_t families);
void tsp_host_composite_palette_probe_frame(void);
void tsp_host_composite_palette_probe_report(void);
int tsp_host_composite_palette_probe_write_cells(const char *path);
int tsp_host_composite_palette_probe_write_cell_masks(const char *path);
int tsp_host_composite_palette_probe_open_states(const char *path);
void tsp_host_composite_palette_probe_state_label(int ix,int iy,int yaw);
uint16_t tsp_host_composite_lit_owner_pixel_count(uint8_t sid);
/* Exact final screen-space ownership bounds. Returns the visible pixel count;
 * zero means the owner is fully outside the view or occluded. */
uint16_t tsp_host_composite_owner_bounds(uint8_t sid,uint8_t *x0,uint8_t *y0,
                                         uint8_t *x1,uint8_t *y1);
/* One owner-resolved semantic sample, in exactly the form the owner contrast
 * preview would draw it. Returns 0 when the pixel is not owned by sid, else
 * 1+v where v is the final 0..7 semantic index. Biasing by one keeps "not
 * owned" distinguishable from SEM_BLACK, so a corpus crop is self-describing
 * without a separate mask plane. */
uint8_t tsp_host_composite_owner_sample(uint8_t sid,uint8_t sx,uint8_t sy);
/* Material family at a pixel owned by sid, 0 when the pixel is not sid's.
 * Companion to tsp_host_composite_owner_sample(): that returns WHAT SHADE the
 * pixel is, this returns WHICH MATERIAL, and the two are deliberately separate
 * planes all the way to the palette. */
uint8_t tsp_host_composite_owner_sample_family(uint8_t sid,uint8_t sx,uint8_t sy);
/* As tsp_host_composite_pixel_ramp(), plus the material family. The plain
 * entry point forwards here with family 0, so an object whose importer
 * supplied no family behaves exactly as before. */
void tsp_host_composite_pixel_ramp_family(uint8_t sx,uint8_t sy,uint8_t sid,
                                          uint8_t ramp_level,uint8_t black,
                                          uint8_t lit,uint8_t recess,
                                          uint8_t family,double depth);
int tsp_host_composite_write_ppm(const char *path);
/* The frame as one byte per pixel (160x144, row-major) in the abstract colour
 * alphabet of the palette probe: 0..7 ambient semantic, 8..15 lit semantic,
 * 16 + (family*5 + stop)*2 + lit for pixels owned by hero_sid. */
int tsp_host_composite_write_floor_cov(const char *path);
int tsp_host_composite_write_colour_ids(const char *path,uint8_t hero_sid);
/* Diagnostics: same preview but masked to one owner id, so a histogram
 * measures a single object's shade distribution. */
int tsp_host_composite_write_owner_ppm(const char *path,uint8_t sid);
int tsp_host_composite_write_owner_mask_pgm(const char *path,uint8_t sid);
int tsp_host_composite_write_owner_contrast_ppm(const char *path,uint8_t sid);
/* Diagnostics: false-colour map of the per-pixel recess field for one object,
 * including sub-threshold values the crease dither will not draw. */
int tsp_host_composite_write_recess_ppm(const char *path,uint8_t sid);
/* Per-pixel material family for sid's pixels, written as family+1 so that 0
 * unambiguously means "not this object". Companion plane to the owner mask:
 * together with a review frame they carry shade, ownership and material, which
 * is everything a palette needs. */
int tsp_host_composite_write_owner_family_pgm(const char *path,uint8_t sid);

#endif
