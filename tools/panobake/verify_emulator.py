#!/usr/bin/env python3
"""Run the panorama walkthrough ROM headless under scripted input and check
every frame pixel for pixel against the packed panoramas.

The ROM publishes, in work RAM, the pan position, the vertical scroll and
which node's column the name table shows for each of the 80 pan columns
(g_colnode). From those and the packer's quantized panoramas (shown.npy)
the expected 160x144 picture is composed -- including mid-dissolve frames,
where columns of two nodes are mixed -- and compared with the frame the
emulator drew. The ROM sets its registers below the window for the NEXT
frame, so state and picture may be one frame apart: both lags are tried and
the better one reported.

Usage: verify_emulator.py SHOT CORE ROM NOI PACK_DIR OUT_DIR FRAMES INPUT
  INPUT as pano_shot's TT_INPUT, e.g. "30-200:R,240-244:U"
Writes OUT_DIR/report.json, a GIF of the run and mismatch images.
"""
import json
import os
import re
import subprocess
import sys

import numpy as np
from PIL import Image


def sym(noi, name):
    for line in open(noi):
        m = re.match(r"DEF (\S+) 0x([0-9A-Fa-f]+)", line)
        if m and m.group(1) == name:
            return int(m.group(2), 16)
    raise SystemExit("no symbol " + name)


def main():
    shot, core, rom, noi, pack, out, frames, inp = sys.argv[1:9]
    frames = int(frames)
    os.makedirs(out, exist_ok=True)
    shown = np.load(os.path.join(pack, "shown.npy"))          # (N,152,640,3)
    q = (shown.astype(np.int32) + 8) // 17                    # 4-bit
    base = sym(noi, "_g_node")
    off = {k: sym(noi, k) - base for k in ("_g_node", "_g_show_pan", "_g_show_vs", "_g_mode",
                                           "_g_frames", "_g_stalls", "_g_colnode",
                                           "_g_pan", "_g_vscroll")}
    span = off["_g_show_vs"] + 1
    env = dict(os.environ, TT_SEQ="1", TT_RAM="%x,%d" % (base - 0xC000, span), TT_INPUT=inp)
    res = subprocess.run([shot, core, rom, str(frames), os.path.join(out, "f")],
                         env=env, capture_output=True, text=True)
    states = {}
    for line in res.stdout.splitlines():
        if line.startswith("RAM "):
            p = line.split()
            b = [int(x, 16) for x in p[2:]]
            states[int(p[1])] = dict(
                node=b[off["_g_node"]], pan=b[off["_g_show_pan"]] | b[off["_g_show_pan"] + 1] << 8,
                vs=b[off["_g_show_vs"]],
                live_pan=b[off["_g_pan"]] | b[off["_g_pan"] + 1] << 8, live_vs=b[off["_g_vscroll"]], mode=b[off["_g_mode"]],
                frame=b[off["_g_frames"]] | b[off["_g_frames"] + 1] << 8,
                stalls=b[off["_g_stalls"]] | b[off["_g_stalls"] + 1] << 8,
                cols=b[off["_g_colnode"]:off["_g_colnode"] + 80])

    def expect(st):
        img = np.zeros((144, 160, 3), np.int32)
        for x in range(160):
            p = (st["pan"] + x) % 640
            n = st["cols"][p >> 3]
            if n == 255:
                return None
            img[:, x] = q[n, st["vs"]:st["vs"] + 144, p]
        return img

    def got(k):
        a = np.asarray(Image.open(os.path.join(out, "f-%05d.ppm" % k)), np.int32)
        return (a * 15 + 127) // 255

    # The core's frame boundary can fall either side of the ROM's blank
    # work, so a frame is accepted if it equals, exactly, the picture of one
    # of the ROM's own states read at this frame or the one before (the
    # published snapshot or the live fields).
    def candidates(k):
        for r in (k - 1, k):
            st = states.get(r)
            if not st:
                continue
            yield dict(st)
            yield dict(st, pan=st["live_pan"], vs=st["live_vs"])

    def per_column(k, g):
        """Fallback: two name-table switches can land between RAM reads.
        Each 8-px pan column must then exactly equal that column of one of
        the nodes any candidate state names for it."""
        cands = list(candidates(k))
        best = None
        for st in cands:
            bad = 0
            for x0 in range(-(st["pan"] % 8), 160, 8):
                xs = [x for x in range(x0, x0 + 8) if 0 <= x < 160]
                c = ((st["pan"] + xs[0]) % 640) >> 3
                opts = {cs["cols"][c] for cs in cands} - {255}
                cols = [(st["pan"] + x) % 640 for x in xs]
                errs = [int((np.abs(g[:, xs] - q[n][st["vs"]:st["vs"] + 144][:, cols]).sum(-1) > 0).sum())
                        for n in opts]
                bad += min(errs) if errs else 144 * len(xs)
            if best is None or bad < best:
                best = bad
        return best

    first = min(k for k, s in states.items() if s["frame"] > 2)
    rs, lag, percol = [], "either", 0
    for k in range(first, frames + 1):
        g = got(k)
        best = None
        for st in candidates(k):
            e = expect(st)
            if e is None:
                continue
            bad = int((np.abs(g - e).sum(-1) > 0).sum())
            if best is None or bad < best[0]:
                best = (bad, st)
            if bad == 0:
                break
        bad = best[0] if best else 160 * 144
        if bad:
            bad = per_column(k, g)
            percol += bad == 0
        rs.append((k, bad))
    badf = [(k, b) for k, b in rs if b]

    def expect_best(k):
        g = got(k)
        return min((expect(st) for st in candidates(k) if expect(st) is not None),
                   key=lambda e: (np.abs(g - e).sum(-1) > 0).sum())
    modes = {}
    for k, s in states.items():
        modes[s["mode"]] = modes.get(s["mode"], 0) + 1
    nodes = []
    for k in sorted(states):
        if not nodes or nodes[-1][1] != states[k]["node"]:
            nodes.append((k, states[k]["node"]))
    rep = dict(frames_checked=len(rs), lag=lag, frames_matched_per_column=percol, frames_mismatched=len(badf),
               worst=sorted(badf, key=lambda t: -t[1])[:10],
               stalls=states[frames]["stalls"], frames_by_mode=modes,
               node_path=nodes, vscroll_values=sorted({s["vs"] for s in states.values()}))
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=1)
    print(json.dumps(rep, indent=1))
    for k, b in rep["worst"][:3]:
        e = expect_best(k)
        g = got(k)
        im = np.concatenate([g, e, (np.abs(g - e).sum(-1, keepdims=True) > 0) * 15 * np.ones(3, int)], 1)
        Image.fromarray((im * 17).astype(np.uint8)).resize((960, 288), Image.NEAREST).save(
            os.path.join(out, "mismatch-%05d.png" % k))
    # GIF of the run, every 2nd frame, 2x
    gif = [Image.open(os.path.join(out, "f-%05d.ppm" % k)).resize((320, 288), Image.NEAREST)
           for k in range(first, frames + 1, 2)]
    gif[0].save(os.path.join(out, "run.gif"), save_all=True, append_images=gif[1:],
                duration=33, loop=0)


if __name__ == "__main__":
    main()
