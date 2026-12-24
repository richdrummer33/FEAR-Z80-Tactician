# Baked Doom on a pretend Wio Terminal

A smoke test: could the Seeed Wio Terminal (SAMD51, Cortex-M4F at 120 MHz,
192 KiB RAM, 320x240 LCD, microSD) play the baked Doom level? The player is
portable C, compiled as a Windows DLL and driven from Python against simulated
hardware. **No real Wio was involved.**

| File | Role |
|---|---|
| `wio_bake.py` | Bakes one room as 360-degree panoramas with the RTX baker of another checkout |
| `wio_pack.py` | Panoramas to `sd.bin` (LZ4 tiles) and `flash.bin` (palette, index, spot grid) |
| `wio_player.c/.h` | The player: streaming, drawing, walking. No heap, no OS |
| `wio_hal.h` | The six functions it needs from hardware |
| `host_hal.c` | Those functions on a simulated clock: LCD wire, card, CPU |
| `wio_sim.py` | `test`, `record` (mp4 beside the Game Gear bake), `play` (a window) |
| `m4_sim.py`, `qemu/` | The same player as real ARM code on an emulated Cortex-M4, cycles counted |
| `wio_light.py`, `rtx_origins.py` | Bounced light for the bake, below |
| `device/` | The real Wio's drivers, start-up and hardware check, and a pretend Wio to test them on: [DEVICE.md](DEVICE.md) |
| `board/` | R, L and C of the real Wio's display lines, from Seeed's Gerbers |
| `armcheck.sh` | Compiles the player for Cortex-M4F with clang in WSL: size and assembly |

## Run

```
<baker checkout>\tools\meshbake\rtx_env.bat <abs path>\wio_bake.py --out <abs path>\build\wio\room
<the same> --geometry --truth 120        (only for a room baked before the warp, and for its test)
python tools\wio\wio_pack.py build\wio\room --every 2 --out build\wio\room12
python tools\wio\wio_sim.py test build\wio\room12
tools\wio\play.bat
```

On the emulated Cortex-M4 (WSL; the first line once, no admin rights):

```
wsl bash tools/wio/qemu/setup.sh
python tools\wio\m4_sim.py build\wio\room12
```

The bake output comes from the Doom WAD: keep it in `build/`, never commit it.

## How it works

- One panorama per standing spot, 1024 columns by 240 rows, spots 12 units apart
  (baked every 6; `--every 1` keeps them all, for four times the card space).
  It is cut into 32 tiles of 32 columns. A view touches 8 or 9.
- Turning slides the window. A flat view is the cylinder with each column
  stretched by the cosine of its angle, so drawing is one table walk per column.
- Walking streams the next spot's tiles; the old spot stays up until they are in.
- No framebuffer. RAM holds 18 tiles (two views), two card buffers, two LCD strips.
- Between spots the picture is warped by its depth, below.
- The LCD is fed column by column, its native portrait order.

Walking has Doom's friction: speed closes on what the buttons ask for by 1 - 0.90625
every 1/35 s, and letting go glides to a stop. For a real Wio, see [DEVICE.md](DEVICE.md).

## The depth warp

Every column of a panorama crosses a few surfaces, and in this level each is a wall
or level: 0 slanted samples in the room, 4.4 surfaces a column (3.7 after joining
those that move within half a pixel of each other). The bake keeps their distances,
802 bytes a tile before LZ4, about 4% more card. For a player `ahead` and `right` of
the spot along a column's ray, a point at distance r from the spot moves:

- across by asin(right / r), and down the column by 1 / (1 - ahead / r).
- A wall has one r a column, so that is one straight, linear walk down one column.
- A floor or ceiling's r is height / slope, so its rows stretch by
  1 / (1 + ahead x slope / height), not linearly, and nearer rows slide sideways
  more. The exact value is worked out every 32 rows, straight in between.
- `find_owners` first sends every wall to where it now appears, the nearest winning.
  Places no picture shows (behind a pillar's edge) repeat what is behind them.

Against panoramas baked at 120 places between the spots, three views each:

| Spots every | Card, this room | Unwarped | Warped | Jump at a change of spot (rms, 0-255) |
|---|---|---|---|---|
| 6 units | 361 MB | 28.8 dB | 34.0 dB | 14.9 to 5.7 |
| 12 units | 95 MB | 25.4 dB | 32.9 dB | 19.1 to 6.6 |

The whole route (`wio_bake.py --level`, then `wio_pack.py`): 11,469 spots, 13 minutes
to bake, 1.68 GB of card and 962 KB of index. Between spots 26.0 dB unwarped, 32.9
warped. One step up or down from a spot, 12 units on: 20.6 unwarped, 21.7 warped but
for height, 28.1 warped. `wio_sim.py route` walks all of it.

Known flaws: a revealed strip beside near pillars is a guess; far edges of ledges and
overhangs seen past a near wall can sit a few pixels off; the top and bottom rows
repeat when the player stands behind the spot.

Steps: each spot keeps its eye height, and the player's eye eases to the height of
the ground it is on. For an eye `up` units above the spot's, a wall slides down by
up x R / r rows and a floor or ceiling stretches by its new height over its old.

## What is modelled, and how

- LCD: 16 bits a pixel, 50 MHz by default. The SAM D5x datasheet (DS60001507N,
  table 54-6) rates a SERCOM's input clock at 100 MHz, and SPI runs at half of
  it at most. The ILI9341's own datasheet rates writes at 10 MHz (100 ns a
  bit), so every useful speed overclocks the panel: Zephyr uses 24 MHz, Seeed's
  library 27, LovyanGFX 60 (which also needs the SERCOM clocked past its rating).
  On a real Wio at 60 MHz, Zephyr PR 121084 reports 29 to 35 full screens a
  second from its own renderer: treat our 40 as a best case.
