#!/usr/bin/env bash
# Route ROM with the enemy (FR_ENEMY), all stages (run in WSL from the repo root):
# pack the sergeant onto an existing route bake, build the ROM, and copy it to
# a USB-connected phone's Download folder (push_phone.sh) if one is there.
# Usage: build_enemy_rom.sh [BAKE_DIR] [CART_MIB] [NAME]
#   BAKE_DIR: the route bake (lattice, pack/); default the route12 bake in
#   ~/fear/FEAR-Z80-Tactician. The soup is BAKE_DIR/../e1m1_route.soup.
# The ROM goes to tools/freeroam/out/NAME.gg.
set -euo pipefail
B=${1:-$HOME/fear/FEAR-Z80-Tactician/build/meshbake/route12}; CART=${2:-512}; NAME=${3:-e1m1_route12_enemy}
SOUP=${SOUP:-$(dirname "$B")/e1m1_route.soup}
export GBDK=${GBDK:-$HOME/fear/FEAR-Z80-Tactician/.toolchain/gbdk}
[ -f ~/mbvenv/bin/activate ] && source ~/mbvenv/bin/activate
DEV=$(python3 -c "import torch;print('cuda' if torch.cuda.is_available() else 'cpu')" 2>/dev/null || echo cpu)
say(){ printf '\n\033[36m>> %s\033[0m\n' "$*"; }
say "1/2 packing the sergeant onto $B ($DEV)"
python3 tools/freeroam/pack_enemy.py "$B/pack" "$B/pack_enemy" --bake "$B" --soup "$SOUP" \
  --sheet assets/enemies/zombie_sergeant_sheet.png --device "$DEV"
say "2/2 building the ROM"
mkdir -p tools/freeroam/out
FR_MAIN=main_fr_persp_gg.c FR_CFLAGS=-DFR_ENEMY \
  bash tools/freeroam/build_freeroam_rom.sh "$B/pack_enemy" "tools/freeroam/out/$NAME.gg" "$CART"
say "done: tools/freeroam/out/$NAME.gg"
bash tools/freeroam/push_phone.sh "tools/freeroam/out/$NAME.gg"
