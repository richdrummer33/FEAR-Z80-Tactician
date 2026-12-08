# Free-roam statue on a 64 MiB GG-X cart

A walkable view around the statue. The statue is static; the player moves on
the floor and turns through 512 view angles.

## Controls

| Input        | Action                         |
| ------------ | ------------------------------ |
| D-pad up/down | walk forward / back           |
| D-pad left/right | turn                       |
| Button 1 / 2 | strafe left / right            |

Speeds are set in world units per second (walk 8, strafe 6) and turn steps
per frame (2 of 512). They are converted to lattice units per frame when the
data is packed (`fr_motion.h`), so they do not depend on the lattice spacing
or the angle step. Speed ramps over 10 frames, and the player slides along
blocked nodes.

## How it works

* **Bake.** A lattice of 6,601 camera positions, 1 world unit apart
  (`tools/freeroam/lattice.py`, `bake_lattice.sh`). Each position gets a
  512 x 144 cylindrical panorama. Pixel column x looks along x/512 of a turn.
  Panoramas are shaded with the turntable thresholds.
* **Pack** (`pack_freeroam.py`). Two hardware palettes are solved over a
  sample of panoramas (`tt_palettes.py`). Every distinct 8x8 tile is stored
  once, row-coded as in the turntable: 623,484 tiles across 884 banks. Each
  node's record holds 64 columns x 18 tile refs plus palette bits. The data
  is 39.9 MiB, from bank 16 onward, all read through slot 2 with 16-bit
  banks.
* **ROM** (`build_freeroam_rom.sh`, `ggx_build_rom.py`). Produces a 64 MiB
  image with the marker `GGX1-16K-BANKED!` at 0x7FD0.
* **Runtime** (`src/main_freeroam_gg.c`).
  * Tile cache: 448 VRAM slots, with reference counts, a hash over tile refs
    and a clock allocator.
  * Columns: 32 map columns are staged around the view.
  * Turning scrolls the background one pixel at a time, only into columns
    that are ready.
  * Moving to a new lattice node stages the new view off screen, then writes
    the visible name-table span in one blank (an asm OUTI chain, ~90 lines).
  * Frame structure: display off from line 0xA8 to 0x14. That period
    carries the commit, scroll and fast uploads. Input, movement, swap start
    and slower uploads run with the display on.

## Running

The cart needs the GG-X mapper (MesenCE GG-X: mapper enum 3,
`gg_supports_mapper(3) == 1`). The MesenCE core refuses a tagged image on
any other mapper. An emulator that ignores the tag and maps the cart
Sega-style boots to an explanatory screen instead: the ROM checks a
signature in bank 256 before it starts.

Test harness:

    python3 tools/freeroam/fr_emu.py libmesengg.so ROM.gg PACK_DIR FRAMES \
        [--script walk.txt] [--png-dir DIR]

It drives the ROM, rebuilds the expected view from the pack for the node and
scroll the ROM reports, and counts frames that differ.

## Verification (MesenCE native, this build)

* **Pilot (100 nodes, 8 MiB):** 400-frame walk/turn/strafe script on 4
  power-on seeds, 0 mismatched frames.
* **Full 64 MiB cart:** 1,800-frame script over 54 nodes; 42 of 1,777
  frames differ from the expected view.
  * One cache overflow during a swap (frame 212) showed a mixed picture for
    3 frames.
  * A stale 8x8 cell (49 px) followed for ~35 frames, until its column was
    restaged.
  * One frame had its first line late.
  * Every other frame matches.

## Known limits / next steps

* Cache overflow on very busy swaps: the window plus the old picture can
  need more than 448 slots. It is handled by a forced partial commit.
* The cylindrical panorama is shown unwarped (about 112 degrees across 160
  px), so straight walls bow.
* `move()` is still SDCC C, at about 30-45 lines a frame while moving.
