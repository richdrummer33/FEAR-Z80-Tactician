# Fixed camera, turning statue: a Game Gear ROM

## What this is

The coloured diorama statue (`hunyuan_diorama_vertical_112-optimized.glb`,
three material families measured from its texture) turns in place in the lit
room, seen from one fixed camera, on a Game Gear. The light stays put in the
room, so the statue's own shading and the shadow it casts on the floor swing
round as it turns, as on a real turntable.

**Variants** (see "Finer, higher, orbiting" below), all with the statue's
peak lightness 12.5% lower than before (see "A dimmer peak"), each checked
pixel for pixel in the emulator:

| ROM | what it adds | size |
| --- | --- | --- |
| `roms/doomguy-turntable-256-dpad-v3.gg` | the build below with the dimmer peak | 2 MB |
| `roms/doomguy-turntable-512.gg` | 512 angles (0.7 degrees apart), half the top speed | 4 MB |
| `roms/doomguy-turntable-2heights.gg` | a second ring of 256 views from eye height 18; UP/DOWN switch rings through a fade | 4 MB |
| `roms/doomguy-orbit-camera-128.gg` | the statue stands still and LEFT/RIGHT orbit the camera round it, 128 positions | 1 MB |

`roms/doomguy-turntable-256-dpad-v2.gg` is the build this document mostly
describes: **the player turns the statue with the d-pad**, RIGHT one way and LEFT the other, easing in
when a direction is pressed and out when it is released (see "Turning it with
the d-pad"). It is a **2 MB** ROM: every tile is stored once for both
directions and row-coded, and tiles stream unthrottled while the display is
off below the LCD's window (see "ROM data and bandwidth"). It has been run in
an emulator under scripted input and checked **pixel for pixel**, phase by
phase, against the packed frames: a full revolution each way (3,431 frames,
every angle reached forwards and backwards), a session of holds, taps and
reversals (1,981 frames), and 381 frames at rest. No frame was dropped and no
pixel was wrong.

`roms/doomguy-turntable-256-dpad.gg` is the first d-pad build, the same
picture in 4 MB (source at commit `1e64ee1`), and
`roms/doomguy-turntable-256.gg` turns by itself at a constant 6 frames per
angle (source at commit `ae6f2d7`).

![before and after](turntable/before-after.png)

*Left: the previous build. Right: this one, each angle's two phases averaged
as the eye sees them.*

| | |
| --- | --- |
| camera | `93.556,0.718,11` looking along yaw 88: the angle of the earlier hand-picked view (see "Matching a view" below), eye at 11 |
| statue scale | 2.6 (default 2.43), anchored at its lowest point on the floor |
| angles per revolution | 256 (1.4 degrees apart) |
| speed | player-controlled; top speed one angle per 6 frames (10 steps/s, a revolution in 25.6 s), reached through a 48-frame smoothstep ease |
| shading | lit by the room's fixed light at every angle (see "The lighting was frozen"), 5 stops per material, no spatial dither on the statue |
| temporal phases | every angle is two pictures, A and B, shown on alternate frames; on up to 24 silhouette cells per angle, pixels alternate between the two colours whose average is nearest the true edge coverage |
| palette | two palettes solved for this bake (`tools/turntable/tt_palettes.py`): one carries all 15 statue shades, the other the room plus 7 statue shades. 91.8% of cells fit one palette whole; the rest, along the silhouette, redraw about 8 pixels each with the nearest shade of the same material |
| VRAM | one shared pool of 475 tile slots, every one used at the busiest angle |
| streamed per angle | 173 to 223 tiles, mean 198, in up to 35 runs |
| name-table cells rewritten | up to 255 per angle swap (mean 204), plus up to 37 per frame for the phase flip |
| ROM | 2 MB (99 of 128 banks): 1.06 MB row-coded tile store, 0.24 MB upload streams (both directions), 0.29 MB name-table spans |
| upload rate | 46 tiles per frame while streaming (unthrottled below the window, 27-29 T per byte on it) |

Earlier builds, for comparison: `roms/doomguy-turntable-128.gg` (camera
`46,24,13.5`, default scale, 3 frames per angle, made by commit `ba9237a`), and
the first 256-angle build (4 frames per angle, frozen lighting, Bayer
dither), which is in git history at `bcbcc99`. The current tools no longer
produce either format.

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
   `rmb_transform` rz). The per-vertex light, AO and crease are re-measured
   on the turned geometry at every angle (`rmb_invalidate_static_lighting`).
   Camera is `ROOM_BUNDLE_TURNTABLE_CAM=x,y,z[,yaw]`; the shipped framing is
   `93.556,0.718,11,88`. `ROOM_BUNDLE_TURNTABLE_SHARD=k/n` bakes only angles
   k, k+n, ..., so n processes share the bake (4 shards: ~40 minutes for 256).
   Each angle is written as:
   - per-pixel abstract colour ids (`tt-NNN.ids`);
   - the statue's shading ingredients per pixel (`tt-NNN.cap`): incident
     term, light visibility, openness, crease, depth, material and a 4x4
     sub-sample coverage mask, from `rmb_capture_begin`/`rmb_capture_write`;
   - the floor's soft-shadow coverage (`tt-NNN.fcov`);
   - a PPM preview.
