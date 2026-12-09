/*
 * Host-only independent room-bundle baker.
 *
 * This deliberately keeps the current heavyweight exact-output philosophy:
 * every camera frame is rasterized on the host, reduced to an exact GG name
 * table plus explicit 32-byte tile-pattern loads, and delta-patched against
 * the preceding frame. The experiment is about composability, NOT ROM size.
 *
 * Two different authored rooms share one canonical S-shaped seam. Each bundle
 * starts from a freshly reset simulated VRAM cache, explores its room, returns
 * into the mathematically safe seam leg, resets the dynamic cache there, and
 * must finish with the exact same canonical name-table words as it started.
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "tilesector_polar.h"
#include "polar_baked_composite.h"
#include "room_mesh_bake.h"

/*
 * Grounding pass, off by default.
 *
 * -DROOM_BUNDLE_DOOMGUY_GROUNDING=1 turns on all four parts with the values
 * they were tuned at; each is still individually overridable. Everything here
 * defaults OFF because every other proof in the repository was measured
 * against the hard point cast of the low-poly proxy, and the shadow map does
 * not reproduce it bit for bit (it agrees to ~99.9%, the rest being a
 * silhouette under one texel too wide). Substituted silently it moved this
 * chamber's tile_loads from 5756 to 5759 -- invisible on screen, and exactly
 * the kind of drift that makes an old measurement untrustworthy.
 *
 * The four parts, and what each one is for:
 *
 *   SHADOW_DETAIL moves the cast from the 188-triangle shadow proxy onto the
 *   full visual mesh, via the silhouette shadow map. Rasterising the caster
 *   once from the light makes the per-receiver cost independent of how complex
 *   the caster is, so the detail is not merely affordable -- it is several
 *   hundred times cheaper than ray casting the same mesh would be.
 *
 *   SOFT_SHADOW gives that shadow a penumbra whose width is measured from how
 *   far the blocker sits above the receiver, so contact is crisp and the far
 *   end is diffuse. (The radius is a float and cannot be tested by the
 *   preprocessor, hence the separate integer flag.)
 *
 *   GROUND_CONTACT darkens the statue's own lower surfaces where the floor
 *   occludes them, and CONTACT_RADIUS darkens the floor where the statue
 *   occludes it. These two are the light-INDEPENDENT half: the cast shadow
 *   only anchors the figure on the side the light happens to throw it, and
 *   from every other angle on the orbit it does nothing at all.
 *
 * These live OUTSIDE the ROOM_BUNDLE_DOOMGUY_GENERATED guard even though only
 * the doomguy chamber reads them: make_doomguy_hero_chamber is compiled in
 * every configuration, so the knobs it dereferences have to exist in every
 * configuration too. Without the generated mesh the chamber is a stub and the
 * OFF defaults make the assignments no-ops.
 */
#ifndef ROOM_BUNDLE_DOOMGUY_GROUNDING
#define ROOM_BUNDLE_DOOMGUY_GROUNDING 0
#endif
/*
 * Deep shading: how much of the figure is allowed to be dark, and how much of
 * the ranking that decides it belongs to occlusion.
 *
 * Grounding gave the statue a shadow and a contact gradient and the figure
 * still read flat, because neither of those is what describes the form on the
 * figure ITSELF. That is the shade ramp, and the ramp was being asked to do it
 * across a lightness range of 0.435 with an equal-quantile policy that fixed
 * the dark share of the surface at 22.5% regardless of how creased the model
 * is. Two changes, in different places, for the same complaint:
 *
 *   - the palette's hero band now reaches down to L 0.290 instead of 0.355
 *     (tools/glb_rmb/gg_palette_design.mjs), so the darkest stop is a dark
 *     value rather than a mid grey. That is a palette change and touches no
 *     baked byte.
 *   - AO_STRENGTH 0.65 -> 0.80 and SHADOW_FRACTION 0 -> 0.32 here. The first
 *     gives occlusion more of the brightness ranking, so the pixels that sort
 *     to the bottom are the creases and the rim rather than merely the
 *     unlit side; the second hands the bottom stop 32% of the surface instead
 *     of 22.5%, so there is somewhere for them to go.
 *
 * Swept at 0.65/none, 0.80/0.32 and 0.90/0.38 against the classic statue;
 * 0.90 starts eating the base into a single dark mass. Costs 1 tile load out
 * of 7725 and nothing at runtime.
 *
 * Defaults to GROUNDING because it answers the same complaint about the same
 * figure, and is separable for the same reason everything else here is.
 */
/*
 * Keep the statue out of the room's lit palette bit. Its lighting is already
 * baked into its own shade ramp, and leaving the bit on doubles its palette
 * cost; see tsp_host_composite_set_owner_unlit(). Off by default so no
 * existing bake moves.
 */
#ifndef ROOM_BUNDLE_DOOMGUY_UNLIT
#define ROOM_BUNDLE_DOOMGUY_UNLIT 0
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_DEEP_SHADING
#define ROOM_BUNDLE_DOOMGUY_DEEP_SHADING ROOM_BUNDLE_DOOMGUY_GROUNDING
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SHADOW_FRACTION
#if ROOM_BUNDLE_DOOMGUY_DEEP_SHADING
#define ROOM_BUNDLE_DOOMGUY_SHADOW_FRACTION 0.32
#else
/* 0 keeps equal quantiles below the highlight reserve. The value that
 * reproduces that exactly for this ramp is (1-0.10)/4 = 0.225, so anything
 * above it is "give the creases more of the figure"; see
 * rmb_set_object_ramp_shadow_fraction. */
#define ROOM_BUNDLE_DOOMGUY_SHADOW_FRACTION 0.0
#endif
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL
#define ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL ROOM_BUNDLE_DOOMGUY_GROUNDING
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SOFT_SHADOW
#define ROOM_BUNDLE_DOOMGUY_SOFT_SHADOW ROOM_BUNDLE_DOOMGUY_GROUNDING
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_GROUND_CONTACT
#define ROOM_BUNDLE_DOOMGUY_GROUND_CONTACT ROOM_BUNDLE_DOOMGUY_GROUNDING
#endif
/* Resolution of the silhouette shadow map. 1024 agrees with the exact ray cast
 * to 99.87% on the proxy and 99.43% on the visual mesh, always in the
 * over-shadowing direction; 2048 halves the remaining error for four times the
 * build cost, which is not worth it at 160x144. */
#ifndef ROOM_BUNDLE_DOOMGUY_SHADOW_MAP_DIM
#define ROOM_BUNDLE_DOOMGUY_SHADOW_MAP_DIM 1024
#endif
/* Source disc radius in world units. Zero keeps the shadow hard even with a
 * map. 3.0 puts the penumbra at roughly a tile wide at the far end of this
 * chamber's throw while staying crisp at the feet. */
#ifndef ROOM_BUNDLE_DOOMGUY_SOURCE_RADIUS
#if ROOM_BUNDLE_DOOMGUY_GROUNDING
#define ROOM_BUNDLE_DOOMGUY_SOURCE_RADIUS 3.0
#else
#define ROOM_BUNDLE_DOOMGUY_SOURCE_RADIUS 0.0
#endif
#endif
/* How far out across the floor the statue occludes ambient light. */
#ifndef ROOM_BUNDLE_DOOMGUY_CONTACT_RADIUS
#if ROOM_BUNDLE_DOOMGUY_GROUNDING
#define ROOM_BUNDLE_DOOMGUY_CONTACT_RADIUS 5.0
#else
#define ROOM_BUNDLE_DOOMGUY_CONTACT_RADIUS 0.0
#endif
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CONTACT_STRENGTH
#define ROOM_BUNDLE_DOOMGUY_CONTACT_STRENGTH 0.80
#endif
/*
 * How far up the statue the floor still occludes it, in world units.
 *
 * Sized to the object -- it is ~29.5 tall here -- and deliberately NOT to
 * AO_RADIUS, which is 2.5 because it is sized to the statue's own crevices. A
 * contact band 2.5 units tall is three screen pixels and nobody can see it.
 * Swept at 4 / 6 / 9: 4 barely reads, 9 darkens over half the skirt, 6 puts
 * the gradient on the base where the eye looks for it.
 */
#ifndef ROOM_BUNDLE_DOOMGUY_GROUND_REACH
#define ROOM_BUNDLE_DOOMGUY_GROUND_REACH 6.0
#endif
/* World Z of the surface the statue stands on. Floor-mount puts it on the room
 * floor; the plinth build stands it on the plinth top, and contact occlusion
 * has to be measured against whichever it actually touches. */
#ifndef ROOM_BUNDLE_DOOMGUY_FLOOR_CONTACT_Z
#if defined(ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT) && ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
#define ROOM_BUNDLE_DOOMGUY_FLOOR_CONTACT_Z 0.0
#else
#define ROOM_BUNDLE_DOOMGUY_FLOOR_CONTACT_Z 3.0
#endif
#endif

#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
#include "generated/doomguy_mesh.inc"
#ifdef ROOM_BUNDLE_DOOMGUY_SEAMS
#include "generated/doomguy_seams.inc"
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SHADE_LEVELS
#define ROOM_BUNDLE_DOOMGUY_SHADE_LEVELS 1
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_LIGHTING_PROXY
#define ROOM_BUNDLE_DOOMGUY_LIGHTING_PROXY 0
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CREASE_COVERAGE
#define ROOM_BUNDLE_DOOMGUY_CREASE_COVERAGE 0.30
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CREASE_DEPTH
#define ROOM_BUNDLE_DOOMGUY_CREASE_DEPTH 0.55
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_DITHER
#define ROOM_BUNDLE_DOOMGUY_DITHER 1
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CREASE
#define ROOM_BUNDLE_DOOMGUY_CREASE 1
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_STATIC_LIGHT
#define ROOM_BUNDLE_DOOMGUY_STATIC_LIGHT 1
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_INCIDENT
#define ROOM_BUNDLE_DOOMGUY_INCIDENT 0.60
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_AO_RADIUS
#define ROOM_BUNDLE_DOOMGUY_AO_RADIUS 2.5
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_AO_STRENGTH
#if ROOM_BUNDLE_DOOMGUY_DEEP_SHADING
#define ROOM_BUNDLE_DOOMGUY_AO_STRENGTH 0.80
#else
#define ROOM_BUNDLE_DOOMGUY_AO_STRENGTH 0.65
#endif
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_LIGHT_RADIUS
#define ROOM_BUNDLE_DOOMGUY_LIGHT_RADIUS 0.0
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SHADOW_FLOOR
#define ROOM_BUNDLE_DOOMGUY_SHADOW_FLOOR 0.45
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_RAMP
#define ROOM_BUNDLE_DOOMGUY_RAMP 5
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_EQUALIZE
#define ROOM_BUNDLE_DOOMGUY_EQUALIZE 1
#endif
/* Keep genuine specular-ish peaks, but stop the front-lit view from assigning
 * a full equal-quantile fifth of the hero to the same near-white used by lit
 * architecture. The lower four bands share the remaining ninety percent. */
#ifndef ROOM_BUNDLE_DOOMGUY_HIGHLIGHT_FRACTION
#define ROOM_BUNDLE_DOOMGUY_HIGHLIGHT_FRACTION 0.10
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SMOOTH
#define ROOM_BUNDLE_DOOMGUY_SMOOTH 1
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CONSOLIDATE
#define ROOM_BUNDLE_DOOMGUY_CONSOLIDATE 0
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CONSOLIDATE_PASSES
#define ROOM_BUNDLE_DOOMGUY_CONSOLIDATE_PASSES 1
#endif
/* Quality-first hero codec: the camera envelope is fixed before compression.
 * Only fully enclosed visual-owner cells are approximated by this many
 * route-trained resident patterns. */
#ifndef ROOM_BUNDLE_DOOMGUY_CODEC_PATTERNS
#define ROOM_BUNDLE_DOOMGUY_CODEC_PATTERNS 16
#endif
/* Dense object-relative training: same offline sample count as the old two
 * 192-frame routes, but spread over the full circle and three distances. */
#ifndef ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_ANGLES
#define ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_ANGLES 128
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_BANDS
#define ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_BANDS 3
#endif
/* Opt-in: stand the statue directly on the floor at 2x scale instead of on
 * the plinth. Defaults OFF so every existing proof (doomguy-playable-proof,
 * doomguy-hero-chamber-proof, etc, all built without this define) keeps its
 * already-verified plinth/1.35-scale/22-unit-clearance behaviour untouched.
 * Pass -DROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT=1 to build the requested placement. */
#ifndef ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
#define ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT 0
#endif
#if ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
/* Requested 1.8x pass over the previous 1.35 art-direction scale (revised
 * down from an initial 2x request), now that the statue stands directly on
 * the floor instead of a plinth: 1.35 * 1.8 = 2.43. */
#ifndef ROOM_BUNDLE_DOOMGUY_SCALE
#define ROOM_BUNDLE_DOOMGUY_SCALE 2.43
#endif
/* No plinth, no offset: the importer anchors local Z=0 at the mesh's own
 * minimum bound, and apply_xf scales before it translates, so a zero here
 * places that minimum exactly on the world floor at any scale -- flush, no
 * air gap -- rather than trusting a second constant to track the scale. */
#ifndef ROOM_BUNDLE_DOOMGUY_FLOOR_Z
#define ROOM_BUNDLE_DOOMGUY_FLOOR_Z 0.0
#endif
/* ROOM_BUNDLE_MESH_BOUNDS_PROBE=1 prints the doomguy hero chamber's actual
 * world-space bounds after scale/floor placement. The closed-form distance
 * for "tippy top at screen_y=0" is d = (topZ - eyeZ) * 80 / 72 (see
 * project() / RMB_CY=72 / RMB_FOCAL=80 in room_mesh_bake.c), but that alone
 * is not sufficient for this asset: it is a wide flared diorama, not a
 * narrow upright figure, and the closed-form distance (15.05 at the
 * measured topZ=29.55, eyeZ=16.0) puts the camera inside the piece's own
 * silhouette at several angles -- confirmed by rendering it. The value
 * below was instead chosen by rendering candidates from 15 through 50 and
 * picking the smallest one clear of the geometry at every tested angle
 * (0/15/30/45/60/75/90 degrees of the orbit): the closest approach (15
 * degrees) lands the tippy top just short of the top row, matching "give
 * or take"; the rest of the orbit has comfortable headroom. This is the
 * "min distance" both the playable grid's quality envelope
 * (doom_play_position_valid) and the showcase route's closest legal
 * approach (doomguy_quality_clamp) treat as one constant.
 *
 * KNOWN LIMITATION at this value with this asset: the strict DOOM_PLAY_*
 * walkable-grid pack (ROOM_BUNDLE_PLAYABLE=1) currently fails
 * doom_play_grid_connected. Unlike the earlier placeholder asset (which
 * clipped the TOP of the screen from being too tall), this one clips the
 * BOTTOM (y1=143) at many off-axis grid positions -- the flared base is
 * wide enough that a camera merely far enough away on the min-clearance
 * circle is not necessarily far enough away at an angle that does not look
 * straight at the piece. Raising MIN_CLEARANCE does not fix this (verified
 * for 22..40): it is a base-width problem, not a distance problem. The
 * showcase/route bake and its review video (ROOM_BUNDLE_ONLY=11,
 * ROOM_BUNDLE_CAPTURE_REVIEW=1) are unaffected -- doomguy_quality_clamp
 * pushes rather than excludes, so it cannot disconnect. Fixing the grid
 * would need either a wider room or per-position framing (not just
 * distance) validation in doom_play_position_valid; not attempted here. */
#ifndef ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE
#define ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE 28.0
#endif
/* rmb_render owners are 0x80 + the mesh object's creation-order index within
 * its RMBScene. add_doomguy_proxy_mesh creates the visual object FIRST for
 * w->mesh, and nothing else adds to that scene before it now that the
 * plinth is gone, so the visual mesh is object 0 -> owner 0x80. This used
 * to be 0x81 when the plinth (object 0) was created first; removing it
 * silently broke every hardcoded 0x81 owner reference below (every one now
 * routes through this constant instead, so a future object-order change
 * only needs to update the derivation here). */
#define ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER 0x80u
#else
#ifndef ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE
#define ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE 22.0
#endif
/* Plinth present: visual is object 1 (plinth is object 0), unchanged. */
#define ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER 0x81u
#endif
#ifndef ROOM_BUNDLE_DOOMGUY_SEAM_COMPONENTS
#define ROOM_BUNDLE_DOOMGUY_SEAM_COMPONENTS 0
#endif
#endif

#ifdef ROOM_BUNDLE_BONSAI_GENERATED
#include "generated/bonsai_mesh.inc"
#ifdef ROOM_BUNDLE_BONSAI_SEAMS
#include "generated/bonsai_seams.inc"
#endif
#ifndef ROOM_BUNDLE_BONSAI_RAMP
#define ROOM_BUNDLE_BONSAI_RAMP 5
#endif
#ifndef ROOM_BUNDLE_BONSAI_SMOOTH
#define ROOM_BUNDLE_BONSAI_SMOOTH 1
#endif
#ifndef ROOM_BUNDLE_BONSAI_LIGHTING_PROXY
#define ROOM_BUNDLE_BONSAI_LIGHTING_PROXY 0
#endif
#ifndef ROOM_BUNDLE_BONSAI_STATIC_LIGHT
#define ROOM_BUNDLE_BONSAI_STATIC_LIGHT 1
#endif
/* Canopy scale, not seam scale: the occlusion probe has to reach across the
 * gap between a leaf mass and the branches under it, otherwise the underside
 * of the canopy never registers as enclosed. */
#ifndef ROOM_BUNDLE_BONSAI_AO_RADIUS
#define ROOM_BUNDLE_BONSAI_AO_RADIUS 8.0
#endif
#ifndef ROOM_BUNDLE_BONSAI_AO_STRENGTH
#define ROOM_BUNDLE_BONSAI_AO_STRENGTH 0.40
#endif
#ifndef ROOM_BUNDLE_BONSAI_LIGHT_RADIUS
#define ROOM_BUNDLE_BONSAI_LIGHT_RADIUS 0.0
#endif
#ifndef ROOM_BUNDLE_BONSAI_SHADOW_FLOOR
#define ROOM_BUNDLE_BONSAI_SHADOW_FLOOR 0.55
#endif
/*
 * Equalization spreads the ramp evenly over the surface, which is right for a
 * figure lit from the side but wrong for a top-lit tree: it forces a fifth of
 * the canopy into each band and so cancels the very contrast that makes an
 * underside look like an underside. Off keeps the measured brightness.
 */
#ifndef ROOM_BUNDLE_BONSAI_EQUALIZE
#define ROOM_BUNDLE_BONSAI_EQUALIZE 0
#endif
#ifndef ROOM_BUNDLE_BONSAI_CONSOLIDATE
#define ROOM_BUNDLE_BONSAI_CONSOLIDATE 4
#endif
#ifndef ROOM_BUNDLE_BONSAI_CONSOLIDATE_PASSES
#define ROOM_BUNDLE_BONSAI_CONSOLIDATE_PASSES 3
#endif
#ifndef ROOM_BUNDLE_BONSAI_SEAM_COMPONENTS
#define ROOM_BUNDLE_BONSAI_SEAM_COMPONENTS 0
#endif
#endif

#define BUNDLE_COUNT 13u
#define ROUTE_FRAMES 192u
#define MAX_SEGMENTS 64u
#define MAX_SCENE_VERTICES (MAX_SEGMENTS*2u)
#define MAX_SCENE_RECTS 12u
#define MAX_HSURFS 32u
#define PATCH_MAX (2u + TSP_MAP_CELLS * 5u)
#define TILEPATCH_MAX (4u + TSP_MAP_CELLS * (2u + TSP_HOST_TILE_BYTES))
#define PI 3.14159265358979323846

typedef struct V2 { double x,y; } V2;
typedef struct Seg {
    V2 a,b;
    double z0,z1;
    int8_t shade_bias;
} Seg;
typedef struct HSurf {
    V2 p[4];
    double z;
    int8_t shade_bias;
} HSurf;
typedef struct World {
    Seg seg[MAX_SEGMENTS];
    uint8_t count;
    HSurf hsurf[MAX_HSURFS];
    uint8_t hsurf_count;
    TSPHostSceneVertex scene_vertices[MAX_SCENE_VERTICES];
    TSPHostSceneSegment scene_segments[MAX_SEGMENTS];
    TSPHostSceneLight scene_lights[1];
    TSPHostSceneRect scene_rects[MAX_SCENE_RECTS];
    TSPHostCompositeScene scene;
    RMBScene mesh;
    uint8_t scene_vertex_count;
    uint8_t scene_rect_count;
    uint8_t lighting_stage;
    /* Whether the silhouette shadow map covers this world's caster and light.
     * Recorded rather than assumed: the detailed-shadow path has no usable
     * fallback (ray casting the full visual mesh per receiver pixel is orders
     * of magnitude slower than the proxy it replaced), so a failure here has
     * to be loud. */
    uint8_t shadow_map_ok;
} World;
typedef struct Pose {
    double x,y,z;
    uint8_t yaw;
} Pose;
typedef struct RenderHit {
    double t;
    uint8_t sid;
} RenderHit;
typedef struct FramePack {
    uint16_t patch_len;
    uint16_t changed;
    uint16_t runs;
    uint16_t tile_len;
    uint16_t tile_loads;
    uint16_t tile_safe_preloads;
    uint8_t patch[PATCH_MAX];
    uint8_t tile[TILEPATCH_MAX];
} FramePack;
typedef struct BundleStats {
    uint32_t patch_bytes;
    uint32_t tile_bytes;
    uint32_t tile_loads;
    uint16_t peak_tile_loads;
    uint16_t raw_peak_tile_loads;
    uint16_t scheduled_budget;
    uint16_t atomic_unsafe_peak;
    uint16_t changed_words;
} BundleStats;
typedef struct TileJob {
    uint16_t release;
    uint16_t deadline;
    uint16_t slot;
    uint16_t assigned;
    uint8_t bytes[TSP_HOST_TILE_BYTES];
} TileJob;

static void die(const char *msg){
    fprintf(stderr,"fatal: %s\n",msg);
    exit(2);
}
static void add_seg(World *w,double ax,double ay,double bx,double by,
                    double z0,double z1,int8_t bias){
    Seg *s;
    TSPHostSceneSegment *ls;
    uint8_t sid=w->count;
    uint8_t v0=w->scene_vertex_count;
    uint8_t v1=(uint8_t)(v0+1u);
    if(w->count>=MAX_SEGMENTS||v1>=MAX_SCENE_VERTICES)
        die("too many room PoC segments");
    s=&w->seg[w->count++];
    s->a.x=ax;s->a.y=ay;s->b.x=bx;s->b.y=by;
    s->z0=z0;s->z1=z1;s->shade_bias=bias;

    w->scene_vertices[v0].x=(int16_t)lround(ax);
    w->scene_vertices[v0].y=(int16_t)lround(ay);
    w->scene_vertices[v0].x_q4=(int16_t)lround(ax*16.0);
    w->scene_vertices[v0].y_q4=(int16_t)lround(ay*16.0);
    w->scene_vertices[v0].has_exact_q4=1u;
    w->scene_vertices[v1].x=(int16_t)lround(bx);
    w->scene_vertices[v1].y=(int16_t)lround(by);
    w->scene_vertices[v1].x_q4=(int16_t)lround(bx*16.0);
    w->scene_vertices[v1].y_q4=(int16_t)lround(by*16.0);
    w->scene_vertices[v1].has_exact_q4=1u;
    w->scene_vertex_count=(uint8_t)(v1+1u);

    ls=&w->scene_segments[sid];
    ls->v0=v0;ls->v1=v1;
    ls->profile=TSP_PROFILE_FULL;
    ls->blocks_light=1u;
    ls->light_front_sign=0;
    ls->visual_front_sign=0;
    ls->z0_q4=(int16_t)lround(z0*16.0);
    ls->z1_q4=(int16_t)lround(z1*16.0);
    ls->has_exact_z=1u;
}

