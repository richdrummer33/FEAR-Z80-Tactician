#!/usr/bin/env bash
# Build the turntable ROM from a pack directory written by pack_turntable.py.
# Usage: build_turntable_rom.sh PACK_DIR OUT.gg   (GBDK at $GBDK or .toolchain/gbdk)
#
# The tile store (PACK/tt_store.bin, raw 16 KB banks) is not linked: it is
# appended after the last linked bank, and that bank number is patched into
# tt_store_base, which the ROM adds to each part's relative store bank.
set -euo pipefail
PACK=$(cd "$1" && pwd); OUT=$2
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LCC=${GBDK:-$ROOT/.toolchain/gbdk}/bin/lcc
OBJ=$PACK/obj; rm -rf "$OBJ"; mkdir -p "$OBJ"
FLAGS=(-mz80:gg -autobank -Wb-max=255 -Wb-reserve=1:10 -Wb-ext=.rel -Wl-j -Wm-yoA -Wm-yt0x00 -I"$PACK" -Isrc)
"$LCC" "${FLAGS[@]}" -Wf--opt-code-speed -c -o "$OBJ/main.o" "$ROOT/src/main_doomguy_turntable_gg.c"
"$LCC" "${FLAGS[@]}" -c -o "$OBJ/fixed.o" "$PACK/turntable_fixed.c"
for f in "$PACK"/tt_boot.c "$PACK"/tt_angle_*.c "$PACK"/tt_back_*.c "$PACK"/tt_up[fb]_*.c; do
  "$LCC" "${FLAGS[@]}" -c -o "$OBJ/$(basename "${f%.c}").o" "$f"
done
"$LCC" "${FLAGS[@]}" -o "$OUT" "$OBJ"/*.o
python3 "$ROOT/tools/turntable/place_store.py" "$OUT" "${OUT%.gg}.noi" "$PACK/tt_store.bin"
ls -l "$OUT"
