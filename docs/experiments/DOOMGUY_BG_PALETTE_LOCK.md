# A coloured statue in the background plane

## What this settles

A three-material statue can be drawn **entirely in the background plane**, in
**three material colours** with **three shade stops each**, over the full
free-walk lattice, with no cell violating the hardware's one-palette-per-cell
rule. `assets/gg-hero/doomguy-bg-palettes.json` holds the result.

### Which statue

Measured on `hunyuan_diorama_vertical_112-optimized.glb`, whose three
materials are measured out of its texture. **Not** the classic statue
(`FullDoomguyclassic-single-notex.glb`): that asset carries no material
information whatsoever, so its families are authored in
`FullDoomguyclassic-regions.json`, and there are currently two of them.

This matters for what transfers and what does not. The palette result is about
the colour *budget* -- families x stops, plus the room's ten abstract colours
-- so it holds for any asset that can supply three families. The classic
statue needs a third authored region before it is one of them, and the exact
drop-sets below would then want re-solving against its own geometry, since
which cells put green next to a lit floor is a question about shape.

## Why the background plane at all

Palette access on the VDP is asymmetric, not mutually exclusive. A background
name-table word carries a palette-select bit (0x0800), so a background tile may
use *either* palette; a sprite pattern can only use the second one. Baking the
statue into the background therefore buys access to both palettes — but the
choice is made per 8x8 cell, so a single cell cannot straddle them. That is the
whole constraint, and the whole difficulty.

## The budget

CRAM is 32 words of 12-bit BGR444: two 16-entry palettes. The room needs ten
abstract colours (ambient and lit variants of the semantic shades). Each statue
material family needs one entry per ramp stop. With the statue excluded from the
lighting pass, a family costs `stops` entries rather than `2 * stops`, because
there is no lit variant to carry.

| materials x stops | colours | outcome |
| --- | --- | --- |
| 3 x 5 | 36 | impossible by counting: 36 > 32 |
| 2 x 4 | 24 | 215 cells short |
| **3 x 3** | **19** | **0 cells short** |

Note what the first row means: it fails *arithmetically*, before any assignment
is attempted. No clever packing recovers it.

## Excluding the statue from the lighting pass

`ROOM_BUNDLE_DOOMGUY_UNLIT=1` is what halves the statue's palette cost, and the
place it is applied matters. `g_lit` is written by several passes in sequence —
the mesh rasteriser, the point-light pass, the soft-shadow coverage pass, the
dither sweep — so a flag applied where the statue's pixels are first written is
simply overwritten downstream. The exclusion runs as a final sweep in
`tsp_host_composite_export`, after every lighting pass and immediately before
`point_tile_encode` reads the bits. That is the only point at which it holds.

The visible cost is real: the statue no longer takes the room's light, so its
form comes entirely from its own baked ramp. In exchange it keeps its colour.

## Solving the assignment exactly

With 19 colours and two 16-entry palettes, each palette drops exactly three.
A colour dropped by both could never be drawn at all, so the two drop-sets must
be disjoint, and a cell is unsatisfiable precisely when its colour set touches
both. That makes the whole problem `C(19,3) * C(16,3) = 542,640` pairs, which
`tools/palette/exact_bg_palettes.py` enumerates. The answer is an exact
minimum, not a search result that might be one swap from better — worth having,
because the earlier annealing run (`search_bg_palettes.py`) reached the same
3 cells and could not prove they were the floor.

The optimum splits the work by role:

- **Palette 0** carries all three material families, and drops the floor
  shades (`amb:FLOOR`, `amb:NEAR`, `lit:FLOOR`).
- **Palette 1** carries the full room alphabet, and drops the green family.

So a cell showing the statue's green against a lit floor is the one conflict
the geometry can produce. It happens three times in 86,400.

## The last three cells

Spending a palette entry on three cells would be absurd, so they take a
substitution instead: the missing colour is remapped one stop along its own
ramp. The restriction that makes this safe is that the target must *already be
present in the same cell* — so the cell loses a shade boundary it was standing
next to anyway, rather than gaining a colour or shifting hue, and its colour
count cannot grow. `tools/palette/nudge_check.py` verifies all three close.

## Reproducing

```sh
cc -std=c99 -O2 -Wall -Wextra -Wpedantic -Werror \
   -DROOM_BUNDLE_DOOMGUY_GENERATED -DROOM_BUNDLE_DOOMGUY_FLOOR_MOUNT=1 \
   -DROOM_BUNDLE_DOOMGUY_GROUNDING=1 -DROOM_BUNDLE_DOOMGUY_RAMP=3 \
   -DROOM_BUNDLE_DOOMGUY_UNLIT=1 -Isrc -Itools \
   tools/polar_baked_composite.c tools/room_mesh_bake.c tools/room_bundle_poc_gen.c \
   -lm -o build/bake-lock

ROOM_BUNDLE_PALETTE_PROBE=3 \
ROOM_BUNDLE_PALETTE_SETS=build/lock/sets-3.txt \
ROOM_BUNDLE_PALETTE_PROBE_DUMP=build/lock/dump \
  ./build/bake-lock build/probe

python3 tools/palette/exact_bg_palettes.py build/lock 3
python3 tools/palette/nudge_check.py build/lock 3
```

`ROOM_BUNDLE_PALETTE_PROBE_DUMP` also writes `probe-cell-masks.txt`, the
per-cell requirement mask for one aimed frame, which is what lets the palette
decision be checked *where it happens on screen* rather than only in aggregate.

## The pattern vocabulary, which is a separate wall

The palette question is closed. The pattern question is not, and it turns out
to be the harder of the two. Measured by `tools/palette/state_transitions.py`
over the same lattice:

| | |
| --- | --- |
| distinct canonical patterns, all 240 states | 9,495 |
| occupancy, worst single state | 178 of a 180 pattern pool |
| full upload per move (double buffered) | 178 tiles worst, 62 median |
| delta upload per move (incremental) | 167 tiles worst, 53 median |

Three numbers that are easy to conflate, so worth separating: **occupancy** is
how many patterns one state needs on screen at once and is bounded by the
pool; **full** is what a double-buffered design uploads per move, the whole
next state into the pool not being displayed; **delta** is what an incremental
design would upload, only what the next state needs and the current one lacks.

Occupancy fits -- 178 against a 180 pool, with two slots spare. That is the
good news and it is the smaller of the two constraints.

The traffic does not. At roughly 48 tiles per VBlank, 178 tiles is about 3.7
frames, call it 62ms per move: a visible hitch rather than a walk.

**And incremental uploading does not rescue it.** This is the result worth
recording, because the intuition runs the other way. Two states one step or
one yaw apart look almost identical, so one expects them to share nearly all
of their patterns and the delta to come in far under the full upload. It does
not: 167 against 178, a saving of about 6% in the worst case, and 53 against
62 at the median. The reason is that the tiles are *baked*, so they encode
position-dependent shading -- the dithered penumbra and contact gradient are
per-pixel patterns that shift as the camera moves. Almost every tile is a
different tile from a slightly different place, even where the picture looks
the same.

So the obvious optimisation is already spent, and the lever has to be
something that reduces the vocabulary itself rather than the traffic between
entries in it. The fixed-camera idea in `IDEAS.md` is exactly such a lever,
and this measurement is the argument for it: with the viewpoint fixed, the
background stops contributing to the per-state vocabulary at all, and only the
statue and the region its shadow falls on remain.