static void add_hsurf_quad(World *w,V2 a,V2 b,V2 c,V2 d,
                           double z,int8_t bias){
    HSurf *s;
    if(w->hsurf_count>=MAX_HSURFS)die("too many horizontal room surfaces");
    s=&w->hsurf[w->hsurf_count++];
    s->p[0]=a;s->p[1]=b;s->p[2]=c;s->p[3]=d;
    s->z=z;s->shade_bias=bias;
}

/*
 * Host-only volumetric wall authoring.
 *
 * The legacy room PoC stores every vertical face as an infinitely thin Seg.
 * That is still the right representation for room/perimeter boundaries, but
 * it is a poor authoring primitive for free-standing interior walls: authors
 * otherwise have to draw both broad sides plus every exposed end/reveal by
 * hand. These helpers keep the runtime format unchanged and expand one
 * centerline into the exposed vertical faces of a rectangular wall prism.
 *
 * Full-height solids are therefore closed laterally by construction. Horizontal
 * cap/reveal planes (table tops, window sills/lintels) are deliberately not
 * emitted here because the current room baker is a vertical-wall ray caster.
 */
#define SOLID_WALL_DEFAULT_THICKNESS 1.0

static V2 v2_lerp(V2 a,V2 b,double q){
    V2 p;
    p.x=a.x+(b.x-a.x)*q;
    p.y=a.y+(b.y-a.y)*q;
    return p;
}

static void wall_offsets(double ax,double ay,double bx,double by,double thickness,
                         V2 *a_left,V2 *a_right,V2 *b_left,V2 *b_right,
                         double *length_out){
    double dx=bx-ax,dy=by-ay,len=sqrt(dx*dx+dy*dy);
    double nx,ny,h;
    if(len<=1e-9)die("solid wall line has zero length");
    if(thickness<=0.0)die("solid wall thickness must be positive");
    nx=-dy/len;
    ny= dx/len;
    h=thickness*0.5;
    a_left->x=ax+nx*h; a_left->y=ay+ny*h;
    a_right->x=ax-nx*h;a_right->y=ay-ny*h;
    b_left->x=bx+nx*h; b_left->y=by+ny*h;
    b_right->x=bx-nx*h;b_right->y=by-ny*h;
    if(length_out)*length_out=len;
}

static void add_solid_wall_line_caps(World *w,
                                     double ax,double ay,double bx,double by,
                                     double thickness,double z0,double z1,
                                     int8_t bias,uint8_t cap_a,uint8_t cap_b){
    V2 al,ar,bl,br;
    wall_offsets(ax,ay,bx,by,thickness,&al,&ar,&bl,&br,(double *)0);

    /* The two broad faces plus only the physically exposed end caps. */
    add_seg(w,al.x,al.y,bl.x,bl.y,z0,z1,bias);
    add_seg(w,br.x,br.y,ar.x,ar.y,z0,z1,bias);
    if(cap_a)add_seg(w,ar.x,ar.y,al.x,al.y,z0,z1,bias);
    if(cap_b)add_seg(w,bl.x,bl.y,br.x,br.y,z0,z1,bias);
}

static void add_solid_wall_line(World *w,
                                double ax,double ay,double bx,double by,
                                double thickness,double z0,double z1,
                                int8_t bias){
    add_solid_wall_line_caps(w,ax,ay,bx,by,thickness,z0,z1,bias,1u,1u);
}

/*
 * A rectangular window cut through a solid wall. open_from/open_to are world
 * distances measured along the authored centerline from A toward B.
 *
 * The broad front/back faces are split above, below and beside the opening,
 * and the two vertical jamb/reveal faces across wall thickness are generated
 * automatically. The sill and lintel underside are emitted as horizontal
 * quads too, completing the visible four-sided reveal of the opening.
 */
static void add_solid_window_line_caps(World *w,
                                       double ax,double ay,double bx,double by,
                                       double thickness,
                                       double open_from,double open_to,
                                       double open_z0,double open_z1,
                                       double z0,double z1,int8_t bias,
                                       uint8_t cap_a,uint8_t cap_b){
    V2 al,ar,bl,br,l0,l1,r0,r1;
    double len,u0,u1;
    wall_offsets(ax,ay,bx,by,thickness,&al,&ar,&bl,&br,&len);
    if(open_from<=0.0||open_to>=len||open_from>=open_to)
        die("window opening must lie strictly inside wall endpoints");
    if(open_z0<=z0||open_z1>=z1||open_z0>=open_z1)
        die("window vertical opening must lie strictly inside wall height");

    u0=open_from/len;
    u1=open_to/len;
    l0=v2_lerp(al,bl,u0);l1=v2_lerp(al,bl,u1);
    r0=v2_lerp(ar,br,u0);r1=v2_lerp(ar,br,u1);

    /* Left/broad side. */
    add_seg(w,al.x,al.y,l0.x,l0.y,z0,z1,bias);
    add_seg(w,l0.x,l0.y,l1.x,l1.y,z0,open_z0,bias);
    add_seg(w,l0.x,l0.y,l1.x,l1.y,open_z1,z1,bias);
    add_seg(w,l1.x,l1.y,bl.x,bl.y,z0,z1,bias);

    /* Right/broad side, reverse winding for outward consistency. */
    add_seg(w,br.x,br.y,r1.x,r1.y,z0,z1,bias);
    add_seg(w,r1.x,r1.y,r0.x,r0.y,z0,open_z0,bias);
    add_seg(w,r1.x,r1.y,r0.x,r0.y,open_z1,z1,bias);
    add_seg(w,r0.x,r0.y,ar.x,ar.y,z0,z1,bias);

    /* Physical wall ends. */
    if(cap_a)add_seg(w,ar.x,ar.y,al.x,al.y,z0,z1,bias);
    if(cap_b)add_seg(w,bl.x,bl.y,br.x,br.y,z0,z1,bias);

    /* The part the old thin-segment model could not infer: window jambs. */
    add_seg(w,r0.x,r0.y,l0.x,l0.y,open_z0,open_z1,bias);
    add_seg(w,l1.x,l1.y,r1.x,r1.y,open_z0,open_z1,bias);

    /* Horizontal reveal planes: sill top and lintel underside. They are
     * double-sided host surfaces; visibility is resolved solely by depth. */
    add_hsurf_quad(w,l0,l1,r1,r0,open_z0,bias);
    add_hsurf_quad(w,r0,r1,l1,l0,open_z1,bias);
}

static void self_test_solid_wall_geometry(void){
    World w;
    memset(&w,0,sizeof(w));
    add_solid_wall_line(&w,0.0,0.0,10.0,0.0,1.0,0.0,32.0,0);
    if(w.count!=4u)die("solid wall self-test: expected four vertical faces");

    memset(&w,0,sizeof(w));
    add_solid_window_line_caps(&w,0.0,0.0,10.0,0.0,1.0,
                               2.0,8.0,10.0,22.0,0.0,32.0,0,1u,1u);
    if(w.count!=12u)die("solid window self-test: expected 12 vertical faces");
    if(w.hsurf_count!=2u)die("solid window self-test: expected sill + lintel planes");
    if(fabs(w.seg[10].a.y-w.seg[10].b.y-1.0)>1e-8 &&
       fabs(w.seg[10].b.y-w.seg[10].a.y-1.0)>1e-8)
        die("solid window self-test: jamb does not span wall thickness");
}

static void add_rect(World *w,int16_t x0,int16_t y0,int16_t x1,int16_t y1,
                     int16_t floor_z,int16_t ceiling_z){
    TSPHostSceneRect *r;
    if(w->scene_rect_count>=MAX_SCENE_RECTS)die("too many room scene rectangles");
    r=&w->scene_rects[w->scene_rect_count++];
    r->x0=x0;r->y0=y0;r->x1=x1;r->y1=y1;
    r->floor_z=floor_z;r->ceiling_z=ceiling_z;
}

/* Derive vertical step/riser faces from adjacent axis-aligned floor regions.
 * Rect bounds are inclusive; neighboring regions therefore meet when one
 * maximum + 1 equals the other's minimum. Only floor-height differences emit
 * geometry. Ceiling differences can later use the same pattern for bulkheads. */
static uint8_t add_risers_from_rects(World *w,uint8_t first,uint8_t count,int8_t bias){
    uint8_t i,j,added=0u;
    if((uint16_t)first+count>w->scene_rect_count)
        die("riser derivation rectangle range invalid");
    for(i=first;i<(uint8_t)(first+count);++i){
        const TSPHostSceneRect *a=&w->scene_rects[i];
        for(j=(uint8_t)(i+1u);j<(uint8_t)(first+count);++j){
            const TSPHostSceneRect *b=&w->scene_rects[j];
            int16_t z0,z1;
            if(a->floor_z==b->floor_z)continue;
            z0=a->floor_z<b->floor_z?a->floor_z:b->floor_z;
            z1=a->floor_z>b->floor_z?a->floor_z:b->floor_z;

            if(a->x1+1==b->x0||b->x1+1==a->x0){
                int16_t x=(a->x1+1==b->x0)?b->x0:a->x0;
                int16_t y0=a->y0>b->y0?a->y0:b->y0;
                int16_t y1=a->y1<b->y1?a->y1:b->y1;
                if(y0<=y1){
                    add_seg(w,x,y0,x,y1,z0,z1,bias);
                    ++added;
                }
            }else if(a->y1+1==b->y0||b->y1+1==a->y0){
                int16_t y=(a->y1+1==b->y0)?b->y0:a->y0;
                int16_t x0=a->x0>b->x0?a->x0:b->x0;
                int16_t x1=a->x1<b->x1?a->x1:b->x1;
                if(x0<=x1){
                    add_seg(w,x0,y,x1,y,z0,z1,bias);
                    ++added;
                }
            }
        }
    }
    return added;
}

static void self_test_derived_riser(void){
    World w;
    memset(&w,0,sizeof(w));
    add_rect(&w,0,0,7,7,0,32);
    add_rect(&w,8,0,15,7,3,35);
    if(add_risers_from_rects(&w,0u,2u,1)!=1u)
        die("derived riser self-test: expected one shared height edge");
    if(w.count!=1u||w.seg[0].z0!=0.0||w.seg[0].z1!=3.0)
        die("derived riser self-test: incorrect vertical range");
}
static void init_world(World *w){
    memset(w,0,sizeof(*w));
    rmb_scene_init(&w->mesh);
}

static int room_mesh_light_occluder(const void *user,
                                    double lx,double ly,double lz,
                                    double wx,double wy,double wz){
    return rmb_segment_occluded((const RMBScene *)user,lx,ly,lz,wx,wy,wz);
}

static uint8_t room_mesh_light_coverage(const void *user,
                                        double lx,double ly,double lz,
                                        double wx,double wy,double wz,
                                        double source_radius){
    return rmb_shadow_coverage((const RMBScene *)user,lx,ly,lz,wx,wy,wz,
                               source_radius);
}

static uint8_t room_mesh_contact(const void *user,
                                 double wx,double wy,double wz,double radius){
    return rmb_ground_contact_openness((const RMBScene *)user,wx,wy,wz,radius);
}

static void finalize_scene(World *w){
    w->scene.vertices=w->scene_vertices;
    w->scene.vertex_count=w->scene_vertex_count;
    w->scene.segments=w->scene_segments;
    w->scene.segment_count=w->count;
    w->scene.lights=w->scene_lights;
    w->scene.light_count=(uint8_t)(w->lighting_stage>=TSP_HOST_LIGHT_HARD?1u:0u);
    w->scene.rects=w->scene_rects;
    w->scene.rect_count=w->scene_rect_count;
    w->scene.extra_occluder=w->mesh.triangle_count?room_mesh_light_occluder:(TSPHostExtraOccluderFn)0;
    w->scene.extra_occluder_user=w->mesh.triangle_count?(const void *)&w->mesh:(const void *)0;
    w->scene.extra_coverage=w->mesh.triangle_count?room_mesh_light_coverage:(TSPHostExtraCoverageFn)0;
    w->scene.extra_coverage_user=w->mesh.triangle_count?(const void *)&w->mesh:(const void *)0;
    w->scene.extra_contact=w->mesh.triangle_count?room_mesh_contact:(TSPHostContactFn)0;
    w->scene.extra_contact_user=w->mesh.triangle_count?(const void *)&w->mesh:(const void *)0;
    /* Default to the exact point cast; chambers with a high, gappy occluder
     * opt into a soft source. */
    w->scene.source_radius=0.0;
    w->scene.contact_radius=0.0;
    w->scene.contact_strength=0.0;

    /*
     * No shadow map by default.
     *
     * The map agrees with the exact ray cast to about 99.9% and the remaining
     * 0.1% is a silhouette under a texel too wide -- invisible, but not
     * nothing: built unconditionally it moved this chamber's tile_loads from
     * 5756 to 5759. Every other proof in the repository was measured against
     * the exact cast, so a scene has to ask for the map rather than have it
     * quietly substituted underneath it.
     */
    rmb_shadow_map_reset();
    w->shadow_map_ok=0u;
}

/*
 * Opt a finished world into the silhouette shadow map.
 *
 * Reset first rather than letting the builder decide it can reuse what it has:
 * World is an ordinary local, so two chambers built one after another can land
 * on the same stack address, and a map keyed on that pointer would be handed
 * to the wrong scene. Cheap to rebuild, unpleasant to debug if it is wrong.
 */
#if defined(ROOM_BUNDLE_DOOMGUY_GENERATED) && \
    (ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL || ROOM_BUNDLE_DOOMGUY_SOFT_SHADOW)
static void enable_shadow_map(World *w,uint16_t dim){
    double lx,ly,lz;
    rmb_shadow_map_reset();
    w->shadow_map_ok=0u;
    if(!w->mesh.triangle_count||!w->scene.light_count)return;
    lx=(double)w->scene_lights[0].x_q4/16.0;
    ly=(double)w->scene_lights[0].y_q4/16.0;
    lz=(double)w->scene_lights[0].height_q4/16.0;
    w->shadow_map_ok=(uint8_t)rmb_shadow_map_build(&w->mesh,lx,ly,lz,dim);
}
#endif
static void add_transformed_exit_seg(World *w,double ax,double ay,double bx,double by){
    add_seg(w,152.0-ax,48.0-ay,152.0-bx,48.0-by,0,32,0);
}

static void transform_point(double x,double y,double tx,double ty,uint8_t rot,
                            double *ox,double *oy){
    double rx=x-36.0,ry=y-24.0,nx,ny;
    switch(rot&3u){
        case 1u:nx=-ry;ny=rx;break;
        case 2u:nx=-rx;ny=-ry;break;
        case 3u:nx=ry;ny=-rx;break;
        default:nx=rx;ny=ry;break;
    }
    *ox=tx+nx;*oy=ty+ny;
}
static void add_xform_seg(World *w,double ax,double ay,double bx,double by,
                          double tx,double ty,uint8_t rot){
    double x0,y0,x1,y1;
    transform_point(ax,ay,tx,ty,rot,&x0,&y0);
    transform_point(bx,by,tx,ty,rot,&x1,&y1);
    add_seg(w,x0,y0,x1,y1,0,32,0);
}
static void add_xform_seg_z(World *w,double ax,double ay,double bx,double by,
                            double tx,double ty,uint8_t rot,
                            double z0,double z1){
    double x0,y0,x1,y1;
    transform_point(ax,ay,tx,ty,rot,&x0,&y0);
    transform_point(bx,by,tx,ty,rot,&x1,&y1);
    add_seg(w,x0,y0,x1,y1,z0,z1,0);
}
static void add_canonical_seam(World *w,double tx,double ty,uint8_t rot,
                               double mouth_lo,double mouth_hi){
    add_xform_seg(w,0,-4,20,-4,tx,ty,rot);
    add_xform_seg(w,20,-4,20,20,tx,ty,rot);
    add_xform_seg(w,20,20,28,20,tx,ty,rot);
    add_xform_seg(w,28,20,36,mouth_lo,tx,ty,rot);
    add_xform_seg(w,12,4,12,28,tx,ty,rot);
    add_xform_seg(w,12,28,28,28,tx,ty,rot);
    add_xform_seg(w,28,28,36,mouth_hi,tx,ty,rot);
}
static void add_canonical_seam_z(World *w,double tx,double ty,uint8_t rot,
                                 double mouth_lo,double mouth_hi,double zbase){
    add_xform_seg_z(w,0,-4,20,-4,tx,ty,rot,zbase,zbase+32.0);
    add_xform_seg_z(w,20,-4,20,20,tx,ty,rot,zbase,zbase+32.0);
    add_xform_seg_z(w,20,20,28,20,tx,ty,rot,zbase,zbase+32.0);
    add_xform_seg_z(w,28,20,36,mouth_lo,tx,ty,rot,zbase,zbase+32.0);
    add_xform_seg_z(w,12,4,12,28,tx,ty,rot,zbase,zbase+32.0);
    add_xform_seg_z(w,12,28,28,28,tx,ty,rot,zbase,zbase+32.0);
    add_xform_seg_z(w,28,28,36,mouth_hi,tx,ty,rot,zbase,zbase+32.0);
}
static void add_two_portal_seams(World *w,double mouth_lo,double mouth_hi){
    add_canonical_seam(w,36.0,24.0,0u,mouth_lo,mouth_hi);
    add_canonical_seam(w,116.0,24.0,2u,mouth_lo,mouth_hi);
}

/* Shared S-shaped seam plus one room beyond its east aperture.
 *
 * seam:
 *   old aperture x=0, y=-4..4
 *   inner wall x=12, y=4..28
 *   inner wall x=20, y=-4..20
 *   new aperture x=36, y=20..28
 *
 * The route uses only the new/east room. The old side exists only to make the
 * seam geometry complete and symmetric for later predecessor handoff tests.
 */
static void make_linear_world(uint8_t bundle,World *w){
    double mouth_lo=bundle==0u?12.0:16.0;
    double mouth_hi=bundle==0u?36.0:32.0;
    double room_y0=bundle==0u?-28.0:-4.0;
    double room_y1=bundle==0u?76.0:52.0;

    init_world(w);

    /* Canonical inner S-throat remains narrow. Only the final hidden leg
     * flares toward the room. This preserves the seam serialization proof
     * while avoiding player-width room apertures. */
    add_seg(w,0,-4,20,-4,0,32,0);
    add_seg(w,20,-4,20,20,0,32,0);
    add_seg(w,20,20,28,20,0,32,0);
    add_seg(w,28,20,36,mouth_lo,0,32,0);
    add_seg(w,12,4,12,28,0,32,0);
    add_seg(w,12,28,28,28,0,32,0);
    add_seg(w,28,28,36,mouth_hi,0,32,0);

    /* Exact 180-degree transformed exit throat. */
    add_transformed_exit_seg(w,0,-4,20,-4);
    add_transformed_exit_seg(w,20,-4,20,20);
    add_transformed_exit_seg(w,20,20,28,20);
    add_transformed_exit_seg(w,28,20,36,mouth_lo);
    add_transformed_exit_seg(w,12,4,12,28);
    add_transformed_exit_seg(w,12,28,28,28);
    add_transformed_exit_seg(w,28,28,36,mouth_hi);

    /* Main room. Bundle zero is intentionally very wide; bundle one remains
     * tighter so the stream demonstrates spatial rhythm rather than one
     * repeated corridor width. */
    add_seg(w,36,room_y0,36,mouth_lo,0,32,0);
    add_seg(w,36,mouth_hi,36,room_y1,0,32,0);
    add_seg(w,116,room_y0,116,(48.0-mouth_hi),0,32,0);
    add_seg(w,116,(48.0-mouth_lo),116,room_y1,0,32,0);
    add_seg(w,36,room_y0,116,room_y0,0,32,0);
    add_seg(w,116,room_y1,36,room_y1,0,32,0);

    add_rect(w,36,(int16_t)room_y0,116,(int16_t)room_y1,0,32);

    if(bundle==0u){
        /* Portal-shadow room: put the lamp BEHIND the aperture. The two flared
         * jambs are therefore deliberate shadow casters, producing diverging
         * opening-corner shadows plus long far-wall cuts. */
        w->scene_lights[0].x_q4=(int16_t)(28<<4);
        w->scene_lights[0].y_q4=(int16_t)(24<<4);
        w->scene_lights[0].height_q4=(uint8_t)(12<<4);
        w->scene_lights[0].radius_world=112u;
        w->scene_lights[0].intensity=255u;
    }else{
        /* Inset/spooky room: a low side light sits below a short baffle.
         * Light escaping around its ends should form a curious asymmetric pool
         * while the deeper occluder contributes a strong vertical shadow cut. */
        add_seg(w,68,8,84,8,0,32,0);
        add_solid_wall_line(w,94,18,94,38,SOLID_WALL_DEFAULT_THICKNESS,0,32,1);
        w->scene_lights[0].x_q4=(int16_t)(76<<4);
        w->scene_lights[0].y_q4=(int16_t)(0<<4);
        w->scene_lights[0].height_q4=(uint8_t)(8<<4);
        w->scene_lights[0].radius_world=88u;
        w->scene_lights[0].intensity=255u;
    }

    w->lighting_stage=TSP_HOST_LIGHT_POINT;
    finalize_scene(w);
}

static void make_split_world(World *w){
    const double mouth_lo=12.0,mouth_hi=36.0;
    init_world(w);

    /* Portal 0: west entry. Portal 1: north exit. Portal 2: south exit.
     * All three are exact rigid transforms of the canonical hidden seam. */
    add_canonical_seam(w,36.0,24.0,0u,mouth_lo,mouth_hi);
    add_canonical_seam(w,76.0,88.0,3u,mouth_lo,mouth_hi);
    add_canonical_seam(w,76.0,-40.0,1u,mouth_lo,mouth_hi);

    /* Broad T-room. The two exit mouths are simultaneously visible from much
     * of the centre, while each successor remains hidden beyond its S-throat. */
    add_seg(w,36,-40,36,12,0,32,0);
    add_seg(w,36,36,36,88,0,32,0);
    add_seg(w,116,-40,116,88,0,32,0);
    add_seg(w,36,88,64,88,0,32,0);
    add_seg(w,88,88,116,88,0,32,0);
    add_seg(w,36,-40,64,-40,0,32,0);
    add_seg(w,88,-40,116,-40,0,32,0);

    /* Central divider gives the junction a readable silhouette without
     * preventing both branch mouths being visible from the main floor. */
    add_solid_wall_line(w,94,10,94,38,SOLID_WALL_DEFAULT_THICKNESS,0,32,1);

    add_rect(w,36,-40,116,88,0,32);
    w->lighting_stage=TSP_HOST_LIGHT_BASELINE;
    finalize_scene(w);
}

static void make_stair_world(World *w){
    init_world(w);

    /* Entry floor zero, exit floor +4 after a clockwise quarter turn. */
    add_canonical_seam_z(w,36.0,24.0,0u,12.0,36.0,0.0);
    add_canonical_seam_z(w,76.0,80.0,3u,12.0,36.0,4.0);

    /* Outer L-shaped stairwell walls, partitioned by local floor band so wall
     * bottoms climb with the steps instead of extending below the floor. */
    add_seg(w,36,12,56,12,0,32,0);
    add_seg(w,56,12,72,12,1,33,0);
    add_seg(w,72,12,96,12,2,34,0);

    add_seg(w,96,12,96,52,2,34,0);
    add_seg(w,96,52,96,64,3,35,0);
    add_seg(w,96,64,96,80,4,36,0);

    add_seg(w,56,80,64,80,4,36,0);
    add_seg(w,88,80,96,80,4,36,0);

    add_seg(w,56,36,56,52,2,34,0);
    add_seg(w,56,52,56,64,3,35,0);
    add_seg(w,56,64,56,80,4,36,0);
    add_seg(w,36,36,56,36,0,32,0);

    /* Horizontal receivers: non-overlapping bands with matched ceiling shift.
     * The vertical risers are derived from these floor discontinuities below. */
    {
        uint8_t floor_first=w->scene_rect_count;
        add_rect(w,36,12,55,36,0,32);
        add_rect(w,56,12,71,36,1,33);
        add_rect(w,72,12,96,36,2,34);
        add_rect(w,56,37,96,51,2,34);
        add_rect(w,56,52,96,63,3,35);
        add_rect(w,56,64,96,80,4,36);
        /* Five shared height discontinuities are implied. The old manual
         * geometry listed only four and omitted the z=1 -> z=2 turn/landing
         * face; deriving from the floor regions closes that hole. */
        if(add_risers_from_rects(w,floor_first,6u,1)!=5u)
            die("stair world did not derive five expected risers");
    }

    w->lighting_stage=TSP_HOST_LIGHT_BASELINE;
    finalize_scene(w);
}

