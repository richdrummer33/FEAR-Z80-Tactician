# Fixed camera, turning statue: a Game Gear ROM

## What this is

The coloured diorama statue (`hunyuan_diorama_vertical_112-optimized.glb`,
three material families measured from its texture) turns in place in the lit
room, seen from one fixed camera, on a Game Gear. The light stays put in the
room, so the statue's own shading and the shadow it casts on the floor swing
round as it turns, as on a real turntable.

`roms/doomguy-turntable-128.gg` is the build. It has been run in an emulator
and checked **pixel for pixel** against the host bake over a full revolution:
401 consecutive frames, all 128 angles, no frame dropped, no pixel wrong.

| | |
| --- | --- |
| angles per revolution | 128 (2.8 degrees apart) |
| frames per angle | 3, fixed, so the speed is constant |
| speed | 20 angle steps/s, one revolution every 6.4 s |
| palette | the locked pair in `assets/gg-hero/doomguy-bg-palettes.json`: 3 materials x 3 stops, statue unlit. Every one of 23,040 cells over the 128 angles fits one palette directly; no substitution or nearest-colour fallback was needed |
| static screen | 188 of 360 cells never change and are written once at boot |
| dynamic screen | 174 cells in 14 row spans: the statue and the floor its shadow sweeps |
| VRAM | 179 resident tiles + 2 x 114 streaming buffers = 407 of 448 pattern slots |
| streamed per angle | 80 to 114 tiles, mean 96 |
| ROM | 512 KB, ~440 KB of it the per-angle stream |

## Why fixed camera

`IDEAS.md` parked this, and `DOOMGUY_BG_PALETTE_LOCK.md` measured why it is the
lever that matters: on the free-walk lattice almost every tile changes between
neighbouring camera states, so a move costs nearly a full-screen upload (~178
tiles), and incremental uploading saves only ~6%. With the camera fixed, half
the screen never changes at all, and the half that does is bounded by the
statue and its shadow.

## How it is made

1. **Bake.** `ROOM_BUNDLE_TURNTABLE=<angles>` in `tools/room_bundle_poc_gen.c`
   re-makes the hero-chamber world once per angle with the statue rotated about
   its own vertical axis (`g_doomguy_yaw_deg`, fed into the statue's
   `rmb_transform` rz), so AO, creases and the cast shadow are re-measured on
   the turned geometry rather than rotated as a picture. Camera is
   `ROOM_BUNDLE_TURNTABLE_CAM=x,y,z[,yaw]`; the shipped framing is `46,24,13.5`,
   32 units from the statue with the eye at its hips. Each angle is written as
   per-pixel abstract colour ids (`tsp_host_composite_write_colour_ids`, the
   same alphabet the palette probe and the lock use) plus a PPM preview.
2. **Pack.** `tools/turntable/pack_turntable.py` assigns each 8x8 cell to one
   of the two locked palettes, encodes 4bpp tiles, splits the screen into static
   cells and dynamic row spans, chooses the resident tile set (static tiles plus
   the dynamic tiles used by the most angles, as many as keep
   resident + 2 x worst upload inside 448 slots), and emits GBDK C. It then
   **replays the ROM's exact VRAM and name-table sequence on the host** and
   counts wrong cells over the whole loop (`replay_mismatched_cells`, 0).
3. **Build.** `tools/turntable/build_turntable_rom.sh PACK OUT.gg` with GBDK
   4.5.0 (`$GBDK`, or `.toolchain/gbdk`).
4. **Verify.** `tools/turntable/verify_emulator.py` runs the ROM headless
   (`tools/turntable/tt_shot.c`, a libretro front end extended from
   `tools/emu/libretro_shot.c` to write every frame and read work RAM), reads
   which angle the ROM says is on screen, and compares each frame against the
   host render of that angle.

## How the ROM runs

- **Double-buffered tiles.** Angle *i* streams into buffer *i & 1* while angle
  *i-1*, in the other buffer, stays on screen untouched.
- **Atomic swap.** Once an angle's tiles are resident, its name-table spans are
  written at the start of the next VBlank (~43 lines, inside the 70-line
  VBlank). A half-drawn angle is never shown.
- **Streaming during active display.** Tiles go out at 28 T-states per byte
  (`OUTI` + 3 `NOP`), inside the VDP's safe rate outside VBlank, so streaming
  is not confined to VBlank. That is what makes 3 frames per angle possible:
  VBlank-only streaming needed 11.
