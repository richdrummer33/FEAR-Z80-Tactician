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
# FR_LINEPAL: the interrupt vector at 0x38 (GBDK's jp _INT_ISR) jumps to fr_line_isr
if grep -q "DEF _fr_line_isr " "$OBJ/base.noi" 2>/dev/null; then
  python3 - "$OBJ/base.gg" "$OBJ/base.noi" <<'PY'
import re, sys
rom, noi = sys.argv[1], open(sys.argv[2]).read()
a = int(re.search(r"DEF _fr_line_isr 0x([0-9A-Fa-f]+)", noi).group(1), 16)
b = bytearray(open(rom, "rb").read())
assert b[0x38] == 0xC3, "no jp at 0x38"
b[0x39], b[0x3A] = a & 255, a >> 8
open(rom, "wb").write(b)
print("0x38 -> _fr_line_isr 0x%04X" % a)
PY
fi
BANK=$(sed -n 's/#define FR_DATA_BANK \([0-9]*\)u/\1/p' "$PACK/fr_data.h")
python3 "$GGX_BUILD" "$OBJ/base.gg" "$OUT" --size-mib "$SIZE" --asset "$BANK" 0 "$PACK/fr_data.bin"
cp "$OBJ/base.noi" "${OUT%.gg}.noi" 2>/dev/null || true
ls -l "$OUT"
