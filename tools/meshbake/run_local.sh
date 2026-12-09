#!/usr/bin/env bash
# Local (desktop) run of the E1M1 pool-room bake: bake -> pack -> GG-X ROM.
# Tracing and pair-snap run on the GPU when PyTorch sees CUDA (auto), else on
# the CPU (C tracer, numpy pair-snap).
# See tools/meshbake/LOCAL_GPU.md.
#
# Usage: tools/meshbake/run_local.sh [OUT_DIR] [--fresh] [--device auto|cpu|cuda]
#                                    [--tracer auto|c|torch]
#   OUT_DIR   default build/meshbake/pool4 (the package ships its lattice,
#             palettes and tile set there, so only the bake itself runs)
#   --fresh   redo sample, palette and tile training too (+3-4 min)
# Resumable: rerun after a stop and the bake carries on from its last
# 25-node checkpoint.
set -euo pipefail
cd "$(dirname "$0")/../.."
P=build/meshbake/pool4; FRESH=0; DEV=auto; TR=auto
while [ $# -gt 0 ]; do
  case $1 in
    --fresh) FRESH=1;;
    --device) DEV=$2; shift;;
    --tracer) TR=$2; shift;;
    *) P=$1;;
  esac; shift
done
SOUP=build/meshbake/e1m1.soup
CFG=tools/meshbake/scenes/e1m1_poolroom.json
MB="python3 tools/meshbake/meshbake.py"
T0=$(date +%s)
stamp() { echo "[$(( $(date +%s) - T0 ))s] $*"; }

[ -f "$SOUP" ] || { echo "missing $SOUP (unzip the package at the repo root)"; exit 1; }
mkdir -p "$P"
if [ ! -f "$P/lattice.json" ]; then stamp lattice; $MB lattice "$SOUP" $CFG "$P"; fi
if [ $FRESH = 1 ] || [ ! -f "$P/palettes.json" ]; then
  stamp sample;  $MB sample "$SOUP" $CFG "$P" --nodes 48 --tracer $TR 2>&1 | grep -v "^light cache"
  stamp palette; $MB palette "$P"
fi
if [ $FRESH = 1 ] || [ ! -f "$P/vocab.npy" ]; then stamp train; $MB train "$P" --k 384; fi

START=$(python3 -c "import json;print(json.load(open('$P/lattice.json'))['start_node']*64)")
stamp "bake (tracer $TR, pair-snap $DEV)"
$MB bake "$SOUP" $CFG "$P" --tracer "$TR" --device "$DEV" --max-b 64 --batch 256 \
  --keep-truth $(seq $START $((START+63))) 2>&1 | grep -v "^light cache"
stamp preview; $MB preview "$P" $(seq $START 8 $((START+63)))

pack() {
  python3 tools/freeroam/pack_persp.py - "$P/palettes.json" "$P" "$P" "$P/pack" \
    --start -780 -3232 180 --walk 128 --strafe 96 --turn 2 --sprint 2 > "$P/pack.log" 2>&1
}
stamp pack
if ! pack; then   # over 64 MiB: fewer dither patches a view, then again
  tail -2 "$P/pack.log"; stamp "pack too big: trimming B to 48 patches a view"
  $MB trim-b "$P" --max-b 48; pack || { tail -5 "$P/pack.log"; exit 1; }
fi
stamp rom
mkdir -p build/meshbake
FR_MAIN=main_fr_persp_gg.c tools/freeroam/build_freeroam_rom.sh "$P/pack" build/meshbake/e1m1_pool_persp.gg 64
stamp "done: build/meshbake/e1m1_pool_persp.gg  (previews in $P/preview)"
