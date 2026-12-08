# Panorama lattice walk (Game Gear): results

Tooling: `tools/panobake/` (see its README for the commands). ROM source: `src/main_panowalk_gg.c`.

## What it is

The walkable floor is sampled on a 64-unit lattice. Every node gets a baked 360° cylindrical panorama
of 640×152 px (80 tile columns × 19 tile rows). The player turns in place freely and walks one lattice
step at a time in 8 directions. A step down onto the lower inset is a second "level": the same
column dissolve plus a vertical-scroll ramp (8 px per level). The intermediate heights are not baked.

## Test scene (original, `make_scene.py`)

- Room 512×384 with two columns.
- A sunken inset (−24) next to an east window; hazard-striped step faces.
- A west hallway.
- A sunlit courtyard behind the window.
- A low sun (el 17°) through the window, which casts a long light patch on the floor.
- Log distance fog `ln(1+d/160)/ln(1+1400/160)`.
- Tone: exposure 1.3, gamma 1.35 (dark interiors, bright sun patches).

`gltf_to_soup.py` loads any glTF or GLB (node transforms, Y-up, per-material ambient and fullbright).
The bake pipeline is mesh-agnostic.

## Numbers (sunroom, 40 nodes: 36 at level 0, 4 at level −1)

| | |
|---|---|
| cells | 60 800 |
| unique tiles, no flips | 19 309 |
| unique tiles, with H/V flips | 16 307 (26.8 %) |
| ROM | 2 code + 20 map + 32 store banks = 54 → padded to 64 banks (1 MB) |
| palette | one global CRAM: 2×16 colours, Oklab k-means plus split swap search |

## Runtime

**Turning.** Turning is hardware horizontal scroll over a 32-column name-table ring. The 80-column
panorama isn't a multiple of 32, so a ring bias of +16 is applied at each panorama seam. Tile columns
stream into 23 VRAM groups of 19 tiles.

**Frame timing.** With interrupts off, each frame runs:
- Display is off from line 168 to line 20. Fast OUTI upload runs in this window.
- During active display, input and logic run first, then a throttled 30 T/byte upload.

**Walking.** Walking settles on a column boundary, then runs an interleaved 20-column dissolve
(order 0,10,5,15,2,12,...). Each finished column is switched in at once (a one-frame tear is accepted).

## Emulator verification (Gearsystem libretro, `verify_emulator.py`, run v5)

- 870 frames: turns, walks east down into the inset (vscroll 0→8), walks back up.
- 0 stalls.
- 801 frames pixel-exact against the baked panoramas; 5 more matched per column.
- 64 frames differ, worst 640 px. All are one-frame mid-dissolve tears.
- The dissolve averages ~13 frames per step (105 frames over 8 steps). The bandwidth estimate
  (~2.9 columns per frame) suggests ~7 is reachable.

## Next ideas (not done)

- Same-xy two-height node pairs, so step transitions are purely vertical blends.
- Offline mip and LOD tiles for distant surfaces, for better whole-scene dedup.
- A LUT-driven row decoder for compressed tiles.
- A wider bank field for 64 MiB mappers.
- Faster dissolve: move the remaining C bookkeeping to asm.
