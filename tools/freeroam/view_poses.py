#!/usr/bin/env python3
"""Sample camera poses for the perspective-view vocabulary probe.

Writes a poses file for the baker (ROOM_BUNDLE_VIEWS: "id x y yaw", yaw in
0..255) and poses.json describing which ids form which test sequence:

  train   random walkable positions, random yaw (vocabulary training set)
  walk    lines of consecutive forward steps of STEP world units
  strafe  lines of consecutive sideways steps of STEP world units
  turn    consecutive yaw units (1/256 turn) at a fixed position

Walkable = the nearest node of the free-roam lattice (lattice.json) exists.

Usage: view_poses.py LATTICE_JSON OUT_DIR [--train 1500] [--lines 16]
           [--steps 16] [--step 0.25] [--turns 12] [--turn-len 64] [--seed 1]
"""
import argparse
import json
import math
import os
import random


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lattice")
    ap.add_argument("out")
    ap.add_argument("--train", type=int, default=1500)
    ap.add_argument("--lines", type=int, default=16)
    ap.add_argument("--steps", type=int, default=16)
    ap.add_argument("--step", type=float, default=0.25)
    ap.add_argument("--turns", type=int, default=12)
    ap.add_argument("--turn-len", type=int, default=64)
    ap.add_argument("--seed", type=int, default=1)
    o = ap.parse_args()
    lat = json.load(open(o.lattice))
    ox, oy = lat["origin"]
    sp = lat["spacing"]
    grid = lat["grid"]
    nx, ny = lat["nx"], lat["ny"]
    rnd = random.Random(o.seed)

    def walkable(x, y):
        i, j = round((x - ox) / sp), round((y - oy) / sp)
        return 0 <= i < nx and 0 <= j < ny and grid[j][i] >= 0

    def rand_pos():
        while True:
            x = ox + rnd.uniform(0, (nx - 1) * sp)
            y = oy + rnd.uniform(0, (ny - 1) * sp)
            if walkable(x, y):
                return x, y

    poses, seqs = [], {"train": [], "walk": [], "strafe": [], "turn": []}

    def add(x, y, yaw):
        poses.append((len(poses), x, y, yaw % 256))
        return len(poses) - 1

    for _ in range(o.train):
        x, y = rand_pos()
        seqs["train"].append(add(x, y, rnd.randrange(256)))
    for kind in ("walk", "strafe"):
        n = o.lines if kind == "walk" else o.lines // 2
        for _ in range(n):
            while True:
                x, y = rand_pos()
                yaw = rnd.randrange(256)
                a = yaw * 2 * math.pi / 256
                dx, dy = math.cos(a), math.sin(a)
                if kind == "strafe":
                    dx, dy = -dy, dx
                pts = [(x + dx * o.step * k, y + dy * o.step * k)
                       for k in range(o.steps + 1)]
                if all(walkable(*p) for p in pts):
                    break
            seqs[kind].append([add(px, py, yaw) for px, py in pts])
    for _ in range(o.turns):
        x, y = rand_pos()
        y0 = rnd.randrange(256)
        seqs["turn"].append([add(x, y, y0 + k) for k in range(o.turn_len + 1)])

    os.makedirs(o.out, exist_ok=True)
    with open(os.path.join(o.out, "poses.txt"), "w") as f:
        for i, x, y, yaw in poses:
            f.write("%d %.4f %.4f %d\n" % (i, x, y, yaw))
    json.dump({"step": o.step, "poses": poses, "seqs": seqs},
              open(os.path.join(o.out, "poses.json"), "w"))
    print("poses=%d train=%d walk=%d strafe=%d turn=%d"
          % (len(poses), len(seqs["train"]), len(seqs["walk"]),
             len(seqs["strafe"]), len(seqs["turn"])))


if __name__ == "__main__":
    main()
