#!/usr/bin/env python3
"""Compare the turntable ROM, as run by an emulator, with the host bake.

Runs tt_shot for a span of frames, reads which angle the ROM says is on screen
(g_tt_angle) and the frame counter (g_tt_frames), and checks every captured
frame pixel for pixel against the host render of that angle's colour ids in the
designed GG colours. Also checks that no frame is dropped: the ROM's frame
counter must advance exactly once per emulated frame.

Usage: verify_emulator.py SHOT CORE ROM NOI DESIGN FRAME_DIR STEP OUT_DIR FIRST LAST

A two-ring ROM (g_tt_ring) is checked against FRAME_DIR on ring 0 and the
directory in $TT_RING1_FRAMES on ring 1. Its fades between rings are dimmed
on purpose, so their frames are reported as mismatched ranges.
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
    phased = "_g_tt_phase" in sym
    if phased:
        assert int(sym["_g_tt_phase"], 16) - 0xC000 == base + 3
    # More than 256 angles: the high byte of the angle is g_tt_angle_hi.
    hi_off = int(sym["_g_tt_angle_hi"], 16) - 0xC000 - base if "_g_tt_angle_hi" in sym else None
    ring_off = int(sym["_g_tt_ring"], 16) - 0xC000 - base if "_g_tt_ring" in sym else None
    span = max([4] + [o + 1 for o in (hi_off, ring_off) if o is not None])
    os.makedirs(out, exist_ok=True)
    env = dict(os.environ, TT_SEQ=str(first - int(os.environ.get("TT_STATE_LAG", "0"))),
               TT_RAM="%x,%d" % (base, span))
    run = subprocess.run([shot, core, rom, str(last), os.path.join(out, "emu")],
                         env=env, capture_output=True, text=True, check=True)
    ram, late = {}, None
    for line in run.stdout.splitlines():
        if line.startswith("RAM "):
            v = line.split()[1:]
            f, a, lo, hi, ph = v[:5]
            if len(v) > 6:
                late = int(v[6], 16)      # g_tt_late, base + 5
            a = int(a, 16) | (int(v[1 + hi_off], 16) << 8 if hi_off is not None else 0)
            ram[int(f)] = (a, int(lo, 16) | int(hi, 16) << 8,
                           int(ph, 16) if phased else 0,
                           int(v[1 + ring_off], 16) if ring_off is not None else 0)
    pal = gg_colours(design)
    universe = sorted(set(pal.values()))
    cache = {}

    def snap(rgb):
        if rgb not in cache:
            cache[rgb] = min(universe, key=lambda c: sum(
                (a - b * 17) ** 2 for a, b in zip(rgb, c)))
        return cache[rgb]
    def listing(d):
        return sorted(f for f in glob.glob(os.path.join(d, "tt-*.ids"))
                      if re.search(r"tt-\d{3}\.ids$", f))[::step]
    rings = [listing(fdir)]
    if os.environ.get("TT_RING1_FRAMES"):
        rings.append(listing(os.environ["TT_RING1_FRAMES"]))
    files = rings[0]

    def phase_file(ring, angle, ph):
        f = rings[ring][angle][:-4] + (".b.ids" if ph else ".a.ids")
        return f if os.path.exists(f) else rings[ring][angle]
    want = {}
    bad_frames, seen, drops = [], set(), 0
    # A ROM whose frame work starts above VBlank (at line 168, below the GG's
    # window) has already moved on to the next frame's state when the
    # emulator ends a frame: the picture of frame f is then the state read
    # after frame f - 1. TT_STATE_LAG=1 says so.
    lag = int(os.environ.get("TT_STATE_LAG", "0"))
    prev = None
    for f in range(first, last + 1):
        angle, count, ph, ring = ram[f - lag]
        if prev is not None and count != (prev + 1) & 0xFFFF:
            drops += 1
        prev = count
        key = (ring, angle, ph)
        if key not in want:
            want[key] = [pal[v] for v in load_ids(phase_file(ring, angle, ph))]
        got = Image.open(os.path.join(out, "emu-%05d.ppm" % f)).convert("RGB").getdata()
        # Emulators expand 4-bit colour their own way (Gearsystem goes through
        # RGB565), so snap each output pixel back to the nearest GG colour.
        diff = sum(1 for g, w in zip(got, want[key]) if snap(g) != w)
        seen.add((ring, angle))
        if diff:
            bad_frames.append((f, angle, diff))
    print("EMU_VERIFY frames=%d angles_seen=%d/%d dropped=%d mismatched_frames=%d"
          % (last - first + 1, len(seen), sum(map(len, rings)), drops, len(bad_frames))
          + ("" if late is None else " late_steps=%d" % late))
    for b in bad_frames[:10]:
        print("  frame %d angle %d: %d pixels differ" % b)
    if bad_frames:
        rs = []
        for f, _, _ in bad_frames:
            if rs and rs[-1][1] == f - 1:
                rs[-1][1] = f
            else:
                rs.append([f, f])
        print("  mismatched frame ranges: " + ", ".join(
            "%d-%d" % (x, y) if x != y else str(x) for x, y in rs))
    return 1 if bad_frames or drops or len(seen) != sum(map(len, rings)) else 0


if __name__ == "__main__":
    sys.exit(main())