static void make_gallery_world(World *w){
    init_world(w);
    add_two_portal_seams(w,8.0,40.0);

    add_seg(w,36,-48,36,8,0,32,0);
    add_seg(w,36,40,36,96,0,32,0);
    add_seg(w,116,-48,116,8,0,32,0);
    add_seg(w,116,40,116,96,0,32,0);
    add_seg(w,36,-48,116,-48,0,32,0);
    add_seg(w,116,96,36,96,0,32,0);

    /* Sparse architectural fins leave the centre broad and open. */
    /* Wall zero is attached to the north perimeter and carries a real
     * through-window. The baker now derives both thickness faces plus the two
     * vertical window reveals from this one centerline declaration. */
    add_solid_window_line_caps(w,68,-48,68,-18,SOLID_WALL_DEFAULT_THICKNESS,
                               8.0,20.0,10.0,22.0,0,32,1,0u,1u);
    /* Wall one terminates into the south perimeter, so its buried cap is
     * intentionally omitted. */
    add_solid_wall_line_caps(w,90,66,90,96,SOLID_WALL_DEFAULT_THICKNESS,
                             0,32,1,1u,0u);

    add_rect(w,36,-48,116,96,0,32);
    w->lighting_stage=TSP_HOST_LIGHT_BASELINE;
    finalize_scene(w);
}

static void make_turn_world(World *w){
    init_world(w);

    /* West entry, north exit: a genuine flat quarter-turn module. */
    add_canonical_seam(w,36.0,24.0,0u,12.0,36.0);
    add_canonical_seam(w,76.0,80.0,3u,12.0,36.0);

    add_seg(w,36,8,96,8,0,32,0);
    add_seg(w,96,8,96,80,0,32,0);
    add_seg(w,60,80,64,80,0,32,0);
    add_seg(w,88,80,96,80,0,32,0);
    add_seg(w,60,40,60,80,0,32,0);
    add_seg(w,36,40,60,40,0,32,0);
    add_seg(w,36,8,36,12,0,32,0);
    add_seg(w,36,36,36,40,0,32,0);

    /* Short corner baffle gives the inset light a deliberate shadow edge. */
    add_solid_wall_line(w,80,48,92,48,SOLID_WALL_DEFAULT_THICKNESS,0,32,1);

    add_rect(w,36,8,96,40,0,32);
    add_rect(w,60,40,96,80,0,32);

    w->scene_lights[0].x_q4=(int16_t)(88<<4);
    w->scene_lights[0].y_q4=(int16_t)(60<<4);
    w->scene_lights[0].height_q4=(uint8_t)(9<<4);
    w->scene_lights[0].radius_world=82u;
    w->scene_lights[0].intensity=255u;
    w->lighting_stage=TSP_HOST_LIGHT_POINT;
    finalize_scene(w);
}

static void make_step_world(World *w){
    static const int16_t x0[5]={36,52,68,84,100};
    static const int16_t x1[5]={51,67,83,99,116};
    static const int16_t z[5]={0,2,4,2,0};
    uint8_t i;
    init_world(w);
    add_two_portal_seams(w,12.0,36.0);

    /* End walls around the wide entry/exit mouths. */
    add_seg(w,36,-4,36,12,0,32,0);
    add_seg(w,36,36,36,52,0,32,0);
    add_seg(w,116,-4,116,12,0,32,0);
    add_seg(w,116,36,116,52,0,32,0);

    for(i=0u;i<5u;++i){
        add_seg(w,x0[i],-4,x1[i],-4,z[i],z[i]+32,0);
        add_seg(w,x1[i],52,x0[i],52,z[i],z[i]+32,0);
        add_rect(w,x0[i],-4,x1[i],52,z[i],z[i]+32);
    }

    /* Two steps up, two steps down. */
    add_seg(w,52,-4,52,52,0,2,1);
    add_seg(w,68,-4,68,52,2,4,1);
    add_seg(w,84,-4,84,52,2,4,1);
    add_seg(w,100,-4,100,52,0,2,1);

    w->lighting_stage=TSP_HOST_LIGHT_BASELINE;
    finalize_scene(w);
}

static void make_pillar_world(World *w){
    init_world(w);
    add_two_portal_seams(w,8.0,40.0);

    add_seg(w,36,-40,36,8,0,32,0);
    add_seg(w,36,40,36,88,0,32,0);
    add_seg(w,116,-40,116,8,0,32,0);
    add_seg(w,116,40,116,88,0,32,0);
    add_seg(w,36,-40,116,-40,0,32,0);
    add_seg(w,116,88,36,88,0,32,0);

    /* Two compact full-height pillars. Each is now authored as ONE centerline
     * plus thickness; the baker derives the four enclosed vertical sides. */
    add_solid_wall_line(w,70,2,70,16,12.0,0,32,1);
    add_solid_wall_line(w,96,44,96,58,12.0,0,32,1);

    add_rect(w,36,-40,116,88,0,32);

    /* Side light makes both pillars cast long, readable room-scale shadows. */
    w->scene_lights[0].x_q4=(int16_t)(76<<4);
    w->scene_lights[0].y_q4=(int16_t)(76<<4);
    w->scene_lights[0].height_q4=(uint8_t)(12<<4);
    w->scene_lights[0].radius_world=120u;
    w->scene_lights[0].intensity=255u;
    w->lighting_stage=TSP_HOST_LIGHT_POINT;
    finalize_scene(w);
}

static void add_showcase_shell(World *w){
    add_two_portal_seams(w,8.0,40.0);
    add_seg(w,36,-40,36,8,0,32,0);
    add_seg(w,36,40,36,88,0,32,0);
    add_seg(w,116,-40,116,8,0,32,0);
    add_seg(w,116,40,116,88,0,32,0);
    add_seg(w,36,-40,116,-40,0,32,0);
    add_seg(w,116,88,36,88,0,32,0);
    add_rect(w,36,-40,116,88,0,32);
}


/* Statue yaw about its own vertical axis, in degrees. Zero everywhere except
 * the turntable bake, which re-makes the world once per angle so the cast
 * shadow, AO and crease terms are all re-measured on the turned geometry
 * rather than rotated as a picture. */
#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
static double g_doomguy_yaw_deg=0.0;
#endif

static void add_doomguy_proxy_mesh(RMBScene *m){
#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
#if ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
    /* No plinth: the statue stands directly on the room floor. apply_xf
     * scales before it translates, and the importer anchors the mesh's own
     * minimum bound at local Z=0, so translating by exactly
     * ROOM_BUNDLE_DOOMGUY_FLOOR_Z (0.0) places that bound flush on the floor
     * at any scale -- no separate plinth-height bookkeeping required. */
    RMBTransform t=rmb_transform(78.0,24.0,(double)ROOM_BUNDLE_DOOMGUY_FLOOR_Z,
                                 0,0,g_doomguy_yaw_deg,
                                 (double)ROOM_BUNDLE_DOOMGUY_SCALE,
                                 (double)ROOM_BUNDLE_DOOMGUY_SCALE,
                                 (double)ROOM_BUNDLE_DOOMGUY_SCALE);
#else
    /* Fixed art-direction scale: 135% of the original 19-unit normalization.
     * Plinth height is NOT part of this scale. */
    RMBTransform t=rmb_transform(78.0,24.0,3.0,0,0,g_doomguy_yaw_deg,
                                 1.35,1.35,1.35);
#endif
    uint8_t visual=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t lighting=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t shadow=rmb_new_object(m,RMB_OUTLINE_NONE);

    /* The high-detail hero is allowed to affect the picture but deliberately
     * does not participate in light visibility. A separately simplified,
     * invisible proxy owns cast shadows. Both came from the same normalized
     * GLB master, so their silhouettes remain registered. */
    /* SHADOW_DETAIL moves the cast from the decimated proxy to the visual
     * mesh itself. Both were normalized from the same GLB so they are already
     * registered; what changes is that the shadow's outline finally has as
     * much detail as the thing casting it. */
    rmb_set_object_flags(m,visual,1u,
                         (uint8_t)(ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL?1u:0u));
    rmb_set_object_shade_levels(m,visual,(uint8_t)ROOM_BUNDLE_DOOMGUY_SHADE_LEVELS);
#if ROOM_BUNDLE_DOOMGUY_GROUND_CONTACT
    rmb_set_object_ground_contact(m,visual,1u,
                                  (double)ROOM_BUNDLE_DOOMGUY_FLOOR_CONTACT_Z,
                                  (double)ROOM_BUNDLE_DOOMGUY_GROUND_REACH);
#endif
    /* The family plane only exists when the importer was run with
     * --hue-families and found a genuinely polychrome asset; without it this
     * is the plain recess path and every existing proof is unaffected. */
#ifdef DOOMGUY_VISUAL_FAMILY_COUNT
    rmb_add_indexed_mesh_q8_family(m,visual,&t,
                                   doomguy_visual_xyz_q8,
                                   DOOMGUY_VISUAL_VERTEX_COUNT,
                                   doomguy_visual_indices,
                                   DOOMGUY_VISUAL_TRIANGLE_COUNT,0,
                                   doomguy_visual_recess,
                                   doomguy_visual_hue);
#else
    rmb_add_indexed_mesh_q8_ex(m,visual,&t,
                               doomguy_visual_xyz_q8,DOOMGUY_VISUAL_VERTEX_COUNT,
                               doomguy_visual_indices,
                               DOOMGUY_VISUAL_TRIANGLE_COUNT,0,
                               doomguy_visual_recess);
#endif
#if ROOM_BUNDLE_DOOMGUY_UNLIT
    tsp_host_composite_set_owner_unlit(ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER);
#endif
#if ROOM_BUNDLE_DOOMGUY_STATIC_LIGHT
    rmb_set_object_incident_weight(m,visual,
                                   (double)ROOM_BUNDLE_DOOMGUY_INCIDENT);
    rmb_set_object_static_light(m,visual,
                                (double)ROOM_BUNDLE_DOOMGUY_AO_RADIUS,
                                (double)ROOM_BUNDLE_DOOMGUY_AO_STRENGTH,
                                (double)ROOM_BUNDLE_DOOMGUY_LIGHT_RADIUS,
                                (double)ROOM_BUNDLE_DOOMGUY_SHADOW_FLOOR);
#endif
#if ROOM_BUNDLE_DOOMGUY_RAMP
    /* Incident angle straight onto the compositor brightness ramp. */
    rmb_set_object_ramp_shading(m,visual,(uint8_t)ROOM_BUNDLE_DOOMGUY_RAMP,
                                (uint8_t)ROOM_BUNDLE_DOOMGUY_SMOOTH);
    rmb_set_object_ramp_equalize(m,visual,
                                     (uint8_t)ROOM_BUNDLE_DOOMGUY_EQUALIZE);
    rmb_set_object_ramp_highlight_fraction(
        m,visual,(double)ROOM_BUNDLE_DOOMGUY_HIGHLIGHT_FRACTION);
    rmb_set_object_ramp_shadow_fraction(
        m,visual,(double)ROOM_BUNDLE_DOOMGUY_SHADOW_FRACTION);
#if ROOM_BUNDLE_DOOMGUY_DITHER
    rmb_set_object_ramp_dither(m,visual,1u);
#endif
#if ROOM_BUNDLE_DOOMGUY_CREASE
    rmb_set_object_crease(m,visual,(double)ROOM_BUNDLE_DOOMGUY_CREASE_COVERAGE,
                          (double)ROOM_BUNDLE_DOOMGUY_CREASE_DEPTH);
#endif
#endif
#if ROOM_BUNDLE_DOOMGUY_CONSOLIDATE
    /* Reduce tile vocabulary in screen space rather than by decimating the
     * mesh, so the lit/unlit boundary stays registered to the real anatomy. */
    rmb_set_object_shade_consolidate(m,visual,
                                     (uint8_t)ROOM_BUNDLE_DOOMGUY_CONSOLIDATE,
                                     (uint8_t)ROOM_BUNDLE_DOOMGUY_CONSOLIDATE_PASSES);
#endif

#if ROOM_BUNDLE_DOOMGUY_LIGHTING_PROXY
    rmb_set_object_flags(m,lighting,1u,0u);
    rmb_set_object_shade_levels(m,lighting,3u);
    rmb_set_object_overlay_target(m,lighting,visual);
    rmb_add_indexed_mesh_q8(m,lighting,&t,
                            doomguy_lighting_xyz_q8,DOOMGUY_LIGHTING_VERTEX_COUNT,
                            doomguy_lighting_indices,DOOMGUY_LIGHTING_TRIANGLE_COUNT,0);
#else
    rmb_set_object_flags(m,lighting,0u,0u);
#endif

    /* The proxy stops casting when the visual mesh does it properly; keeping
     * both would union two silhouettes of the same object and put the coarse
     * one's overhang back around the fine one's edge. */
    rmb_set_object_flags(m,shadow,0u,
                         (uint8_t)(ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL?0u:1u));
    rmb_add_indexed_mesh_q8(m,shadow,&t,
                            doomguy_shadow_xyz_q8,DOOMGUY_SHADOW_VERTEX_COUNT,
                            doomguy_shadow_indices,DOOMGUY_SHADOW_TRIANGLE_COUNT,0);
#if defined(ROOM_BUNDLE_DOOMGUY_SEAMS) && DOOMGUY_SEAM_LAYER_COUNT > 0
    {
        uint8_t si;
        for(si=0u;si<DOOMGUY_SEAM_LAYER_COUNT;++si){
            const RMBGeneratedSeamLayer *sl=&doomguy_seam_layers[si];
            uint8_t seam;
            if(sl->rank>(uint8_t)ROOM_BUNDLE_DOOMGUY_SEAM_COMPONENTS)continue;
            seam=rmb_new_object(m,RMB_OUTLINE_NONE);
            rmb_set_object_flags(m,seam,1u,0u);
            rmb_set_object_shade_levels(m,seam,3u);
            rmb_set_object_overlay_target(m,seam,visual);
            rmb_set_object_overlay_dither(m,seam,sl->quarters);
            /* -2 forces the existing darkest semantic endpoint regardless of
             * face/light angle; ordered coverage supplies 25/50/75% falloff. */
            rmb_add_indexed_mesh_q8(m,seam,&t,sl->xyz,sl->vertex_count,
                                    sl->idx,sl->triangle_count,-2);
        }
    }
#endif
#else

    RMBTransform t;
    uint8_t body=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t limb=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t gear=rmb_new_object(m,RMB_OUTLINE_NONE);

    /* Proxy bounds intentionally match the incoming real asset after height
     * normalization: about 13.3 x 12.1 x 19 world units above the plinth. */
    t=rmb_transform(78,24,6.5,0,0,-12,1,1,1);
    rmb_add_box(m,body,&t,3.1,2.8,3.5,0);
    t=rmb_transform(78,24,13.0,0,0,-12,1,1,1);
    rmb_add_box(m,body,&t,4.2,3.1,4.0,0);
    t=rmb_transform(78,24,20.0,0,0,-12,1,1,1);
    rmb_add_uv_sphere(m,body,&t,2.5,4u,8u,0);

    t=rmb_transform(76.0,20.5,14.5,58,10,-12,1,1,1);
    rmb_add_cylinder(m,limb,&t,1.2,8.0,6u,0,1u);
    t=rmb_transform(80.0,27.5,14.5,-50,-8,-12,1,1,1);
    rmb_add_cylinder(m,limb,&t,1.2,8.5,6u,0,1u);

    t=rmb_transform(75.3,21.0,7.0,0,0,-12,1,1,1);
    rmb_add_box(m,limb,&t,1.5,1.6,4.0,0);
    t=rmb_transform(80.7,27.0,7.0,0,0,-12,1,1,1);
    rmb_add_box(m,limb,&t,1.5,1.6,4.0,0);

    /* Raised weapon-shaped mass is important for the eventual shadow proxy. */
    t=rmb_transform(82.0,31.0,17.0,-24,8,-18,1,1,1);
    rmb_add_box(m,gear,&t,0.9,0.9,5.8,0);

#endif
}
static void make_doomguy_hero_chamber(World *w){
    init_world(w);

    /* Canonical west/east traversal mouths remain unchanged. */
    add_two_portal_seams(w,8.0,40.0);
    add_seg(w,36,-40,36,8,0,32,0);
    add_seg(w,36,40,36,88,0,32,0);
    add_seg(w,116,-40,116,8,0,32,0);
    add_seg(w,116,40,116,88,0,32,0);

    /* NORTH perimeter remains infinitely thin. The porthole is a true hole:
     * a 12-unit horizontal aperture with lower/upper wall spans only. */
    add_seg(w,36,-40,66,-40,0,32,0);
    add_seg(w,66,-40,78,-40,0,8,0);
    add_seg(w,66,-40,78,-40,22,32,0);
    add_seg(w,78,-40,116,-40,0,32,0);
    add_seg(w,116,88,36,88,0,32,0);
    add_rect(w,36,-40,116,88,0,32);

    /* Four square eight-by-eight solid pillars, close to the room corners. */
    add_solid_wall_line(w,54,-20,54,-12,8.0,0,32,1);
    add_solid_wall_line(w,102,-20,102,-12,8.0,0,32,1);
    add_solid_wall_line(w,54,60,54,68,8.0,0,32,1);
    add_solid_wall_line(w,102,60,102,68,8.0,0,32,1);

#if !ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
    {
        uint8_t plinth=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
        RMBTransform pt=rmb_transform(78,24,1.5,0,0,0,1,1,1);
        rmb_add_box(&w->mesh,plinth,&pt,10.0,9.0,1.5,0);
    }
#endif
    /* ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT: no plinth, statue stands directly on
     * the floor. add_doomguy_proxy_mesh anchors its own minimum bound at
     * world Z=0 in that mode. */
    add_doomguy_proxy_mesh(&w->mesh);

    /* Outside light chosen from aperture geometry:
     *  light (62,-96,18) -> porthole x 66..78, z 8..22
     * encloses the 13.3x12.1x19 normalized hero proxy and magnifies its
     * silhouette to nearly room height on the south wall. */
    w->scene_lights[0].x_q4=(int16_t)(62<<4);
    w->scene_lights[0].y_q4=(int16_t)(-96*16);
    w->scene_lights[0].height_q4=(int16_t)(18*16);
    w->scene_lights[0].radius_world=220u;
    w->scene_lights[0].intensity=255u;
    w->lighting_stage=TSP_HOST_LIGHT_HARD;
    finalize_scene(w);
#if ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL || ROOM_BUNDLE_DOOMGUY_SOFT_SHADOW
    enable_shadow_map(w,(uint16_t)ROOM_BUNDLE_DOOMGUY_SHADOW_MAP_DIM);
#if ROOM_BUNDLE_DOOMGUY_SHADOW_DETAIL
    /* In detail mode the low-poly proxy has stopped casting, so there is
     * nothing cheap left to fall back to -- ray casting the full visual mesh
     * per receiver pixel is several hundred times slower than the proxy it
     * replaced. A failure here has to stop the bake, not slow it down. */
    if(!w->shadow_map_ok)
        die("shadow-detail mode needs a silhouette shadow map and none built");
#endif
#endif
    w->scene.source_radius=(double)ROOM_BUNDLE_DOOMGUY_SOURCE_RADIUS;
    w->scene.contact_radius=(double)ROOM_BUNDLE_DOOMGUY_CONTACT_RADIUS;
    w->scene.contact_strength=(double)ROOM_BUNDLE_DOOMGUY_CONTACT_STRENGTH;
}

static void add_bonsai_generated_mesh(RMBScene *m){
#ifdef ROOM_BUNDLE_BONSAI_GENERATED
    RMBTransform t=rmb_transform(78.0,24.0,0.0,0,0,0,1,1,1);
    uint8_t visual=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t lighting=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t shadow=rmb_new_object(m,RMB_OUTLINE_NONE);

    rmb_set_object_flags(m,visual,1u,0u);
    rmb_set_object_shade_levels(m,visual,1u);
    rmb_add_indexed_mesh_q8(m,visual,&t,
                            bonsai_visual_xyz_q8,BONSAI_VISUAL_VERTEX_COUNT,
                            bonsai_visual_indices,BONSAI_VISUAL_TRIANGLE_COUNT,0);

#if ROOM_BUNDLE_BONSAI_RAMP
    /*
     * Same treatment as the Doomguy hero: incident angle onto the compositor
     * brightness ramp, with self-shadow and cavity occlusion baked per vertex.
     *
     * It matters more here than it did on the statue. The light sits directly
     * overhead, so with flat shading a tree is a single silhouette blob -- the
     * canopy has no top or bottom. Self-shadowing is what separates the lit
     * upper leaf mass from the branches it hangs over, and the occlusion term
     * is what makes the underside read as an underside rather than as more
     * foliage.
     */
    rmb_set_object_ramp_shading(m,visual,(uint8_t)ROOM_BUNDLE_BONSAI_RAMP,
                                (uint8_t)ROOM_BUNDLE_BONSAI_SMOOTH);
    rmb_set_object_ramp_equalize(m,visual,
                                 (uint8_t)ROOM_BUNDLE_BONSAI_EQUALIZE);
#if ROOM_BUNDLE_BONSAI_STATIC_LIGHT
    rmb_set_object_static_light(m,visual,
                                (double)ROOM_BUNDLE_BONSAI_AO_RADIUS,
                                (double)ROOM_BUNDLE_BONSAI_AO_STRENGTH,
                                (double)ROOM_BUNDLE_BONSAI_LIGHT_RADIUS,
                                (double)ROOM_BUNDLE_BONSAI_SHADOW_FLOOR);
#endif
#if ROOM_BUNDLE_BONSAI_CONSOLIDATE
    rmb_set_object_shade_consolidate(m,visual,
                                     (uint8_t)ROOM_BUNDLE_BONSAI_CONSOLIDATE,
                                     (uint8_t)ROOM_BUNDLE_BONSAI_CONSOLIDATE_PASSES);
#endif
#endif

#if ROOM_BUNDLE_BONSAI_LIGHTING_PROXY
    rmb_set_object_flags(m,lighting,1u,0u);
    rmb_set_object_shade_levels(m,lighting,3u);
    rmb_set_object_overlay_target(m,lighting,visual);
    rmb_add_indexed_mesh_q8(m,lighting,&t,
                            bonsai_lighting_xyz_q8,BONSAI_LIGHTING_VERTEX_COUNT,
                            bonsai_lighting_indices,BONSAI_LIGHTING_TRIANGLE_COUNT,0);
#else
    /* Superseded by the ramp path above, exactly as on the hero statue. */
    rmb_set_object_flags(m,lighting,0u,0u);
#endif

    rmb_set_object_flags(m,shadow,0u,1u);
    rmb_add_indexed_mesh_q8(m,shadow,&t,
                            bonsai_shadow_xyz_q8,BONSAI_SHADOW_VERTEX_COUNT,
                            bonsai_shadow_indices,BONSAI_SHADOW_TRIANGLE_COUNT,0);
#if defined(ROOM_BUNDLE_BONSAI_SEAMS) && BONSAI_SEAM_LAYER_COUNT > 0
    {
        uint8_t si;
        for(si=0u;si<BONSAI_SEAM_LAYER_COUNT;++si){
            const RMBGeneratedSeamLayer *sl=&bonsai_seam_layers[si];
            uint8_t seam;
            if(sl->rank>(uint8_t)ROOM_BUNDLE_BONSAI_SEAM_COMPONENTS)continue;
            seam=rmb_new_object(m,RMB_OUTLINE_NONE);
            rmb_set_object_flags(m,seam,1u,0u);
            rmb_set_object_shade_levels(m,seam,3u);
            rmb_set_object_overlay_target(m,seam,visual);
            rmb_set_object_overlay_dither(m,seam,sl->quarters);
            rmb_add_indexed_mesh_q8(m,seam,&t,sl->xyz,sl->vertex_count,
                                    sl->idx,sl->triangle_count,-2);
        }
    }
#endif
#else
    (void)m;
#endif
}