- Card: 2 MB/s plus 1 ms per jump. Adafruit measured 2.4 MB/s reading on a
  PyPortal, a SAMD51 board with SPI at 24 MHz. The 1 ms is a guess, near the
  0.78 ms (some cards 1 ms) Alkgrove timed for one block on a SAMD51. Seeed's SD
  library defaults to 4 MHz, 0.5 MB/s at best: raise it.
- CPU: counted, see below. The PC simulation uses constants fitted to that count.
- Look-ahead: only turning has it (`read_ahead`). It cut the tour's waits from
  244 to 72 ms, measured before the warp.
- Not modelled: interrupts, DMA and CPU competing for RAM, flash wait states,
  sound, monsters.

## On an emulated Cortex-M4

`m4_sim.py` compiles `wio_player.c` with Arm's gcc and runs it on QEMU's
`mps2-an386`, a generic Cortex-M4F board, linked into the Wio's 512 KiB of flash
and 192 KiB of RAM. The idea, the cycle table (`m4_timing.c`) and the QEMU recipe
are [cyclebench-m4](https://github.com/oreparaz/cyclebench-m4)'s. Our plugin adds a
clock the program can read, so the player lives on its own counted time while the
pretend LCD and card (`qemu/m4_board.c`, not counted) run beside it.

| Counted on the 10 s tour, slowest case | 12 units, warped | 6 units, no warp (before) |
|---|---|---|
| Pixel loops | 9.7 ms a picture | 8.8 ms |
| The warp's sums | 7.4 ms a picture | none |
| Unpacking a slice | 1.03 ms | 0.95 ms |
| Pictures a second, LCD at 50 MHz | 37 | 40 |

- 37 ARM pictures compared with the PC build's: at least 99.997% of pixels equal
  (the ARM fuses multiply and add, so a rounding can differ).
- On cyclebench-m4's own SHA-256 benchmark, our plugin and theirs agree: 9,504,370
  and 9,504,365 cycles.
- Every load and store costs two cycles and every taken branch three extra, so the
  real core should need fewer.
- The warped player's code is bigger than the SAMD51's 4 KiB cache: about 87,000
  misses in 10 s, under 0.1% of the time at an assumed 10 cycles each.
- Not counted: DMA slowing the CPU's RAM accesses, reads of the index in
  flash, interrupts. The drivers in `device/` are not part of this count; each start is
  charged 300 cycles and each poll 10, both guesses.

### Bounced light

`wio_bake.py ... --bounce 4` lights the bake with `wio_light.py` in place of the flat fill light:
sun, sky and the map's lamp textures, traced with OptiX and passed on four times. All of it is in
the pictures, so the player is unchanged.

- Start room and the hallway to the lamps: 6.1 million points, 3.7 billion rays, about 15 s on an
  RTX 3080. No surface of the map slants, so a point grid per triangle is all the light map needs.
- Average picture level over that walk 92 before, 68 after (0-255); darkest picture 55 and 29.
  18.8 and 18.6 pictures a second at 25 MHz (PC simulation).
- Lamps are always on. The map's floor lamps (things, not surfaces) give no light yet. The whole
  route (`--level`) makes a light map for each of its eight sun positions in turn. `--draft` makes a
  rough one, with `--limit N` or `--near="X,Y;X,Y"` for a look before a long bake.
- A lamp's strength is set per panel (`LAMPS`), not worked out from its texels: TLITE6_5 is a few
  red dots, yet the map sets the floor below it to full brightness. Pot lights aim down (`FOCUS`).
- The light falls off as it should (1/r^2 from a small lamp) and is shown a little steeper than
  the usual 2.2 curve (`SHOW` 1.7). What the baker adds on top was flattening the dark: a haze and a
  dark grey fog by distance, everywhere, and my own minimum light. Now the haze is only there where
  it is lit, distance darkens towards black (`FADE`), and the minimum shrinks in tight corners.
- The air outside is clear: haze, sun shafts and fade count only the part of a line of sight that
  has a roof over it, so the far walls outside show as you walk up to a window.
- Scattering: Doom's textures are dark, so what a surface passes on is lifted towards real materials
  (`SPREAD`), the sun is passed on 2.5 times as strong as shown (`INDIRECT`), and the sunlit dust
  lights what is round it (`AIR`). Hallway off the first room: 16 to 30 of 255. `AO` darkens what has
  something within 72 units, more than the tracing does by itself.
- Whole route: 11,469 spots, 1.6 GB, about 30 minutes on an RTX 3080. Start to end in 27 s at 18.7
  pictures a second with the display at 25 MHz (PC simulation), no errors.
- `play.bat` opens the start room, the hallway and the second room lit this way, if they are baked
  (6,157 spots, 927 MB, about 8 minutes); `play.bat route` the whole route with the flat light; `play_full.bat`
  the whole route lit this way.
- In the window: `[` `]` take a fixed amount off the darks or add it, `-` `=` brightness, E eyes, R reset.

### Turning and sprint

A turn button is only on or off, so time stands in for a stick's travel: the first 0.12 s turn at 75 degrees a second,
for small corrections, then 180, and a turn stops dead (`TAP`, `TAP_SPEED`, `SPIN_UP`, `SPIN_DOWN`). Doom does the same,
more slowly. T in the play window compares it with no slow start and with a glide at the end. Easing in felt laggy, and
gliding 8 to 11 degrees felt heavy. Walking glides with Doom's own friction. Holding B (Shift on the PC) doubles the walk, as in Doom: the route in 18 s in place of 27, at
the same 18.6 pictures a second (PC simulation). The stick's press is the one input still free.

### Hardware scrolling (off: `wio_slide(1)`)

Sending a picture takes about 50 ms. Turning, the panel slides what it already shows every 10 ms meanwhile (ILI9341
commands 33h and 37h: they scroll its long side, which is sideways on the Wio), and the columns that come in are
drawn at once. The slide is right in the middle of the screen and a little off near the sides until the redraw gets
there. The chip takes a new position at its next scan (datasheet, page 129). Turning at 150 degrees a second, against
the true view at every scan (PC simulation, the lit route), the middle was 0.7 pixels off on average in place of 19,
the sides 4 to 6 in place of 14 to 23. The panel's memory is exactly one screen, so what slides off one side comes
back on the other: 6 black columns at each side (`EDGE`) keep that out of sight. Not yet seen on a real panel: if it
slides the wrong way there, `hal_lcd_scroll()` has the sign. Off because it looked bad in play.
H in the play window turns it on, WIO_SLIDE=1 elsewhere. The pretend chip tests run with it on.

### Dark colours on a 5-6-5 screen

The LCD has 32 levels of red and blue, and a bake has 256 colours: a dark wall's shading came out as
a few flat patches. The packer now matches colours by level^0.7, which gives the darks more of them,
and the player rounds neighbouring pixels at four different points, 2x2 (1.5 KB more RAM; 4x4 does
not fit beside the tile cache). What the dither costs in speed on a real Wio has not been measured.

### Eyes that adjust

`wio_pack.py ... --eyes 90,55,48` makes the player brighten dark views and darken bright ones, as
eyes do: slowly into the dark (about 1.4 s), faster into the light (0.4 s), and only part of the
way, so dark places stay darker. It samples a few hundred of the view's pixels, then rebuilds the
256-colour palette when the brightness has moved by a 64th or more. Without `--eyes` nothing changes.

- Start room to the lamps and back: 0.77 times as bright as baked at the windows, up to 1.83
  times in the dark.
- No cost that shows: 35.7 and 35.9 pictures a second, one with it and one without (merged simulation,
  room12 tour, display at 50 MHz).
- The index is now format WIO5: 8 bits a colour, rounded to the screen's 5-6-5 after the
  brightness is set. Rooms packed before must be packed again.

### Everything at once

`device/full_sim.py` joins this cycle count to the pretend screen and card of `device/`: the
real loader, drivers, interrupts and player on one clock. It needs `device.py ROOM` first.

| Whole route in one walk | display at 25 MHz | 50 MHz |
|---|---|---|
| Pictures a second | 18 | 32 |
| Longest gap between two | 64 ms | 43 ms |
| Switch-on to first picture | 1.1 s | 1.0 s |
| Player to the spot shown, mean / 95% below / worst | 6.4 / 16.6 / 38.9 units | 4.7 / 8.7 / 19.9 |

- 12 and 21 pictures compared with the PC build's: at least 99.996% of pixels equal. No card or
  unpacking errors. In 20 separate pieces the route
  gave 18 and 33 pictures a second (before the loading ahead below).
- The loader checks the 1.7 GB file's chain in the card's file table 64 KB at a time, in the
  player's memory before it starts. One sector a command, this took 3.4 s.
- The player loads the spot and view it will be at one picture from now, by its speed and turn.
  Loading for where it stood, the spot shown was 18 units behind on average at 25 MHz (67 at
  worst), and passing right by a corner the warp broke up into steps: it had to invent what the
  old spot could not see. At 25 MHz 5% of pictures are still more than 17 units off.
- `device/lcd_look.py` shows that walk as a cheap TN panel would: its colours, contrast, slow
  crystal and scan, beside a normal monitor. The panel numbers are another maker's (see the
  file): Seeed's panel has no public datasheet.