2. **Shade.** `tools/turntable/tt_shade.py` recomputes the statue's
   brightness from the capture and writes the two phases
   (`tt-NNN.a.ids`, `tt-NNN.b.ids`). See "Shading and anti-aliasing".
3. **Palettes.** `tools/turntable/tt_palettes.py` solves the CRAM pair for
   the shaded frames (below).
4. **Pack.** `tools/turntable/pack_turntable.py` assigns each 8x8 cell to one
   of the two palettes, encodes 4bpp tiles and lays every angle's tiles (both
   phases) out in **one shared VRAM pool**, so a tile the next angle still
   uses keeps its slot. Each stretch of angles a tile is on screen is an arc
   on the circle, holding its slot from the frame it is uploaded to its last
   angle. The arcs are coloured with slots (best fit, cutting the circle
   where fewest arcs are live), which is periodic by construction: no seam,
   and the boot image is angle 0's slots. Where a pair of angles would not
   fit the pool, phase-B cells fall back to their phase-A tile (245 of 6,144
   here). Per angle it emits the upload runs, the changed name-table cells
   for the swap, and the two flip streams. It then **replays the ROM's exact
   VRAM and name-table sequence on the host** twice round the loop, every
   phase included, counting wrong cells and any upload that would land on a
   slot on screen (`replay_mismatched_cells`, 0). It also writes the frames
   exactly as they will be shown (`shown/`), for the emulator check.
5. **Build.** `tools/turntable/build_turntable_rom.sh PACK OUT.gg` with GBDK
   4.5.0 (`$GBDK`, or `.toolchain/gbdk`).
6. **Verify.** `tools/turntable/verify_emulator.py` runs the ROM headless
   (`tools/turntable/tt_shot.c`, a libretro front end extended from
   `tools/emu/libretro_shot.c` to write every frame and read work RAM), reads
   which angle and phase the ROM says is on screen, and compares each frame
   against that picture.

## The lighting was frozen

The first 256-angle build was not actually re-lit as the statue turned. The
baker caches the per-vertex light visibility, AO, crease, normals and
stop thresholds, keyed on the scene's address and size. The turntable
rebuilds a same-sized world at the same stack address for every angle, and
the program renders the yaw-0 scene once before the turntable starts. So every
angle used the vertex lighting of yaw 0, rotated with the statue like paint,
instead of the light staying put in the room. The same bake also depended on
how it was sharded: the same angle came out up to a stop different depending
on what that process had baked first. `rmb_invalidate_static_lighting()` now
clears the cache per angle. Angle 0 is byte-identical to before, which
confirms the diagnosis; every other angle now has the room's light on it.

## Shading and anti-aliasing

`tt_shade.py`, from the captured ingredients:

- **Self-shading.** Openness (AO) and creases weigh more (0.95 and 0.80, from
  0.65 and 0.55), the incident term more (0.75 from 0.60), and a
  screen-space occlusion term darkens a surface lying just behind a nearer
  part of the statue (within 3 px, more than 1.5 units nearer). That last term
  draws the edges between overlapping parts, such as a wing over the body.
- **Peak kept, blanket removed.** Stops are set by share of the visible
  statue over the whole revolution: the darkest 15% on stop 0, the brightest
  15% on stop 4, and the middle split evenly over stops 1-3. Previously ~70%
  of the statue sat on its brightest stop.
