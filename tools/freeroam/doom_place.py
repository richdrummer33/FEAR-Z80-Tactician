#!/usr/bin/env python3
"""Put a Doom map's monsters on a route bake's lattice.

The vrchris glTF of E1M1 (the bake's soup) is Doom's map turned a half turn:
soup (x, y, z) = (-doom x, -doom y, doom z), same units. This was checked by
laying the WAD's linedefs over the soup's walls (78% of points along the
linedefs fall within 4-8 units of a soup wall under this transform, 4% or
less under the seven other axis swaps and mirrors; the rest are linedefs
with no wall, such as light boundaries) and the region (WAD x -768..3808,
y -4864..-2048 = soup x -3808..768, y 2048..4864).

The lattice has y = -soup y, so lattice (x, y) = (-doom x, doom y) less its
origin, and a lattice heading (forward (cos t, sin t)) is t = 180 - Doom
angle: Doom's east (0) is the lattice's west, north (90) stays 90.

A monster goes to the walkable node nearest its spot whose floor is the
floor of the sector it stands in (within a step); one with no such node
within --snap units is left out (off the route: behind a secret door, in
the nukage, outside the bake's region).

    python3 doom_place.py SOURCE BAKE_DIR [--skill 3] [--png OUT.png]
"""
import argparse
import json
import math
import os

import numpy as np

import doom_wad


def doom_to_lattice(lat, x, y):
    ox, oy = lat["origin"]
    sp = lat["spacing"]
    return ((-x) - ox) / sp, (y - oy) / sp


def lattice_yaw(angle):
    """Doom angle (degrees) -> lattice heading, 1/512 turn."""
    return int(round((180 - angle) / 360 * 512)) & 511


def sector_at(m, x, y):
    """The sector holding Doom point (x, y): the nearest linedef crossed by
    a ray toward +x, and which side of it the point is."""
    v = m["verts"]
    best = None
    for L in m["lines"]:
        x1, y1 = float(v[L["v1"]]["x"]), float(v[L["v1"]]["y"])
        x2, y2 = float(v[L["v2"]]["x"]), float(v[L["v2"]]["y"])
        if (y1 > y) == (y2 > y):
            continue
        xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
        if xi < x:
            continue
        if best is None or xi < best[0]:
            best = (xi, L, x1, y1, x2, y2)
    if best is None:
        return None
    _, L, x1, y1, x2, y2 = best
    # right side: cross((v2 - v1), (p - v1)) < 0
    right = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1) < 0
    sd = L["right"] if right else L["left"]
    if sd == 0xFFFF:
        return None
    return int(m["sides"][sd]["sector"])


def place(src, bake, mapname="E1M1", skill=3, snap=32.0, step=24.0):
    w = doom_wad.Wad(src)
    m = w.map(mapname)
    lat = json.load(open(os.path.join(bake, "lattice.json")))
    grid = np.array(lat["grid"])
    floor = np.array(lat["node_floor"])
    sp = lat["spacing"]
    gyx = np.argwhere(grid >= 0)
    nxy = np.zeros((lat["nodes"], 2), int)
    nxy[grid[gyx[:, 0], gyx[:, 1]]] = gyx[:, ::-1]
    placed, dropped = [], []
    for d in doom_wad.monsters(m, skill):
        if not d["on_skill"]:
            continue
        gx, gy = doom_to_lattice(lat, d["x"], d["y"])
        sec = sector_at(m, d["x"], d["y"])
        fz = float(m["sectors"][sec]["floor"]) if sec is not None else None
        d.update(gx=gx, gy=gy, sector=sec, floor=fz, yaw512=lattice_yaw(d["angle"]))
        dist = np.hypot(nxy[:, 0] - gx, nxy[:, 1] - gy) * sp
        ok = dist <= snap
        if fz is not None:
            ok &= np.abs(floor - fz) <= step
        if not ok.any():
            near = int(dist.argmin())
            why = ("nearest walkable node %.0f units away (floor %.0f, its sector's %s)"
                   % (dist[near], floor[near], "%.0f" % fz if fz is not None else "?"))
            if not (0 <= gx < lat["nx"] and 0 <= gy < lat["ny"]):
                why = "outside the bake's region"
            d["why"] = why
            dropped.append(d)
            continue
        k = int(np.where(ok, dist, 1e9).argmin())
        d.update(node=k, node_x=int(nxy[k, 0]), node_y=int(nxy[k, 1]), snap=float(dist[k]))
        placed.append(d)
    return m, lat, nxy, placed, dropped


