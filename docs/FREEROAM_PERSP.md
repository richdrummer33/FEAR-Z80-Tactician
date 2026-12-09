# Perspective free roam (fixed tile set)

The second free-roam design. The panorama cart (`FREEROAM_GGX.md`) streamed
60-230 new tiles per node swap and managed about 2 view updates a second
while walking. Here every view is drawn from one fixed set of tiles that
is loaded into VRAM at boot and never changes, so a view swap uploads no
tiles at all: it is only a name-table rewrite.

## Controls

| Input | Action |
| --- | --- |
| D-pad up/down | walk forward / back (8 world units / s) |
| D-pad left/right | turn (2/512 of a turn a frame) |
| Button 1 / 2 | strafe (6 world units / s) |
| Start (held) | sprint, 2x walk and strafe |

Every speed eases in and out over about 10 frames (sprint over 20).

## Pipeline

1. `persp_poses.py LATTICE OUT [--region X0 Y0 X1 Y1] [--headings 64]`: the
   lattice (optionally a crop, renumbered), and one pose per node and heading.
2. `bake_views.sh POSES OUT [JOBS] [CHUNK]`: planar 160 x 144 renders
   (`ROOM_BUNDLE_VIEWS`, focal 80 = 90 degrees across, true perspective),
   shaded with the turntable settings, in resumable chunks.
3. `persp_tiles.py DESIGN LOCK train VIEWS TILES`: the fixed set, K = 410:
   every flat tile that occurs, plus weighted k-means medoids where each tile
   may match in any of its four flips (the name table's flip bits make a
   410-tile set behave like ~1,600 shapes).
   `persp_tiles.py DESIGN LOCK snap VIEWS TILES`: every view, cell by cell,
   to its nearest (tile, flip): 360 name words a view.
4. `pack_persp.py DESIGN LOCK LATTICE TILES OUT`: the views as op streams
   (copy a run from 1, 20, 21 or 19 words back; a literal word; or one of 64
   common words), a 4-byte index per view, the tile bank, headers.
5. `build_freeroam_rom.sh PACK OUT.gg SIZE` with `FR_MAIN=main_fr_persp_gg.c`.
6. `fr_persp_emu.py LIB ROM PACK FRAMES --script S`: drives the ROM on native
   MesenCE and rebuilds each frame from the pack alone, pixel for pixel.

## Runtime (`src/main_fr_persp_gg.c`)

* Display on (lines 0x10-0xA8): input, movement, and when the node or the
  nearest baked heading changes, the new view's stream is decoded (asm) to
  720 bytes of RAM.
* Blank (display off, 0xA8-0x10): the decoded view is written to the name
  table, 18 rows x 22 map columns (the edge columns repeated either side
  for the scroll), ~55 lines of OUTI; then the scroll. A frame whose work
  ran late, or a blank that starts after 0xC0, keeps the write for the next
  blank. Writes measured end by 0xFD; the display comes back on at 0x10, 8
  lines before the first LCD line (0x18), which absorbs the emulator's
  occasional late step (at 0x14 one frame in ~1,500 lost its top row).
* Turning: 64 baked headings, 5.6 degrees apart; between them the hardware
  scroll moves the nearest one by the remainder (one 1/512 step is ~0.98 px).
  The scroll is exact at the centre and off by up to ~4 px at the screen
  edges until the next heading arrives.

## Pilot (25 x 25 nodes, 40,000 views)

* 410 tiles; views average 164 bytes (p95 318); 6.7 MiB.
* MesenCE native, 1,000-frame walk / turn / strafe / sprint script:
  0 of 969 checked frames differ from the pack.
* The view is current on 79% of frames and at most 2 frames behind on 98%.

## Front of the room (1,534 nodes, 98,176 views)

* Region x 52..100, y -26..14 (the statue and the walls around it); bake
  ~34 ms/view on 4 jobs, run in resumable 6,000-view chunks.
* Snap to the same 410 tiles: mean squared error 0.43, 56.6% of cells exact.
* Views average 180 bytes (p95 385, max 557); 17.7 MiB, in a 32 MiB cart.
* MesenCE native, 1,500-frame script (walk to the statue, turn, strafe both
  ways, sprint, back up): 0 of 1,469 checked frames differ, on 5 seeds.

## Temporal dither (pilot, 40,000 views)

* Shading `--stops 5 --half --floor --truth`: each half stop is the stop
  above in phase A and below in phase B; `--truth` keeps the continuous
  image. 384 tiles trained on both phases (`persp_tiles.py ... train
  --phases ab --k 384`), so the B name table fits at VRAM 0x3000.
* `persp_tiles.py ... pairsnap`: per cell the tile pair whose average is
  nearest the truth (a = nearest(T), b = nearest(2T - a), refit); a cell
  gets its own B only if that saves 0.05 per pixel, at most 128 a view.
  Error per pixel against the truth: single 0.38, dithered 0.26.
* Pack: B is a patch list after A's stream (count, then gap / word); views
  average 57 patches. 13.4 MiB for the pilot.
* ROM (FR_DITHER): A at 0x3800, B at 0x3000, register 2 flips every frame.
  A new view: A written and shown, B patched in RAM while the display is
  on, B written and shown the next blank.
* MesenCE, 1,000-frame walk: 0 of 973 frames differ from the pack (phase
  included); view changes as quick as without dither.

## Bake speed

* Profile: the baker's start-up (floor contact grid, statue vertex
  lighting) is ~8 s a process; a view renders in ~2.5 ms. Shading was
  ~20 ms a view, now ~9 (whole-array silhouette AA, byte-identical).
* `stream_bake.py POSES OUT {shade|pairsnap}`: one baker per worker
  streams views down a pipe (ROOM_BUNDLE_VIEWS_STREAM), shading and
  pair-snapping in memory with a cache of cells already matched (85-90%
  hits); only name words are kept (1.4 KB a view instead of ~0.67 MB on
  disk). Outputs are identical to the file pipeline.

## Known limits

* `move()` is SDCC C at ~40 lines a frame; with a decode (~80-100 lines) a
  swap frame overruns the window and the write waits one blank. A view
  change therefore takes 1-2 frames.
* Phases A and B of the shading are identical with the current options, so
  there is no temporal dither yet.
* The statue posterizes; up close its outline steps in 8-px cells.