- **Five stops, no pepper.** The free-walk palette lock had to serve every
  camera position, so it carries 3 stops per material, and the baker filled
  the gaps with a 4x4 Bayer dither. This scene has one camera and its own
  CRAM, so `tt_palettes.py` solves a pair that carries all 5 design stops:
  the dither, and its isolated dots, are gone from the statue. The solver
  minimises a fallback cost rather than counting cells, with a large penalty
  for changing material, so the cells that cannot fit lose a shade stop, not
  a hue.
- **Edge AA, spatial.** A silhouette pixel the statue only partly covers
  (from the 4x4 coverage mask) takes whichever available colour, a stop of
  its material or the room colour behind, is nearest the coverage-weighted
  mix of the two.
- **Edge AA, temporal.** In the silhouette cells where that helps most (up
  to 24 per angle), the pixel alternates between the two colours whose
  average is nearest the mix, in a checkerboard so an edge never blinks as a
  block. On the Game Gear's slow LCD, and to the eye at 60 Hz, that reads as
  the in-between shade.

### Why not temporal dithering everywhere

The obvious version shows phase A and phase B of the *whole* statue on
alternate frames, replacing the spatial dither with a temporal one. It does
not fit. Each phase of an angle needs about 215 distinct tiles, and the two
phases together about 390. Two consecutive angles, which must both be
resident when the swap happens, would need about 700 against a pool of 475.
Streaming phase B in instead of holding it is bounded by the VDP: about 56
tiles per frame in active display, so a ~175-tile phase change takes 3 to 4
frames, which caps the flip at about 7.5 Hz. That is a visible shimmer, not
a blend. So the shading uses real colours (5 stops) for the gradients, and
the temporal phase is spent where palette colours cannot reach: partial
coverage along the silhouette.

