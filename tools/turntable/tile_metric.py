#!/usr/bin/env python3
"""Tile cost of a ring of views, measured on the raw bake (tt-NNN.ids).

Per step between neighbouring views: 8x8 cells whose pixels change, and
tiles the next view has that this one does not; per view, distinct tiles;
and distinct tiles over the whole ring. A quick proxy for what the packer
will stream, used to compare turning the statue with moving the camera.

Usage: tile_metric.py BAKE_DIR [STEP]   (STEP: use every Nth view)
"""
import glob
import re
import sys


def tiles(path):
    b = open(path, "rb").read()
    return [bytes(b[(ty * 8 + y) * 160 + tx * 8 + x] for y in range(8) for x in range(8))
            for ty in range(18) for tx in range(20)]


def main():
    d = sys.argv[1]
    step = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    fs = sorted(f for f in glob.glob(d + "/tt-*.ids")
                if re.search(r"tt-\d{3}\.ids$", f))[::step]
    t = [tiles(f) for f in fs]
    n = len(t)
    ch = [sum(a != b for a, b in zip(t[i], t[(i + 1) % n])) for i in range(n)]
    new = [len(set(t[(i + 1) % n]) - set(t[i])) for i in range(n)]
    dist = [len(set(x)) for x in t]
    print("%s views=%d changed_cells/step=%.0f (max %d) new_tiles/step=%.0f (max %d) "
          "distinct/view=%.0f ring_distinct=%d"
          % (d, n, sum(ch) / n, max(ch), sum(new) / n, max(new), sum(dist) / n,
             len(set().union(*map(set, t)))))


if __name__ == "__main__":
    main()
