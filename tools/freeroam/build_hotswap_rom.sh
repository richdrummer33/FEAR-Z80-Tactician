#!/usr/bin/env bash
# Room 1 hot-slot test ROM (WSL, from the -npc worktree): patch the finished
# st4 route ROM with tools/meshbake/hotswap.py's box (hspatch.py), build the
# runtime with FR_HOTSWAP against the hs_data.h that wrote, splice it in, zip
# it, and push it to a USB-connected phone.
#   build_hotswap_rom.sh [WORK] [BAKE] [PACK] [ROM]
set -euo pipefail
cd /mnt/g/Git/FEAR-Z80-Tactician-npc
[ -f ~/mbvenv/bin/activate ] && source ~/mbvenv/bin/activate
W=${1:-build/hotswap1}
B=${2:-build/meshbake/route12_rtx_st4}
PK=${3:-$B/pack_e1m1_route12_st4_uv}
ROM=${4:-tools/freeroam/out/e1m1_route12_st4_uv.gg}
OUT=$W/room1_hotswap.gg
LCC=${GBDK:-$HOME/fear/FEAR-Z80-Tactician/.toolchain/gbdk}/bin/lcc
say(){ printf '\n\033[36m>> %s\033[0m\n' "$*"; }
say "1/4 the box's views, wish lists and pool into the ROM's free banks"
python3 -u tools/freeroam/hspatch.py --rom "$ROM" --out "$OUT" --pack "$PK" --bake "$B" --work "$W" --hdr-out "$W"
say "2/4 the runtime with hot slots"
mkdir -p "$W/obj"
"$LCC" -mz80:gg -Wl-j -Wm-yoA -Wm-yt0x00 -I"$W" -I"$PK" -Isrc -Wf--opt-code-speed -DFR_ENEMY -DFR_HOTSWAP=1 \
  -c -o "$W/obj/main.o" "$W/code/main_fr_persp_gg.c"
"$LCC" -mz80:gg -Wl-j -Wm-yoA -Wm-yt0x00 -o "$W/obj/base.gg" "$W/obj/main.o"
END=$(sed -n 's/.*\([0-9A-F]\{8\}\)  s__GSFINA.*/\1/p' "$W/obj/base.map")
echo "code ends at 0x$END (the GG-X marker is at 0x7FD0)"
[ $((16#$END)) -le $((16#7FD0)) ] || { echo "the runtime runs into the GG-X marker" >&2; exit 1; }
say "3/4 splice"
python3 -u tools/freeroam/hspatch.py --splice "$W/obj/base.gg" --out "$OUT"
cp "$W/obj/base.noi" "${OUT%.gg}.noi"
say "4/4 zip + phone"
python3 -c "import zipfile,sys;z=zipfile.ZipFile(sys.argv[1],'w',zipfile.ZIP_DEFLATED,compresslevel=1);z.write(sys.argv[2],'room1_hotswap.gg');z.close()" "$W/room1_hotswap.zip" "$OUT"
ls -l "$W/room1_hotswap.zip"
bash tools/freeroam/push_phone.sh "$OUT" || echo "(no phone)"
say "done: $OUT"
