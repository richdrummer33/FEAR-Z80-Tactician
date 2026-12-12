#!/usr/bin/env bash
# Re-pack and rebuild a finished video bake (new runtime or soundtrack), no
# re-render: pack (+ PSG soundtrack) -> ROM -> zip -> phone.
# Usage: repack_video.sh NAME [CART_MIB] [fit]   (run in WSL from the repo root)
set -euo pipefail
NAME=$1; CART=${2:-512}; FIT=${3:-}
O=~/videobake/$NAME
GBDK=${GBDK:-$HOME/fear/FEAR-Z80-Tactician/.toolchain/gbdk}
source ~/mbvenv/bin/activate
say(){ printf '\n\033[36m>> %s\033[0m\n' "$*"; }
say "1/3 packing $NAME (with the PSG soundtrack)"
python3 tools/videobake/videobake.py pack "$O" --cart-mib "$CART" ${FIT:+--fit}
say "2/3 building the ROM"
GBDK=$GBDK FR_MAIN=main_fr_video_gg.c bash tools/freeroam/build_freeroam_rom.sh "$O/pack" "$O/$NAME.gg" "$CART"
mkdir -p tools/videobake/out
cp "$O/$NAME.gg" "$O/$NAME.noi" tools/videobake/out/
( cd tools/videobake/out && rm -f "$NAME.zip" && python3 -c "import zipfile,sys;z=zipfile.ZipFile(sys.argv[1]+'.zip','w',zipfile.ZIP_DEFLATED,compresslevel=9);z.write(sys.argv[1]+'.gg');z.close()" "$NAME" )
say "3/3 phone"
bash tools/videobake/push_phone.sh "tools/videobake/out/$NAME.gg"
say "done: tools/videobake/out/$NAME.gg  ·  $(python3 -c "import json,sys;r=json.load(open(sys.argv[1]));print('%.2f of %d MiB' % (r['image_used_mib'], r['cart_mib']))" "$O/pack/fr_pack.json")"
