# panobake: a textured room as a lattice of panoramas, on a Game Gear

Bakes any textured glTF room into a Game Gear ROM you can look around in
(LEFT/RIGHT, any speed, pixel-smooth) and walk through (UP/DOWN), including
stepping down a level, with sunlight through a window, AO and logarithmic
distance fog baked in. Verified pixel for pixel in Gearsystem under scripted
input. Results and measurements: `docs/PANORAMA_LATTICE.md`.

## Pipeline

```sh
# 0. a scene (the original test room; any textured .gltf/.glb works the same)
python3 tools/panobake/make_scene.py build/pano/scene
python3 tools/panobake/gltf_to_soup.py build/pano/scene/scene.gltf build/pano/scene.soup
# 1. lattice: nodes where a player fits, levels, 8-way neighbours
python3 tools/panobake/lattice.py tools/panobake/scenes/sunroom.json build/pano/sunroom
# 2. trace one 640x152 cylindrical panorama per node
gcc -std=c99 -O2 -fopenmp -o build/pano/pano_trace tools/panobake/pano_trace.c -lm
build/pano/pano_trace build/pano/scene.soup build/pano/sunroom/nodes.txt build/pano/sunroom/pano \
  -sun -8,17,1.7 -suncol 1.0,0.82,0.58 -fog 160,1400 -fogcol 0.10,0.09,0.08 -ao 40,0.5,12 -exposure 1.3 -gamma 1.35
# 3. palettes, scene-wide tile dedup (with flips), ROM data + C header
python3 tools/panobake/pack_pano.py build/pano/sunroom build/pano/sunroom/pack
# 4. ROM (GBDK 4.5.0)
GBDK=/path/to/gbdk tools/panobake/build_rom.sh build/pano/sunroom/pack build/pano/panowalk.gg
# 5. verify in Gearsystem's libretro core
gcc -O2 -o build/pano/pano_shot tools/panobake/pano_shot.c -ldl
python3 tools/panobake/verify_emulator.py build/pano/pano_shot gearsystem_libretro.so \
  build/pano/panowalk.gg build/pano/sunroom/pack/obj/code.noi build/pano/sunroom/pack \
  build/pano/verify 900 "40-41:U,80-81:U,120-121:U,160-161:U,200-201:U,250-290:R,320-400:L,430-470:R,500-501:D,540-541:D,580-760:R"
```

The scene config (`scenes/*.json`) holds the walkable regions with their
floor heights, obstacles, grid spacing, eye height, spawn and the trace
options. For another mesh, convert it with `gltf_to_soup.py` (Y-up glTF ->
Z-up world, `--scale`, `--bounds` to cut out just the part to bake,
`--fullbright` for light fixtures) and write a config for its coordinates.

## The ideas

**A node is a cylindrical panorama.** 640 x 152 pixels = 80 x 19 tiles,
yaw 0..360 across, no pitch. Turning never needs a bake per angle: it is the
hardware horizontal scroll over a 32-column name-table ring, as in a
side-scroller. Only the 20-21 columns in view plus one each side are in VRAM
(23 "groups" of 19 slots = 437 of the 448 slots below the name table); a
column entering the margin streams in (19 tiles) while the view keeps
moving. 80 columns do not divide into the ring's 32, so the ring carries a
bias that steps by 16 when the view crosses the panorama's seam.

**Walking is a column dissolve.** The view settles on a column boundary
(so 20 columns are in view and 3 groups are spare), then the 20 columns are
replaced in an interleaved order, each uploaded into a spare group and
switched in by rewriting one name-table column below the LCD's window.

**Stepping down is the same dissolve plus the vertical scroll register.**
A node one step lower is traced with its horizon `step_px` (8) lower in the
panorama and shown at vertical scroll 8. During the dissolve the scroll
ramps from the old node's value to the new one's in proportion to the
columns replaced. An old column scrolled up by s approximates the view from
part way down; so does a new column, which at scroll s sits 8 - s below its
own rest position. No intermediate heights are baked. 8 px is the shift a
24-unit step makes at ~300 units' depth with this focal length.

**Distance fog is the bake's horizon.** `ln(1 + d/d0) / ln(1 + dmax/d0)`:
rises fast near, slowly far, and everything past `dmax` is flat fog colour,
which deduplicates to almost nothing.

**One CRAM, scene-wide dedup.** Two 16-colour palettes (fitted in Oklab:
32-colour k-means, a swap search for the best 16/16 split by per-cell
error, refit on the GG's 4-bit grid) serve every node, so a dissolve never
changes palettes. Tiles are deduplicated across the whole scene under H/V
flip; repeated textures collapse wherever the projection lines them up.

## ROM layout

- banks 0-1: code and tables (`src/main_panowalk_gg.c`, must stay in bank 0:
  frame 1 is remapped to read node maps);
- from bank 2: node maps, two per bank, 80 x 19 cells x 4 bytes
  `[store bank, addr lo, addr hi, name-word high byte]`, read through
  frame 1;
- then the tile store, 512 tiles per bank, read through frame 2.

Bank numbers are one byte (Sega mapper, 4 MB). A larger cart (a custom
mapper) needs the first map byte widened; nothing else changes.

## Frame structure

As in `tools/turntable`: the GG's LCD shows VDP lines 24-167. From line 168
the display is off: name-table columns switched, scroll registers set, tiles
streamed with OTIR until line 15. At line 20 the display comes back on; the
input and bookkeeping run, then tiles stream at 30 T per byte (OUTI, NOP,
JP NZ) until line 164. Interrupts stay off; lines are found by polling the
V counter with one read per test.
