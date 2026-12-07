# Fixed camera, turning statue: a Game Gear ROM

## What this is

The coloured diorama statue (`hunyuan_diorama_vertical_112-optimized.glb`,
three material families measured from its texture) turns in place in the lit
room, seen from one fixed camera, on a Game Gear. The light stays put in the
room, so the statue's own shading and the shadow it casts on the floor swing
round as it turns, as on a real turntable.

`roms/doomguy-turntable-256.gg` is the current build. It has been run in an
emulator and checked **pixel for pixel** against the host bake over a full
revolution: 1,081 consecutive frames, all 256 angles, no frame dropped, no
pixel wrong. Over two revolutions every angle stayed on screen for exactly 4
frames, and no angle was late.

| | |
| --- | --- |
| camera | `93.556,0.718,11` looking along yaw 88: the angle of the earlier hand-picked view (see "Matching a view" below), eye lowered from 16 to 11 |
| statue scale | 2.6 (default 2.43), still anchored at its lowest point on the floor, so the same slice of the model meets the floor |
| angles per revolution | 256 (1.4 degrees apart) |
| frames per angle | 4, fixed, so the speed is constant |
| speed | 15 angle steps/s, one revolution every 17.1 s (the 128-angle build took 6.4 s, so this is 62.5% slower) |
| palette | the locked pair in `assets/gg-hero/doomguy-bg-palettes.json`: 3 materials x 3 stops, statue unlit. All 92,160 cells over the 256 angles fit one palette directly |
| screen | the statue now covers most of the frame: only 59 of 360 cells never change, and an angle uses up to 252 distinct tiles |
| VRAM | one shared pool, at most 436 of 448 pattern slots |
| streamed per angle | 137 to 191 tiles, mean 165, in up to 104 runs |
| name-table cells rewritten per angle | up to 247 (mean 201), in up to 25 spans |
| ROM | 2 MB, ~1.5 MB of it the per-angle stream |

The 128-angle build (`roms/doomguy-turntable-128.gg`, camera `46,24,13.5`,
default scale) is kept for comparison. It was made by commit `ba9237a`, whose
packer and ROM used the A/B buffer scheme described there; the current tools
no longer produce that format.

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
   `ROOM_BUNDLE_TURNTABLE_CAM=x,y,z[,yaw]`; the shipped framing is
   `93.556,0.718,11,88`. `ROOM_BUNDLE_TURNTABLE_SHARD=k/n` bakes only angles
   k, k+n, ..., so n processes share the bake (4 shards: ~10 minutes for 256). Each angle is written as
   per-pixel abstract colour ids (`tsp_host_composite_write_colour_ids`, the
   same alphabet the palette probe and the lock use) plus a PPM preview.
2. **Pack.** `tools/turntable/pack_turntable.py` assigns each 8x8 cell to one
   of the two locked palettes, encodes 4bpp tiles and lays every angle's tiles
   out in **one shared VRAM pool**: a tile the next angle still uses keeps its
   slot, and a new tile takes the lowest free slot that the angle on screen
   does not use. Because the loop wraps, the slot assignment is iterated until
   angle 0 after angle 255 lands where the boot image put it (3 iterations), so
   there is no seam. Per angle it emits the upload runs and only the
   name-table cells that change, merged into row spans across gaps of up to two
   cells. It then **replays the ROM's exact VRAM and name-table sequence on
   the host** twice round the loop, counting wrong cells and any upload that
   would land on a slot on screen (`replay_mismatched_cells`, 0).
3. **Build.** `tools/turntable/build_turntable_rom.sh PACK OUT.gg` with GBDK
   4.5.0 (`$GBDK`, or `.toolchain/gbdk`).
4. **Verify.** `tools/turntable/verify_emulator.py` runs the ROM headless
   (`tools/turntable/tt_shot.c`, a libretro front end extended from
   `tools/emu/libretro_shot.c` to write every frame and read work RAM), reads
   which angle the ROM says is on screen, and compares each frame against the
   host render of that angle.

## How the ROM runs

