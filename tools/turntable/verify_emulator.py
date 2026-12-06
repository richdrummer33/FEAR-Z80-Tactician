#!/usr/bin/env python3
"""Compare the turntable ROM, as run by an emulator, with the host bake.

Runs tt_shot for a span of frames, reads which angle the ROM says is on screen
(g_tt_angle) and the frame counter (g_tt_frames), and checks every captured
frame pixel for pixel against the host render of that angle's colour ids in the
designed GG colours. Also checks that no frame is dropped: the ROM's frame
counter must advance exactly once per emulated frame.

Usage: verify_emulator.py SHOT CORE ROM NOI DESIGN FRAME_DIR STEP OUT_DIR FIRST LAST
"""
import glob
import os
import re
import subprocess
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ttcolours import gg_colours, load_ids  # noqa: E402


def main():
    shot, core, rom, noi, design, fdir, step, out, first, last = sys.argv[1:11]
    step, first, last = int(step), int(first), int(last)
    sym = dict(re.findall(r"DEF (\S+) 0x([0-9A-F]+)", open(noi).read()))
    base = int(sym["_g_tt_angle"], 16) - 0xC000
    assert int(sym["_g_tt_frames"], 16) - 0xC000 == base + 1
    os.makedirs(out, exist_ok=True)
    env = dict(os.environ, TT_SEQ=str(first), TT_RAM="%x,3" % base)
    run = subprocess.run([shot, core, rom, str(last), os.path.join(out, "emu")],
                         env=env, capture_output=True, text=True, check=True)
    ram = {}
    for line in run.stdout.splitlines():
        if line.startswith("RAM "):
            f, a, lo, hi = line.split()[1:]
            ram[int(f)] = (int(a, 16), int(lo, 16) | int(hi, 16) << 8)
    pal = gg_colours(design)
    universe = sorted(set(pal.values()))
    cache = {}

    def snap(rgb):
        if rgb not in cache:
            cache[rgb] = min(universe, key=lambda c: sum(
                (a - b * 17) ** 2 for a, b in zip(rgb, c)))
        return cache[rgb]
    files = sorted(glob.glob(os.path.join(fdir, "tt-*.ids")))[::step]
    want = {}
    bad_frames, seen, drops = [], set(), 0
    prev = None
    for f in range(first, last + 1):
        angle, count = ram[f]
        if prev is not None and count != (prev + 1) & 0xFFFF:
            drops += 1
        prev = count
        if angle not in want:
            want[angle] = [pal[v] for v in load_ids(files[angle])]
        got = Image.open(os.path.join(out, "emu-%05d.ppm" % f)).convert("RGB").getdata()
        # Emulators expand 4-bit colour their own way (Gearsystem goes through
        # RGB565), so snap each output pixel back to the nearest GG colour.
        diff = sum(1 for g, w in zip(got, want[angle]) if snap(g) != w)
        seen.add(angle)
        if diff:
            bad_frames.append((f, angle, diff))
    print("EMU_VERIFY frames=%d angles_seen=%d/%d dropped=%d mismatched_frames=%d"
          % (last - first + 1, len(seen), len(files), drops, len(bad_frames)))
    for b in bad_frames[:10]:
        print("  frame %d angle %d: %d pixels differ" % b)
    return 1 if bad_frames or drops or len(seen) != len(files) else 0


if __name__ == "__main__":
    sys.exit(main())