The floor's soft cast-shadow edge has the same spatial dither. `tt_shade.py
--floor` re-dithers it temporally (the complementary threshold in phase B),
but at this framing it needs more VRAM than there is, so the shipped build
keeps the floor as baked.

## How the ROM runs

- **Shared pool, safe slots.** The next angle's new tiles only ever go to slots
  neither phase on screen is using, so they stream in while the picture is
  shown, untouched. The pool is 475 slots: the 448 below the name table at
  0x3800, plus the name-table rows the Game Gear never shows (rows 0-2 and
  21-27; its 160x144 window is rows 3-20), plus 0x3F20-0x3FFF. No sprites
  are used, so the only sprite-table byte the VDP reads is the 0xD0
  terminator at 0x3F00.
- **Phase flip.** Each frame starts by rewriting only the cells that differ
  between the angle's phases (up to 37 words).
- **Atomic swap.** Once an angle's tiles are in and the current angle has had
  its 6 frames, the changed name-table spans are written below the LCD's
  window (from line 168, with the display off), in place of a B -> A flip, so
  every angle starts in phase A. A half-drawn angle is never shown.
- **Two streaming speeds, paced by the V counter.** The GG's LCD shows lines
  24-167 of the VDP's 192. Each frame's work starts at line 168: the display
  is turned off, the name table is rewritten, and tiles stream unthrottled
  through lines 168-191, VBlank and lines 0-14 of the next frame. At line 22
  the display goes back on and tiles stream at 27-29 T per byte, inside the
  VDP's safe rate during active display, until line 168. Before each tile the
  stream checks the V counter; it resumes next time mid-run if need be (the
  cursor keeps the VRAM address). The loops are in assembly.
- **Fixed cadence.** Every angle takes at least 6 frames whatever its size
  (the d-pad build's top speed; the auto-spin build uses exactly 6).
  (At 4, 31% of angles needed more time: this build uploads ~20% more per
  angle than the previous one.) An angle whose tiles are not in time waits
  and is counted in `g_tt_late`; over two revolutions in the emulator that
  count is 0.
- **Interrupts off, V counter polled.** See "Hardware traps" below.

LEFT and RIGHT turn it; see "Turning it with the d-pad".

## Turning it with the d-pad

**Data.** Turning backwards needs its own stream per angle *i*: the tiles of
*i* that *i+1* does not have (the arcs whose last angle is *i*), and the
name-table spans from *i+1*'s phase B to *i*'s phase A. No new slot
assignment is needed. Everything on screen at *i+1* was also live at *i*, so
it overlapped those arcs and has other slots: the backward upload can never
touch the picture. The packer emits both directions, pointing at one shared
copy of each tile (see "ROM data and bandwidth"). Besides the forward replay, the packer replays a seeded 3,000-step
random walk in which preloads are often abandoned part way when the player
reverses (`walk_mismatched_cells`, 0).

**Motion.** A ramp position moves one step per frame toward +48 (RIGHT held),
-48 (LEFT) or 0 (neither). The speed is a smoothstep of it, so pressing
eases in over 0.8 s, releasing eases out, and reversing decelerates through
standstill. The speed accumulates into a sub-angle position that is
**rounded**, not truncated: a step is due half way to the next angle. So the
first step comes about 0.35 s after a press, a quick tap nudges exactly one
angle, and a release settles on the nearest angle.

**Streaming.** The ROM always preloads the neighbour in the direction of
travel (the way it is moving, else the way it is pushed, else the way it last
went). On a reversal it restarts the preload the other way: the abandoned
part only touched slots that are not on screen. A step is taken only from
phase B, and only once the preload is complete. A step that is due but not
ready holds the position at the threshold rather than banking the debt, so a
late step is never followed by a lurch (`g_tt_late` counts those frames; one
in the scripted session, just after a reversal).

Measured under scripted input: holding LEFT from rest, steps come 21, 10, 8
and then 6 frames apart; on release, 6, 8, 8, 20 frames apart, then it stops.

## ROM data and bandwidth

Three changes, each checked pixel for pixel in the emulator under the same
scripted input and recorded for comparison. Measured with
`tools/turntable/upload_rate.py` (tiles uploaded per frame while streaming).

| stage | ROM data | ROM | tiles per frame |
| --- | --- | --- | --- |
| 0: first d-pad build | 3.57 MB | 4 MB | ~50 (not measured with this tool) |
| 1: one shared tile store | 2.15 MB | 4 MB | 49.7 |
| 2: row codec | 1.60 MB | 2 MB | 43.0 |
| 3: unthrottled below the window | 1.60 MB | 2 MB | 46.0 |

At 6 frames per angle every stage has room to spare: the biggest angle (223
tiles) needs under 5 frames of streaming at 46 tiles a frame, and no step
was late.

**1. One shared tile store.** Each tile used to sit in ROM twice: in the
forward stream of the angle where it appears and in the backward stream of
the angle where it disappears. Now the tile data lives once in a store of raw
16 KB banks appended after the linked ones (`tools/turntable/place_store.py`
patches its first bank number into the ROM) and read through mapper frame 2
(0x8000). Each direction's stream lists, per tile, its VRAM run and its
address in the store. Most tiles stay on screen for one or two angles, so
both uses fall in nearby store banks; a stream is split into one part per
store bank it touches.

**2. Row codec.** Each store bank starts with its own table of the 256 most
common 4-byte tile rows, stored as four 256-byte planes so a row byte is one
`LD A,(DE) / INC D` away. A tile is a mask byte plus, per row, a table index
(1 byte) or the row itself (4 bytes). The bank's rows recur: 44% of rows hit
its table, and the store shrinks from 1.63 MB to 1.06 MB. The decoder writes
as it decodes, 27 T per table byte and 29 T per literal byte, so it keeps
the active-display safe rate without NOP padding to fill; it keeps its
cursor in the alternate registers. The cost is per-row branching: a tile
takes ~5.6 lines instead of ~4.9.

**3. Unthrottled below the window.** Lines 168-191 and 0-23 are rendered by
the VDP but not shown on the GG's LCD. With the display switched off there,
nothing limits VRAM access from line 168 to line 22: 118 lines a frame,
VBlank included. A second copy of the decoder runs there with no padding (16
T per literal byte with `OUTI`, 23 per table byte); the throttled one runs
from line 22 to 168. The gain is smaller than the window suggests: in the
blank window the decoder's own per-row work, not the VDP, sets the pace
(~4.6 lines a tile). A raw-tile stream (stage 1's format) would gain more
there, about a quarter, at the cost of the ROM space stage 2 saves.

The packer decodes every emitted stream on the host, as the ROM will, and
checks it against the slot plan before writing anything.

**Considered and dropped, by measurement** (`tools/turntable` corpus, 256
angles): matching tiles across horizontal and vertical flips finds 1.2% more
duplicates and saves 0.3% of uploads; reusing a tile slot within one frame
would cost a re-upload every frame, which bandwidth cannot pay.

## A dimmer peak

The statue's five stops per material span Oklab lightness 0.29 to 0.79. At
the top of that band the Game Gear's 4-bit channels clip: the main
material's two brightest stops were `[14,6,5]` and `[15,9,8]`, red pinned at
the ceiling, so the lit side of the statue, seen head on, lost the steps
that carry its shape and went pastel. `gg_palette_design.mjs` now takes
`--hero-l-ceil`; the turntable's palette (`tools/generated/turntable_hero_palette.json`)
uses 0.69125, 12.5% under the default, and spreads the same five stops over
the shorter band. No channel reaches 15 now (top stops `[14,7,5]`,
`[11,9,7]`, `[8,10,6]`), every adjacent pair still differs by at least
0.056 in lightness, the room is unchanged, and the palette fit and ROM size
are the same as before. The shared `hero_colour_palette` is unchanged.

![before and after](turntable/peak-before-after.png)

*Top: before. Bottom: peak 12.5% lower. Phases averaged.*

## Finer, higher, orbiting

**512 angles.** The odd angles were baked into the even ones' directory
(the even ones are the 256-angle bake: same yaws). The surprise is the
cost: halving the step hardly shrinks a step's upload, 189 tiles on average
against 198, because a tile is replaced whenever any of its 64 pixels
changes, and a 0.7 degree turn still moves the outline through most cells.
So the data nearly doubles (3.05 MB, 188 of 256 banks) and, at the same
bandwidth, the top speed halves: 6 frames per angle is clean (full turn each
way, 6,281 frames, no late step); at 4 frames per angle 182 steps ran late,
which shows as stutter. Smoother, slower.

**Two heights.** A second ring of 256 views from eye height 18 (the renderer
has no pitch, so a higher eye sees the statue lower in the frame, more floor
and a look down onto it). Both rings share one palette solved over both
(`tt_palettes.py` on a directory linking both rings' frames), so the CRAM
never changes. The second ring is packed with `--prefix tth` and linked into
the same ROM (`build_turntable_rom.sh PACK OUT.gg PACK2`, which compiles
with `TT_TWO_RINGS`): the ROM reads the ring on screen through a table of
its pointers. Each ring's store has its own base byte.

A switch cannot stream like a step: none of the other ring's tiles are in
VRAM, and the new picture needs most of the 475 slots the old one is using.
So it cuts. The packer emits an **entry point** every 2 angles
(`--entries 2`): every tile on screen at that angle (pointers into the
store, so no tile is stored twice) and its full name table, 1.4 KB each. On
UP or DOWN the palette fades to black over 8 frames (precomputed levels,
written below the window), the ROM snaps to the nearest entry angle,
streams its ~260 tiles with the display off (about 4 frames), writes the
name table, and fades back in: about 20 frames, a third of a second. The
statue keeps turning through the fades. ROM: 3.39 MB of data, 209 of 256
banks. Checked over 3,761 frames with seven switches (turning either way,
and at rest): every frame outside the switch windows matches its ring's
picture; 4 steps ran late, each the first step after a cut made mid-turn.

**Orbiting camera.** `tools/turntable/orbit_bake.py` bakes the statue
standing still and the camera on a circle round it (radius 28, eye 11,
always facing the statue's pivot): 128 positions. It is just another ring
of views, so the packer and ROM take it unchanged, and LEFT/RIGHT now walk
the camera round. The whole background moves, yet it costs the same as the
turntable: 212 tiles a step (turntable 198), 853 KB, 6 frames per view with
no late step, pixel-exact over a full orbit each way. The orbit is centred
on the pivot, not on the diorama's bulk, so on one side it frames tight.

## Free roam: what it would cost

The question was how finely a camera could roam round a still statue,
keeping it the subject. Measured on the bakes above
(`tools/turntable/tile_metric.py` on raw ids; the packer for ROM bytes):

| ring | views | new tiles per step | ROM per view |
| --- | --- | --- | --- |
| turntable | 256 | 198 | 6.2 KB |
| turntable | 512 | 189 | 6.0 KB |
| high ring (with entries) | 256 | 174 | 6.3 KB |
| orbit camera | 128 | 212 | 6.7 KB |
| orbit camera, raw ids, every 2nd / 4th view | 64 / 32 | 186 / 188 | |

Two numbers govern everything, and neither depends on how far apart the
views are:

- **ROM: about 6.5 KB a view.** 4 MB (the mapper's 256 banks, less ~0.4 MB
  of code and tables) holds about 550 views. Finer spacing does not make a
  view cheaper.
- **Time: about 5-6 frames a step** at 46 tiles a frame, again whatever
  the step size. The camera moves about 10 views a second; a finer lattice
  moves slower through the world.

So the budget is a lattice of ~550 views in (orbit angle, distance,
height), e.g. 128 angles x 4 rings (two distances x two heights), or 64 x
8. Within a ring the camera glides as in these ROMs; between rings it cuts,
as the two-height ROM does, unless:

- **Seamless steps between rings** need the slot plan solved on the grid,
  not round a loop: every view's tiles in slots that are free in each of its
  neighbours. That costs one more upload stream per extra neighbour (~1 KB
  a view), not more tiles, since the store is shared. It is the next thing
  to try. Whether the colouring still fits 475 slots on a grid is the open
  question.
- **Keeping the statue the subject** is a choice of lattice: aim every view
  at the statue, keep the distances where it fills most of the frame (it
  is what makes a step expensive anyway, so the background costs little
  extra), and centre the orbit on its bulk.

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

## Hardware traps found on the way

Each produced a picture that was *almost* right, which is why the
pixel-exact emulator check is worth keeping.

**Polling the VDP status flag for VBlank loses frames.** The first build waited
on bit 7 of the status port and ran at less than half speed with no error
anywhere: a status read that lands as the flag is set clears it unseen, and
the whole frame is missed. Measured in the emulator, a loop iteration was
taking 2-3 frames even with almost no work in it. The ROM now waits for the V
counter (port 0x7E). It visits each line below 0xD5 once per frame and a
line lasts 228 T, far longer than the poll loop, so it cannot be stepped over.

**Two reads of the V counter in one test.** A wait written as `while (v < 22
|| v >= 168)` with `v` read twice can see 0xFF on the first read and 0x00 on
the second, pass both tests, and turn the display on at line 0: an extra loop
iteration, every dozen frames or so. Each wait now reads the counter once.

**GBDK's `DISPLAY_ON` re-enables interrupts.** `__WRITE_VDP_REG` ends with an
unconditional `EI`, so every earlier build ran GBDK's VBlank handler each
frame, despite disabling interrupts before it. It was harmless while the
stream always finished before line 192. Once a tile could be in flight at
VBlank, the handler (which writes the sprite table) redirected the rest of
that tile and the run after it to 0x3F00, wrapping into slot 0. Interrupts
are now disabled after `DISPLAY_ON`, and the display is toggled in the loop
by writing register 1 directly.

**The cartridge header overwrote data.** `makebin` writes the 16-byte
"TMR SEGA" header at 0x7FF0, the end of bank 1, over whatever the linker put
there. Once a stream landed at the end of bank 1 its last bytes were header.
`bankpack -reserve=1:10` keeps those bytes free. (The released builds were
not affected: their bank 1 stopped short of 0x7FF0.)

**Default sprite registers drew stray sprites out of the tile buffers.** No
sprites are used, and the 0xD0 terminator is written at 0x3F00, but with
start-up register values the VDP still drew 8x8 sprites whose patterns come
from slots 256 and up -- exactly where the streaming buffers live. They showed
as single wrong cells, some not cell-aligned, changing as tiles streamed. R5
(sprite table at 0x3F00) and R6 (sprite patterns from 0x0000) are now set
explicitly at boot, and every frame matches.

## Not done yet

- **Real hardware.** Verified in Gearsystem 3.9.16 only. Gearsystem does not
  model VDP access timing, so the 27-29 T active-display rate is argued from
  the hardware documentation (26 T is the commonly quoted minimum), not
  observed. Nor is the display toggle: the ROM switches the display off at
  line 168 and on at line 22, two lines before the window, and a
  cycle-accurate emulator (MesenCE) or a flash cart should confirm both.
  Gearsystem drew line 24 blank whenever the display came on during line 23,
  which is why the unthrottled stream stops at line 15. Also unchecked: tiles
  stored in the unshown name-table rows and behind the sprite-table
  terminator.
- **CI.** Nothing here runs in a workflow yet: it needs GBDK (untracked since
  `59f13e3`) and a built libretro core, the same gap `tools/emu/` already
  records.
- **The bake is slow**: with capture on, ~14 s per angle per core, because
  each angle re-runs the statue's static-light pass on the turned mesh.
  Sharding spreads it over cores (256 angles in ~15 minutes on 4). Shading changes need no re-bake: they run
  on the capture in under a minute.
- **The flicker on real hardware.** The temporal phases rely on the LCD's
  slow response to blend. An emulator, a capture or a fast modern screen
  shows the alternation more plainly than a Game Gear would.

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
   -lm -o build/tt/bake
mkdir -p build/tt/c256
for k in 0 1 2 3; do
  ROOM_BUNDLE_TURNTABLE=256 ROOM_BUNDLE_TURNTABLE_CAM=93.556,0.718,11,88 \
  ROOM_BUNDLE_TURNTABLE_SHARD=$k/4 ./build/tt/bake build/tt/c256 \
    > build/tt/c256/shard$k.log &
done; wait

python3 tools/turntable/tt_shade.py build/tt/c256 build/tt/s256 --stops 5 --aa-cells 24
python3 tools/turntable/tt_palettes.py build/tt/s256 build/tt/s256_pal.json --iters 30000
python3 tools/turntable/pack_turntable.py \
  tools/generated/hero_colour_palette.json build/tt/s256_pal.json \
  build/tt/s256 build/tt/pk256 --min-frames 6
GBDK=/path/to/gbdk tools/turntable/build_turntable_rom.sh build/tt/pk256 build/tt/tt256.gg

cc -std=c99 -O2 -o build/tt/tt_shot tools/turntable/tt_shot.c -ldl
# TT_INPUT holds buttons over frame ranges: here a full turn each way.
# TT_STATE_LAG=1: this ROM's frame work starts at line 168, so at an emulator
# frame boundary its state already names the next frame's picture.
TT_STATE_LAG=1 TT_INPUT="30-1660:R,1700-3330:L" python3 tools/turntable/verify_emulator.py \
  build/tt/tt_shot /path/to/gearsystem_libretro.so build/tt/tt256.gg build/tt/tt256.noi \
  tools/generated/hero_colour_palette.json build/tt/pk256/shown 1 build/tt/verify256 20 3450
# Tiles uploaded per frame while streaming:
python3 tools/turntable/upload_rate.py build/tt/tt256.gg build/tt/tt256.noi \
  build/tt/pk256 /path/to/gearsystem_libretro.so
```

