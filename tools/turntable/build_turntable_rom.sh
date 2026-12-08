#!/usr/bin/env bash
# Build the turntable ROM from a pack directory written by pack_turntable.py.
# Usage: build_turntable_rom.sh PACK_DIR OUT.gg [RING2_PACK_DIR]
#        (GBDK at $GBDK or .toolchain/gbdk; extra C flags in $TT_CFLAGS)
#
# A second pack (packed with --prefix tth --entries N) is a second ring of
# views, switched to with UP/DOWN: the ROM is built with TT_TWO_RINGS.
#
# The tile store (PACK/tt_store.bin, raw 16 KB banks) is not linked: it is
# appended after the last linked bank, and that bank number is patched into
# tt_store_base, which the ROM adds to each part's relative store bank.
set -euo pipefail
PACK=$(cd "$1" && pwd); OUT=$2; PACK2=${3:+$(cd "$3" && pwd)}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LCC=${GBDK:-$ROOT/.toolchain/gbdk}/bin/lcc
OBJ=$PACK/obj; rm -rf "$OBJ"; mkdir -p "$OBJ"
FLAGS=(-mz80:gg -autobank -Wb-max=255 -Wb-reserve=1:10 -Wb-ext=.rel -Wl-j -Wm-yoA -Wm-yt0x00 -Isrc)
MAINF=(-I"$PACK")
STORES=("$PACK/tt_store.bin:_tt_store_base")
[ -n "$PACK2" ] && MAINF+=(-I"$PACK2" -DTT_TWO_RINGS) && STORES+=("$PACK2/tt_store.bin:_tth_store_base")
# shellcheck disable=SC2086
"$LCC" "${FLAGS[@]}" "${MAINF[@]}" ${TT_CFLAGS:-} -Wf--opt-code-speed -c -o "$OBJ/main.o" "$ROOT/src/main_doomguy_turntable_gg.c"
OBJS=("$OBJ/main.o")
for P in "$PACK" ${PACK2:+"$PACK2"}; do
  O=$OBJ/$(basename "$P"); mkdir -p "$O"
  for f in "$P"/turntable_fixed.c "$P"/tt_boot.c "$P"/tt_angle_*.c "$P"/tt_back_*.c "$P"/tt_up[fb]_*.c \
           $(ls "$P"/tt_entry_*.c 2>/dev/null); do
    "$LCC" "${FLAGS[@]}" -I"$P" -c -o "$O/$(basename "${f%.c}").o" "$f"
    OBJS+=("$O/$(basename "${f%.c}").o")
  done
done
"$LCC" "${FLAGS[@]}" -o "$OUT" "${OBJS[@]}"
python3 "$ROOT/tools/turntable/place_store.py" "$OUT" "${OUT%.gg}.noi" "${STORES[@]}"
ls -l "$OUT"
