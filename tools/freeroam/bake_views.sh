#!/bin/sh
# Bake and shade perspective views (ROOM_BUNDLE_VIEWS) in parallel, keeping
# the raw captures only until they are shaded.
# Usage: bake_views.sh POSES_TXT OUT_DIR [JOBS] [BAKER]
set -e
POS=$1; OUT=$2; JOBS=${3:-4}; BAKER=${4:-./build/tt/bake}
cd "$(dirname "$0")/../.."
RAW=$OUT/raw; mkdir -p "$OUT/s" "$RAW"
n=$(wc -l < "$POS"); per=$(( (n+JOBS-1)/JOBS ))
split -l $per -d "$POS" "$RAW/p"
for f in "$RAW"/p??; do ROOM_BUNDLE_VIEWS=$f $BAKER "$RAW" > $f.log & done; wait
python3 tools/turntable/tt_shade.py "$RAW" "$OUT/s" --name view --width 160 --stops 5 \
   --aa-cells 0 --design tools/generated/turntable_hero_palette.json \
   --thresholds build/tt/tt_thresholds.json --jobs $JOBS > "$OUT/shade.json"
rm -rf "$RAW"
echo "baked $n views"
