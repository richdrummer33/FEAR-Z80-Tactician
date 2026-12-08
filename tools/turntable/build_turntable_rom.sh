#!/usr/bin/env bash
# Build the turntable ROM from a pack directory written by pack_turntable.py.
# Usage: build_turntable_rom.sh PACK_DIR OUT.gg   (GBDK at $GBDK or .toolchain/gbdk)
set -euo pipefail
PACK=$(cd "$1" && pwd); OUT=$2
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LCC=${GBDK:-$ROOT/.toolchain/gbdk}/bin/lcc
OBJ=$PACK/obj; rm -rf "$OBJ"; mkdir -p "$OBJ"
FLAGS=(-mz80:gg -autobank -Wb-max=255 -Wb-ext=.rel -Wl-j -Wm-yoA -Wm-yt0x00 -I"$PACK" -Isrc)
"$LCC" "${FLAGS[@]}" -Wf--opt-code-speed -c -o "$OBJ/main.o" "$ROOT/src/main_doomguy_turntable_gg.c"
"$LCC" "${FLAGS[@]}" -c -o "$OBJ/fixed.o" "$PACK/turntable_fixed.c"
for f in "$PACK"/tt_boot.c "$PACK"/tt_angle_*.c "$PACK"/tt_back_*.c "$PACK"/tt_upf?_*.c "$PACK"/tt_upb?_*.c; do
  "$LCC" "${FLAGS[@]}" -c -o "$OBJ/$(basename "${f%.c}").o" "$f"
done
"$LCC" "${FLAGS[@]}" -o "$OUT" "$OBJ"/*.o
ls -l "$OUT"