- **Shared pool, safe slots.** The next angle's new tiles only ever go to slots
  the angle on screen is not using, so they stream in while the picture is
  shown, untouched.
- **Atomic swap.** Once an angle's tiles are in and the current angle has had
  its 4 frames, the changed name-table spans are written at the start of
  VBlank. Measured in the emulator, the swap always ends by line 242, inside
  VBlank. A half-drawn angle is never shown.
- **Streaming during active display, paced by the V counter.** Tiles go out at
  28 T-states per byte (`OUTI` + 3 `NOP`), inside the VDP's safe rate outside
  VBlank. Before each tile the stream checks the V counter and stops at line
  0xBA, resuming next frame (mid-run if need be: the cursor keeps the VRAM
  address). The whole run loop is in assembly, because an angle now has up to
  104 runs and per-run C overhead would cost a frame.
- **Fixed cadence.** Every angle takes exactly 4 frames whatever its size. If
  an angle's tiles were ever not in time, it would wait a frame and count it
  in `g_tt_late`; over two revolutions in the emulator that count is 0.
- **Interrupts off, V counter polled.** See below.

START pauses and resumes; holding LEFT or RIGHT while paused lets it turn.

## Matching a view

The camera was chosen to frame the room as one earlier screenshot did (a panel
from the palette comparison sheet). No position on the free-walk lattice
matched it: the best still had 32% of room pixels wrong. The palette orbit
probe (`ROOM_BUNDLE_PALETTE_PROBE_FRAMES=<dir>` dumps each probe frame's colour
ids) matched it at radius 28, eye 16, angle 27 of 32, with 3.8% of room pixels
left over: a wall shadow wedge, most likely from older light settings, and a
1 px offset on a pillar. That gives camera `93.556,0.718`, yaw 88. With the
camera position and yaw kept, the eye was lowered to 11 and the statue scaled
from 2.43 to 2.6 to use the screen's spare height. At a few angles the wing
tips graze the edge of the frame. The statue's cast shadows on the floor stay
in view throughout.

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
- **The bake is slow**: ~9 s per angle, because each angle re-runs the
  statue's static-light pass on the turned mesh. Sharding spreads it over
  cores.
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
   -DROOM_BUNDLE_DOOMGUY_UNLIT=1 -DROOM_BUNDLE_DOOMGUY_SCALE=2.6 -Isrc -Itools \
   tools/polar_baked_composite.c tools/room_mesh_bake.c tools/room_bundle_poc_gen.c \
   -lm -o build/tt/bake-2.6
mkdir -p build/tt/b256
for k in 0 1 2 3; do
  ROOM_BUNDLE_TURNTABLE=256 ROOM_BUNDLE_TURNTABLE_CAM=93.556,0.718,11,88 \
  ROOM_BUNDLE_TURNTABLE_SHARD=$k/4 ./build/tt/bake-2.6 build/tt/b256 \
    > build/tt/b256/shard$k.log &
done; wait

python3 tools/turntable/pack_turntable.py \
  tools/generated/hero_colour_palette.json assets/gg-hero/doomguy-bg-palettes.json \
  build/tt/b256 build/tt/pack256 --min-frames 4
GBDK=/path/to/gbdk tools/turntable/build_turntable_rom.sh build/tt/pack256 build/tt/tt256.gg

cc -std=c99 -O2 -o build/tt/tt_shot tools/turntable/tt_shot.c -ldl
python3 tools/turntable/verify_emulator.py build/tt/tt_shot \
  /path/to/gearsystem_libretro.so build/tt/tt256.gg build/tt/tt256.noi \
  tools/generated/hero_colour_palette.json build/tt/b256 1 build/tt/verify256 20 1100
```

`--min-frames` sets the frames per angle (the packer raises it if its tile
budget needs more), so it sets the speed. For this bake the budget needs 4, the value shipped.
`--step 2` packs every other angle. `tools/turntable/contact_sheet.py` renders
any bake directory as a sheet.

Captured from the emulator, not the host: `turntable/emulator-sheet.png` (every
16th angle) and `turntable/emulator-revolution.gif` (one revolution, sampled
at the 15 angle steps per second the ROM shows).
