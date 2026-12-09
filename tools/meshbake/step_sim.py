#!/usr/bin/env python3
"""Host model of the cart's step transition (src/main_fr_persp_gg.c,
FR_STEPS): what the screen shows, frame by frame, when the player walks from
one node onto a neighbour at another floor height.

It replays the runtime's schedule on the baked layouts: sub-height 1 = the
old view (A/B dither) scrolled by d/4; 2 = old A in table A at +d/2 and new
A in table B at -d/2, flipping every frame; 3 = new A in both at -d/4;
4 = new A/B at rest. d = -dz * step_px (content up when the eye goes down).
Lines the scroll brings in from outside the window show the fill tile
(name word 0), as on the cart.

Writes OUT/preview/step-N1-N2-hH.gif (the LCD's two-frame average, the way
the dither is seen; 2x) and a PNG strip of the distinct perceived frames.

Usage: step_sim.py OUT_DIR [--pair N1 N2] [--heading H] [--step-px 0.5]
           [--subf 3]
"""
import argparse
import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import meshbake as mb  # noqa: E402


def shifted(img, fill, v):
    """Screen with vertical scroll v (content moves up by v px)."""
    if v == 0:
        return img
    out = np.empty_like(img)
    if v > 0:
        out[:-v], out[-v:] = img[v:], fill[:v]
    else:
        out[-v:], out[:-v] = img[:v], fill[:(-v)]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--pair", type=int, nargs=2)
    ap.add_argument("--heading", type=int, default=32)
    ap.add_argument("--step-px", type=float, default=0.5)
    ap.add_argument("--subf", type=int, default=3)
    ap.add_argument("--hold", type=int, default=12, help="frames at rest before and after")
    o = ap.parse_args()
    lat = json.load(open(os.path.join(o.out, "lattice.json")))
    H = lat["headings"]
    floor = lat["node_floor"]
    grid = np.array(lat["grid"])
    if o.pair:
        n1, n2 = o.pair
    else:   # first east-west neighbours with different floors, facing west
        n1 = n2 = None
        for j in range(grid.shape[0]):
            for i in range(grid.shape[1] - 1):
                a, b = grid[j, i + 1], grid[j, i]
                if a >= 0 and b >= 0 and floor[a] != floor[b] and n1 is None:
                    n1, n2 = int(a), int(b)
    pal = np.array(json.load(open(os.path.join(o.out, "palettes.json")))["rgb15"], np.float32)
    vocab = np.load(os.path.join(o.out, "vocab.npy"))
    LA = np.load(os.path.join(o.out, "layouts.npy"), mmap_mode="r")
    LB = np.load(os.path.join(o.out, "layouts_b.npy"), mmap_mode="r")
    h = o.heading
    v1, v2 = n1 * H + h, n2 * H + h
    old_a, old_b = mb.render_words(LA[v1], vocab, pal), mb.render_words(LB[v1], vocab, pal)
    new_a, new_b = mb.render_words(LA[v2], vocab, pal), mb.render_words(LB[v2], vocab, pal)
    fill = mb.render_words(np.zeros(360, np.uint16), vocab, pal)
    dz = floor[n2] - floor[n1]
    d = int(round(-dz * o.step_px))
    ln = max(2, round(abs(dz) * o.subf / 8))
    frames = []                       # (image, label)
    for k in range(o.hold):
        frames.append((old_a if k % 2 == 0 else old_b, "rest"))
    for k in range(ln):
        frames.append((shifted(old_a if k % 2 else old_b, fill, d // 4), "1/4"))
    for k in range(ln):
        frames.append(((shifted(old_a, fill, d // 2) if k % 2 else shifted(new_a, fill, -(d // 2))), "1/2"))
    for k in range(ln):
        frames.append((shifted(new_a, fill, -(d // 4)), "3/4"))
    for k in range(o.hold):
        frames.append((new_a if k % 2 == 0 else new_b, "rest"))
    seen = [((a.astype(np.uint16) + b) // 2).astype(np.uint8)
            for (a, _), (b, _) in zip(frames, frames[1:])]
    pdir = os.path.join(o.out, "preview")
    os.makedirs(pdir, exist_ok=True)
    tag = "step-%d-%d-h%d" % (n1, n2, h)
    ims = [Image.fromarray(s).resize((320, 288), Image.NEAREST) for s in seen]
    ims[0].save(os.path.join(pdir, tag + ".gif"), save_all=True, append_images=ims[1:],
                duration=1000 // 60 * 2, loop=0)
    # strip: rest, each sub-height, rest
    pick, last = [], None
    for i, (_, lab) in enumerate(frames[1:]):
        if lab != last:
            pick.append(i)
            last = lab
    strip = np.concatenate([seen[min(i + 1, len(seen) - 1)] for i in pick] + [seen[-1]], 1)
    Image.fromarray(strip).resize((strip.shape[1] * 2, 288), Image.NEAREST).save(
        os.path.join(pdir, tag + ".png"))
    print(json.dumps({"from": n1, "to": n2, "floor": [floor[n1], floor[n2]], "d_px": d,
                      "frames_per_sub": ln, "gif": os.path.join(pdir, tag + ".gif")}))


if __name__ == "__main__":
    main()
