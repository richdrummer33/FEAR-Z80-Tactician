# Getting the player onto a real Wio Terminal

Built, but never run on a real Wio. Pins and limits come from Seeed's board files and
schematic, the SAM D5x and ILI9341 datasheets, Zephyr, TinyGo and LovyanGFX.

    python tools/wio/device/device.py build/wio/route          # writes build/wio/route/device/
    python tools/wio/device/device.py build/wio/room12 --test  # also runs it on a pretend Wio, 50 s

| File | What |
|---|---|
| `wio_check.uf2` | hardware check: colour bars, buttons, card speed; nothing of Doom's in it |
| `wio_player.uf2` | the player, display clock 25 MHz: about 18 fps in simulation |
| `wio_fast.uf2` | the same at 50 MHz: about 32 fps, if the display takes it |
| `WIO.BIN` | the pictures, for the card |

All but the check derive from the Doom WAD: never commit or publish them.

## The code, in `device/`

`wio_player.c` is the same file the PC and the emulator run. It reaches hardware only
through the seven functions of `wio_hal.h`, which `wio_board.c` provides:

| Function | On the Wio |
|---|---|
| `hal_us` | the CPU's cycle counter over 120 |
| `hal_buttons` | read ports C and D, flip (pressed = 0) |
| `hal_lcd_start`, `hal_lcd_done` | set a window, then one DMA transfer of 3,840 bytes |
| `hal_lcd_scroll` | the display's scroll register, command 37 |
| `hal_sd_start`, `hal_sd_done` | read command, then it runs by itself: a 20 us tick looks for each block's start token, DMA moves the block, its interrupt goes on to the next |

`wio_main.c` has start-up, the loader and the check. `samd51.h` has the register
numbers. `wio_model.c` is the pretend Wio: the chip's registers, an ILI9341 and an SD
card, byte by byte, on QEMU's Cortex-M4. It stops at any register, bit or order it does
not expect.

Tested on it: the player's pictures equal the PC's (over 99.99% of pixels) at both
display speeds; the card is read through a real FAT32 image, with and without a
partition table; a file in pieces and a missing card give a message. The pretend card
sends its bits 14 ns late: read half a clock later the walk is right, read the old way it
stops. With a wrong bit in every ninth block, each one is caught and read again and the
pictures stay right; a block that is always wrong stops with a message. 73 register numbers
were also compared with Microchip's own C headers: all equal. The model comes from the
same reading of the datasheets as the drivers, so it cannot show a misread one, and it
says nothing about signal quality or real timing.

## Memory

| Where | Address | Size | What |
|---|---|---|---|
| Internal flash | 0x00000000 | 16 KB | the bootloader: never touch |
| Internal flash | 0x00004000 | 496 KB | the program, 18 KB, then the index: 425 KB for the whole route |
| RAM | 0x20000000 | 192 KB | player 175 KB, drivers 7 KB, stack 6 KB kept (1 KB used) |
| External flash (W25Q32) | | 4 MB | not used |
| microSD | | 1.7 GB | `WIO.BIN`, a plain file on a FAT32 card |

- The program must link at 0x4000. The emulator build links at 0.
- The index holds a spot's place on the card, its tiles' lengths in sectors (half a byte
  each) and the grid that finds the nearest spot. A map over about 1.15 times the
  route's size would not fit and needs the external flash.
- The program checks that the card's file has the size it was built with.
- `WIO.BIN` must lie in one piece on the card, because the player reads by sector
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
  Worked out from the datasheet, so the check program shows it first.
- Speed: panel datasheet 10 MHz, Zephyr 24, Seeed 27, LovyanGFX 60. Chip limit 50.
  Start at 25 and step up. Reads are far slower and the player needs none.
- The clock line, worked out from Seeed's Gerbers and Eagle board (`board/`): 30 mm on the third layer,
  2.6 to 4.5 pF, 13 to 17 nH and 0.1 to 0.4 ohm over common ways to build a 1.0 mm board, then 33 ohm and
  10 pF by the connector. The processor's pin matters far more. With IBIS
  curves from a sister chip scaled to this one's datasheet (`board/ibis.py`), strong drive
  gives full levels at 25 MHz and at worst 2 to 98% at 50; weak drive can fall short of
  valid levels for most of each half clock at 50, so the drivers set strong. The display's input, 10 pF, is a guess.
- Timing: the chip's data may settle 9 ns after the falling clock (datasheet 54-56), so it is ready 11 ns before
  the edge at 25 MHz and 1 ns at 50. The panel's datasheet wants 30 ns, and a 100 ns clock: both speeds are past it.
  25 rests on what others run (above), not on paper.
- No tearing signal reaches the processor on the schematic.

## microSD: SPI only

Clock PC17, data to the card PC16, data back PC18, select PC19, card present PD21,
unit SERCOM6. Only one data line is used, so about 2 MB/s at 25 MHz on the pretend card. It is a
separate bus from the display, so both can run at once by DMA.

- Sampling: the chip wants data 18 ns before the edge and a card may take 14 to send it, about
  35 ns with the wires (`board/read_budget.py`). Plain SPI mode 0 gives half a clock, 20 ns at
  25 MHz. So the drivers talk to the card in mode 0 and listen in mode 1, which gives a whole
  clock, 40 ns. While listening, the wire to the card is an ordinary pin held high, because in
  mode 1 it would change just as the card samples it. `SD_LATE=0` brings plain mode 0 back.
- Checksums: the DMA sums each block as it comes in (CRC-16) and the driver compares that with
  the card's own. A wrong block is fetched again, up to three times, then the program stops with
  `CARD CHECKSUM`. If the DMA's sum disagrees, the CPU works it out before the block counts as
  wrong, so a misread datasheet there costs speed, not pictures.
- The check program shows how many blocks it had to read again, after `AGAIN:`. Anything but 0 or
  a few means the card or its contacts are marginal: raise the number `SD_BAUD` to 2 for 16.7 MHz.
- The DMA channels share one priority level: with several, revision A of the chip can stall
  (errata DS80000748T, 2.10.2). The lowest channel, the card's, still goes first.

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

Which top button is on the left comes from a forum post, not from Seeed: C left, A
right. The player steps left with the left one and right with the right one.

## Upload

1. Format a card as FAT32 (Seeed says 16 GB at most) and copy `WIO.BIN` onto it before anything else.
   Put it in the Wio.
2. Slide the power switch down twice, quickly. The Wio shows up as a USB drive named
   Arduino. Copy `wio_check.uf2` onto it; it restarts into the program.
3. Look: white bar on the left, black on the right, text upright. Each button lights its
   square. The card's speed shows in green, or a fault in red. Pressing the stick steps
   the display clock through 25, 50 and 16.7 MHz; torn or speckled bars mean too fast.
4. The same way, `wio_player.uf2`, then `wio_fast.uf2` if 50 MHz looked clean.

In the player, pressing the stick turns the smooth scrolling off and on; a tap of the middle top button, the slow walk.

The bootloader stays, so a bad program is replaced the same way. If the screen stays
dark, the fault is in start-up or the display code. A message on screen names the rest.
