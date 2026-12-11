#!/usr/bin/env bash
# 360 video -> GG-X look-around ROM, all stages (run in WSL from the repo root).
# Usage: bake_video.sh VIDEO|auto START END [FPS] [PITCHES] [CART_MIB] [NAME] [fit]
#   fit: if the bake is over the cart, drop frames from the start until it
#   fits (END is kept, ~2 MiB left free)
#   e.g. bake_video.sh "360° Video - half (1st half, one life).webm" 7 40 15 7 256 hl2_train_look
# Work folder ~/videobake/NAME; the ROM and a zip go to tools/videobake/out,
# and the ROM to a USB-connected phone's Download folder (push_phone.sh).
set -euo pipefail
VIDEO=$1; [ "$VIDEO" = auto ] && VIDEO=$(ls -1 *.webm | head -1); S=$2; E=$3; FPS=${4:-15}; NP=${5:-7}; CART=${6:-256}; NAME=${7:-video_look}; FIT=${8:-}
O=~/videobake/$NAME
GBDK=${GBDK:-$HOME/fear/FEAR-Z80-Tactician/.toolchain/gbdk}
VB="python3 tools/videobake/videobake.py"
MB="python3 tools/meshbake/meshbake.py"
source ~/mbvenv/bin/activate
mkdir -p "$O"
say(){ printf '\n\033[36m>> %s\033[0m\n' "$*"; }
say "1/7 decoding $S s to $E s at $FPS fps";   $VB frames "$VIDEO" "$O" --start "$S" --end "$E" --fps "$FPS"
say "2/7 lattice ($NP pitch levels x 64 headings)"; $VB lattice "$O" --pitches "$NP"
say "3/7 sample views";                         $VB sample "$O"
say "4/7 palettes + tile set";                  $MB palette "$O"; $MB train "$O" --k 384
say "5/7 projecting + tile-fitting every view"; $VB bake "$O" --keep-truth $((NP / 2 * 64)) $((NP / 2 * 64 + 16)) $((NP / 2 * 64 + 32))
$MB preview "$O" $((NP / 2 * 64)) $((NP / 2 * 64 + 16)) $((NP / 2 * 64 + 32)) >/dev/null
say "6/7 packing";                              $VB pack "$O" --cart-mib "$CART" ${FIT:+--fit}
say "7/7 building the ROM"
GBDK=$GBDK FR_MAIN=main_fr_video_gg.c bash tools/freeroam/build_freeroam_rom.sh "$O/pack" "$O/$NAME.gg" "$CART"
mkdir -p tools/videobake/out
cp "$O/$NAME.gg" "$O/$NAME.noi" tools/videobake/out/
( cd tools/videobake/out && rm -f "$NAME.zip" && python3 -c "import zipfile,sys;z=zipfile.ZipFile(sys.argv[1]+'.zip','w',zipfile.ZIP_DEFLATED,compresslevel=9);z.write(sys.argv[1]+'.gg');z.close()" "$NAME" )
say "done: tools/videobake/out/$NAME.gg (+ .zip)  ·  $(python3 -c "import json,sys;v=json.load(open(sys.argv[1]));print('%.2f s to %.2f s, %d frames' % (v['start'], v['end'], v['frames']))" "$O/video.json")  ·  $(python3 -c "import json,sys;r=json.load(open(sys.argv[1]));print('%.1f of %d MiB' % (r['image_used_mib'], r['cart_mib']))" "$O/pack/fr_pack.json")"
bash tools/videobake/push_phone.sh "tools/videobake/out/$NAME.gg"
