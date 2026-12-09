#!/usr/bin/env bash
# Build the free-roam GG-X ROM from a pack directory (pack_freeroam.py).
# Usage: build_freeroam_rom.sh PACK_DIR OUT.gg [SIZE_MIB]
#        (GBDK at $GBDK; GG-X builder at $GGX_BUILD, default ggx/build_rom.py
#        next to MesenCE's GG-X source)
set -euo pipefail
PACK=$(cd "$1" && pwd); OUT=$2; SIZE=${3:-64}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LCC=${GBDK:-$ROOT/.toolchain/gbdk}/bin/lcc
GGX_BUILD=${GGX_BUILD:-$ROOT/tools/freeroam/ggx_build_rom.py}
OBJ=$PACK/obj; rm -rf "$OBJ"; mkdir -p "$OBJ"
"$LCC" -mz80:gg -Wl-j -Wm-yoA -Wm-yt0x00 -I"$PACK" -Isrc -Wf--opt-code-speed ${FR_CFLAGS:-} \
  -c -o "$OBJ/main.o" "$ROOT/src/${FR_MAIN:-main_freeroam_gg.c}"
"$LCC" -mz80:gg -Wl-j -Wm-yoA -Wm-yt0x00 -o "$OBJ/base.gg" "$OBJ/main.o"
BANK=$(sed -n 's/#define FR_DATA_BANK \([0-9]*\)u/\1/p' "$PACK/fr_data.h")
python3 "$GGX_BUILD" "$OBJ/base.gg" "$OUT" --size-mib "$SIZE" --asset "$BANK" 0 "$PACK/fr_data.bin"
cp "$OBJ/base.noi" "${OUT%.gg}.noi" 2>/dev/null || true
ls -l "$OUT"
