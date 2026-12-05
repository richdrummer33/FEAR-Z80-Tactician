#!/bin/sh
# Build the headless front end if needed and capture a ROM's screen.
#
# The libretro core is NOT vendored: point GEARSYSTEM_CORE at a built
# gearsystem_libretro.so, or at any other libretro core that accepts the ROM.
# Keeping it external means this repository carries no third-party binary and
# no build of one.
#
# Usage: GEARSYSTEM_CORE=/path/core.so tools/emu/run_rom_capture.sh ROM FRAMES OUT.ppm
set -eu
ROM=$1; FRAMES=$2; OUT=$3
: "${GEARSYSTEM_CORE:?set GEARSYSTEM_CORE to a libretro core .so}"
SHOT=${SHOT:-build/emu/libretro_shot}
if [ ! -x "$SHOT" ]; then
    mkdir -p "$(dirname "$SHOT")"
    cc -std=c99 -O2 -Wall -Wextra -Wpedantic -Werror \
       -o "$SHOT" tools/emu/libretro_shot.c -ldl
fi
"$SHOT" "$GEARSYSTEM_CORE" "$ROM" "$FRAMES" "$OUT"
