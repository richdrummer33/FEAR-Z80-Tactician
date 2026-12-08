#!/usr/bin/env python3
"""Solve the two 16-colour background palettes for a turntable bake.

The free-walk palette lock (assets/gg-hero/doomguy-bg-palettes.json) had to
serve every camera position, so it carries only three shade stops per
material. The turntable has one camera, so it can afford its own CRAM: this
finds the pair of palettes that lets the most 8x8 cells, over every angle and
phase, draw all their colours from one palette, by local search from a
material/room split. Writes a lock-format JSON the packer reads unchanged.

Usage: tt_palettes.py FRAME_DIR OUT_JSON [--iters N]
"""
import argparse
import collections
import glob
import json
import os
import random
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ttcolours import gg_colours, name, swap_cost  # noqa: E402


def cell_sets(d):
    sets = collections.Counter()
    # Turntable frames (tt-NNN, 160 wide) or free-roam panoramas (pano-NNNNN,
    # 512 wide): the width comes from the file size.
    files = [f for f in glob.glob(os.path.join(d, "*.ids"))
             if re.search(r"(tt-\d{3}|pano-\d+)(\.[ab])?\.ids$", f)]
    phased = any(f.endswith((".a.ids", ".b.ids")) for f in files)
    for f in sorted(files):
        if phased and re.search(r"(tt-\d{3}|pano-\d+)\.ids$", f):
            continue
        raw = np.fromfile(f, np.uint8)
        cols = raw.size // (144 * 8)
        a = raw.reshape(18, 8, cols, 8).transpose(0, 2, 1, 3).reshape(18 * cols, 64)
        for c in a:
            m = 0
            for v in set(c.tolist()):
                m |= 1 << v
            sets[m] += 1
    return sets


def score(sets, m0, m1):
    return sum(c for m, c in sets.items() if m & ~m0 == 0 or m & ~m1 == 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("frames")
    ap.add_argument("out")
    ap.add_argument("--iters", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--design", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "generated",
        "hero_colour_palette.json"))
    o = ap.parse_args()
    sets = cell_sets(o.frames)
    uni = 0
    for m in sets:
        uni |= m
    U = [b for b in range(64) if uni >> b & 1]
    total = sum(sets.values())
    if len(U) > 32:
        raise SystemExit("%d colours cannot fit two palettes" % len(U))
    freq = collections.Counter()
    for m, c in sets.items():
        for b in U:
            if m >> b & 1:
                freq[b] += c
    # Start: statue colours in palette 0, room colours in palette 1, the
    # spare entries filled with the most used colours of the other side.
    hero = [b for b in U if b >= 16]
    room = [b for b in U if b < 16]
    p0 = set(hero[:16])
    p1 = set(room[:16])
    for b in sorted(U, key=lambda b: -freq[b]):
        if b not in p0 and len(p0) < 16:
            p0.add(b)
    for b in sorted(U, key=lambda b: -freq[b]):
        if b not in p1 and len(p1) < 16:
            p1.add(b)

    def mask(p):
        m = 0
        for b in p:
            m |= 1 << b
        return m
    # Objective: total fallback cost over all cells (0 for a cell that fits
    # a palette whole), so a cell that must lose a colour prefers to lose a
    # shade stop rather than a material.
    rgb = gg_colours(o.design)
    idx = {b: i for i, b in enumerate(U)}
    ms = list(sets)
    S = np.array([[m >> b & 1 for b in U] for m in ms], float)
    cnt = np.array([sets[m] for m in ms], float)
    C = np.array([[swap_cost(rgb, v, k) for k in U] for v in U], float)

    def cost(q0, q1):
        out = []
        for q in (q0, q1):
            cols = [idx[b] for b in q]
            out.append(S @ C[:, cols].min(1))
        return float((np.minimum(out[0], out[1]) * cnt).sum())
    rng = random.Random(o.seed)
    best = cur = cost(p0, p1)
    bestp = (set(p0), set(p1))
    for it in range(o.iters):
        q0, q1 = set(p0), set(p1)
        tgt = q0 if rng.random() < 0.5 else q1
        out = rng.choice(sorted(tgt))
        cand = [b for b in U if b not in tgt]
        if not cand:
            continue
        tgt.discard(out)
        tgt.add(rng.choice(cand))
        if any(b not in q0 and b not in q1 for b in U):
            continue
        c = cost(q0, q1)
        temp = max(1e-3, 2000.0 * (1 - it / o.iters))
        if c <= cur or rng.random() < pow(2.718, (cur - c) / temp):
            p0, p1, cur = q0, q1, c
            if c < best:
                best, bestp = c, (set(q0), set(q1))
    p0, p1 = bestp
    order = lambda p: sorted(p)
    res = {
        "_comment": ["Solved by tools/turntable/tt_palettes.py for one turntable bake."],
        "config": {"source": o.frames},
        "measured": {"cells": total, "colours": len(U),
                     "fit_directly": score(sets, mask(p0), mask(p1)),
                     "fallback_cost": best},
        "palette0": {"entries": [name(b) for b in order(p0)]},
        "palette1": {"entries": [name(b) for b in order(p1)]},
        "substitutions": {},
    }
    json.dump(res, open(o.out, "w"), indent=1)
    print(json.dumps(res["measured"]), "\np0", res["palette0"]["entries"],
          "\np1", res["palette1"]["entries"])
    miss = collections.Counter()
    for m, c in sets.items():
        if not (m & ~mask(p0) == 0 or m & ~mask(p1) == 0):
            miss[m] += c
    for m, c in miss.most_common(6):
        print("  unfit x%d:" % c, [name(b) for b in U if m >> b & 1])


if __name__ == "__main__":
    main()
