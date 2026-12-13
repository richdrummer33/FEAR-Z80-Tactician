#!/usr/bin/env bash
# Run bake_ui.py in the WSL copy of the repo (where the bakes live), with
# this checkout's tools and runtime copied over first. Resumes a part-done
# bake in OUT from its last checkpoint (every 25 spots) unless you pass
# --fresh or --restart-bake, so after a crash (Ctrl+C, a driver reset, a
# reboot) run the same command again.
#   bake.sh [bake_ui args...]   e.g.  bake.sh --scene route12 --out build/meshbake/route12x --tiles 360 --tracer gpu --tilefit gpu
set -euo pipefail
SRC=$(cd "$(dirname "$0")/../.." && pwd)
DST=${FEAR_WSL_REPO:-$HOME/fear/FEAR-Z80-Tactician}
mkdir -p "$DST"
[ "$SRC" != "$DST" ] && cp -a "$SRC/tools" "$SRC/src" "$DST/"
[ -f ~/mbvenv/bin/activate ] && source ~/mbvenv/bin/activate
cd "$DST"
exec python3 tools/meshbake/bake_ui.py "$@"
