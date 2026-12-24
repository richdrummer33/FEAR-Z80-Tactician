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
| `armcheck.sh` | Compiles the player for Cortex-M4F with clang in WSL: size and assembly |

## Run

```
<baker checkout>\tools\meshbake\rtx_env.bat <abs path>\wio_bake.py --out <abs path>\build\wio\room
python tools\wio\wio_pack.py build\wio\room
python tools\wio\wio_sim.py test build\wio\room
tools\wio\play.bat
```

The bake output comes from the Doom WAD: keep it in `build/`, never commit it.

## How it works

- One panorama per standing spot, 1024 columns by 240 rows, spots 6 units apart.
  It is cut into 32 tiles of 32 columns. A view touches 8 or 9.
- Turning slides the window. A flat view is the cylinder with each column
  stretched by the cosine of its angle, so drawing is one table walk per column.
- Walking streams the next spot's tiles; the old spot stays up until they are in.
- No framebuffer. RAM holds 18 tiles (two views), two card buffers, two LCD strips.
- The LCD is fed column by column, its native portrait order.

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
- CPU: 10 cycles a pixel, 4 a byte plus 45 a sequence for LZ4. Estimated by
  reading clang's Cortex-M4 output, not timed. Internal flash needs 5 wait states
  at 120 MHz (tables 54-38/39); the 4 KB cache has to hide them in the hot loops.
- Look-ahead: only turning has it (`read_ahead`). It cut the tour's waits from
  244 to 72 ms. A trial that also loaded the next spot along the walking
  direction moved the picture's mean position error from 3.1 to 2.7 units; not kept.
- Not modelled: interrupts, DMA and CPU competing for RAM, flash wait states,
  sound, monsters.
