#!/bin/sh
# Bake and shade perspective views (ROOM_BUNDLE_VIEWS) in chunks, JOBS baker
# processes at a time, keeping a chunk's raw captures (~0.55 MB a view) only
# until it is shaded. Chunks already shaded are skipped, so a stopped bake
# resumes where it was.
# Usage: bake_views.sh POSES_TXT OUT_DIR [JOBS] [CHUNK] [BAKER]
# SHADE_ARGS adds tt_shade options (e.g. "--half --floor --truth" for the
# temporal dither: half-stop phases, the floor edge, the continuous truth).
set -e
POS=$1; OUT=$2; JOBS=${3:-4}; CHUNK=${4:-6000}; BAKER=${5:-./build/tt/bake}
cd "$(dirname "$0")/../.."
RAW=$OUT/raw; mkdir -p "$OUT/s"
total=$(wc -l < "$POS"); start=0
while [ $start -lt $total ]; do
  last=$(tail -n +$((start+1)) "$POS" | head -n $CHUNK | tail -1 | cut -d' ' -f1)
  if [ -f "$OUT/s/view-$(printf %07d $last).a.ids" ]; then start=$((start+CHUNK)); continue; fi
  rm -rf "$RAW"; mkdir -p "$RAW"
  tail -n +$((start+1)) "$POS" | head -n $CHUNK > "$RAW/chunk"
  n=$(wc -l < "$RAW/chunk"); per=$(( (n+JOBS-1)/JOBS ))
  split -l $per -d "$RAW/chunk" "$RAW/p"
  for f in "$RAW"/p??; do ROOM_BUNDLE_VIEWS=$f $BAKER "$RAW" > $f.log & done; wait
  python3 tools/turntable/tt_shade.py "$RAW" "$OUT/s" --name view --width 160 --stops 5 \
     --aa-cells 0 --design tools/generated/turntable_hero_palette.json \
     --thresholds build/tt/tt_thresholds.json --jobs $JOBS $SHADE_ARGS > /dev/null
  start=$((start+CHUNK)); echo "baked $start / $total"
done
rm -rf "$RAW"
echo "baked $total views"