static void make_bonsai_hero_chamber(World *w){
    init_world(w);
    add_showcase_shell(w);
    add_bonsai_generated_mesh(&w->mesh);

    /* Deliberately impossible-scale test: generated asset height is 64 world
     * units, exactly 2x the nominal 32-unit room ceiling. Ceiling is semantic
     * background, not an occluding mesh, so the canopy may extend through it. */
    w->scene_lights[0].x_q4=(int16_t)(78<<4);
    w->scene_lights[0].y_q4=(int16_t)(24<<4);
    w->scene_lights[0].height_q4=(int16_t)(78<<4);
    w->scene_lights[0].radius_world=180u;
    w->scene_lights[0].intensity=255u;
    w->lighting_stage=TSP_HOST_LIGHT_HARD;
    finalize_scene(w);
    /* Canopy spans z=40..64 under a light at z=78, so this radius puts the
     * floor penumbra at roughly 4 to 18 world units -- wider than the 2-to-6
     * unit gaps in the canopy, which is what merges them into one soft mass
     * instead of printing each gap as its own hard polygon. */
    w->scene.source_radius=2.0;
}

static void make_statue_showcase_world(World *w){
    RMBTransform t;
    uint8_t plinth,torso,head,limbs,sword;
    init_world(w);
    add_showcase_shell(w);

    /* Four old-fashioned solid architectural pillars remain scene segments,
     * so the existing baked point-light pass can cast long room shadows. */
    add_solid_wall_line(w,58,-4,58,4,8.0,0,32,1);
    add_solid_wall_line(w,98,-4,98,4,8.0,0,32,1);
    add_solid_wall_line(w,58,48,58,56,8.0,0,32,1);
    add_solid_wall_line(w,98,48,98,56,8.0,0,32,1);

    plinth=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    torso=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    head=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    limbs=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    sword=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);

    t=rmb_transform(78,24,3,0,0,8,1,1,1);
    rmb_add_box(&w->mesh,plinth,&t,8.5,7.0,3.0,0);

    t=rmb_transform(78,24,14,0,0,8,1,1,1);
    rmb_add_box(&w->mesh,torso,&t,3.5,5.0,6.0,0);
    t=rmb_transform(78,24,23.5,0,0,8,1,1,1);
    rmb_add_uv_sphere(&w->mesh,head,&t,3.7,4u,8u,0);

    t=rmb_transform(78,20.8,8.5,0,0,8,1,1,1);
    rmb_add_box(&w->mesh,limbs,&t,2.0,1.7,5.5,0);
    t=rmb_transform(78,27.2,8.5,0,0,8,1,1,1);
    rmb_add_box(&w->mesh,limbs,&t,2.0,1.7,5.5,0);

    t=rmb_transform(78,17.6,16.0,58,0,8,1,1,1);
    rmb_add_cylinder(&w->mesh,limbs,&t,1.5,9.0,6u,0,1u);
    t=rmb_transform(78,30.4,16.0,-58,0,8,1,1,1);
    rmb_add_cylinder(&w->mesh,limbs,&t,1.5,9.0,6u,0,1u);

    /* Ridiculous ceremonial sword, because this is a research branch. */
    t=rmb_transform(79.5,33.5,13.5,-18,8,10,1,1,1);
    rmb_add_box(&w->mesh,sword,&t,0.65,0.65,9.5,1);

    w->scene_lights[0].x_q4=(int16_t)(48<<4);
    w->scene_lights[0].y_q4=(int16_t)(70<<4);
    w->scene_lights[0].height_q4=(uint8_t)(11<<4);
    w->scene_lights[0].radius_world=124u;
    w->scene_lights[0].intensity=255u;
    /* Keep dramatic pillar-cast shadows but avoid the one-pixel penumbra
     * pattern explosion on this deliberately busy hero composition. */
    w->lighting_stage=TSP_HOST_LIGHT_HARD;
    finalize_scene(w);
}

static void make_curved_showcase_world(World *w){
    RMBTransform t;
    uint8_t cyl,sphere,platform,dome;
    init_world(w);
    add_showcase_shell(w);

    cyl=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    sphere=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    platform=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);
    dome=rmb_new_object(&w->mesh,RMB_OUTLINE_NONE);

    /* Intentionally no polygon-edge ink on any curved primitive. */
    t=rmb_transform(60,8,16,0,0,0,1,1,1);
    rmb_add_cylinder(&w->mesh,cyl,&t,7.0,32.0,20u,0,1u);

    t=rmb_transform(80,48,6.5,0,0,0,1,1,1);
    rmb_add_uv_sphere(&w->mesh,sphere,&t,6.5,8u,18u,1);

    t=rmb_transform(98,18,3.0,0,0,0,1,1,1);
    rmb_add_cylinder(&w->mesh,platform,&t,11.0,6.0,24u,0,1u);

    t=rmb_transform(99,56,0.0,0,0,0,1,1,1);
    rmb_add_dome(&w->mesh,dome,&t,8.5,6u,20u,0,1u);

    w->scene_lights[0].x_q4=(int16_t)(74<<4);
    w->scene_lights[0].y_q4=(int16_t)(76<<4);
    w->scene_lights[0].height_q4=(uint8_t)(15<<4);
    w->scene_lights[0].radius_world=120u;
    w->scene_lights[0].intensity=255u;
    w->lighting_stage=TSP_HOST_LIGHT_POINT;
    finalize_scene(w);
}

static void add_table_mesh(RMBScene *m){
    RMBTransform parent,child,t;
    uint8_t obj=rmb_new_object(m,RMB_OUTLINE_NONE);
    static const double lx[4]={-7.0,7.0,-7.0,7.0};
    static const double ly[4]={-4.0,-4.0,4.0,4.0};
    uint8_t i;

    parent=rmb_transform(78,23,9.0,68,17,27,1,1,1);
    child=rmb_transform(0,0,0,0,0,0,1,1,1);
    t=rmb_compose(&parent,&child);
    rmb_add_box(m,obj,&t,9.0,6.0,1.0,0);

    for(i=0u;i<4u;++i){
        child=rmb_transform(lx[i],ly[i],-4.5,0,0,0,1,1,1);
        t=rmb_compose(&parent,&child);
        rmb_add_box(m,obj,&t,0.85,0.85,3.8,0);
    }
}

static void add_shelf_mesh(RMBScene *m){
    RMBTransform parent,child,t;
    uint8_t obj=rmb_new_object(m,RMB_OUTLINE_NONE);
    uint8_t i;
    parent=rmb_transform(97,57,10,0,0,-24,1,1,1);

    child=rmb_transform(0,0,0,0,0,0,1,1,1);
    t=rmb_compose(&parent,&child);
    rmb_add_box(m,obj,&t,0.7,6.5,10.0,0);

    child=rmb_transform(0,6.0,0,0,0,0,1,1,1);
    t=rmb_compose(&parent,&child);
    rmb_add_box(m,obj,&t,4.5,0.7,10.0,0);
    child=rmb_transform(0,-6.0,0,0,0,0,1,1,1);
    t=rmb_compose(&parent,&child);
    rmb_add_box(m,obj,&t,4.5,0.7,10.0,0);

    /* Three shelves are enough to read instantly as a bookcase at GG
     * resolution; the fourth plane was mostly tile-pattern entropy. */
    for(i=0u;i<3u;++i){
        child=rmb_transform(0,0,-7.0+7.0*(double)i,0,0,0,1,1,1);
        t=rmb_compose(&parent,&child);
        rmb_add_box(m,obj,&t,4.5,6.0,0.55,0);
    }
}

static void make_prop_showcase_world(World *w){
    init_world(w);
    add_showcase_shell(w);
    add_table_mesh(&w->mesh);
    add_shelf_mesh(&w->mesh);

    w->scene_lights[0].x_q4=(int16_t)(50<<4);
    w->scene_lights[0].y_q4=(int16_t)(64<<4);
    w->scene_lights[0].height_q4=(uint8_t)(10<<4);
    w->scene_lights[0].radius_world=120u;
    w->scene_lights[0].intensity=255u;
    w->lighting_stage=TSP_HOST_LIGHT_HARD;
    finalize_scene(w);
}

static void make_world(uint8_t bundle,World *w){
    if(bundle<2u)make_linear_world(bundle,w);
    else if(bundle==2u)make_split_world(w);
    else if(bundle==3u)make_stair_world(w);
    else if(bundle==4u)make_gallery_world(w);
    else if(bundle==5u)make_turn_world(w);
    else if(bundle==6u)make_step_world(w);
    else if(bundle==7u)make_pillar_world(w);
    else if(bundle==8u)make_statue_showcase_world(w);
    else if(bundle==9u)make_curved_showcase_world(w);
    else if(bundle==10u)make_prop_showcase_world(w);
    else if(bundle==11u)make_doomguy_hero_chamber(w);
    else if(bundle==12u)make_bonsai_hero_chamber(w);
    else die("invalid room bundle id");
}

static uint8_t yaw_lerp(uint8_t a,uint8_t b,double q){
    int d=(int)(int8_t)(b-a);
    int v=(int)a+(int)lround((double)d*q);
    return (uint8_t)v;
}
static double lerp(double a,double b,double q){return a+(b-a)*q;}

static Pose entry_outbound_pose(uint16_t f){
    Pose p;
    double q;
    p.z=16.0;
    if(f<16u){
        q=(double)f/15.0;
        p.x=16.0;p.y=lerp(12.0,16.0,q);p.yaw=64u;return p;
    }
    if(f<32u){
        q=(double)(f-16u)/15.0;
        p.x=16.0;p.y=lerp(16.0,24.0,q);p.yaw=yaw_lerp(64u,0u,q);return p;
    }
    q=(double)(f-32u)/31.0;
    p.x=lerp(16.0,62.0,q);p.y=24.0;p.yaw=0u;return p;
}

static Pose exit_transform(Pose p){
    p.x=152.0-p.x;
    p.y=48.0-p.y;
    p.yaw=(uint8_t)(p.yaw+128u);
    return p;
}

static Pose portal_transform_pose(Pose p,uint8_t portal){
    double tx,ty,nx,ny;
    uint8_t rot;
    if(portal==0u){tx=36.0;ty=24.0;rot=0u;}
    else if(portal==1u){tx=76.0;ty=88.0;rot=3u;}
    else if(portal==2u){tx=76.0;ty=-40.0;rot=1u;}
    else die("invalid split portal");
    transform_point(p.x,p.y,tx,ty,rot,&nx,&ny);
    p.x=nx;p.y=ny;p.yaw=(uint8_t)(p.yaw+(uint8_t)(rot*64u));
    return p;
}
static Pose portal_transform_pose_z(Pose p,double tx,double ty,uint8_t rot,double zbase){
    double nx,ny;
    transform_point(p.x,p.y,tx,ty,rot,&nx,&ny);
    p.x=nx;p.y=ny;p.z+=zbase;
    p.yaw=(uint8_t)(p.yaw+(uint8_t)(rot*64u));
    return p;
}
static double stair_floor_z(double x,double y){
    if(y>=64.0)return 4.0;
    if(y>=52.0&&x>=56.0)return 3.0;
    if(y>=36.0&&x>=56.0)return 2.0;
    if(x>=72.0)return 2.0;
    if(x>=56.0)return 1.0;
    return 0.0;
}
static double step_room_floor_z(double x){
    if(x<52.0)return 0.0;
    if(x<68.0)return 2.0;
    if(x<84.0)return 4.0;
    if(x<100.0)return 2.0;
    return 0.0;
}
static uint8_t yaw_from_vec(double dx,double dy){
    double a=atan2(dy,dx);
    int v=(int)lround(a*(256.0/(2.0*PI)));
    return (uint8_t)v;
}

