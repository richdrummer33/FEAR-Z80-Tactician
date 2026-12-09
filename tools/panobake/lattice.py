#!/usr/bin/env python3
"""Place the panorama lattice for a scene config and write the tracer's node
list plus the graph the ROM walks.

A node sits on a square grid (spacing, grid_origin) wherever a player disc
(margin) fits inside one walkable region and clear of obstacles. Regions
later in the list win where they overlap (the inset is cut out of the room).
A node's level is how many steps (of the first region's floor minus its
floor, in units of the step) it is below the main floor; its panorama is
framed step_px lower per level, and the ROM shows it at vertical scroll
step_px * level (see README.md, "Stepping down").

Neighbours: the 8 compass directions in the ROM's yaw order (E, SE, S, SW,
W, NW, N, NE: clockwise from +X, like the panorama columns), linked when
both nodes exist, the midpoint is walkable, and the floors differ by at
most one step.

Usage: lattice.py SCENE.json OUT_DIR    (writes nodes.txt and graph.json)
"""
import json
import math
import os
import sys

DIRS = [(1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1)]
STEP = 24.0


def main():
    cfg = json.load(open(sys.argv[1]))
    out = sys.argv[2]
    os.makedirs(out, exist_ok=True)
    regs, m, sp = cfg["regions"], cfg["margin"], cfg["spacing"]
    base_z = regs[0]["z"]

    def floor_at(x, y, margin):
        z = None
        for r in regs:
            if r["x0"] + margin <= x <= r["x1"] - margin and r["y0"] + margin <= y <= r["y1"] - margin:
                z = r["z"]
            elif r["x0"] < x < r["x1"] and r["y0"] < y < r["y1"]:
                z = None          # too close to the edge of a later region
        for (ox, oy, rad) in cfg.get("obstacles", []):
            if math.hypot(x - ox, y - oy) < rad + margin:
                return None
        return z

    xs = [r["x0"] for r in regs] + [r["x1"] for r in regs]
    ys = [r["y0"] for r in regs] + [r["y1"] for r in regs]
    gx0, gy0 = cfg["grid_origin"]
    i0 = math.floor((min(xs) - gx0) / sp)
    i1 = math.ceil((max(xs) - gx0) / sp)
    j0 = math.floor((min(ys) - gy0) / sp)
    j1 = math.ceil((max(ys) - gy0) / sp)
    nodes, at = [], {}
    for j in range(j0, j1 + 1):
        for i in range(i0, i1 + 1):
            x, y = gx0 + i * sp, gy0 + j * sp
            z = floor_at(x, y, m)
            if z is None:
                continue
            level = int(round((base_z - z) / STEP))
            at[(i, j)] = len(nodes)
            nodes.append(dict(i=i, j=j, x=x, y=y, floor=z, level=level))
    for n in nodes:
        nb = []
        for (di, dj) in DIRS:
            k = at.get((n["i"] + di, n["j"] + dj))
            ok = k is not None
            if ok:
                o = nodes[k]
                mid = floor_at((n["x"] + o["x"]) / 2, (n["y"] + o["y"]) / 2, 0)
                ok = mid is not None and abs(o["floor"] - n["floor"]) <= STEP
            nb.append(k if ok else -1)
        n["nb"] = nb
    sx, sy = cfg["spawn"]
    spawn = min(range(len(nodes)), key=lambda k: math.hypot(nodes[k]["x"] - sx, nodes[k]["y"] - sy))
    with open(os.path.join(out, "nodes.txt"), "w") as f:
        for k, n in enumerate(nodes):
            cy = 72 + cfg["step_px"] * n["level"]
            f.write("n%03d %g %g %g %g\n" % (k, n["x"], n["y"], n["floor"] + cfg["eye"], cy))
    json.dump(dict(nodes=nodes, spawn=spawn, step_px=cfg["step_px"],
                   spawn_yaw_deg=cfg.get("spawn_yaw_deg", 0)),
              open(os.path.join(out, "graph.json"), "w"), indent=1)
    lv = {}
    for n in nodes:
        lv[n["level"]] = lv.get(n["level"], 0) + 1
    print("%d nodes (by level %s), spawn n%03d" % (len(nodes), lv, spawn))
    grid = {}
    for n in nodes:
        grid[(n["i"], n["j"])] = "#" if n["level"] else "o"
    grid[(nodes[spawn]["i"], nodes[spawn]["j"])] = "S"
    for j in range(j1, j0 - 1, -1):
        print("".join(grid.get((i, j), ".") for i in range(i0, i1 + 1)))


if __name__ == "__main__":
    main()