- **Fixed cadence.** Frame 0 of an angle carries the swap plus 44 tiles; frames
  1 and 2 stream 56 each (ends around line 162, a full frame's margin short of
  the next VBlank). Every angle takes exactly 3 frames whatever its size.
- **Interrupts off, V counter polled.** See below.

START pauses and resumes; holding LEFT or RIGHT while paused steps it.

## Two hardware traps found on the way

Both produced a picture that was *almost* right, which is why the
pixel-exact emulator check is worth keeping.

**Polling the VDP status flag for VBlank loses frames.** The first build waited
on bit 7 of the status port and ran at less than half speed with no error
anywhere: a status read that lands as the flag is set clears it unseen, and
the whole frame is missed. Measured in the emulator, a loop iteration was
taking 2-3 frames even with almost no work in it. The ROM now waits for the V
counter (port 0x7E) to read 0xC0. It visits that value once per frame and a
line lasts 228 T, far longer than the poll loop, so it cannot be stepped over.

**Default sprite registers drew stray sprites out of the tile buffers.** No
sprites are used, and the 0xD0 terminator is written at 0x3F00, but with
start-up register values the VDP still drew 8x8 sprites whose patterns come
from slots 256 and up -- exactly where the streaming buffers live. They showed
as single wrong cells, some not cell-aligned, changing as tiles streamed. R5
(sprite table at 0x3F00) and R6 (sprite patterns from 0x0000) are now set
explicitly at boot, and every frame matches.

## Not done yet

- **Real hardware.** Verified in Gearsystem 3.9.16 only. Gearsystem does not
  model VDP access timing, so the 28 T active-display rate is argued from the
  hardware documentation, not observed. It is the first thing to check on a
  flash cart.
- **CI.** Nothing here runs in a workflow yet: it needs GBDK (untracked since
  `59f13e3`) and a built libretro core, the same gap `tools/emu/` already
  records.
- **The bake is slow**: ~8.5 s per angle, ~18 minutes for 128, because each
  angle re-runs the statue's static-light pass on the turned mesh.
- **Temporal dithering** (`IDEAS.md`) fits naturally here: the room is static,
  so alternating two tile variants per frame on the shadow edge would cost
  name-table bandwidth only in the spans that already change.

## Reproducing

```sh
node tools/glb_rmb/convert.mjs \
  assets/gg-hero/hunyuan_diorama_vertical_112-optimized.glb \
  tools/generated/doomguy_mesh.inc \
  --name doomguy --up y --height 12.2 \
  --visual-tris 5200 --shadow-tris 200 --recess-radius 0.5 --hue-families 3
node tools/glb_rmb/gg_palette_design.mjs \
  tools/generated/doomguy_mesh_palette.json tools/generated/hero_colour_palette

cc -std=c99 -O2 -Wall -Wextra -Wpedantic -Werror \
   -DROOM_BUNDLE_DOOMGUY_GENERATED -DROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT=1 \
   -DROOM_BUNDLE_DOOMGUY_GROUNDING=1 -DROOM_BUNDLE_DOOMGUY_RAMP=3 \
   -DROOM_BUNDLE_DOOMGUY_UNLIT=1 -Isrc -Itools \
   tools/polar_baked_composite.c tools/room_mesh_bake.c tools/room_bundle_poc_gen.c \
   -lm -o build/tt/bake
mkdir -p build/tt/a128
ROOM_BUNDLE_TURNTABLE=128 ROOM_BUNDLE_TURNTABLE_CAM=46,24,13.5 \
  ./build/tt/bake build/tt/a128

python3 tools/turntable/pack_turntable.py \
  tools/generated/hero_colour_palette.json assets/gg-hero/doomguy-bg-palettes.json \
  build/tt/a128 build/tt/pack128
GBDK=/path/to/gbdk tools/turntable/build_turntable_rom.sh build/tt/pack128 build/tt/tt128.gg

cc -std=c99 -O2 -o build/tt/tt_shot tools/turntable/tt_shot.c -ldl
python3 tools/turntable/verify_emulator.py build/tt/tt_shot \
  /path/to/gearsystem_libretro.so build/tt/tt128.gg build/tt/tt128.noi \
  tools/generated/hero_colour_palette.json build/tt/a128 1 build/tt/verify128 20 420
```

`--step 2` on the packer gives a 64-angle build (217 KB stream, same 3 frames
per angle, so it turns twice as fast in coarser steps).
`tools/turntable/contact_sheet.py` renders any bake directory as a sheet.

Captured from the emulator, not the host: `turntable/emulator-sheet.png` (every 16th angle) and `turntable/emulator-revolution.gif` (one revolution, 20 steps/s).
