#!/bin/sh
# Bake, stitch and shade every lattice panorama in chunks, keeping only the
# shaded colour ids (the raw capture is ~1.9 MB per position).
# Usage: bake_lattice.sh POSITIONS OUT_SHADED [JOBS] [CHUNK]
set -e
POS=$1; OUT=$2; JOBS=${3:-4}; CHUNK=${4:-400}
cd "$(dirname "$0")/../.."
RAW=$OUT.raw; mkdir -p "$OUT" "$RAW"
total=$(wc -l < "$POS"); start=0
while [ $start -lt $total ]; do
  rm -rf "$RAW"/*; rm -f "$RAW"/.stitched
  tail -n +$((start+1)) "$POS" | head -n $CHUNK > "$RAW/chunk"
  # skip chunks already shaded
  last=$(tail -1 "$RAW/chunk" | cut -d' ' -f1)
  if [ -f "$OUT/pano-$(printf %05d $last).a.ids" ]; then start=$((start+CHUNK)); continue; fi
  n=$(wc -l < "$RAW/chunk"); per=$(( (n+JOBS-1)/JOBS ))
  split -l $per -d "$RAW/chunk" "$RAW/p"
  for f in "$RAW"/p*; do ROOM_BUNDLE_PANORAMA=$f ./build/tt/bake "$RAW" > $f.log & done; wait
  python3 tools/freeroam/pano_stitch.py "$RAW" > /dev/null
  python3 tools/turntable/tt_shade.py "$RAW" "$RAW/s" --name pano --width 512 --stops 5 \
     --aa-cells 0 --design tools/generated/turntable_hero_palette.json \
     --thresholds build/tt/tt_thresholds.json --jobs $JOBS > /dev/null
  for f in "$RAW"/s/pano-*.a.ids; do mv "$f" "$OUT/"; done
  start=$((start+CHUNK)); echo "baked $start / $total"
done
rm -rf "$RAW"
