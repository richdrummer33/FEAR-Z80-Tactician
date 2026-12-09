# Mesh bake: a textured glTF level as a perspective free-roam cart

The perspective free-roam (`FREEROAM_PERSP.md`) baked the Doomguy statue
chamber from the hand-built room baker. `tools/meshbake` feeds the same
cart from any textured glTF: the panorama tracer (`tools/panobake`) gains a
true-perspective mode, and a driver fits palettes, trains the fixed tile set
and pair-snaps every view for the A/B temporal dither.

First scene: the blue-pool room of Doom E1M1 ("Doom E1M1: Hangar - Map" by
vrchris on Sketchfab, CC-BY-4.0), lit by a low sun through its two west
windows, with the E1M1 sky replaced by a mountain skybox.

## Pipeline

`tools/meshbake/run_e1m1_pool.sh scene.gltf` runs all of it:

1. `gltf_to_soup.py`: glTF -> triangle soup (Z-up, textures).
2. `meshbake.py lattice SOUP CFG OUT`: grid through the start point
   (16 units), floor by a ray down, 18 units clear of walls at knee and eye
   height, headroom, connected to the start with steps <= 24. Writes
   `lattice.json` (with `node_floor`), `nodes.txt`, `map.png`.
3. `meshbake.py sample`: 48 nodes x 64 headings traced and kept.
4. `meshbake.py palette`: 2 x 16 GG colours (Oklab k-means plus split swap
   search, from panobake), highlights forced neutral and one white (sun).
5. `meshbake.py train`: per sample cell the A phase (nearest entry) and B
   phase (entry whose average with A is nearest the truth); 384 tiles =
   flat tiles + flip-invariant weighted k-means medoids (vocab_probe).
6. `meshbake.py bake`: one tracer process streams every view (raw RGB on
   a pipe), Python pair-snaps it in batches (persp_tiles' pairsnap), keeps
   only the A and B name words. Resumable every 25 nodes.
7. `pack_persp.py - palettes.json ...`: the unchanged packer, taking the
   fitted CRAM, plus the per-node floor table for steps.
8. `build_freeroam_rom.sh` with `FR_MAIN=main_fr_persp_gg.c`.

## Tracer additions (`pano_trace.c`)

| option | what |
|---|---|
| `-planar F -headings N` | true-perspective views, heading h clockwise from +X; OUTDIR `-` streams raw RGB |
| `-lcache T -lcfocus x,y,r` | light (AO + sun shadow) precomputed per triangle on a T-unit grid, coarser with distance; a pixel then costs one ray |
| `-skymat i` | material drawn as sky and open to shadow and AO rays (Doom's F_SKY1) |
| `-sky img -skyv v0,span` | skybox image; sun disc and glow (`-sunsize`) drawn in it |
| `-sunpow p -sunrange R` | sun falloff and shadow-ray reach |
| `-mip bias` | footprint-matched mipmaps |
| `-linfog d0,d1,max -linfogcol` | linear haze: tints distance, never hides it |
| `-sat s` | saturation of lit surfaces |

Lattice convention: lattice y = -world y, so the runtime's "right = toward
increasing yaw" is a right turn with the tracer's clockwise headings.

## Look (scene `scenes/e1m1_poolroom.json`)

Sun az 190 el 18, above the skybox mountains, visible through the windows,
soft beams across the floor; matte (n.L), saturation 0.7, ambient 0.62 x
material 0.8, warm linear haze 0 -> 30 % over 200..2500 units. No
distance-hiding fog: not needed for size or speed (below).

## Measurements

Mip A/B on the same 48 sample nodes (384 tiles each, scored on every 4th
view against that run's own truth):

| | single snap | A/B dither |
|---|---|---|
| no mip | 0.399 | 0.291 |
| mip | 0.374 | 0.272 |

Error is mean squared GG-level error per pixel (luma + half-weight chroma).
Muting the look (saturation, matte, brighter mid-tones) mattered more:
0.27 -> 0.16 with dither.

Full bake, E1M1 pool room (4 cores, this environment):

| | |
|---|---|
| lattice | 1,523 nodes, 16 units, 64 headings = 97,472 views |
| sample + palette + train | ~1 + ~2 + ~3 min |
| streamed bake | 34.3 min (47 views/s; the Python pair-snap is the bottleneck, the tracer alone does ~88/s) |
| error per pixel vs truth | single snap 0.188, A/B dither 0.125 |
| pack | 628 bytes a view (A stream 441, 237 of 360 cells literal; B 62 patches); 60.2 MiB, 64 MiB GG-X cart |

The textured views pack ~3.5x larger than the statue's (180 bytes): few
cells repeat. B was first capped at 128 patches (79 MiB, over 64 MiB) and
trimmed to 64 without re-tracing (`meshbake.py trim-b`: keep the cells
with the largest |A - B|^2, about the error dropping B costs).

Quality: walls, pillars, windows and the pool read; the hex floor's pattern
does not survive 384 fixed tiles and breaks into dark blotches.

Previews: `docs/meshbake/` (start node headings: truth | A | B | A+B;
`walk_start_to_pool_sim.mp4`: the walk west from the start down both steps
as the cart's schedule shows it, LCD two-frame average).

## Steps without extra bakes (FR_STEPS)

The pool is two 8-unit steps down (floor 0, -8, -16). The runtime stores
each node's floor (`fr_zq`, 2 units a count). Walking onto a node at
another height stops the player (lateral and turn speed go to zero) and
moves the eye instead, through four sub-heights built from the two baked
views only:

| sub-height | table A | table B | vertical scroll |
|---|---|---|---|
| 1/4 | old A | old B | +d/4 |
| 1/2 | old A | **new A** | A at +d/2, B at -d/2 (cross-fade by the dither flip) |
| 3/4 | new A | new A | -d/4 |
| 1 | new A | new B | 0 |

d = height change x `--step-px` (0.5 px a unit: 4 px for an 8-unit step,
the shift of content ~160 units away). Each sub-height lasts
`--step-subf` (3) frames per 8 units: an 8-unit step takes ~12 frames. The
new view is decoded during sub-height 1 and patched into B during 3, so
the step uses the existing writes and no extra blank time. During the step
up to d/2 lines of the fill tile show at the top or bottom edge.

`step_sim.py OUT` renders the same schedule on the host from the baked
layouts (GIF of the LCD's two-frame average).

Status: compiles with GBDK 4.5.0 and builds a GG-X image; not yet run on
MesenCE GG-X (not available in the bake environment).
`fr_persp_emu.py` reports `g_fr_step` and `g_fr_vscroll` for a harness.