COLOURS = {3004: (90, 200, 90), 9: (240, 200, 60), 3001: (230, 90, 50)}


def render(m, lat, nxy, placed, dropped, start, out, scale=0.5):
    """Top-down check: walkable nodes grey, the map's linedefs white
    (one-sided) or dim (two-sided), monsters coloured by type with an arrow
    for their facing (placed: filled at the node; dropped: hollow at their
    Doom spot), the player start blue. Drawn in the lattice frame
    (Doom x and y both flipped), then turned half round, so it reads like
    the automap: north up, east right."""
    from PIL import Image, ImageDraw
    sp = lat["spacing"]
    W, H = int(lat["nx"] * sp * scale), int(lat["ny"] * sp * scale)
    im = Image.new("RGB", (W, H), (16, 16, 24))
    dr = ImageDraw.Draw(im)

    def P(gx, gy):
        return gx * sp * scale, gy * sp * scale

    for gx, gy in nxy:
        x, y = P(gx, gy)
        dr.rectangle([x - 1, y - 1, x, y], fill=(105, 105, 125))
    v = m["verts"]
    for L in m["lines"]:
        a = P(*doom_to_lattice(lat, float(v[L["v1"]]["x"]), float(v[L["v1"]]["y"])))
        b = P(*doom_to_lattice(lat, float(v[L["v2"]]["x"]), float(v[L["v2"]]["y"])))
        dr.line([a, b], fill=(235, 235, 235) if L["left"] == 0xFFFF else (120, 120, 140), width=1)

    def arrow(x, y, yaw512, col, fill):
        t = yaw512 / 512 * 2 * math.pi
        r = 7
        dr.ellipse([x - r, y - r, x + r, y + r], outline=col, fill=col if fill else None, width=2)
        dr.line([(x, y), (x + 22 * math.cos(t), y + 22 * math.sin(t))], fill=col, width=3)

    labels = []
    for d in dropped:
        x, y = P(d["gx"], d["gy"])
        arrow(x, y, d["yaw512"], COLOURS.get(d["type"], (200, 200, 200)), False)
        labels.append((x, y, "%s%d dropped" % (d["sprite"][0], d["index"])))
    for d in placed:
        x, y = P(d["node_x"], d["node_y"])
        arrow(x, y, d["yaw512"], COLOURS.get(d["type"], (200, 200, 200)), True)
        labels.append((x, y, "%s%d" % (d["sprite"][0], d["index"])))
    if start:
        sx, sy = doom_to_lattice(lat, start[0], start[1])
        arrow(*P(sx, sy), lattice_yaw(start[2]), (80, 140, 255), True)
    im = im.rotate(180)                 # lattice frame -> north up, east right
    dr = ImageDraw.Draw(im)
    for x, y, t in labels:
        dr.text((W - x + 9, H - y - 18), t, fill=(255, 255, 255))
    dr.text((6, 6), "north up, east right. filled = placed at its node, hollow = dropped (at its Doom spot)."
                    " green zombieman, yellow sergeant, red imp, blue player 1 start", fill=(255, 255, 255))
    im.save(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source")
    ap.add_argument("bake")
    ap.add_argument("--map", default="E1M1")
    ap.add_argument("--skill", type=int, default=3)
    ap.add_argument("--png")
    a = ap.parse_args()
    m, lat, nxy, placed, dropped = place(a.source, a.bake, a.map, a.skill)
    for d in placed:
        print("placed  #%-3d %-17s doom (%5d, %5d) angle %3d%s -> node %d (%d, %d), %.0f units off, floor %s"
              % (d["index"], d["name"], d["x"], d["y"], d["angle"], " ambush" if d["ambush"] else "",
                 d["node"], d["node_x"], d["node_y"], d["snap"], d["floor"]))
    for d in dropped:
        print("dropped #%-3d %-17s doom (%5d, %5d): %s" % (d["index"], d["name"], d["x"], d["y"], d["why"]))
    if a.png:
        render(m, lat, nxy, placed, dropped, doom_wad.player_start(m), a.png)


if __name__ == "__main__":
    main()
