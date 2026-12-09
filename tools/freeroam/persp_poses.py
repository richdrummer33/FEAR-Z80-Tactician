#!/usr/bin/env python3
"""Lattice views for the perspective free-roam: every walkable node, HEADINGS
planar views each (heading h looks along h / HEADINGS of a turn).

Optionally crops the lattice to a world rectangle (a pilot region); the crop
is written as its own lattice.json with the nodes renumbered, so the packer
and the ROM treat it as a whole lattice.

Writes OUT/lattice.json, OUT/positions.txt ("id x y") and OUT/poses.txt for
the baker (ROOM_BUNDLE_VIEWS: "view x y yaw", view = node * HEADINGS + h,
yaw = h * 256 / HEADINGS).

Usage: persp_poses.py LATTICE_JSON OUT [--headings 64]
           [--region X0 Y0 X1 Y1]
"""
import argparse
import json
import os


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lattice")
    ap.add_argument("out")
    ap.add_argument("--headings", type=int, default=64)
    ap.add_argument("--region", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"))
    o = ap.parse_args()
    assert 256 % o.headings == 0
    lat = json.load(open(o.lattice))
    ox, oy = lat["origin"]
    sp = lat["spacing"]
    grid = lat["grid"]
    gx0, gy0, gx1, gy1 = 0, 0, lat["nx"] - 1, lat["ny"] - 1
    if o.region:
        x0, y0, x1, y1 = o.region
        gx0, gy0 = max(gx0, round((x0 - ox) / sp)), max(gy0, round((y0 - oy) / sp))
        gx1, gy1 = min(gx1, round((x1 - ox) / sp)), min(gy1, round((y1 - oy) / sp))
    new, pos = [], []
    for gy in range(gy0, gy1 + 1):
        row = []
        for gx in range(gx0, gx1 + 1):
            if grid[gy][gx] >= 0:
                row.append(len(pos))
                pos.append((ox + gx * sp, oy + gy * sp))
            else:
                row.append(-1)
        new.append(row)
    os.makedirs(o.out, exist_ok=True)
    out = dict(lat)
    out.update(origin=[ox + gx0 * sp, oy + gy0 * sp], nx=gx1 - gx0 + 1, ny=gy1 - gy0 + 1,
               nodes=len(pos), grid=new, headings=o.headings)
    json.dump(out, open(os.path.join(o.out, "lattice.json"), "w"))
    with open(os.path.join(o.out, "positions.txt"), "w") as f:
        for i, (x, y) in enumerate(pos):
            f.write("%d %.4f %.4f\n" % (i, x, y))
    step = 256 // o.headings
    with open(os.path.join(o.out, "poses.txt"), "w") as f:
        for i, (x, y) in enumerate(pos):
            for h in range(o.headings):
                f.write("%d %.4f %.4f %d\n" % (i * o.headings + h, x, y, h * step))
    print("nodes=%d grid=%dx%d views=%d" % (len(pos), gx1 - gx0 + 1, gy1 - gy0 + 1,
                                           len(pos) * o.headings))


if __name__ == "__main__":
    main()