static Pose doomguy_quality_clamp(Pose p){
#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
    const double cx=78.0,cy=24.0;
    const double min_d=(double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE;
    double dx=p.x-cx,dy=p.y-cy,d=sqrt(dx*dx+dy*dy);
    if(d<min_d){
        if(d<1e-9){dx=-1.0;dy=0.0;d=1.0;}
        p.x=cx+dx*(min_d/d);
        p.y=cy+dy*(min_d/d);
    }
#else
    (void)p;
#endif
    return p;
}

static Pose showcase_detail_pose(uint8_t bundle,uint16_t f){
    Pose p;
    double tx=78.0,ty=24.0,tz=16.0,rx=20.0,ry=27.0;
    double q=(double)f/119.0;
    double a=(110.0-220.0*q)*(PI/180.0);
    if(bundle==9u){tx=80.0;ty=30.0;rx=24.0;ry=27.0;}
    else if(bundle==10u){tx=80.0;ty=28.0;tz=14.0;rx=21.0;ry=26.0;}
    /* ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT: circular at
     * ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE, tz=16 to match the eye height that
     * constant was derived against, so the review orbit's closest approach
     * frames the mesh's tippy top at the top of the screen exactly like the
     * playable grid's quality envelope does. Otherwise (plinth mode, or the
     * proxy-primitive fallback with no generated mesh at all) keeps the
     * original hand-placed ellipse unchanged. */
    else if(bundle==11u){
        tx=78.0;ty=24.0;tz=16.0;
#if defined(ROOM_BUNDLE_DOOMGUY_GENERATED) && ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
        rx=(double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE;
        ry=(double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE;
#else
        rx=22.0;ry=27.0;
#endif
    }
    else if(bundle==12u){tx=78.0;ty=24.0;tz=16.0;rx=34.0;ry=52.0;}
    /* A deliberately interior ellipse: all review frames remain inside the
     * showcase room instead of occasionally filming the outside of a wall. */
    p.x=tx+rx*cos(a);p.y=ty+ry*sin(a);p.z=tz;
    p.yaw=yaw_from_vec(tx-p.x,ty-p.y);
    return p;
}

/*
 * Two deliberately different passes over a 64-unit tree in a 32-unit room.
 *
 * The camera cannot pitch -- project() puts the horizon on a fixed screen row
 * -- so the only way to fit a tall object is horizontal distance plus eye
 * height. Screen row is 72 - (worldZ - camZ) * 80 / distance, so holding the
 * canopy top (z=64) on screen needs (64 - camZ) * 80 / d <= 72.
 *
 * Pass one stays close and low for the root flare and trunk. Pass two backs
 * off to the room walls and raises the eye to 27, which satisfies that
 * inequality across the wide part of the orbit and puts the whole tree in
 * frame; the very tip still grazes the top edge at the narrow end, which is
 * the room's x extent talking, not the framing.
 */
static Pose bonsai_detail_pose(uint16_t f){
    Pose p;
    const double tx=78.0,ty=24.0;
    if(f<60u){
        double q=(double)f/59.0;
        double a=(125.0-250.0*q)*(PI/180.0);
        p.x=tx+20.0*cos(a);p.y=ty+26.0*sin(a);p.z=15.0;
    }else{
        double q=(double)(f-60u)/59.0;
        double a=(180.0-360.0*q)*(PI/180.0);
        p.x=tx+36.0*cos(a);p.y=ty+52.0*sin(a);p.z=27.0;
    }
    p.yaw=yaw_from_vec(tx-p.x,ty-p.y);
    return p;
}

static Pose window_detail_pose(uint16_t f){
    Pose p;
    double q=(double)f/95.0;
    double deg=50.0-100.0*q;
    double a=deg*(PI/180.0);
    const double tx=68.0,ty=-34.0,r=16.0;
    p.x=tx+r*cos(a);
    p.y=ty+r*sin(a);
    p.z=16.0;
    p.yaw=yaw_from_vec(tx-p.x,ty-p.y);
    return p;
}

static Pose route_pose(uint16_t f,uint8_t bundle){
    Pose p;
    double q,inspect_y=30.0;

    if(bundle==0u)inspect_y=52.0;      /* wide portal-shadow room */
    else if(bundle==1u)inspect_y=46.0; /* clear the inset baffle */
    else if(bundle==4u)inspect_y=54.0; /* broad gallery */
    else if(bundle==6u)inspect_y=44.0; /* stepped room */
    else if(bundle==7u)inspect_y=70.0; /* sweep around both pillars */
    else if(bundle==8u)inspect_y=68.0; /* statue + four shadow pillars */
    else if(bundle==9u)inspect_y=72.0; /* curved primitive gallery */
    else if(bundle==10u)inspect_y=70.0; /* toppled furniture */
    else if(bundle==11u)inspect_y=70.0; /* Doomguy hero chamber */
    else if(bundle==12u)inspect_y=70.0; /* impossible-scale bonsai */

    /* 0..63: canonical entry seam -> inside room. */
    if(f<64u)return entry_outbound_pose(f);

    p.z=16.0;

    /* 64..79: lateral excursion with an intentional side-look. */
    if(f<80u){
        q=(double)(f-64u)/15.0;
        p.x=62.0;
        p.y=lerp(24.0,inspect_y,q);
        p.yaw=yaw_lerp(0u,56u,q);
        return p;
    }

    /* 80..95: travel deep along the offset line, still not facing perfectly
     * along motion. This is the closest analogue to the old scripted strafe. */
    if(f<96u){
        q=(double)(f-80u)/15.0;
        p.x=lerp(62.0,106.0,q);
        p.y=inspect_y;
        p.yaw=yaw_lerp(56u,16u,q);
        return p;
    }

    /* 96..111: cross back toward the exit line while turning to look behind.
     * On the pillar room this happens after the camera has passed the pillars,
     * avoiding an invalid through-solid path while still stressing occlusion. */
    if(f<112u){
        q=(double)(f-96u)/15.0;
        p.x=106.0;
        p.y=lerp(inspect_y,24.0,q);
        p.yaw=yaw_lerp(16u,176u,q);
        return p;
    }

    /* 112..127: settle onto the exit anchor while mostly looking back toward
     * the room we just crossed. */
    q=(double)(f-112u)/15.0;
    p.x=lerp(106.0,90.0,q);
    p.y=24.0;
    p.yaw=yaw_lerp(176u,128u,q);
    if(f<128u)return p;

    /* 128..191: back through the exit throat while still looking toward the
     * old room until the seam mathematically occludes it. */
    p=entry_outbound_pose((uint16_t)(191u-f));
    return exit_transform(p);
}

static Pose split_route_pose(uint16_t f,uint8_t entry_portal,uint8_t exit_portal){
    Pose a,b,p;
    double q,cx=76.0,cy=24.0;
    if(entry_portal>2u||exit_portal>2u||entry_portal==exit_portal)
        die("invalid split route pair");

    if(f<64u)
        return portal_transform_pose(entry_outbound_pose(f),entry_portal);

    if(f>=128u)
        return portal_transform_pose(entry_outbound_pose((uint16_t)(191u-f)),exit_portal);

    a=portal_transform_pose(entry_outbound_pose(63u),entry_portal);
    b=portal_transform_pose(entry_outbound_pose(63u),exit_portal);
    q=(double)(f-64u)/63.0;

    {
        double u=1.0-q;
        p.x=u*u*a.x+2.0*u*q*cx+q*q*b.x;
        p.y=u*u*a.y+2.0*u*q*cy+q*q*b.y;
        p.z=16.0;
    }
    {
        double dx=2.0*(1.0-q)*(cx-a.x)+2.0*q*(b.x-cx);
        double dy=2.0*(1.0-q)*(cy-a.y)+2.0*q*(b.y-cy);
        int look=(int)lround(sin(q*PI)*32.0);
        if(((uint8_t)(entry_portal+exit_portal)&1u)==0u)look=-look;
        p.yaw=(uint8_t)(yaw_from_vec(dx,dy)+(uint8_t)look);
    }
    return p;
}

static Pose stair_forward_pose(uint16_t f){
    Pose p,a,b;
    double q,cx=84.0,cy=36.0;
    if(f<64u){
        p=entry_outbound_pose(f);
        p.z=16.0+stair_floor_z(p.x,p.y);
        return p;
    }
    if(f>=128u){
        p=entry_outbound_pose((uint16_t)(191u-f));
        return portal_transform_pose_z(p,76.0,80.0,3u,4.0);
    }

    a=entry_outbound_pose(63u);
    a.z=16.0+stair_floor_z(a.x,a.y);
    b=portal_transform_pose_z(entry_outbound_pose(63u),76.0,80.0,3u,4.0);
    q=(double)(f-64u)/63.0;
    {
        double u=1.0-q;
        p.x=u*u*a.x+2.0*u*q*cx+q*q*b.x;
        p.y=u*u*a.y+2.0*u*q*cy+q*q*b.y;
        p.z=16.0+stair_floor_z(p.x,p.y);
    }
    {
        double dx=2.0*(1.0-q)*(cx-a.x)+2.0*q*(b.x-cx);
        double dy=2.0*(1.0-q)*(cy-a.y)+2.0*q*(b.y-cy);
        p.yaw=(uint8_t)(yaw_from_vec(dx,dy)+(uint8_t)lround(sin(q*PI)*20.0));
    }
    return p;
}

static Pose turn_forward_pose(uint16_t f){
    Pose p,a,b;
    double q,cx=86.0,cy=38.0;
    if(f<64u)return entry_outbound_pose(f);
    if(f>=128u)
        return portal_transform_pose_z(entry_outbound_pose((uint16_t)(191u-f)),
                                       76.0,80.0,3u,0.0);

    a=entry_outbound_pose(63u);
    b=portal_transform_pose_z(entry_outbound_pose(63u),76.0,80.0,3u,0.0);
    q=(double)(f-64u)/63.0;
    {
        double u=1.0-q;
        p.x=u*u*a.x+2.0*u*q*cx+q*q*b.x;
        p.y=u*u*a.y+2.0*u*q*cy+q*q*b.y;
        p.z=16.0;
    }
    {
        double dx=2.0*(1.0-q)*(cx-a.x)+2.0*q*(b.x-cx);
        double dy=2.0*(1.0-q)*(cy-a.y)+2.0*q*(b.y-cy);
        p.yaw=(uint8_t)(yaw_from_vec(dx,dy)+(uint8_t)lround(sin(q*PI)*24.0));
    }
    return p;
}

static Pose route_pose_portals(uint16_t f,uint8_t bundle,
                               uint8_t entry_portal,uint8_t exit_portal){
    if(bundle==0u||bundle==1u||bundle==4u||bundle==6u||bundle==7u||
       bundle==8u||bundle==9u||bundle==10u||bundle==11u||bundle==12u){
        Pose p;
        if(entry_portal==0u&&exit_portal==1u)
            p=route_pose(f,bundle);
        else if(entry_portal==1u&&exit_portal==0u)
            p=route_pose((uint16_t)(ROUTE_FRAMES-1u-f),bundle);
        else{
            die("invalid straight room route pair");
            return route_pose(f,0u);
        }
        if(bundle==6u)p.z=16.0+step_room_floor_z(p.x);
        if(bundle==11u)p=doomguy_quality_clamp(p);
        return p;
    }
    if(bundle==2u)return split_route_pose(f,entry_portal,exit_portal);
    if(bundle==3u){
        if(entry_portal==0u&&exit_portal==1u)return stair_forward_pose(f);
        if(entry_portal==1u&&exit_portal==0u)
            return stair_forward_pose((uint16_t)(ROUTE_FRAMES-1u-f));
        die("invalid stair route pair");
    }
    if(bundle==5u){
        if(entry_portal==0u&&exit_portal==1u)return turn_forward_pose(f);
        if(entry_portal==1u&&exit_portal==0u)
            return turn_forward_pose((uint16_t)(ROUTE_FRAMES-1u-f));
        die("invalid turn route pair");
    }
    die("invalid room bundle route");
    return route_pose(f,0u);
}

static int ray_seg(double ox,double oy,double dx,double dy,const Seg *s,double *t_out){
    double sx=s->b.x-s->a.x,sy=s->b.y-s->a.y;
    double den=dx*sy-dy*sx,qx,qy,t,u;
    if(fabs(den)<1e-10)return 0;
    qx=s->a.x-ox;qy=s->a.y-oy;
    t=(qx*sy-qy*sx)/den;
    u=(qx*dy-qy*dx)/den;
    if(t<=1e-6||u<-1e-8||u>1.0+1e-8)return 0;
    *t_out=t;return 1;
}
static uint8_t shade_for_inv(double inv,int8_t bias){
    int s=inv>=82.0?2:(inv>=46.0?1:0);
    s+=bias;if(s<0)s=0;if(s>2)s=2;return (uint8_t)s;
}
static int iround(double v){return (int)floor(v+0.5);}

static int point_in_hsurf(const HSurf *s,double x,double y){
    uint8_t i,j;
    int inside=0;
    for(i=0u,j=3u;i<4u;j=i++){
        double ax=s->p[j].x,ay=s->p[j].y;
        double bx=s->p[i].x,by=s->p[i].y;
        double dx=bx-ax,dy=by-ay,px=x-ax,py=y-ay;
        double cross=px*dy-py*dx;
        double dot=px*dx+py*dy,len2=dx*dx+dy*dy;
        if(fabs(cross)<1e-8&&dot>=-1e-8&&dot<=len2+1e-8)return 1;
        if(((ay>y)!=(by>y))&&x<(bx-ax)*(y-ay)/(by-ay)+ax)inside=!inside;
    }
    return inside;
}

extern double g_view_focal;
extern int g_crop_x0,g_crop_w,g_crop_append;

static void render_horizontal_column(const World *w,const Pose *p,int sx){
    double yaw=(double)p->yaw*(2.0*PI/256.0);
    double fx=cos(yaw),fy=sin(yaw),rx=-fy,ry=fx;
    double lateral=((double)sx+0.5-80.0)/g_view_focal;
    double dx=fx+rx*lateral,dy=fy+ry*lateral;
    int sy;
    for(sy=0;sy<144;++sy){
        double vz=-(((double)sy+0.5)-72.0)/g_view_focal;
        uint8_t hi;
        if(fabs(vz)<1e-12)continue;
        for(hi=0u;hi<w->hsurf_count;++hi){
            const HSurf *s=&w->hsurf[hi];
            double depth=(s->z-p->z)/vz;
            double wx,wy;
            int shade;
            if(depth<=1e-6)continue;
            wx=p->x+dx*depth;
            wy=p->y+dy*depth;
            if(!point_in_hsurf(s,wx,wy))continue;
            shade=depth<=31.0?2:(depth<=55.0?1:0);
            shade+=s->shade_bias;
            if(shade<0)shade=0;
            if(shade>2)shade=2;
            /* 0xfe marks a host-only horizontal receiver. Current point-light
             * pass simply leaves such local caps ambient; geometry is exact. */
            tsp_host_composite_pixel_depth((uint8_t)sx,(uint8_t)sy,0xfeu,
                                           (uint8_t)shade,0u,depth);
        }
    }
}

static void render_pose(const World *w,const Pose *p,uint16_t out[TSP_MAP_CELLS]){
    int sx;
    TSPState cam;
    memset(&cam,0,sizeof(cam));
    cam.x_q4=(int16_t)lround(p->x*16.0);
    cam.y_q4=(int16_t)lround(p->y*16.0);
    cam.z_q4=(int16_t)lround(p->z*16.0);
    cam.yaw=p->yaw;

    tsp_host_composite_set_lighting(w->lighting_stage,&cam);
    tsp_host_composite_begin_frame();

    for(sx=0;sx<160;++sx){
        double rel=atan(((double)sx+0.5-80.0)/g_view_focal);
        double ang=(double)p->yaw*(2.0*PI/256.0)+rel;
        double dx=cos(ang),dy=sin(ang);
        RenderHit hit[MAX_SEGMENTS];
        uint8_t hit_count=0u,sid,i;

        /*
         * The old PoC kept only the nearest XY segment. That is sufficient for
         * a single floor-to-ceiling wall, but it cannot represent a window:
         * upper and lower wall bands can share the same XY line, and farther
         * geometry must remain visible through the opening.
         *
         * Collect every crossing, sort far -> near, then let the semantic
         * compositor perform ordinary painter overdraw. Near spans replace
         * only their own screen pixels, so gaps genuinely reveal farther
         * geometry without adding a runtime Z buffer.
         */
        for(sid=0u;sid<w->count;++sid){
            double t;
            if(ray_seg(p->x,p->y,dx,dy,&w->seg[sid],&t)){
                uint8_t pos=hit_count;
                if(hit_count>=MAX_SEGMENTS)die("room render hit capacity exceeded");
                while(pos>0u&&hit[pos-1u].t<t){
                    hit[pos]=hit[pos-1u];
                    --pos;
                }
                hit[pos].t=t;
                hit[pos].sid=sid;
                ++hit_count;
            }
        }

        for(i=0u;i<hit_count;++i){
            const Seg *s=&w->seg[hit[i].sid];
            double depth=hit[i].t*cos(rel);
            double top,bottom,inv;
            int it,ib;
            if(depth<0.01)depth=0.01;
            top=72.0-(s->z1-p->z)*g_view_focal/depth;
            bottom=72.0-(s->z0-p->z)*g_view_focal/depth;
            inv=2560.0/depth;if(inv>255.0)inv=255.0;
            it=iround(top);ib=iround(bottom);
            tsp_host_composite_surface_depth((uint8_t)(sx>>3),(uint8_t)sx,(uint8_t)sx,
                                             (int16_t)it,(int16_t)it,
                                             (int16_t)ib,(int16_t)ib,
                                             hit[i].sid,
                                             shade_for_inv(inv,s->shade_bias),
                                             0u,0u,0u,depth);
        }
        render_horizontal_column(w,p,sx);
    }
    if(w->mesh.triangle_count){
        RMBLight ml;
        memset(&ml,0,sizeof(ml));
        if(w->lighting_stage>=TSP_HOST_LIGHT_HARD&&w->scene.light_count){
            ml.x=(double)w->scene_lights[0].x_q4/16.0;
            ml.y=(double)w->scene_lights[0].y_q4/16.0;
            ml.z=(double)w->scene_lights[0].height_q4/16.0;
            ml.enabled=1u;
        }
        rmb_render(&w->mesh,p->x,p->y,p->z,p->yaw,&ml);
    }
    tsp_host_composite_export(out);
}

static size_t build_patch(const uint16_t *a,const uint16_t *b,uint8_t *dst,
                          uint16_t *changed_out,uint16_t *runs_out){
    size_t p=2u;
    uint16_t changed=0u,runs=0u;
    uint8_t row;
    for(row=0u;row<TSP_ROWS;++row){
        uint8_t x=0u;
        uint16_t base=(uint16_t)row*TSP_COLS;
        while(x<TSP_COLS){
            uint8_t start,count,c;
            while(x<TSP_COLS&&a[base+x]==b[base+x])++x;
            if(x>=TSP_COLS)break;
            start=x;
            while(x<TSP_COLS&&a[base+x]!=b[base+x])++x;
            count=(uint8_t)(x-start);
            if(p+3u+(size_t)count*2u>PATCH_MAX)die("patch overflow");
            dst[p++]=row;dst[p++]=start;dst[p++]=count;
            for(c=0u;c<count;++c){
                uint16_t v=b[base+(uint16_t)start+c];
                dst[p++]=(uint8_t)v;dst[p++]=(uint8_t)(v>>8);
            }
            changed=(uint16_t)(changed+count);++runs;
        }
    }
    dst[0]=(uint8_t)runs;dst[1]=(uint8_t)(runs>>8);
    *changed_out=changed;*runs_out=runs;
    return p;
}
static int apply_patch(uint16_t *map,const uint8_t *src,size_t len){
    size_t p=2u;
    uint16_t n,i;
    if(len<2u)return 0;
    n=(uint16_t)src[0]|((uint16_t)src[1]<<8);
    for(i=0u;i<n;++i){
        uint8_t row,x,count,c;
        uint16_t base;
        if(p+3u>len)return 0;
        row=src[p++];x=src[p++];count=src[p++];
        if(row>=TSP_ROWS||!count||(uint16_t)x+count>TSP_COLS)return 0;
        if(p+(size_t)count*2u>len)return 0;
        base=(uint16_t)row*TSP_COLS+x;
        for(c=0u;c<count;++c){
            map[base+c]=(uint16_t)src[p]|((uint16_t)src[p+1u]<<8);
            p+=2u;
        }
    }
    return p==len;
}
static void capture_tiles(FramePack *fp){
    uint16_t n=tsp_host_composite_frame_load_count(),i;
    const TSPHostTileLoad *loads=tsp_host_composite_frame_loads();
    size_t p=4u;
    fp->tile_loads=n;
    fp->tile_safe_preloads=0u;
    fp->tile[0]=(uint8_t)n;
    fp->tile[1]=(uint8_t)(n>>8);
    fp->tile[2]=0u;
    fp->tile[3]=0u;
    for(i=0u;i<n;++i){
        if(p+2u+TSP_HOST_TILE_BYTES>TILEPATCH_MAX)die("tilepatch overflow");
        fp->tile[p++]=(uint8_t)loads[i].slot;
        fp->tile[p++]=(uint8_t)(loads[i].slot>>8);
        memcpy(fp->tile+p,loads[i].bytes,TSP_HOST_TILE_BYTES);
        p+=TSP_HOST_TILE_BYTES;
    }
    fp->tile_len=(uint16_t)p;
}

static uint16_t frame_tile_loads(const FramePack *fp){
    return (uint16_t)fp->tile[0]|((uint16_t)fp->tile[1]<<8);
}

/* Same release/deadline model as polar_demo_patch_gen.c, but frame zero is
 * deliberately excluded: it is the canonical seam bootstrap. Every normal
 * runtime frame receives the smallest steady-state tile-upload budget that
 * can satisfy all slot-use constraints. */
static uint16_t schedule_bundle_tiles(FramePack frames[ROUTE_FRAMES],
                                      const uint16_t *maps){
    uint32_t job_count=0u,j=0u;
    TileJob *jobs;
    int16_t last_use[512];
    uint16_t t,i;
    uint16_t chosen=0u,budget,max_budget=48u;
    const char *max_env=getenv("ROOM_BUNDLE_SCHEDULER_MAX_UPLOADS");
    const char *atomic_env=getenv("ROOM_BUNDLE_ATOMIC_UPLOAD_CAP");
    uint8_t atomic_mode=(uint8_t)(atomic_env&&*atomic_env);

    if(max_env&&*max_env){
        char *end=(char *)0;
        long v=strtol(max_env,&end,10);
        if(!end||*end||v<1||v>512)
            die("ROOM_BUNDLE_SCHEDULER_MAX_UPLOADS must be 1..512");
        max_budget=(uint16_t)v;
    }

    for(t=1u;t<ROUTE_FRAMES;++t)job_count+=frame_tile_loads(&frames[t]);
    jobs=(TileJob *)malloc((job_count?job_count:1u)*sizeof(TileJob));
    if(!jobs)die("bundle tile scheduler allocation failed");
    for(i=0u;i<512u;++i)last_use[i]=-1;
    for(i=0u;i<TSP_MAP_CELLS;++i){
        uint16_t slot=maps[i]&TSP_TILE_ID_MASK;
        last_use[slot]=0;
    }

    for(t=1u;t<ROUTE_FRAMES;++t){
        const uint8_t *p=frames[t].tile+4u;
        uint16_t n=frame_tile_loads(&frames[t]),q;
        for(q=0u;q<n;++q){
            uint16_t slot=(uint16_t)p[0]|((uint16_t)p[1]<<8);
            p+=2u;
            jobs[j].release=(uint16_t)(last_use[slot]+1);
            jobs[j].deadline=t;
            jobs[j].slot=slot;
            jobs[j].assigned=0xffffu;
            memcpy(jobs[j].bytes,p,TSP_HOST_TILE_BYTES);
            p+=TSP_HOST_TILE_BYTES;
            ++j;
        }
        for(i=0u;i<TSP_MAP_CELLS;++i){
            uint16_t slot=maps[(size_t)t*TSP_MAP_CELLS+i]&TSP_TILE_ID_MASK;
            last_use[slot]=(int16_t)t;
        }
    }
    if(j!=job_count)die("bundle tile scheduler job count mismatch");

    for(budget=1u;budget<=max_budget&&!chosen;++budget){
        uint32_t done=0u;
        for(j=0u;j<job_count;++j)jobs[j].assigned=0xffffu;
        for(t=1u;t<ROUTE_FRAMES;++t){
            uint16_t k;
            for(k=0u;k<budget;++k){
                uint32_t best=UINT32_MAX,x;
                uint16_t best_deadline=0xffffu;
                for(x=0u;x<job_count;++x){
                    if(jobs[x].assigned==0xffffu &&
                       ((!atomic_mode&&jobs[x].release<=t) ||
                        (atomic_mode&&
                         (jobs[x].release<t ||
                          (jobs[x].release==t&&jobs[x].deadline==t)))) &&
                       jobs[x].deadline<best_deadline){
                        best=x;
                        best_deadline=jobs[x].deadline;
                    }
                }
                if(best==UINT32_MAX)break;
                jobs[best].assigned=t;
                ++done;
            }
            for(j=0u;j<job_count;++j){
                if(jobs[j].assigned==0xffffu&&jobs[j].deadline==t)break;
            }
            if(j<job_count)break;
        }
        if(done==job_count)chosen=budget;
    }
    if(!chosen)die("bundle tile scheduler exceeds configured upload search limit");

    for(t=1u;t<ROUTE_FRAMES;++t){
        uint8_t prev_slot[448];
        uint16_t n=0u,safe=0u;
        size_t p=4u;
        memset(prev_slot,0,sizeof(prev_slot));
        for(i=0u;i<TSP_MAP_CELLS;++i){
            uint16_t slot=maps[(size_t)(t-1u)*TSP_MAP_CELLS+i]&TSP_TILE_ID_MASK;
            if(slot<448u)prev_slot[slot]=1u;
        }
        for(j=0u;j<job_count;++j)if(jobs[j].assigned==t){
            ++n;
            if(jobs[j].slot<448u&&!prev_slot[jobs[j].slot])++safe;
        }
        frames[t].tile[0]=(uint8_t)n;
        frames[t].tile[1]=(uint8_t)(n>>8);
        frames[t].tile[2]=(uint8_t)safe;
        frames[t].tile[3]=(uint8_t)(safe>>8);
        frames[t].tile_loads=n;
        frames[t].tile_safe_preloads=safe;

        /* Safe-first ordering is runtime metadata, not a visual approximation.
         * A safe upload targets a slot the currently visible frame does not
         * reference, so it may be staged a refresh early without damaging the
         * old complete picture. */
        {
            uint8_t pass;
            for(pass=0u;pass<2u;++pass)
                for(j=0u;j<job_count;++j)if(jobs[j].assigned==t){
                    uint8_t is_safe=(uint8_t)(jobs[j].slot<448u&&!prev_slot[jobs[j].slot]);
                    if((pass==0u&&!is_safe)||(pass==1u&&is_safe))continue;
                    if(p+2u+TSP_HOST_TILE_BYTES>TILEPATCH_MAX)
                        die("scheduled bundle tilepatch overflow");
                    frames[t].tile[p++]=(uint8_t)jobs[j].slot;
                    frames[t].tile[p++]=(uint8_t)(jobs[j].slot>>8);
                    memcpy(frames[t].tile+p,jobs[j].bytes,TSP_HOST_TILE_BYTES);
                    p+=TSP_HOST_TILE_BYTES;
                }
        }
        frames[t].tile_len=(uint16_t)p;
    }

    /* Optional proof gate for the atomic runtime.  The final publication
     * refresh may carry at most cap uploads; every excess upload must therefore
     * come from the safe prefix that can be staged while the old frame remains
     * visible. */
    {
        const char *cap_env=atomic_env;
        if(cap_env&&*cap_env){
            long cap=strtol(cap_env,(char **)0,10);
            if(cap<1||cap>512)die("ROOM_BUNDLE_ATOMIC_UPLOAD_CAP must be 1..512");
            {
                uint8_t bad=0u;
                for(t=1u;t<ROUTE_FRAMES;++t)
                    if(frames[t].tile_loads>frames[t].tile_safe_preloads+(uint16_t)cap){
                        fprintf(stderr,
                                "ATOMIC_BLOCK frame=%u loads=%u safe=%u unsafe=%u cap=%ld excess_unsafe=%u\n",
                                (unsigned)t,
                                (unsigned)frames[t].tile_loads,
                                (unsigned)frames[t].tile_safe_preloads,
                                (unsigned)(frames[t].tile_loads-frames[t].tile_safe_preloads),
                                cap,
                                (unsigned)(frames[t].tile_loads-frames[t].tile_safe_preloads-(uint16_t)cap));
                        bad=1u;
                    }
                if(bad)die("bundle frame cannot be atomically staged within upload cap");
            }
        }
    }

    free(jobs);
    return chosen;
}

static uint64_t fnv64(const void *data,size_t n){
    const uint8_t *p=(const uint8_t *)data;
    uint64_t h=UINT64_C(1469598103934665603);
    size_t i;
    for(i=0u;i<n;++i){h^=p[i];h*=UINT64_C(1099511628211);}
    return h;
}

static void write_u16(FILE *f,uint16_t v){fputc((int)(v&255u),f);fputc((int)(v>>8),f);}
static void write_u32(FILE *f,uint32_t v){write_u16(f,(uint16_t)v);write_u16(f,(uint16_t)(v>>16));}

static void emit_route(FILE *pack,FILE *manifest,uint8_t bundle,
                       uint8_t entry_portal,uint8_t exit_portal,
                       FramePack frames[ROUTE_FRAMES],
                       BundleStats *stats){
    uint16_t i;
    fprintf(manifest,
            "bundle=%u route=%u->%u frames=%u patch_bytes=%lu tile_bytes=%lu tile_loads=%lu raw_peak_tile_loads=%u scheduled_peak=%u scheduled_budget=%u atomic_unsafe_peak=%u changed_words=%u\n",
            (unsigned)bundle,(unsigned)entry_portal,(unsigned)exit_portal,
            (unsigned)ROUTE_FRAMES,
            (unsigned long)stats->patch_bytes,(unsigned long)stats->tile_bytes,
            (unsigned long)stats->tile_loads,
            (unsigned)stats->raw_peak_tile_loads,
            (unsigned)stats->peak_tile_loads,
            (unsigned)stats->scheduled_budget,
            (unsigned)stats->atomic_unsafe_peak,
            (unsigned)stats->changed_words);
    printf("ROOM_BUNDLE_STATS bundle=%u route=%u->%u frames=%u patch_bytes=%lu tile_bytes=%lu tile_loads=%lu raw_peak=%u scheduled_peak=%u scheduled_budget=%u atomic_unsafe_peak=%u changed_words=%u\n",
           (unsigned)bundle,(unsigned)entry_portal,(unsigned)exit_portal,
           (unsigned)ROUTE_FRAMES,
           (unsigned long)stats->patch_bytes,(unsigned long)stats->tile_bytes,
           (unsigned long)stats->tile_loads,
           (unsigned)stats->raw_peak_tile_loads,
           (unsigned)stats->peak_tile_loads,
           (unsigned)stats->scheduled_budget,
           (unsigned)stats->atomic_unsafe_peak,
           (unsigned)stats->changed_words);

    fputc((int)entry_portal,pack);
    fputc((int)exit_portal,pack);
    write_u16(pack,ROUTE_FRAMES);
    write_u32(pack,stats->patch_bytes);
    write_u32(pack,stats->tile_bytes);
    for(i=0u;i<ROUTE_FRAMES;++i){
        write_u16(pack,frames[i].patch_len);
        write_u16(pack,frames[i].tile_len);
        fwrite(frames[i].patch,1,frames[i].patch_len,pack);
        fwrite(frames[i].tile,1,frames[i].tile_len,pack);
    }
}

#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
static void train_doomguy_codec(World *w){
#if ROOM_BUNDLE_DOOMGUY_CODEC_PATTERNS > 0
    uint16_t dummy[TSP_MAP_CELLS],a;
    uint8_t band;
    const double cx=78.0,cy=24.0;
    tsp_host_composite_set_scene(&w->scene);
    tsp_host_composite_codec_train_begin(ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,
        (uint8_t)ROOM_BUNDLE_DOOMGUY_CODEC_PATTERNS);

    /*
     * Train on object-relative appearance rather than on room traversal.
     *
     * The old dictionary saw two authored 192-frame portal routes. That gave
     * plenty of samples but heavily overrepresented a couple of camera arcs.
     * Keep essentially the same host workload while covering the full orbit at
     * three inspection distances. The world-space light never moves, so these
     * samples retain exactly the same lighting relationship as the playable
     * chamber; only the camera-to-object relation changes.
     */
    for(band=0u;band<(uint8_t)ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_BANDS;++band){
#if ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
        /* Anchored to the same min-distance floor the playable grid and the
         * showcase route already enforce, rather than a fixed 26 units: a
         * bigger statue needs the camera pulled back further before any
         * background cell is fully enclosed by its silhouette at all. */
        double radius=(double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE+6.0*(double)band;
#else
        double radius=26.0+6.0*(double)band;
#endif
        tsp_host_composite_reset_cache();
        for(a=0u;a<(uint16_t)ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_ANGLES;++a){
            double theta=(2.0*PI*(double)a)/
                         (double)ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_ANGLES;
            Pose p;
            p.x=cx+radius*cos(theta);
            p.y=cy+radius*sin(theta);
            p.z=15.0;
            p.yaw=yaw_from_vec(cx-p.x,cy-p.y);
            render_pose(w,&p,dummy);
            if(getenv("ROOM_BUNDLE_CODEC_TRAIN_DEBUG")&&(a%16u)==0u)
                fprintf(stderr,
                        "codec_train_debug band=%u a=%u pose=(%.2f,%.2f,%.2f) "
                        "owner_px=%u lit_px=%u\n",
                        (unsigned)band,(unsigned)a,p.x,p.y,p.z,
                        (unsigned)tsp_host_composite_owner_pixel_count(ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER),
                        (unsigned)tsp_host_composite_lit_owner_pixel_count(ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER));
        }
    }
    tsp_host_composite_codec_train_commit();
    printf("DOOM_CODEC_TRAIN patterns=%u bands=%u angles=%u samples=%lu\n",
           (unsigned)tsp_host_composite_codec_pattern_count(),
           (unsigned)ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_BANDS,
           (unsigned)ROOM_BUNDLE_DOOMGUY_CODEC_TRAIN_ANGLES,
           (unsigned long)tsp_host_composite_codec_sample_count());
#endif
}
#endif

static void bake_route(const char *outdir,FILE *pack,FILE *manifest,
                       uint8_t bundle,World *w,
                       uint8_t entry_portal,uint8_t exit_portal,
                       uint16_t canonical[TSP_MAP_CELLS],
                       uint64_t *canonical_hash,uint8_t *canonical_ready){
    char path[512];
    FramePack *frames=(FramePack *)calloc(ROUTE_FRAMES,sizeof(FramePack));
    uint16_t *maps=(uint16_t *)malloc((size_t)ROUTE_FRAMES*TSP_MAP_CELLS*sizeof(uint16_t));
    uint16_t prev[TSP_MAP_CELLS],cur[TSP_MAP_CELLS],replay[TSP_MAP_CELLS];
    BundleStats stats={0};
    uint16_t f;
    if(!frames||!maps)die("bundle route allocation failed");

    tsp_host_composite_set_scene(&w->scene);
    tsp_host_composite_reset_cache();
#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
    if(bundle==11u)tsp_host_composite_codec_begin_route();
#endif

    for(f=0u;f<ROUTE_FRAMES;++f){
        Pose p=route_pose_portals(f,bundle,entry_portal,exit_portal);

        /* Both route directions terminate inside the canonical hidden leg. */
        if(f==176u)tsp_host_composite_reset_cache();

        render_pose(w,&p,cur);
        capture_tiles(&frames[f]);
        memcpy(maps+(size_t)f*TSP_MAP_CELLS,cur,sizeof(cur));

        if(f==0u){
            memcpy(prev,cur,sizeof(prev));
            memcpy(replay,cur,sizeof(replay));
            frames[f].patch_len=(uint16_t)build_patch(cur,cur,frames[f].patch,
                                                      &frames[f].changed,&frames[f].runs);
            if(!*canonical_ready){
                memcpy(canonical,cur,sizeof(cur));
                *canonical_hash=fnv64(canonical,sizeof(cur));
                *canonical_ready=1u;
            }else if(memcmp(canonical,cur,sizeof(cur))!=0){
                die("route initial seam name table != canonical seam");
            }
        }else{
            frames[f].patch_len=(uint16_t)build_patch(prev,cur,frames[f].patch,
                                                      &frames[f].changed,&frames[f].runs);
            memcpy(replay,prev,sizeof(replay));
            if(!apply_patch(replay,frames[f].patch,frames[f].patch_len)||
               memcmp(replay,cur,sizeof(cur))!=0)
                die("bundle route patch replay != oracle");
            memcpy(prev,cur,sizeof(prev));
        }

        stats.patch_bytes+=frames[f].patch_len;
        stats.tile_bytes+=frames[f].tile_len;
        stats.tile_loads+=frames[f].tile_loads;
        stats.changed_words=(uint16_t)(stats.changed_words+frames[f].changed);
        if(frames[f].tile_loads>stats.raw_peak_tile_loads)
            stats.raw_peak_tile_loads=frames[f].tile_loads;

        if(f==0u||f==64u||f==80u||f==96u||f==112u||f==176u||f==191u){
            snprintf(path,sizeof(path),"%s/bundle%u_route%u%u_frame%u.ppm",
                     outdir,(unsigned)bundle,(unsigned)entry_portal,
                     (unsigned)exit_portal,(unsigned)f);
            if(!tsp_host_composite_write_ppm(path))die("route screenshot write failed");
        }

        /* Review mode emits complete frame sequences for the two geometry
         * stress rooms. CI turns these into downloadable MP4 + PNG proof
         * artifacts without changing the normal room-bundle bake output. */
        if(getenv("ROOM_BUNDLE_CAPTURE_REVIEW") &&
           entry_portal==0u&&exit_portal==1u&&
           (bundle==4u||bundle==7u||bundle==8u||bundle==9u||bundle==10u||bundle==11u||bundle==12u)){
            const char *tag=bundle==4u?"gallery-window":
                            (bundle==7u?"solid-pillars":
                            (bundle==8u?"statue-showcase":
                            (bundle==9u?"curved-showcase":
                            (bundle==10u?"prop-showcase":
                            (bundle==11u?"doomguy-proxy":"bonsai-giant")))));
            snprintf(path,sizeof(path),"%s/review-%s-%03u.ppm",
                     outdir,tag,(unsigned)f);
            if(!tsp_host_composite_write_ppm(path))
                die("review frame write failed");
        }
    }

    if(memcmp(prev,canonical,sizeof(prev))!=0)
        die("route terminal seam name table != canonical seam");

    /* Dedicated visual microscope for the new solid window. This is outside
     * the serialized route and therefore cannot affect runtime bundle data. */
    if(getenv("ROOM_BUNDLE_CAPTURE_REVIEW") &&
       bundle==4u&&entry_portal==0u&&exit_portal==1u){
        uint16_t rf;
        for(rf=0u;rf<96u;++rf){
            Pose rp=window_detail_pose(rf);
            render_pose(w,&rp,cur);
            snprintf(path,sizeof(path),"%s/review-window-detail-%03u.ppm",
                     outdir,(unsigned)rf);
            if(!tsp_host_composite_write_ppm(path))
                die("window detail review frame write failed");
        }
    }

    if(getenv("ROOM_BUNDLE_CAPTURE_REVIEW") &&
       entry_portal==0u&&exit_portal==1u&&bundle>=8u&&bundle<=12u){
        uint16_t rf;
        const char *tag=bundle==8u?"statue-detail":
                        (bundle==9u?"curved-detail":
                        (bundle==10u?"prop-detail":
                        (bundle==11u?"doomguy-detail":"bonsai-detail")));
        for(rf=0u;rf<120u;++rf){
            Pose rp=bundle==12u?bonsai_detail_pose(rf):showcase_detail_pose(bundle,rf);
            render_pose(w,&rp,cur);
            snprintf(path,sizeof(path),"%s/review-%s-%03u.ppm",
                     outdir,tag,(unsigned)rf);
            if(!tsp_host_composite_write_ppm(path))
                die("showcase detail review frame write failed");
            /* Optional owner-masked companion frame for shade diagnostics. */
            if(getenv("ROOM_BUNDLE_CAPTURE_OWNER")){
                uint8_t sid=(uint8_t)(0x80u+
                    (uint8_t)atoi(getenv("ROOM_BUNDLE_CAPTURE_OWNER")));
                snprintf(path,sizeof(path),"%s/owner-%s-%03u.ppm",
                         outdir,tag,(unsigned)rf);
                if(!tsp_host_composite_write_owner_ppm(path,sid))
                    die("owner-masked review frame write failed");
                snprintf(path,sizeof(path),"%s/recess-%s-%03u.ppm",
                         outdir,tag,(unsigned)rf);
                if(!tsp_host_composite_write_recess_ppm(path,sid))
                    die("recess diagnostic frame write failed");
                /* Which pixels belong to the hero. The full-scene review frame
                 * above is written through one preview ramp, so hero and wall
                 * pixels carrying the same brightness semantic are
                 * indistinguishable in it. On hardware they are not the same
                 * pixel at all -- the hero is sprites and reads the SPRITE
                 * palette while the room is background tiles reading the BG
                 * palettes -- so recolouring the two independently needs this
                 * mask, and gets two full 16-entry palettes for free. */
                snprintf(path,sizeof(path),"%s/mask-%s-%03u.pgm",
                         outdir,tag,(unsigned)rf);
                if(!tsp_host_composite_write_owner_mask_pgm(path,sid))
                    die("owner mask frame write failed");
                /* Material family plane. Written as family+1 so 0 means "not
                 * the hero", which makes it usable as a mask on its own. */
                snprintf(path,sizeof(path),"%s/family-%s-%03u.pgm",
                         outdir,tag,(unsigned)rf);
                if(!tsp_host_composite_write_owner_family_pgm(path,sid))
                    die("owner family frame write failed");
            }
        }
    }

    stats.scheduled_budget=schedule_bundle_tiles(frames,maps);
    stats.tile_bytes=0u;
    stats.tile_loads=0u;
    stats.peak_tile_loads=0u;
    for(f=0u;f<ROUTE_FRAMES;++f){
        uint16_t unsafe=(uint16_t)(frames[f].tile_loads-frames[f].tile_safe_preloads);
        stats.tile_bytes+=frames[f].tile_len;
        stats.tile_loads+=frames[f].tile_loads;
        if(frames[f].tile_loads>stats.peak_tile_loads)
            stats.peak_tile_loads=frames[f].tile_loads;
        if(unsafe>stats.atomic_unsafe_peak)stats.atomic_unsafe_peak=unsafe;
    }

    fprintf(manifest,
            "bundle=%u route=%u->%u canonical_begin=PASS canonical_end=PASS terminal_hash=%016llX\n",
            (unsigned)bundle,(unsigned)entry_portal,(unsigned)exit_portal,
            (unsigned long long)fnv64(prev,sizeof(prev)));
    emit_route(pack,manifest,bundle,entry_portal,exit_portal,frames,&stats);
    free(maps);
    free(frames);
}

#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
/*
 * Random-access playable hero chamber.
 *
 * Unlike the route pack, every pose is self-contained: before baking each pose
 * the dynamic cache is reset, so ordinary patterns deterministically occupy
 * slots 3..N while the eight hero-dictionary patterns remain pinned at the top
 * of VRAM. Runtime may therefore relocate the ordinary contiguous block into
 * either of two disjoint VRAM pools and alternate pools on every movement.
 * The next camera image is uploaded entirely into slots the current image does
 * not reference, then its name table is published atomically.
 *
 * Grid centre is Doomguy (78,24). An even 8x8 grid deliberately puts the hero
 * between cells rather than on one; the existing 22-unit radius removes the
 * inner positions. A second picture-quality pass removes any near-quarter
 * point whose nearest aimed view clips the asymmetric figure. Every surviving
 * position receives sixteen independently addressable yaw states.
 */
#ifndef DOOM_PLAY_GRID_W
#define DOOM_PLAY_GRID_W 8u
#endif
#ifndef DOOM_PLAY_GRID_H
#define DOOM_PLAY_GRID_H 8u
#endif
#define DOOM_PLAY_YAWS 16u
#define DOOM_PLAY_STEP 8
#ifndef DOOM_PLAY_ORIGIN_X
#define DOOM_PLAY_ORIGIN_X 50
#endif
#ifndef DOOM_PLAY_ORIGIN_Y
#define DOOM_PLAY_ORIGIN_Y (-4)
#endif
#define DOOM_PLAY_POOL_A_BASE 3u
#define DOOM_PLAY_POOL_SIZE 180u
#define DOOM_PLAY_POOL_B_BASE (DOOM_PLAY_POOL_A_BASE+DOOM_PLAY_POOL_SIZE)
/* Tile patterns stop at 0x3000. The two 2 KiB regions above that are complete
 * name tables; runtime fills the invisible one and flips VDP R2 atomically. */
#define DOOM_PLAY_DICT_TOP 384u
#define DOOM_PLAY_PLAYER_RADIUS 2.0

static double point_segment_distance_sq(double px,double py,const Seg *s){
    double dx=s->b.x-s->a.x,dy=s->b.y-s->a.y;
    double len2=dx*dx+dy*dy,t;
    if(len2<=1e-12){dx=px-s->a.x;dy=py-s->a.y;return dx*dx+dy*dy;}
    t=((px-s->a.x)*dx+(py-s->a.y)*dy)/len2;
    if(t<0.0)t=0.0;else if(t>1.0)t=1.0;
    dx=px-(s->a.x+t*dx);dy=py-(s->a.y+t*dy);
    return dx*dx+dy*dy;
}

static uint8_t doom_play_position_walkable(const World *w,double x,double y){
    uint8_t i,inside=0u;
    double r=DOOM_PLAY_PLAYER_RADIUS;
    for(i=0u;i<w->scene_rect_count;++i){
        const TSPHostSceneRect *q=&w->scene_rects[i];
        if(x>=(double)q->x0+r&&x<=(double)q->x1-r&&
           y>=(double)q->y0+r&&y<=(double)q->y1-r){inside=1u;break;}
    }
    if(!inside)return 0u;
    for(i=0u;i<w->count;++i)
        if(point_segment_distance_sq(x,y,&w->seg[i])<r*r)return 0u;
    return 1u;
}

static uint8_t doom_play_position_valid(const World *w,uint8_t ix,uint8_t iy){
    double x=(double)(DOOM_PLAY_ORIGIN_X+(int)ix*DOOM_PLAY_STEP);
    double y=(double)(DOOM_PLAY_ORIGIN_Y+(int)iy*DOOM_PLAY_STEP);
    double dx=x-78.0,dy=y-24.0;
    return (uint8_t)(doom_play_position_walkable(w,x,y)&&dx*dx+dy*dy >=
                     (double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE*
                     (double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE);
}

static uint8_t doom_play_target_yaw(double x,double y){
    int target=(int)lround(atan2(24.0-y,78.0-x)*
                           (double)DOOM_PLAY_YAWS/(2.0*PI));
    return (uint8_t)(target&(DOOM_PLAY_YAWS-1u));
}

static uint8_t doom_play_position_framed(World *w,uint8_t ix,uint8_t iy){
    Pose p;
    uint16_t dummy[TSP_MAP_CELLS],pixels;
    uint8_t x0=0u,y0=0u,x1=0u,y1=0u;
    p.x=(double)(DOOM_PLAY_ORIGIN_X+(int)ix*DOOM_PLAY_STEP);
    p.y=(double)(DOOM_PLAY_ORIGIN_Y+(int)iy*DOOM_PLAY_STEP);
    p.z=16.0;
    p.yaw=(uint8_t)(doom_play_target_yaw(p.x,p.y)*16u);
    tsp_host_composite_reset_cache();
    tsp_host_composite_codec_begin_route();
    render_pose(w,&p,dummy);
    pixels=tsp_host_composite_owner_bounds(
        ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,&x0,&y0,&x1,&y1);
    if(!pixels||x0==0u||y0==0u||x1==159u||y1==143u){
        fprintf(stderr,
                "quality envelope excludes grid=(%u,%u) world=(%.0f,%.0f) "
                "yaw=%u bounds=(%u,%u)-(%u,%u) pixels=%u distance=%.3f\n",
                (unsigned)ix,(unsigned)iy,p.x,p.y,
                (unsigned)(p.yaw/16u),(unsigned)x0,(unsigned)y0,
                (unsigned)x1,(unsigned)y1,(unsigned)pixels,
                hypot(p.x-78.0,p.y-24.0));
        return 0u;
    }
    return 1u;
}

static uint8_t doom_play_grid_connected(const uint8_t *lut,uint8_t count){
    uint8_t queue[DOOM_PLAY_GRID_W*DOOM_PLAY_GRID_H];
    uint8_t seen[DOOM_PLAY_GRID_W*DOOM_PLAY_GRID_H];
    uint8_t head=0u,tail=0u,visited=0u,i;
    static const int8_t dx[8]={-1,0,1,-1,1,-1,0,1};
    static const int8_t dy[8]={-1,-1,-1,0,0,1,1,1};
    memset(seen,0,sizeof(seen));
    for(i=0u;i<DOOM_PLAY_GRID_W*DOOM_PLAY_GRID_H;++i)if(lut[i]!=0xffu){
        queue[tail++]=i;seen[i]=1u;break;
    }
    while(head<tail){
        uint8_t q=queue[head++],x=(uint8_t)(q%DOOM_PLAY_GRID_W);
        uint8_t y=(uint8_t)(q/DOOM_PLAY_GRID_W),d;
        ++visited;
        for(d=0u;d<8u;++d){
            int nx=(int)x+dx[d],ny=(int)y+dy[d];
            uint8_t ni;
            if(nx<0||ny<0||nx>=(int)DOOM_PLAY_GRID_W||
               ny>=(int)DOOM_PLAY_GRID_H)continue;
            ni=(uint8_t)((uint8_t)ny*DOOM_PLAY_GRID_W+(uint8_t)nx);
            if(!seen[ni]&&lut[ni]!=0xffu){seen[ni]=1u;queue[tail++]=ni;}
        }
    }
    return (uint8_t)(visited==count);
}

/*
 * Palette-feasibility probe over the playable lattice.
 *
 * Same camera states the playable bake uses -- an 8x8 grid of positions
 * filtered for clearance and framing, 16 yaws each -- but instead of writing
 * a pack it asks, per 8x8 cell, how many distinct palette entries that cell
 * would need if the statue carried its own materials. The VDP chooses a
 * palette per cell, so a cell needing more than 16 distinct entries cannot be
 * drawn at all; the host preview picks per pixel and cannot see this.
 */
/*
 * Orbit variant: the camera rides a circle around the statue at one fixed
 * radius, always aimed inward -- "free rotate about" rather than free walk.
 * Distance is no longer a degree of freedom, so this is the cheapest viewing
 * model that still shows every side.
 */
/*
 * Fixed camera, turning statue.
 *
 * The camera never moves, so the room is one static picture and only the
 * statue and the floor its shadow falls on change from angle to angle. Each
 * angle re-makes the world with the statue turned in place, so the light stays
 * fixed in the room and the shadow swings round the base the way it would on
 * a real turntable.
 *
 * Writes, per angle, the frame as per-pixel abstract colour ids (the same
 * alphabet the palette probe and doomguy-bg-palettes.json use) plus a PPM
 * preview. tools/turntable/pack_turntable.py turns those into a ROM pack.
 *
 *   ROOM_BUNDLE_TURNTABLE=<angles>        default 64
 *   ROOM_BUNDLE_TURNTABLE_CAM=x,y,z,yaw   camera, yaw in 0..255 units
 */
static void bake_doomguy_turntable(const char *outdir){
    const char *ae=getenv("ROOM_BUNDLE_TURNTABLE");
    const char *ce=getenv("ROOM_BUNDLE_TURNTABLE_CAM");
    unsigned angles=ae?(unsigned)atoi(ae):64u;
    double cx=78.0-30.0,cy=24.0,cz=13.0;int cyaw=-1;
    unsigned a,shard_k=0u,shard_n=1u;
    uint16_t map[TSP_MAP_CELLS];
    if(!angles||angles>1000u)die("ROOM_BUNDLE_TURNTABLE must be 1..1000");
    if(ce&&sscanf(ce,"%lf,%lf,%lf,%d",&cx,&cy,&cz,&cyaw)<3)
        die("ROOM_BUNDLE_TURNTABLE_CAM wants x,y,z[,yaw]");
    if(cyaw<0)
        cyaw=(int)lround(atan2(24.0-cy,78.0-cx)*256.0/(2.0*PI))&255;
    /* ROOM_BUNDLE_TURNTABLE_SHARD=k/n bakes angles k, k+n, k+2n, ... so a
     * long bake can run as n processes writing into one directory. */
    {   const char *sh=getenv("ROOM_BUNDLE_TURNTABLE_SHARD");
        if(sh&&(sscanf(sh,"%u/%u",&shard_k,&shard_n)!=2||!shard_n||shard_k>=shard_n))
            die("ROOM_BUNDLE_TURNTABLE_SHARD wants k/n with k < n");
    }
    for(a=shard_k;a<angles;a+=shard_n){
        World w;Pose p;char q[512];
        uint8_t x0=0u,y0=0u,x1=0u,y1=0u;uint16_t px;
        g_doomguy_yaw_deg=360.0*(double)a/(double)angles;
        /* Same-sized scene rebuilt at the same address: without this the
         * statue keeps the first angle's per-vertex light and AO. */
        rmb_invalidate_static_lighting();
        make_world(11u,&w);
        tsp_host_composite_codec_disable();
        tsp_host_composite_set_scene(&w.scene);
        p.x=cx;p.y=cy;p.z=cz;p.yaw=(uint8_t)cyaw;
        tsp_host_composite_reset_cache();
        rmb_capture_begin();
        render_pose(&w,&p,map);
        snprintf(q,sizeof(q),"%s/tt-%03u.cap",outdir,a);
        if(!rmb_capture_write(q))die("turntable capture dump failed");
        snprintf(q,sizeof(q),"%s/tt-%03u.fcov",outdir,a);
        if(!tsp_host_composite_write_floor_cov(q))die("turntable floor dump failed");
        px=tsp_host_composite_owner_bounds(
               ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,&x0,&y0,&x1,&y1);
        snprintf(q,sizeof(q),"%s/tt-%03u.ids",outdir,a);
        if(!tsp_host_composite_write_colour_ids(q,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
            die("turntable id dump failed");
        snprintf(q,sizeof(q),"%s/tt-%03u.ppm",outdir,a);
        (void)tsp_host_composite_write_ppm(q);
        printf("TURNTABLE angle=%u yaw_deg=%.2f px=%u bounds=(%u,%u)-(%u,%u)\n",
               a,g_doomguy_yaw_deg,(unsigned)px,(unsigned)x0,(unsigned)y0,
               (unsigned)x1,(unsigned)y1);
        fflush(stdout);
    }
    printf("TURNTABLE_DONE angles=%u cam=%.2f,%.2f,%.2f,%d\n",
           angles,cx,cy,cz,cyaw);
    g_doomguy_yaw_deg=0.0;
}

/*
 * Free-roam panoramas (ROOM_BUNDLE_PANORAMA=<positions file>): the statue
 * stands still and, for each camera position on the floor, the bake writes a
 * 360-degree cylindrical panorama 512 pixels round, so turning the camera on
 * the Game Gear is a horizontal scroll of one pixel per 1/512 turn.
 *
 * Each panorama is stitched from 32 planar renders, yaw 8k (k = 0..31, 11.25
 * degrees apart), keeping each render's central 16 columns (72..87), at a
 * focal length of 512 / 2 pi (81.49 px, 1.9% over the usual 80) so that one
 * column is one 1/512 turn. Within +-8 px of the centre a planar column is
 * within 0.02 px of the cylinder. Files, per position NNNNN, each 32 slices
 * of 144 rows x 16 columns in slice order (tools/freeroam/pano_stitch.py puts
 * them in panorama order): pano-NNNNN.cap, .fcov, .ids.
 *
 *   positions file: one "id x y" per line; eye height
 *   ROOM_BUNDLE_PANORAMA_Z (default 11).
 */
static void bake_doomguy_panoramas(const char *outdir){
    const char *pf=getenv("ROOM_BUNDLE_PANORAMA");
    const char *ze=getenv("ROOM_BUNDLE_PANORAMA_Z");
    double z=ze?atof(ze):11.0;
    FILE *in=fopen(pf,"r");
    World w;
    unsigned id,count=0u;
    double x,y;
    uint16_t map[TSP_MAP_CELLS];
    if(!in)die("ROOM_BUNDLE_PANORAMA: cannot open positions file");
    g_view_focal=512.0/(2.0*PI);
    g_doomguy_yaw_deg=0.0;
    rmb_invalidate_static_lighting();
    make_world(11u,&w);
    tsp_host_composite_codec_disable();
    tsp_host_composite_set_scene(&w.scene);
    while(fscanf(in,"%u %lf %lf",&id,&x,&y)==3){
        unsigned k;
        char q[512];
        for(k=0u;k<32u;++k){
            Pose p;
            p.x=x;p.y=y;p.z=z;p.yaw=(uint8_t)(k*8u);
            tsp_host_composite_reset_cache();
            rmb_capture_begin();
            render_pose(&w,&p,map);
            g_crop_x0=72;g_crop_w=16;g_crop_append=k>0u;
            snprintf(q,sizeof(q),"%s/pano-%05u.cap",outdir,id);
            if(!rmb_capture_write(q))die("panorama capture dump failed");
            snprintf(q,sizeof(q),"%s/pano-%05u.fcov",outdir,id);
            if(!tsp_host_composite_write_floor_cov(q))die("panorama floor dump failed");
            snprintf(q,sizeof(q),"%s/pano-%05u.ids",outdir,id);
            if(!tsp_host_composite_write_colour_ids(q,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
                die("panorama id dump failed");
            g_crop_x0=0;g_crop_w=160;g_crop_append=0;
        }
        printf("PANORAMA id=%u pos=%.3f,%.3f,%.2f\n",id,x,y,z);
        fflush(stdout);
        ++count;
    }
    fclose(in);
    printf("PANORAMA_DONE count=%u\n",count);
    g_view_focal=80.0;
}

/*
 * Free-roam perspective views (ROOM_BUNDLE_VIEWS=<poses file>): one ordinary
 * planar 160 x 144 render per pose, focal ROOM_BUNDLE_VIEWS_FOCAL (default
 * 80, i.e. 90 degrees across). Poses file: "id x y yaw" per line, yaw in
 * 0..255 units; eye height ROOM_BUNDLE_PANORAMA_Z (default 11). Writes
 * view-NNNNN.cap / .fcov / .ids, the turntable layouts at width 160.
 */
static void bake_doomguy_views(const char *outdir){
    const char *pf=getenv("ROOM_BUNDLE_VIEWS");
    const char *ze=getenv("ROOM_BUNDLE_PANORAMA_Z");
    const char *fe=getenv("ROOM_BUNDLE_VIEWS_FOCAL");
    const int stream=getenv("ROOM_BUNDLE_VIEWS_STREAM")!=NULL;
    double z=ze?atof(ze):11.0;
    FILE *in=fopen(pf,"r");
    World w;
    unsigned id,yaw,count=0u;
    double x,y;
    uint16_t map[TSP_MAP_CELLS];
    if(!in)die("ROOM_BUNDLE_VIEWS: cannot open poses file");
    g_view_focal=fe?atof(fe):80.0;
    g_doomguy_yaw_deg=0.0;
    rmb_invalidate_static_lighting();
    make_world(11u,&w);
    tsp_host_composite_codec_disable();
    tsp_host_composite_set_scene(&w.scene);
    while(fscanf(in,"%u %lf %lf %u",&id,&x,&y,&yaw)==4){
        Pose p;
        char q[512];
        p.x=x;p.y=y;p.z=z;p.yaw=(uint8_t)yaw;
        tsp_host_composite_reset_cache();
        rmb_capture_begin();
        render_pose(&w,&p,map);
        g_crop_x0=0;g_crop_w=160;g_crop_append=(uint8_t)stream;  /* no truncation */
        /* ROOM_BUNDLE_VIEWS_STREAM: every view's capture, floor coverage and
         * colour ids go to stdout back to back, in pose order, for a reader
         * that shades them in memory (tools/freeroam/stream_bake.py). */
        if(stream)snprintf(q,sizeof(q),"/dev/stdout");
        else snprintf(q,sizeof(q),"%s/view-%07u.cap",outdir,id);
        if(!rmb_capture_write(q))die("view capture dump failed");
        if(!stream)snprintf(q,sizeof(q),"%s/view-%07u.fcov",outdir,id);
        if(!tsp_host_composite_write_floor_cov(q))die("view floor dump failed");
        if(!stream)snprintf(q,sizeof(q),"%s/view-%07u.ids",outdir,id);
        if(!tsp_host_composite_write_colour_ids(q,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
            die("view id dump failed");
        ++count;
    }
    fclose(in);
    if(!stream)printf("VIEWS_DONE count=%u\n",count);
    else fprintf(stderr,"VIEWS_DONE count=%u\n",count);
    g_view_focal=80.0;
}

static void probe_doomguy_orbit(double radius,uint8_t angles,uint8_t families,
                                const char *dump,double eye_z){
    World w;
    uint8_t a;uint8_t dumped=0u;(void)dumped;
    uint16_t map[TSP_MAP_CELLS];
    make_world(11u,&w);
    tsp_host_composite_codec_disable();
    tsp_host_composite_set_scene(&w.scene);
    {   const char *sh=getenv("ROOM_BUNDLE_PALETTE_PROBE_SHADES");
        if(sh)tsp_host_composite_palette_probe_set_shades((uint8_t)atoi(sh)); }
    tsp_host_composite_palette_probe_begin(
        ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,families);
    for(a=0u;a<angles;++a){
        Pose p;
        double th=(double)a*(2.0*3.14159265358979323846/(double)angles);
        uint8_t x0=0u,y0=0u,x1=0u,y1=0u;
        uint16_t px;
        p.x=78.0+radius*cos(th);
        p.y=24.0+radius*sin(th);
        /* Eye height IS the aim point: the renderer has no pitch, so whatever
         * world Z the camera sits at is what lands on the screen's centre
         * line. Putting it at the figure's hips is what keeps the statue
         * centred instead of sliding up the frame as it gets closer.
         *
         * Yaw is computed at full 8-bit resolution rather than through
         * doom_play_target_yaw(), which quantises to the walkable build's 16
         * facings (and returns 0..15, needing a x16 to become a yaw). For a
         * pure orbit there is no reason to snap: a 22.5 degree aim error is
         * what makes the subject drift across the frame between steps. */
        p.z=eye_z;
        p.yaw=(uint8_t)(((int)lround(atan2(24.0-p.y,78.0-p.x)*256.0/(2.0*PI)))&255);
        tsp_host_composite_reset_cache();
        render_pose(&w,&p,map);
        px=tsp_host_composite_owner_bounds(
               ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,&x0,&y0,&x1,&y1);
        printf("ORBIT angle=%u radius=%.1f eye=%.1f px=%u bounds=(%u,%u)-(%u,%u)"
               " top_clip=%u side_clip=%u\n",
               (unsigned)a,radius,eye_z,(unsigned)px,
               (unsigned)x0,(unsigned)y0,(unsigned)x1,(unsigned)y1,
               (unsigned)(px&&y0==0u),(unsigned)(px&&(x0==0u||x1==159u)));
        tsp_host_composite_palette_probe_frame();
        {   const char *fd=getenv("ROOM_BUNDLE_PALETTE_PROBE_FRAMES");
            if(fd){
                char q[512];
                snprintf(q,sizeof(q),"%s/orbit-%03u.ids",fd,(unsigned)a);
                if(!tsp_host_composite_write_colour_ids(
                       q,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
                    die("orbit frame dump failed");
            }
        }
        if(dump&&px){
            char q[512];
            snprintf(q,sizeof(q),"%s/orbit-%03u.ppm",dump,(unsigned)a);
            (void)tsp_host_composite_write_ppm(q);
            dumped=1u;
        }
    }
    printf("ORBIT_DONE radius=%.1f angles=%u\n",radius,(unsigned)angles);
    tsp_host_composite_palette_probe_report();
}

static void probe_doomguy_palette(void){
    World w;
    uint8_t lut[DOOM_PLAY_GRID_W*DOOM_PLAY_GRID_H];
    uint8_t pos_count=0u,ix,iy,yaw_i,families;
    uint16_t map[TSP_MAP_CELLS];
    uint8_t dumped=0u;
    const char *dump=getenv("ROOM_BUNDLE_PALETTE_PROBE_DUMP");
    const char *states=getenv("ROOM_BUNDLE_PALETTE_STATE_SETS");
    if(states&&!tsp_host_composite_palette_probe_open_states(states))
        die("palette state-set file could not be opened");
    const char *fam_env=getenv("ROOM_BUNDLE_PALETTE_PROBE");
    long want=fam_env?strtol(fam_env,(char **)0,10):3;

    if(want<0||want>3)die("ROOM_BUNDLE_PALETTE_PROBE must be 0..3");
    families=(uint8_t)want;

    make_world(11u,&w);
    tsp_host_composite_codec_disable();
    tsp_host_composite_set_scene(&w.scene);

    memset(lut,0xff,sizeof(lut));
    for(iy=0u;iy<DOOM_PLAY_GRID_H;++iy)for(ix=0u;ix<DOOM_PLAY_GRID_W;++ix)
        if(doom_play_position_valid(&w,ix,iy)&&
           doom_play_position_framed(&w,ix,iy))
            lut[(uint16_t)iy*DOOM_PLAY_GRID_W+ix]=pos_count++;
    if(!pos_count)die("probe found no valid lattice positions");

    {   const char *sh=getenv("ROOM_BUNDLE_PALETTE_PROBE_SHADES");
        if(sh)tsp_host_composite_palette_probe_set_shades((uint8_t)atoi(sh)); }
    tsp_host_composite_palette_probe_begin(
        ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,families);

    for(iy=0u;iy<DOOM_PLAY_GRID_H;++iy)for(ix=0u;ix<DOOM_PLAY_GRID_W;++ix){
        if(lut[(uint16_t)iy*DOOM_PLAY_GRID_W+ix]==0xffu)continue;
        for(yaw_i=0u;yaw_i<DOOM_PLAY_YAWS;++yaw_i){
            Pose p;
            p.x=(double)(DOOM_PLAY_ORIGIN_X+(int)ix*DOOM_PLAY_STEP);
            p.y=(double)(DOOM_PLAY_ORIGIN_Y+(int)iy*DOOM_PLAY_STEP);
            p.z=16.0;
            p.yaw=(uint8_t)(yaw_i*16u);
            tsp_host_composite_reset_cache();
            render_pose(&w,&p,map);
            tsp_host_composite_palette_probe_state_label(
                (int)ix,(int)iy,(int)yaw_i);
            /* Every lattice state as colour ids, so a frame seen elsewhere
             * can be traced back to the camera that produced it. */
            {   const char *fd=getenv("ROOM_BUNDLE_PALETTE_PROBE_FRAMES");
                if(fd){
                    char q[512];
                    snprintf(q,sizeof(q),"%s/state-%u-%u-%02u.ids",fd,
                             (unsigned)ix,(unsigned)iy,(unsigned)yaw_i);
                    if(!tsp_host_composite_write_colour_ids(
                           q,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
                        die("lattice frame dump failed");
                }
            }
            tsp_host_composite_palette_probe_frame();
            /* One aimed state dumped as pictures: the frame itself, which
             * owner each pixel belongs to, and the per-cell requirement, so
             * the histogram can be checked against where the cells actually
             * are on screen. */
            if(dump&&yaw_i==doom_play_target_yaw(p.x,p.y)&&!dumped){
                char q[512];
                snprintf(q,sizeof(q),"%s/probe-frame.ppm",dump);
                if(!tsp_host_composite_write_ppm(q))die("probe frame dump failed");
                snprintf(q,sizeof(q),"%s/probe-owner.ppm",dump);
                if(!tsp_host_composite_write_owner_contrast_ppm(
                       q,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
                    die("probe owner dump failed");
                snprintf(q,sizeof(q),"%s/probe-cells.pgm",dump);
                if(!tsp_host_composite_palette_probe_write_cells(q))
                    die("probe cell dump failed");
                snprintf(q,sizeof(q),"%s/probe-cell-masks.txt",dump);
                if(!tsp_host_composite_palette_probe_write_cell_masks(q))
                    die("probe cell mask dump failed");
                dumped=1u;
            }
        }
    }
    printf("PALETTE_PROBE_LATTICE positions=%u yaws=%u states=%u\n",
           (unsigned)pos_count,(unsigned)DOOM_PLAY_YAWS,
           (unsigned)((uint16_t)pos_count*DOOM_PLAY_YAWS));
    tsp_host_composite_palette_probe_report();
}

static void bake_doomguy_playable(const char *outdir){
    World w;
    FILE *pack,*manifest;
    char path[512];
    uint8_t lut[DOOM_PLAY_GRID_W*DOOM_PLAY_GRID_H];
    uint8_t pos_count=0u,ix,iy,yaw_i,dict_count,k,quality_excluded=0u;
    uint16_t state_count=0u,peak_patterns=0u,aimed_states=0u;
    uint32_t sum_patterns=0u;
    double min_distance=1e30;
    uint16_t map[TSP_MAP_CELLS];
    uint8_t dict_bytes[32u][TSP_HOST_TILE_BYTES];
    uint16_t dict_base;

    make_world(11u,&w);
    tsp_host_composite_codec_disable();
    tsp_host_composite_set_tile_limit(DOOM_PLAY_DICT_TOP);
    train_doomguy_codec(&w);
    dict_count=tsp_host_composite_codec_pattern_count();
    if(!dict_count||dict_count>32u)die("playable hero dictionary invalid");
    dict_base=(uint16_t)(DOOM_PLAY_DICT_TOP-dict_count);
    if(DOOM_PLAY_POOL_B_BASE+DOOM_PLAY_POOL_SIZE>dict_base)
        die("playable hero VRAM pools overlap dictionary");

    tsp_host_composite_set_scene(&w.scene);
    memset(lut,0xff,sizeof(lut));
    for(iy=0u;iy<DOOM_PLAY_GRID_H;++iy)for(ix=0u;ix<DOOM_PLAY_GRID_W;++ix)
        if(doom_play_position_valid(&w,ix,iy)){
            double x=(double)(DOOM_PLAY_ORIGIN_X+(int)ix*DOOM_PLAY_STEP);
            double y=(double)(DOOM_PLAY_ORIGIN_Y+(int)iy*DOOM_PLAY_STEP);
            double d=hypot(x-78.0,y-24.0);
            if(!doom_play_position_framed(&w,ix,iy)){
                ++quality_excluded;
                continue;
            }
            if(d<min_distance)min_distance=d;
            lut[(uint16_t)iy*DOOM_PLAY_GRID_W+ix]=pos_count++;
        }
    state_count=(uint16_t)pos_count*DOOM_PLAY_YAWS;
    if(pos_count<24u||!doom_play_grid_connected(lut,pos_count))
        die("playable hero quality envelope disconnects the walkable ring");
    tsp_host_composite_codec_reset_metrics();

    for(k=0u;k<dict_count;++k)
        tsp_host_composite_codec_pattern_4bpp(k,dict_bytes[k]);

    snprintf(path,sizeof(path),"%s/doomguy_playable.pack",outdir);
    pack=fopen(path,"wb");if(!pack)die("cannot create playable hero pack");
    fwrite("DGP1",1,4,pack);
    write_u16(pack,1u);
    fputc(DOOM_PLAY_GRID_W,pack);
    fputc(DOOM_PLAY_GRID_H,pack);
    fputc(DOOM_PLAY_YAWS,pack);
    fputc(pos_count,pack);
    write_u16(pack,(uint16_t)(int16_t)DOOM_PLAY_ORIGIN_X);
    write_u16(pack,(uint16_t)(int16_t)DOOM_PLAY_ORIGIN_Y);
    fputc(DOOM_PLAY_STEP,pack);
    fputc(16u,pack); /* eye z */
    write_u16(pack,DOOM_PLAY_POOL_A_BASE);
    write_u16(pack,DOOM_PLAY_POOL_B_BASE);
    write_u16(pack,DOOM_PLAY_POOL_SIZE);
    write_u16(pack,dict_base);
    fputc(dict_count,pack);
    fputc(0u,pack);
    write_u16(pack,state_count);
    fwrite(lut,1,sizeof(lut),pack);
    for(k=0u;k<dict_count;++k)
        fwrite(dict_bytes[k],1,TSP_HOST_TILE_BYTES,pack);

    snprintf(path,sizeof(path),"%s/doomguy_playable_manifest.txt",outdir);
    manifest=fopen(path,"w");if(!manifest)die("cannot create playable hero manifest");
    fprintf(manifest,
            "Doomguy playable random-access bake v1\n"
            "grid=%ux%u step=%u origin=(%d,%d) positions=%u yaws=%u states=%u\n"
            "quality_min_clearance=%.2f pool_a=%u pool_b=%u pool_size=%u dict_base=%u dict_count=%u\n",
            (unsigned)DOOM_PLAY_GRID_W,(unsigned)DOOM_PLAY_GRID_H,
            (unsigned)DOOM_PLAY_STEP,DOOM_PLAY_ORIGIN_X,DOOM_PLAY_ORIGIN_Y,
            (unsigned)pos_count,(unsigned)DOOM_PLAY_YAWS,(unsigned)state_count,
            (double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE,
            (unsigned)DOOM_PLAY_POOL_A_BASE,(unsigned)DOOM_PLAY_POOL_B_BASE,
            (unsigned)DOOM_PLAY_POOL_SIZE,(unsigned)dict_base,(unsigned)dict_count);

    tsp_host_composite_set_scene(&w.scene);

    for(iy=0u;iy<DOOM_PLAY_GRID_H;++iy)for(ix=0u;ix<DOOM_PLAY_GRID_W;++ix){
        uint8_t ordinal=lut[(uint16_t)iy*DOOM_PLAY_GRID_W+ix];
        if(ordinal==0xffu)continue;
        for(yaw_i=0u;yaw_i<DOOM_PLAY_YAWS;++yaw_i){
            Pose p;
            const TSPHostTileLoad *loads;
            uint16_t n,li,dyn_count=0u,s;
            uint8_t present[DOOM_PLAY_POOL_SIZE];
            uint8_t patterns[DOOM_PLAY_POOL_SIZE][TSP_HOST_TILE_BYTES];

            p.x=(double)(DOOM_PLAY_ORIGIN_X+(int)ix*DOOM_PLAY_STEP);
            p.y=(double)(DOOM_PLAY_ORIGIN_Y+(int)iy*DOOM_PLAY_STEP);
            p.z=16.0;
            p.yaw=(uint8_t)(yaw_i*16u);

            memset(present,0,sizeof(present));
            tsp_host_composite_reset_cache();
            tsp_host_composite_codec_begin_route();
            render_pose(&w,&p,map);

            /* One nearest-to-target yaw per position is the framing oracle.
             * The 22-unit barrier is a picture-quality promise: when the user
             * deliberately faces the statue, it must exist and remain wholly
             * inside the Game Gear viewport. */
            {
                uint8_t target_yaw=doom_play_target_yaw(p.x,p.y);
                if(yaw_i==target_yaw){
                    uint8_t x0=0u,y0=0u,x1=0u,y1=0u;
                    uint16_t pixels=tsp_host_composite_owner_bounds(
                        ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER,&x0,&y0,&x1,&y1);
                    char eval_path[512];
                    if(!pixels)die("playable aimed state cannot see Doomguy");
                    if(x0==0u||y0==0u||x1==159u||y1==143u)
                        die("playable aimed state clips Doomguy at screen edge");
                    if(getenv("ROOM_BUNDLE_PLAYABLE_CAPTURE")){
                        snprintf(eval_path,sizeof(eval_path),
                                 "%s/playable-eval-%03u.ppm",outdir,
                                 (unsigned)ordinal);
                        if(!tsp_host_composite_write_owner_contrast_ppm(
                               eval_path,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
                        die("cannot write playable eval frame");
                        snprintf(eval_path,sizeof(eval_path),
                                 "%s/playable-mask-%03u.pgm",outdir,
                                 (unsigned)ordinal);
                        if(!tsp_host_composite_write_owner_mask_pgm(
                               eval_path,ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER))
                        die("cannot write playable owner mask");
                    }
                    ++aimed_states;
                }
            }
            loads=tsp_host_composite_frame_loads();
            n=tsp_host_composite_frame_load_count();

            for(li=0u;li<n;++li){
                uint16_t slot=loads[li].slot;
                uint16_t q;
                if(slot>=dict_base){
                    if(slot>=DOOM_PLAY_DICT_TOP)
                        die("playable hero emitted tile outside hardware VRAM");
                    continue; /* resident dictionary, loaded once at boot */
                }
                if(slot<DOOM_PLAY_POOL_A_BASE)
                    die("playable hero unexpectedly reloads a permanent base tile");
                q=(uint16_t)(slot-DOOM_PLAY_POOL_A_BASE);
                if(q>=DOOM_PLAY_POOL_SIZE)
                    die("playable hero state exceeds one VRAM pool");
                present[q]=1u;
                memcpy(patterns[q],loads[li].bytes,TSP_HOST_TILE_BYTES);
                if(q+1u>dyn_count)dyn_count=(uint16_t)(q+1u);
            }
            for(s=0u;s<dyn_count;++s)
                if(!present[s])die("playable hero dynamic tile block is not contiguous");

            /* Every ordinary reference must live inside this state's compact
             * A-pool block. Dictionary/base references are shared resident. */
            for(s=0u;s<TSP_MAP_CELLS;++s){
                uint16_t id=(uint16_t)(map[s]&TSP_TILE_ID_MASK);
                if(id>=DOOM_PLAY_POOL_A_BASE&&id<dict_base &&
                   id>=DOOM_PLAY_POOL_A_BASE+dyn_count)
                    die("playable hero map references unloaded dynamic slot");
            }

            write_u16(pack,dyn_count);
            for(s=0u;s<TSP_MAP_CELLS;++s)write_u16(pack,map[s]);
            for(s=0u;s<dyn_count;++s)
                fwrite(patterns[s],1,TSP_HOST_TILE_BYTES,pack);

            sum_patterns+=dyn_count;
            if(dyn_count>peak_patterns)peak_patterns=dyn_count;

            if(yaw_i==0u)
                fprintf(manifest,"position=%u grid=(%u,%u) world=(%.0f,%.0f)\n",
                        (unsigned)ordinal,(unsigned)ix,(unsigned)iy,p.x,p.y);
        }
    }

    fprintf(manifest,
            "state_pack=PASS peak_dynamic_patterns=%u mean_dynamic_patterns_x100=%lu "
            "codec_cells=%lu codec_mean_hamming_x1000=%lu codec_max_hamming=%u\n",
            (unsigned)peak_patterns,
            (unsigned long)(state_count?((uint64_t)sum_patterns*100u)/state_count:0u),
            (unsigned long)tsp_host_composite_codec_cell_count(),
            (unsigned long)(tsp_host_composite_codec_cell_count()?
                ((uint64_t)tsp_host_composite_codec_error_sum()*1000u)/
                tsp_host_composite_codec_cell_count():0u),
            (unsigned)tsp_host_composite_codec_error_max());
    fprintf(manifest,"random_access_double_buffer=PASS\n");
    fprintf(manifest,"quality_clearance_grid=PASS\n");
    fprintf(manifest,"level_collision_grid=PASS player_radius=%.2f\n",
            DOOM_PLAY_PLAYER_RADIUS);
    fprintf(manifest,"aimed_framing=PASS states=%u min_distance=%.3f\n",
            (unsigned)aimed_states,min_distance);
    fprintf(manifest,"quality_envelope_excluded=%u\n",
            (unsigned)quality_excluded);
    fprintf(manifest,"walkable_graph=PASS connectivity=8-neighbour\n");
    fprintf(manifest,"playable_states=%u\n",(unsigned)state_count);
    fflush(pack);
    fprintf(manifest,"pack_bytes=%ld\n",ftell(pack));
    fclose(manifest);
    fclose(pack);

    printf("DOOM_PLAYABLE_PASS positions=%u states=%u peak_patterns=%u "
           "mean_patterns_x100=%lu dict=%u\n",
           (unsigned)pos_count,(unsigned)state_count,(unsigned)peak_patterns,
           (unsigned long)(state_count?((uint64_t)sum_patterns*100u)/state_count:0u),
           (unsigned)dict_count);
}

/* ---------------------------------------------------------------------------
 * Dense hero-only view corpus  (DHC1)
 *
 * The playable pack stores whole chamber states: "camera state 173 in the
 * room". A view codec cannot be designed against that, because every measured
 * difference between two neighbouring samples mixes three unrelated causes:
 *
 *   1. the hero genuinely turned (appearance),
 *   2. the camera stood somewhere else on an 8-unit lattice (placement),
 *   3. the aim yaw was quantized to 16 steps, so the hero slid up to 11 deg
 *      off centre (framing).
 *
 * Causes 2 and 3 are artefacts of the walkable grid, not of the object. This
 * corpus removes both analytically instead of searching them out afterwards:
 *
 *   * the camera orbits the authored hero pivot on an exact circle, so the
 *     forward depth of the pivot equals the band radius for every sample;
 *   * the angle count divides 256, so the aim yaw lands exactly on a hardware
 *     yaw step and the pivot projects to screen x = 80.0 with zero residual;
 *   * therefore the placement anchor is known in closed form rather than
 *     estimated, and every remaining pixel difference is appearance.
 *
 * Each record is object-only: the owner-resolved crop of the hero, its bbox,
 * and its anchor. Room pixels cannot contaminate it, and the corpus stays
 * usable if the chamber is re-authored around the statue.
 *
 * The tile codec is deliberately disabled while capturing. The corpus is the
 * appearance signal a codec has to compress; quantizing it first would mean
 * measuring last year's dictionary rather than this year's geometry.
 */
#define HERO_CORPUS_MAX_BANDS 8u
/* Authored hero pivot: centre of the plinth top, which is where the feet sit.
 * Feet, not head or arms -- it is the one landmark that does not move as the
 * figure is viewed from a different side. */
#define HERO_CORPUS_PIVOT_X 78.0
#define HERO_CORPUS_PIVOT_Y 24.0
#define HERO_CORPUS_PIVOT_Z 3.0
/* Matches the playable pack's eye height so the corpus describes the geometry
 * the runtime will actually have to draw. */
#define HERO_CORPUS_EYE_Z 16.0
#define HERO_CORPUS_OWNER ROOM_BUNDLE_DOOMGUY_VISUAL_OWNER

static void write_i16(FILE *f,int16_t v){write_u16(f,(uint16_t)v);}
static void write_i32(FILE *f,int32_t v){write_u32(f,(uint32_t)v);}

static unsigned corpus_env_uint(const char *name,unsigned fallback,
                                unsigned allow_zero){
    const char *v=getenv(name);
    long n;
    if(!v||!*v)return fallback;
    n=strtol(v,NULL,10);
    if(n<0||(n==0&&!allow_zero))
        die("hero corpus: non-positive count in environment override");
    return (unsigned)n;
}

static unsigned corpus_parse_bands(double *out){
    const char *v=getenv("HERO_CORPUS_BANDS");
    unsigned n=0u;
    if(!v||!*v){
        /* Inside the chamber the statue sits 38 units from the nearest wall
         * plane and 43 from the nearest pillar, so 36 is the largest radius
         * whose whole orbit stays in open air. 24 is just inside the closest
         * legal walkable position (23.32), which is the tightest framing the
         * shipping game can produce. */
        out[0]=24.0;out[1]=28.0;out[2]=32.0;out[3]=36.0;
        return 4u;
    }
    while(*v){
        char *end;
        double r=strtod(v,&end);
        if(end==v)die("hero corpus: malformed HERO_CORPUS_BANDS");
        if(n>=HERO_CORPUS_MAX_BANDS)die("hero corpus: too many distance bands");
        if(r<8.0||r>36.0)
            die("hero corpus: band radius leaves the open chamber annulus");
        out[n++]=r;
        v=end;
        while(*v==','||*v==' ')++v;
    }
    if(!n)die("hero corpus: empty HERO_CORPUS_BANDS");
    return n;
}

static void bake_hero_dense_corpus(const char *outdir){
    World w;
    FILE *pack,*manifest;
    char path[512];
    double radius[HERO_CORPUS_MAX_BANDS];
    unsigned bands=corpus_parse_bands(radius);
    unsigned angles=corpus_env_uint("HERO_CORPUS_ANGLES",256u,0u);
    unsigned preview_every=corpus_env_uint("HERO_CORPUS_PREVIEW_EVERY",32u,1u);
    unsigned band,a;
    uint32_t total_pixels=0u,payload_bytes=0u;
    uint16_t min_pixels=0xffffu,max_pixels=0u;
    uint8_t min_w=255u,max_w=0u,min_h=255u,max_h=0u;

    if(angles>256u||(256u%angles)!=0u)
        die("hero corpus: angle count must divide 256 so aim stays exact");

    make_world(11u,&w);
    /* Raw appearance, not codec output. */
    tsp_host_composite_codec_disable();
    tsp_host_composite_set_tile_limit(448u);
    tsp_host_composite_set_scene(&w.scene);

    snprintf(path,sizeof(path),"%s/doomguy_dense_corpus.dhc",outdir);
    pack=fopen(path,"wb");
    if(!pack)die("cannot create hero dense corpus");
    snprintf(path,sizeof(path),"%s/doomguy_dense_corpus_manifest.txt",outdir);
    manifest=fopen(path,"w");
    if(!manifest)die("cannot create hero dense corpus manifest");

    /* Format 2 appends a per-pixel MATERIAL FAMILY plane after each record's
     * shade plane. Version 1 readers reject it by version rather than
     * misreading it, and a version-2 file whose mesh carried no families is
     * simply all zeros -- so the two planes are always both present and the
     * reader has no optional path to get wrong. */
    fwrite("DHC1",1,4,pack);
    write_u16(pack,2u);
    fputc(160,pack);
    fputc(144,pack);
    write_u16(pack,(uint16_t)angles);
    fputc((int)bands,pack);
    fputc((int)HERO_CORPUS_OWNER,pack);
    write_i32(pack,(int32_t)lround(HERO_CORPUS_PIVOT_X*256.0));
    write_i32(pack,(int32_t)lround(HERO_CORPUS_PIVOT_Y*256.0));
    write_i32(pack,(int32_t)lround(HERO_CORPUS_PIVOT_Z*256.0));
    write_i32(pack,(int32_t)lround(HERO_CORPUS_EYE_Z*256.0));
    write_u16(pack,(uint16_t)lround(80.0*256.0/256.0)); /* focal, whole units */
    for(band=0u;band<HERO_CORPUS_MAX_BANDS;++band)
        write_u32(pack,band<bands?(uint32_t)lround(radius[band]*256.0):0u);

    fprintf(manifest,
            "Doomguy dense hero view corpus v2 (shade + family planes)\n"
            "angles=%u bands=%u owner=0x%02x pivot=(%.1f,%.1f,%.1f) eye_z=%.1f\n",
            angles,bands,(unsigned)HERO_CORPUS_OWNER,
            HERO_CORPUS_PIVOT_X,HERO_CORPUS_PIVOT_Y,HERO_CORPUS_PIVOT_Z,
            HERO_CORPUS_EYE_Z);

    for(band=0u;band<bands;++band){
        double r=radius[band];
        double anchor_y=72.0-(HERO_CORPUS_PIVOT_Z-HERO_CORPUS_EYE_Z)*80.0/r;
        fprintf(manifest,"band=%u radius=%.3f anchor=(80.000,%.3f)\n",
                band,r,anchor_y);
        tsp_host_composite_reset_cache();
        for(a=0u;a<angles;++a){
            unsigned step=256u/angles;
            double theta=(2.0*PI*(double)a)/(double)angles;
            Pose p;
            uint16_t dummy[TSP_MAP_CELLS];
            uint8_t x0=0u,y0=0u,x1=0u,y1=0u,cw,ch,px,py;
            uint16_t pixels;

            p.x=HERO_CORPUS_PIVOT_X+r*cos(theta);
            p.y=HERO_CORPUS_PIVOT_Y+r*sin(theta);
            p.z=HERO_CORPUS_EYE_Z;
            /* Exact opposite of the orbit angle: the pivot lands on the view
             * axis, so its screen x is 80.0 with no rounding residual. */
            p.yaw=(uint8_t)(((a*step)+128u)&255u);

            render_pose(&w,&p,dummy);
            pixels=tsp_host_composite_owner_bounds(HERO_CORPUS_OWNER,
                                                   &x0,&y0,&x1,&y1);
            if(!pixels)die("hero corpus: sample cannot see the hero");
            if(x0==0u||y0==0u||x1>=159u||y1>=143u)
                die("hero corpus: band radius clips the hero at a screen edge");

            cw=(uint8_t)(x1-x0+1u);
            ch=(uint8_t)(y1-y0+1u);
            write_u16(pack,(uint16_t)a);
            fputc((int)band,pack);
            fputc((int)p.yaw,pack);
            write_i32(pack,(int32_t)lround(p.x*256.0));
            write_i32(pack,(int32_t)lround(p.y*256.0));
            write_i16(pack,(int16_t)lround(80.0*256.0));
            write_i16(pack,(int16_t)lround(anchor_y*256.0));
            fputc(x0,pack);fputc(y0,pack);fputc(x1,pack);fputc(y1,pack);
            write_u16(pack,pixels);
            for(py=y0;py<=y1;++py)for(px=x0;px<=x1;++px)
                fputc(tsp_host_composite_owner_sample(HERO_CORPUS_OWNER,px,py),
                      pack);
            for(py=y0;py<=y1;++py)for(px=x0;px<=x1;++px)
                fputc(tsp_host_composite_owner_sample_family(
                          HERO_CORPUS_OWNER,px,py),pack);

            total_pixels+=pixels;
            payload_bytes+=(uint32_t)cw*(uint32_t)ch;
            if(pixels<min_pixels)min_pixels=pixels;
            if(pixels>max_pixels)max_pixels=pixels;
            if(cw<min_w)min_w=cw;
            if(cw>max_w)max_w=cw;
            if(ch<min_h)min_h=ch;
            if(ch>max_h)max_h=ch;

            if(preview_every&&(a%preview_every)==0u){
                char preview[512];
                snprintf(preview,sizeof(preview),
                         "%s/corpus-b%u-a%03u.ppm",outdir,band,a);
                if(!tsp_host_composite_write_owner_contrast_ppm(
                       preview,HERO_CORPUS_OWNER))
                    die("cannot write hero corpus preview");
            }
        }
    }

    fprintf(manifest,
            "samples=%u owned_pixels_min=%u mean=%lu max=%u\n"
            "crop_w=%u..%u crop_h=%u..%u payload_bytes=%lu\n",
            angles*bands,(unsigned)min_pixels,
            (unsigned long)(total_pixels/(angles*bands)),(unsigned)max_pixels,
            (unsigned)min_w,(unsigned)max_w,(unsigned)min_h,(unsigned)max_h,
            (unsigned long)payload_bytes);
    fflush(pack);
    fprintf(manifest,"corpus_bytes=%ld\n",ftell(pack));
    fclose(manifest);
    fclose(pack);

    printf("DOOM_DENSE_CORPUS_PASS samples=%u angles=%u bands=%u "
           "owned_pixels_mean=%lu crop=%ux%u..%ux%u\n",
           angles*bands,angles,bands,
           (unsigned long)(total_pixels/(angles*bands)),
           (unsigned)min_w,(unsigned)min_h,(unsigned)max_w,(unsigned)max_h);
}
#endif

int main(int argc,char **argv){
    const char *outdir;
    char path[512];
    FILE *pack,*manifest;
    uint16_t canonical[TSP_MAP_CELLS];
    uint64_t canonical_hash=0u;
    uint8_t canonical_ready=0u;
    uint8_t bundle;
    int only_bundle=-1;
    uint8_t output_bundle_count=BUNDLE_COUNT;

    if(argc!=2){fprintf(stderr,"usage: %s OUTPUT_DIR\n",argv[0]);return 2;}
    outdir=argv[1];
    if(getenv("ROOM_BUNDLE_SHADOW_SELFCHECK")){
        /*
         * The shadow map against the thing it replaced, over a grid covering
         * the whole chamber floor.
         *
         * The map is an approximation of the exact ray cast and the useful
         * question is not "are they identical" but "is the approximation
         * one-sided". Conservative rasterisation over-covers by under a texel,
         * so the map must be a strict SUPERSET of the true shadow: extra
         * shadowed cells are a silhouette a hair too wide and invisible at
         * this pixel scale, whereas a missing one is a lit speckle inside a
         * shadow and reads as noise. missed == 0 is therefore the assertion,
         * and extra is reported so a regression that widens it is visible.
         */
        static World w;
        const double lx=62.0,ly=-96.0,lz=18.0;
        const double x0=36.0,x1=116.0,y0=-40.0,y1=88.0;
        const int n=160;
        unsigned dim=(unsigned)atoi(getenv("ROOM_BUNDLE_SHADOW_SELFCHECK"));
        int gx,gy,exact_count=0,map_count=0,missed=0,extra=0;
        static uint8_t panel[160*160*3];
        const char *fdump=getenv("ROOM_BUNDLE_SHADOW_FLOOR_DUMP");
        if(dim<64u)dim=1024u;
        make_world(11u,&w);
        /* Explicit: the chamber only enables a map when its defines ask for
         * one, and this check has to work either way. */
        if(!rmb_shadow_map_build(&w.mesh,lx,ly,lz,(uint16_t)dim))
            die("shadow self-check: no shadow map could be built");
        for(gy=0;gy<n;++gy)for(gx=0;gx<n;++gx){
            double wx=x0+(x1-x0)*((double)gx+0.5)/(double)n;
            double wy=y0+(y1-y0)*((double)gy+0.5)/(double)n;
            int e=rmb_segment_occluded_exact(&w.mesh,lx,ly,lz,wx,wy,0.0);
            int a=rmb_shadow_coverage(&w.mesh,lx,ly,lz,wx,wy,0.0,0.0)<128u;
            if(e)++exact_count;
            if(a)++map_count;
            if(e&&!a)++missed;
            if(a&&!e)++extra;
            /* Three panels side by side: exact cast, map, and the two
             * overlaid, so a shape difference is visible rather than only a
             * count. */
            panel[(gy*3*n)+gx]=(uint8_t)(e?0u:255u);
            panel[(gy*3*n)+n+gx]=(uint8_t)(a?0u:255u);
            panel[(gy*3*n)+2*n+gx]=
                (uint8_t)(e&&a?64u:(e?0u:(a?160u:255u)));
        }
        if(getenv("ROOM_BUNDLE_SHADOW_DUMP"))
            rmb_shadow_map_write_pgm(getenv("ROOM_BUNDLE_SHADOW_DUMP"));
        if(fdump){
            FILE *pf=fopen(fdump,"wb");
            if(!pf)die("cannot write shadow floor comparison");
            fprintf(pf,"P5\n%d %d\n255\n",n*3,n);
            fwrite(panel,1,(size_t)n*3u*(size_t)n,pf);
            fclose(pf);
        }
        printf("SHADOW_SELFCHECK dim=%u grid=%dx%d exact=%d map=%d "
               "missed=%d extra=%d agree_pct_x1000=%d\n",
               dim,n,n,exact_count,map_count,missed,extra,
               (int)((double)(n*n-missed-extra)*100000.0/(double)(n*n)));
        return missed?1:0;
    }
    if(getenv("ROOM_BUNDLE_ONLY")){
        only_bundle=atoi(getenv("ROOM_BUNDLE_ONLY"));
        if(only_bundle<0||only_bundle>=(int)BUNDLE_COUNT)
            die("ROOM_BUNDLE_ONLY outside catalog");
        output_bundle_count=1u;
    }

    /* Fail before a multi-thousand-frame bake if the authoring expansion ever
     * stops producing the promised closed vertical wall/window topology. */
    self_test_solid_wall_geometry();
    self_test_derived_riser();
    {
        RMBScene m;
        RMBTransform t=rmb_transform(0,0,0,0,0,37,1,1,1);
        uint8_t o;
        rmb_scene_init(&m);
        o=rmb_new_object(&m,RMB_OUTLINE_SILHOUETTE);
        rmb_add_box(&m,o,&t,1,2,3,0);
        if(m.vertex_count!=8u||m.triangle_count!=12u||m.edge_count!=18u)
            die("mesh authoring self-test failed");
        if(!rmb_segment_occluded(&m,-4,0,0,4,0,0))
            die("mesh shadow self-test: through-box ray should block");
        if(rmb_segment_occluded(&m,-4,6,0,4,6,0))
            die("mesh shadow self-test: outside-box ray should pass");
        rmb_set_object_flags(&m,o,1u,0u);
        if(rmb_segment_occluded(&m,-4,0,0,4,0,0))
            die("mesh flags self-test: non-caster should not block");
        rmb_set_object_flags(&m,o,0u,1u);
        if(!rmb_segment_occluded(&m,-4,0,0,4,0,0))
            die("mesh flags self-test: shadow-only caster should block");
    }
    {
        static const int16_t q8_xyz[12]={
            -256,-256,0, 256,-256,0, 0,256,0, 0,0,512
        };
        static const uint16_t idx[12]={0,2,1,0,1,3,1,2,3,2,0,3};
        RMBScene m;
        RMBTransform t=rmb_transform(0,0,0,0,0,0,1,1,1);
        uint8_t o;
        rmb_scene_init(&m);
        o=rmb_new_object(&m,RMB_OUTLINE_NONE);
        rmb_add_indexed_mesh_q8(&m,o,&t,q8_xyz,4u,idx,4u,0);
        if(m.vertex_count!=4u||m.triangle_count!=4u||m.edge_count!=0u)
            die("indexed mesh ingestion self-test failed");
    }

#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
    if(getenv("ROOM_BUNDLE_PALETTE_PROBE")){
        const char *orb=getenv("ROOM_BUNDLE_PALETTE_PROBE_ORBIT");
        if(orb){
            const char *fe=getenv("ROOM_BUNDLE_PALETTE_PROBE");
            const char *ae=getenv("ROOM_BUNDLE_PALETTE_PROBE_ANGLES");
            const char *ey=getenv("ROOM_BUNDLE_PALETTE_PROBE_EYE");
            probe_doomguy_orbit(atof(orb),
                                (uint8_t)(ae?atoi(ae):32),
                                (uint8_t)atoi(fe),
                                getenv("ROOM_BUNDLE_PALETTE_PROBE_DUMP"),
                                ey?atof(ey):16.0);
            return 0;
        }
        probe_doomguy_palette();
        return 0;
    }
    if(getenv("ROOM_BUNDLE_VIEWS")){
        bake_doomguy_views(outdir);
        return 0;
    }
    if(getenv("ROOM_BUNDLE_PANORAMA")){
        bake_doomguy_panoramas(outdir);
        return 0;
    }
    if(getenv("ROOM_BUNDLE_TURNTABLE")){
        bake_doomguy_turntable(outdir);
        return 0;
    }
    if(getenv("ROOM_BUNDLE_PLAYABLE")){
        bake_doomguy_playable(outdir);
        return 0;
    }
    if(getenv("ROOM_BUNDLE_HERO_CORPUS")){
        bake_hero_dense_corpus(outdir);
        return 0;
    }
    if(getenv("ROOM_BUNDLE_MESH_BOUNDS_PROBE")){
        /* Prints the doomguy hero chamber mesh's actual world-space bounds
         * after scale/floor placement, so ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE
         * (and any orbit/detail-pass camera radius) can be re-derived from a
         * measured bake instead of a guess whenever the imported asset or
         * ROOM_BUNDLE_DOOMGUY_SCALE changes. scale/floor_z are only real
         * build-time constants under ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT=1; the
         * plinth-mode values are hardcoded literals, printed as such. */
        World w;
#if ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT
        const double probe_scale=(double)ROOM_BUNDLE_DOOMGUY_SCALE;
        const double probe_floor_z=(double)ROOM_BUNDLE_DOOMGUY_FLOOR_Z;
#else
        const double probe_scale=1.35,probe_floor_z=3.0;
#endif
        make_world(11u,&w);
        printf("DOOMGUY_MESH_BOUNDS min=(%.4f,%.4f,%.4f) max=(%.4f,%.4f,%.4f) "
               "scale=%.4f floor_z=%.4f floor_mount=%u\n",
               w.mesh.bounds_min.x,w.mesh.bounds_min.y,w.mesh.bounds_min.z,
               w.mesh.bounds_max.x,w.mesh.bounds_max.y,w.mesh.bounds_max.z,
               probe_scale,probe_floor_z,
               (unsigned)ROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT);
        return 0;
    }
#endif

    snprintf(path,sizeof(path),"%s/room_bundle_poc.pack",outdir);
    pack=fopen(path,"wb");if(!pack)die("cannot create room bundle pack");
    fwrite("RBP2",1,4,pack);
    write_u16(pack,2u);
    fputc(output_bundle_count,pack);
    fputc(0,pack);

    snprintf(path,sizeof(path),"%s/room_bundle_poc_manifest.txt",outdir);
    manifest=fopen(path,"w");if(!manifest)die("cannot create room bundle manifest");
    fprintf(manifest,"Room bundle PoC pack v2 - independently scheduled portal routes\n");

    for(bundle=0u;bundle<BUNDLE_COUNT;++bundle){
        World w;
        if(only_bundle>=0&&bundle!=(uint8_t)only_bundle)continue;
        make_world(bundle,&w);
        tsp_host_composite_codec_disable();
#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
        if(bundle==11u)train_doomguy_codec(&w);
#endif
        /* The GG dispatcher requires dense bundle ids from zero, so a subset
         * pack must renumber. Without this a ROOM_BUNDLE_ONLY pack carries its
         * original catalogue id and room_bundle_pack_to_c.py rejects it, which
         * made subset packs unbuildable into a ROM. */
        fputc((int)(only_bundle>=0?0:bundle),pack);
        if(bundle==2u){
            static const uint8_t pairs[6][2]={{0,1},{1,0},{0,2},{2,0},{1,2},{2,1}};
            uint8_t r;
            fputc(6,pack);
            write_u16(pack,0u);
            for(r=0u;r<6u;++r)
                bake_route(outdir,pack,manifest,bundle,&w,pairs[r][0],pairs[r][1],
                           canonical,&canonical_hash,&canonical_ready);
        }else{
            fputc(2,pack);
            write_u16(pack,0u);
            bake_route(outdir,pack,manifest,bundle,&w,0u,1u,
                       canonical,&canonical_hash,&canonical_ready);
            bake_route(outdir,pack,manifest,bundle,&w,1u,0u,
                       canonical,&canonical_hash,&canonical_ready);
#ifdef ROOM_BUNDLE_DOOMGUY_GENERATED
            if(bundle==11u){
                uint32_t cc=tsp_host_composite_codec_cell_count();
                uint32_t ce=tsp_host_composite_codec_error_sum();
                fprintf(manifest,
                        "doomguy_codec_patterns=%u samples=%lu enclosed_cells=%lu mean_hamming_x1000=%lu max_hamming=%u min_clearance_x100=%u\n",
                        (unsigned)tsp_host_composite_codec_pattern_count(),
                        (unsigned long)tsp_host_composite_codec_sample_count(),
                        (unsigned long)cc,
                        (unsigned long)(cc?((uint64_t)ce*1000u)/cc:0u),
                        (unsigned)tsp_host_composite_codec_error_max(),
                        (unsigned)lround((double)ROOM_BUNDLE_DOOMGUY_MIN_CLEARANCE*100.0));
            }
#endif
        }
    }

    if(!canonical_ready)die("canonical seam was never established");
    fprintf(manifest,"canonical_seam_fnv64=%016llX\n",(unsigned long long)canonical_hash);
    fprintf(manifest,"independent_bundle_replay=PASS\n");
    fprintf(manifest,"cross_bundle_canonical_handoff=PASS\n");
    fprintf(manifest,"bidirectional_portal_routes=PASS\n");
    fprintf(manifest,"three_portal_split_routes=PASS\n");
    fprintf(manifest,"quarter_stair_height_rebase_routes=PASS\n");
    /*
     * Traversal cost probe. Answers the question a route bake cannot: how much
     * of the screen actually changes for ONE step of a walking player, as
     * opposed to one frame of a fast authored camera. The route moves about
     * 2.75 world units per frame; a player on a 1-unit grid moves far less, and
     * delta cost is driven by how much changed, not by how far the world is.
     */
    if(getenv("ROOM_BUNDLE_STEP_PROBE")){
        static const double steps[]={0.25,0.5,1.0,2.0,4.0,8.0};
        static const uint8_t yaws[]={1u,2u,4u,8u,16u};
        World w;
        Pose base,q;
        uint16_t a_map[TSP_MAP_CELLS],b_map[TSP_MAP_CELLS];
        uint8_t buf[PATCH_MAX];
        uint16_t changed,runs;
        size_t n;
        unsigned i;

        {   int pb=atoi(getenv("ROOM_BUNDLE_STEP_PROBE"));
            if(pb<0||pb>=(int)BUNDLE_COUNT)pb=11;
            make_world((uint8_t)pb,&w);
            fprintf(stderr,"\n[probe bundle %d]\n",pb);
        }
        base.x=78.0;base.y=60.0;base.z=16.0;base.yaw=192u;
        render_pose(&w,&base,a_map);

        fprintf(stderr,"\nSTEP PROBE (bundle 11, one step from x=78 y=60 yaw=192)\n");
        fprintf(stderr,"  translation:\n");
        for(i=0u;i<sizeof(steps)/sizeof(steps[0]);++i){
            q=base;q.y=base.y-steps[i];
            render_pose(&w,&q,b_map);
            n=build_patch(a_map,b_map,buf,&changed,&runs);
            fprintf(stderr,"    %5.2f units forward -> %4u/%u words changed, "
                    "%4u patch bytes\n",steps[i],(unsigned)changed,
                    (unsigned)TSP_MAP_CELLS,(unsigned)n);
        }
        fprintf(stderr,"  rotation:\n");
        for(i=0u;i<sizeof(yaws)/sizeof(yaws[0]);++i){
            q=base;q.yaw=(uint8_t)(base.yaw+yaws[i]);
            render_pose(&w,&q,b_map);
            n=build_patch(a_map,b_map,buf,&changed,&runs);
            fprintf(stderr,"    %2u/256 turn      -> %4u/%u words changed, "
                    "%4u patch bytes\n",(unsigned)yaws[i],(unsigned)changed,
                    (unsigned)TSP_MAP_CELLS,(unsigned)n);
        }
        fprintf(stderr,"\n");
    }

    if(only_bundle<0)fprintf(manifest,"thirteen_module_catalog=PASS\n");
    if(only_bundle==11||only_bundle<0)fprintf(manifest,"doomguy_hero_chamber=PASS\n");
    if(only_bundle==12||only_bundle<0)fprintf(manifest,"bonsai_giant_chamber=PASS\n");
    fprintf(manifest,"mesh_shadow_occlusion=PASS\n");
    fprintf(manifest,"host_mesh_raster=PASS\n");
    fprintf(manifest,"silent_internal_mesh_edges=PASS\n");
    fprintf(manifest,"arbitrary_mesh_transform=PASS\n");
    fprintf(manifest,"solid_interior_wall_expansion=PASS\n");
    fprintf(manifest,"window_vertical_reveal_generation=PASS\n");
    fprintf(manifest,"window_horizontal_reveal_generation=PASS\n");
    fprintf(manifest,"derived_stair_risers=PASS\n");

    snprintf(path,sizeof(path),"%s/room_bundle_poc_canonical.bin",outdir);
    {
        FILE *cf=fopen(path,"wb");
        if(!cf)die("cannot create canonical seam map");
        if(fwrite(canonical,1,sizeof(canonical),cf)!=sizeof(canonical))
            die("canonical seam map write failed");
        fclose(cf);
    }

    fclose(manifest);fclose(pack);
    tsp_host_composite_set_scene((const TSPHostCompositeScene *)0);

    printf("ROOM_BUNDLE_POC_PASS bundles=%u ordinary_routes=2 split_routes=6 stair_routes=2 frames_per_route=%u canonical=%016llX\n",
           (unsigned)output_bundle_count,ROUTE_FRAMES,(unsigned long long)canonical_hash);
    return 0;
}
