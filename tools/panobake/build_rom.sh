#!/usr/bin/env bash
# Build the panorama walkthrough ROM from a pack directory (pack_pano.py).
# Usage: build_rom.sh PACK_DIR OUT.gg      (GBDK at $GBDK or .toolchain/gbdk)
#
# Links src/main_panowalk_gg.c into banks 0-1 (it must stay in bank 0: the
# ROM maps node maps through frame 1), then appends PACK/pano_store.bin from
# bank 2 and pads to a power-of-two bank count for the Sega mapper.
set -euo pipefail
PACK=$(cd "$1" && pwd); OUT=$2
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
LCC=${GBDK:-$ROOT/.toolchain/gbdk}/bin/lcc
OBJ=$PACK/obj; rm -rf "$OBJ"; mkdir -p "$OBJ"
"$LCC" -mz80:gg -Wm-yoA -Wl-j -Wf--opt-code-speed -I"$PACK" -c -o "$OBJ/main.o" "$ROOT/src/main_panowalk_gg.c"
"$LCC" -mz80:gg -Wl-j -Wm-yo2 -o "$OBJ/code.gg" "$OBJ/main.o"
python3 - "$OBJ/code.gg" "$PACK/pano_store.bin" "$OUT" "$OBJ/code.map" <<'PY'
import sys, re, os
code = bytearray(open(sys.argv[1], "rb").read())
assert len(code) == 32768, len(code)
store = open(sys.argv[2], "rb").read()
# Everything the ROM runs must sit below 0x4000 (frame 1 is remapped).
used = max(i for i in range(0x7FF0) if code[i] not in (0xFF,)) if any(code[:0x7FF0]) else 0
for i in range(0x4000, 0x7FF0):
    if code[i] != 0xFF and code[i] != 0x00:
        raise SystemExit("code spills into bank 1 at 0x%04X" % i)
rom = code + store
banks = len(rom) // 16384
n = 1
while n < banks:
    n *= 2
rom += b"\xff" * (n * 16384 - len(rom))
open(sys.argv[3], "wb").write(rom)
print("%s: %d banks (%d used), code ends near 0x%04X" % (sys.argv[3], n, banks, used))
PY