The variants (the verifier takes the second ring's frames from
`TT_RING1_FRAMES`, and prints the ranges of mismatched frames, which for the
two-height ROM are its fades):

```sh
D=tools/generated/turntable_hero_palette.json
node tools/glb_rmb/gg_palette_design.mjs tools/generated/doomguy_mesh_palette.json \
  tools/generated/turntable_hero_palette --hero-l-ceil 0.69125
# shade, palettes and pack as above, with --design $D on tt_shade.py and
# tt_palettes.py and $D as the packer's first argument.

# 512 angles: link c256's angle k as c512's angle 2k, then bake the odd ones.
for k in 1 3 5 7; do
  ROOM_BUNDLE_TURNTABLE=512 ROOM_BUNDLE_TURNTABLE_CAM=93.556,0.718,11,88 \
  ROOM_BUNDLE_TURNTABLE_SHARD=$k/8 ./build/tt/bake build/tt/c512 &
done; wait

# Two heights: bake c256h at eye 18 (CAM=93.556,0.718,18,88), shade both
# rings, solve one palette over a directory linking both (ring 2 as angles
# 256-511), then
python3 tools/turntable/pack_turntable.py $D both_pal.json s256 pkL --min-frames 6 --entries 2
python3 tools/turntable/pack_turntable.py $D both_pal.json s256h pkH --min-frames 6 --entries 2 --prefix tth
tools/turntable/build_turntable_rom.sh pkL ttLH.gg pkH

# Orbiting camera:
python3 tools/turntable/orbit_bake.py build/tt/bake build/tt/o128 128 28 11
```

`tt_shade.py` options set the look: `--dark`/`--peak` (shares on the bottom
and top stop), `--ao`, `--crease`, `--incident-weight`, `--ssao`,
`--aa-cells` (0 for spatial AA only, no temporal phase), `--stops 3` for the
locked palette's 3 stops with half stops shown temporally. On the packer,
`--min-frames` sets the frames per angle (raised if its tile budget needs
more) and `--hold` forces it; check `g_tt_late` in the emulator if you force
it lower. `tools/turntable/contact_sheet.py` renders any bake directory as a
sheet.

Captured from the emulator and the packed frames: `turntable/emulator-sheet.png`
(every 16th angle, phases averaged), `turntable/emulator-revolution.gif` (one
revolution, one frame per angle, phases averaged) and
`turntable/before-after.png`.
