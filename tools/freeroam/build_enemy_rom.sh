#!/usr/bin/env bash
# Route ROM with enemies (FR_ENEMY), all stages (run in WSL from the repo root):
# pack the monsters onto an existing route bake, build the ROM, and copy it to
# a USB-connected phone's Download folder (push_phone.sh) if one is there.
#
# Usage: build_enemy_rom.sh SOURCE [BAKE_DIR] [CART_MIB] [NAME]
#   SOURCE: where the monsters come from:
#     - a Doom WAD (IWAD, or a PWAD with the sprites), or a folder of its
#       lumps (MAPS/E1M1.wad + SPRITES/*.png + PLAYPAL, as in the
#       Doom_Decompiled_Advenced archive), or that .rar itself (its
#       "Doom 1" folder is extracted to a temporary folder with bsdtar or
#       unrar): E1M1's monsters at skill $SKILL (default 4, Ultra-
#       Violence), their sprites ripped from it now. Nothing taken from the
#       WAD is written into the repo.
#     - a magenta-keyed sheet PNG (assets/enemies/zombie_sergeant_sheet.png):
#       one sergeant ahead of the start, as before.
#   BAKE_DIR: the route bake (lattice, pack/); default the route12 bake in
#   ~/fear/FEAR-Z80-Tactician. The soup is BAKE_DIR/../e1m1_route.soup.
# The ROM goes to tools/freeroam/out/NAME.gg (default e1m1_route12_uv, or
# e1m1_route12_enemy for a sheet); for a WAD, the top-down picture of where
# the monsters stand goes next to it as NAME_monsters.png.
set -euo pipefail
SRC=${1:?usage: build_enemy_rom.sh SOURCE [BAKE_DIR] [CART_MIB] [NAME]}
case "$SRC" in [A-Za-z]:\\*|[A-Za-z]:/*) SRC=$(wslpath -a "$SRC");; esac   # from the .bat
B=${2:-$HOME/fear/FEAR-Z80-Tactician/build/meshbake/route12}; CART=${3:-512}
SKILL=${SKILL:-4}; MAP=${MAP:-E1M1}
case "$SRC" in
  *.png|*.PNG) KIND=sheet; NAME=${4:-e1m1_route12_enemy};;
  *) KIND=doom; NAME=${4:-e1m1_route12_$(case $SKILL in 1) echo itytd;; 2) echo hntr;; 3) echo hmp;; 4) echo uv;; *) echo nm;; esac)};;
esac
SOUP=${SOUP:-$(dirname "$B")/e1m1_route.soup}
export GBDK=${GBDK:-$HOME/fear/FEAR-Z80-Tactician/.toolchain/gbdk}
[ -f ~/mbvenv/bin/activate ] && source ~/mbvenv/bin/activate
DEV=$(python3 -c "import torch;print('cuda' if torch.cuda.is_available() else 'cpu')" 2>/dev/null || echo cpu)
say(){ printf '\n\033[36m>> %s\033[0m\n' "$*"; }
mkdir -p tools/freeroam/out
OUT=$B/pack_$NAME
mkdir -p "$OUT"
# the depth bake is the slow part and does not depend on the monsters: reuse one
if [ ! -f "$OUT/depth.npy" ]; then
  for c in "$B"/pack_*/depth.npy; do [ -f "$c" ] && { cp "$c" "$OUT/"; break; }; done
fi
if [ $KIND = doom ]; then
  case "$SRC" in *.rar|*.RAR)
    TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
    say "extracting the Doom 1 folder of $SRC"
    if command -v bsdtar >/dev/null; then bsdtar -xf "$SRC" -C "$TMP" "Doom 1"
    elif command -v unrar >/dev/null; then unrar x -inul "$SRC" "Doom 1/*" "$TMP/"
    else echo "no bsdtar or unrar in WSL: extract the archive's 'Doom 1' folder and pass that" >&2; exit 1; fi
    SRC="$TMP/Doom 1";;
  esac
  say "1/2 packing $MAP's skill-$SKILL monsters from $SRC onto $B ($DEV)"
  python3 tools/freeroam/pack_enemy.py "$B/pack" "$OUT" --bake "$B" --soup "$SOUP" \
    --doom "$SRC" --map "$MAP" --skill "$SKILL" --device "$DEV" \
    --png "tools/freeroam/out/${NAME}_monsters.png"
else
  say "1/2 packing the sergeant onto $B ($DEV)"
  python3 tools/freeroam/pack_enemy.py "$B/pack" "$OUT" --bake "$B" --soup "$SOUP" \
    --sheet "$SRC" --device "$DEV"
fi
say "2/2 building the ROM"
FR_MAIN=main_fr_persp_gg.c FR_CFLAGS=-DFR_ENEMY \
  bash tools/freeroam/build_freeroam_rom.sh "$OUT" "tools/freeroam/out/$NAME.gg" "$CART"
say "done: tools/freeroam/out/$NAME.gg"
bash tools/freeroam/push_phone.sh "tools/freeroam/out/$NAME.gg"
