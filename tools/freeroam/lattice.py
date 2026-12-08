#!/usr/bin/env python3
"""Lay out the free-roam camera lattice: where on the floor the camera may be.

The floor is the Doomguy chamber (x 36..116, y -40..88), kept MARGIN units
off the walls and the four corner pillars, and CLEAR units off the statue.
The statue's footprint is measured, not assumed: a probe bake of panoramas
round it (pano-*.cap/.ids, stitched) gives, for every statue pixel, the
point where its ray meets the statue (column angle, depth), and the union of
those points over all the probes is the diorama's outline from the floor.

Writes OUT/positions.txt ("id x y" per walkable node, for the baker) and
OUT/lattice.json (origin, spacing, size, node id grid with -1 = blocked).

Usage: lattice.py PROBE_DIR PROBE_POSITIONS OUT SPACING [--clear 3] [--margin 4]
"""
import argparse
import json
import math
import os

import numpy as np

CAP = np.dtype([("incident", "<f4"), ("vis", "<f4"), ("open", "<f4"), ("crease", "<f4"),
                ("depth", "<f4"), ("cover", "<u2"), ("family", "u1"), ("hit", "u1")])
ROOM = (36.0, -40.0, 116.0, 88.0)
# Pillars: add_solid_wall_line centre lines (x, y0..y1), 8 units thick.
PILLARS = [(54, -20, -12), (102, -20, -12), (54, 60, 68), (102, 60, 68)]


def footprint(probe, positions):
    pos = [tuple(map(float, line.split()[1:3])) for line in open(positions)]
    pts = []
    for i, (cx, cy) in enumerate(pos):
        c = np.fromfile(os.path.join(probe, "pano-%05d.cap" % i), CAP).reshape(144, 512)
        ids = np.fromfile(os.path.join(probe, "pano-%05d.ids" % i), np.uint8).reshape(144, 512)
        ys, xs = np.nonzero((ids >= 16) & (c["hit"] > 0))
        d = c["depth"][ys, xs]
        th = xs * 2 * math.pi / 512
        pts.append(np.stack([cx + d * np.cos(th), cy + d * np.sin(th)], 1))
    return np.concatenate(pts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("probe")
    ap.add_argument("probe_positions")
    ap.add_argument("out")
    ap.add_argument("spacing", type=float)
    ap.add_argument("--clear", type=float, default=3.0)
    ap.add_argument("--margin", type=float, default=4.0)
    o = ap.parse_args()
    pts = footprint(o.probe, o.probe_positions)
    # Statue occupancy on a 0.25-unit grid, then distance-to-statue by dilation.
    res = 0.25
    x0, y0, x1, y1 = ROOM
    gw, gh = int((x1 - x0) / res) + 1, int((y1 - y0) / res) + 1
    occ = np.zeros((gh, gw), bool)
    ix = ((pts[:, 0] - x0) / res).astype(int)
    iy = ((pts[:, 1] - y0) / res).astype(int)
    ok = (ix >= 0) & (ix < gw) & (iy >= 0) & (iy < gh)
    occ[iy[ok], ix[ok]] = True
    r = int(math.ceil(o.clear / res))
    near = np.zeros_like(occ)
    ys, xs = np.nonzero(occ)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dx * dx + dy * dy <= r * r:
                yy, xx = ys + dy, xs + dx
                k = (yy >= 0) & (yy < gh) & (xx >= 0) & (xx < gw)
                near[yy[k], xx[k]] = True

    def walkable(x, y):
        m = o.margin
        if not (x0 + m <= x <= x1 - m and y0 + m <= y <= y1 - m):
            return False
        for px, py0, py1 in PILLARS:
            # The pillar is 8 thick, centred on its line: x within 4 of it.
            if abs(x - px) <= 4 + m and py0 - m <= y <= py1 + m:
                return False
        return not near[int((y - y0) / res), int((x - x0) / res)]
    s = o.spacing
    lx0, ly0 = x0 + o.margin, y0 + o.margin
    nx = int((x1 - o.margin - lx0) / s) + 1
    ny = int((y1 - o.margin - ly0) / s) + 1
    grid = -np.ones((ny, nx), int)
    os.makedirs(o.out, exist_ok=True)
    n = 0
    with open(os.path.join(o.out, "positions.txt"), "w") as f:
        # Serpentine order: neighbouring ids are neighbouring positions, so
        # a bake shard and the tile store's banks follow the floor.
        for j in range(ny):
            cols = range(nx) if j % 2 == 0 else range(nx - 1, -1, -1)
            for i in cols:
                x, y = lx0 + i * s, ly0 + j * s
                if walkable(x, y):
                    grid[j, i] = n
                    f.write("%d %.4f %.4f\n" % (n, x, y))
                    n += 1
    json.dump({"origin": [lx0, ly0], "spacing": s, "nx": nx, "ny": ny, "nodes": n,
               "clear": o.clear, "margin": o.margin, "grid": grid.tolist()},
              open(os.path.join(o.out, "lattice.json"), "w"))
    print("lattice %dx%d spacing %.3f: %d walkable nodes" % (nx, ny, s, n))
    for j in range(0, ny, max(1, ny // 40)):  # noqa: preview
        print("".join("#" if grid[j, i] < 0 else "." for i in range(0, nx, max(1, nx // 70))))


if __name__ == "__main__":
    main()
