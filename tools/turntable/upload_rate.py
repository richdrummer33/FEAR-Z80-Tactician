#!/usr/bin/env python3
"""Tiles the turntable ROM uploads per frame while it streams.

Usage: upload_rate.py ROM NOI PACK CORE [SHOT]

Holds RIGHT for a revolution in the emulator, reads the upload cursor at each
frame boundary, maps it to tiles done in its stream (from PACK's stream
sources), and reports the per-frame progress between boundaries the stream
ran across. SHOT defaults to tt_shot beside the ROM."""
import bisect
import os
import re
import shutil
import subprocess
import sys
import tempfile
rom, noi, pack, core = sys.argv[1:5]
shot = os.path.join(os.path.dirname(os.path.abspath(rom)), "tt_shot") if len(sys.argv) < 6 else sys.argv[5]

sym = {k: int(v, 16) for k, v in re.findall(r"DEF (\S+) 0x([0-9A-F]+)", open(noi).read())}
# streams: (bank, start addr) -> cumulative tiles by offset
streams = []
for k, v in sym.items():
    m = re.match(r"_tt_up([fb])_(\d{3})$", k)
    if not m: continue
    d = open(os.path.join(pack, k[1:] + ".c")).read()
    x = [int(t, 16) for t in re.findall(r"0x[0-9A-Fa-f]+", d[d.index("{"):])]
    marks = []
    p = 1
    for _ in range(x[0]):
        nr = x[p + 1]; p += 2
        for _ in range(nr):
            c = x[p + 2]; p += 3
            for j in range(c):
                marks.append(p + 2); p += 2
    streams.append((v >> 16, v & 0xFFFF, len(x), marks))
streams.sort()
lo = sym["_g_tt_angle"]; hi = sym["_g_up_tbank"]
env = dict(os.environ, TT_SEQ="1", TT_RAM="%x,%d" % (lo - 0xC000, hi - lo + 1), TT_INPUT="30-1660:R")
tmp = os.path.join(tempfile.mkdtemp(), "rt")
r = subprocess.run([shot, core, rom, "1660", tmp], env=env,
                   capture_output=True, text=True, check=True)
shutil.rmtree(os.path.dirname(tmp))


def where(bank, ptr):
    for b, a, n, marks in streams:
        if b == bank and a <= ptr <= a + n:
            return (b, a), bisect.bisect_right(marks, ptr - a)
    return None, None
prev = None; deltas = []
for l in r.stdout.splitlines():
    if not l.startswith("RAM "): continue
    f = int(l.split()[1]); b = [int(x, 16) for x in l.split()[2:]]
    if f < 200: continue
    g = lambda s, n=1: b[sym[s] - lo] | (b[sym[s] - lo + 1] << 8 if n == 2 else 0)
    busy = g("_g_up_parts") or g("_g_up_runs") or g("_g_up_left")
    key, done = where(g("_g_up_bank"), g("_g_up_ptr", 2)) if busy else (None, None)
    if prev and key and prev[0] == key: deltas.append(done - prev[1])
    prev = (key, done) if key else None
deltas.sort()
core_d = deltas[len(deltas) // 10: len(deltas) * 9 // 10]
print("%s: tiles per streaming frame median %d mean(middle 80%%) %.1f  (n=%d)"
      % (os.path.basename(rom), deltas[len(deltas) // 2], sum(core_d) / len(core_d), len(deltas)))
