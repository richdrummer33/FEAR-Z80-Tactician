# Getting the player onto a real Wio Terminal

Not built yet, and never run on a real Wio. Pins and limits come from Seeed's board
files and schematic, the SAM D5x and ILI9341 datasheets, Zephyr, TinyGo and LovyanGFX.

## What changes in the code

`wio_player.c` stays as it is: it reaches hardware only through `wio_hal.h`. New is
one file with that header's six functions, start-up, and a loader:

| Function | On the Wio |
|---|---|
| `hal_us` | a 32-bit timer counting microseconds |
| `hal_buttons` | read ports C and D, flip (pressed = 0) |
| `hal_lcd_start`, `hal_lcd_done` | set a window, then one DMA transfer of 3,840 bytes |
| `hal_sd_start`, `hal_sd_done` | read command, wait for the card's start token, DMA; the wait has to run from `hal_sd_done`, not block |

## Memory

| Where | Address | Size | What |
|---|---|---|---|
| Internal flash | 0x00000000 | 16 KB | the bootloader: never touch |
| Internal flash | 0x00004000 | 496 KB | the program, about 15 KB |
| RAM | 0x20000000 | 192 KB | player 175 KB, the rest for stack and drivers |
| External flash (W25Q32), mapped by the QSPI unit | 0x04000000 | 4 MB | the index, `flash.bin`; about 1 MB for the whole route |
| microSD | | about 2 GB | `sd.bin`, a plain file on a FAT32 card |

- The program must link at 0x4000. The emulator build links at 0.
- `flash.bin` also goes on the card. On first start the program copies it to the
  external flash, so nothing has to write that chip over USB. That erases whatever
  the external flash held.
- `sd.bin` must lie in one piece on the card, because the player reads by sector
  number. Format the card, copy the file first; the loader checks and says if not.

## Display: ILI9341, 320x240, write over SPI

| Signal | Pin | | Signal | Pin |
|---|---|---|---|---|
| Clock | PB20 | | Data/command | PC06 |
| Data to the display | PB19 | | Reset | PC07 |
| Data back | PB18 | | Backlight | PC05, high = on |
| Chip select | PB21, low = on | | Unit | SERCOM7 |

- One data wire, 16 bits a pixel, high byte first. Command bytes go with
  data/command low, everything else with it high.
- Start: reset, power and gamma settings, `3A 55` (16-bit pixels), `11` (wake), wait
  120 ms, `29` (on).
- Our strips go down columns, so the chip should scan its native portrait way:
  `36 C8` (MX, MY, BGR; no MV). That is Seeed's upright rotation 3 (`E8`) with the
  row/column swap off. Then `2A` rows 0-239, `2B` columns x to x+7, `2C`, pixels.
  Worked out from the datasheet, so check it first on the device.
- Speed: panel datasheet 10 MHz, Zephyr 24, Seeed 27, LovyanGFX 60. Chip limit 50.
  Start at 24 and step up. Reads are far slower and the player needs none.
- No tearing signal reaches the processor on the schematic.

## microSD: SPI only

Clock PC17, data to the card PC16, data back PC18, select PC19, card present PD21,
unit SERCOM6. Only one data line is used, so about 2.4 MB/s in practice at 24 MHz. It is a
separate bus from the display, so both can run at once by DMA.

## Buttons

All read 0 when pressed.

| 5-way stick | Pin | | Top buttons | Pin |
|---|---|---|---|---|
| Up | PD20 | | A | PC26 |
| Down | PD08 | | B | PC27 |
| Left | PD12 | | C | PC28 |
| Right | PD09 | | | |
| Press | PD10 | | | |

Seeed, Zephyr and TinyGo agree on these. MicroPython and the schematic use the
names SWITCH_X to SWITCH_U in another order: go by the pins, not by those names.
The stick is a switch, not analog, so there is no half speed.

## Upload

Slide the power switch down twice, quickly. The Wio shows up as a USB drive named
Arduino; copy a `.uf2` file onto it and it restarts into the program. The bootloader
stays, so a bad program can be replaced the same way.

## Order

1. Colour bars, for wiring, rotation and colour order. Raise the clock until it breaks.
2. Show the buttons on screen.
3. Read a known file from the card, check it, time it.
4. Copy the index to external flash and check it.
5. The player with the one-room pack (95 MB), then the whole route. Compare its
   frame times with the emulator's.
