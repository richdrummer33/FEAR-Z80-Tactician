#!/usr/bin/env bash
# The E1M1 pool-room bake end to end (docs/FREEROAM_MESHBAKE.md).
# Usage: run_e1m1_pool.sh PATH/TO/scene.gltf [OUT_DIR] [CART_MIB]
#   needs GBDK 4.5.0 at $GBDK or .toolchain/gbdk for the ROM step
set -euo pipefail
GLTF=$1; B=${2:-build/meshbake}; MIB=${3:-32}
CFG=tools/meshbake/scenes/e1m1_poolroom.json
P=$B/pool; MB="python3 tools/meshbake/meshbake.py"
mkdir -p "$B"
python3 tools/panobake/gltf_to_soup.py "$GLTF" "$B/e1m1.soup" --ambient 0.8 --fullbright F_SKY1
$MB lattice "$B/e1m1.soup" $CFG $P          # 1,523 nodes at 16 units
$MB sample  "$B/e1m1.soup" $CFG $P --nodes 48   # ~1 min
$MB palette $P                              # ~2 min
$MB train   $P --k 384                      # ~2 min
START=$(python3 -c "import json;print(json.load(open('$P/lattice.json'))['start_node']*64)")
$MB bake "$B/e1m1.soup" $CFG $P --keep-truth $(seq $START $((START+63)))   # ~45 min, resumable
$MB preview $P $(seq $START 8 $((START+63)))
python3 tools/freeroam/pack_persp.py - $P/palettes.json $P $P $P/pack \
  --start -780 -3232 180 --walk 128 --strafe 96 --turn 2 --sprint 2
FR_MAIN=main_fr_persp_gg.c tools/freeroam/build_freeroam_rom.sh $P/pack $B/e1m1_pool_persp.gg $MIB
