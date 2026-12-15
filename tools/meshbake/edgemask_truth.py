#!/usr/bin/env python3
"""Edge-mask prototype, step 1: render the test views (the truth).

For each area of a finished areas bake: a straight walk of up to WALK
spots along +x or -x through the area's middle, every heading of every
spot (walk = forward or strafe, turn = all headings of one spot); and a
spread of random spots over the whole map. Saves OUT/truth_walk.npy
(n_spots, 64, H, W, 3), walk.json, OUT/truth_rand.npy, rand.json.

    python edgemask_truth.py BAKE OUT [--walk 20] [--rand 64]

Run from a checkout root whose build/meshbake holds the soup and the
player-shadow file (the scene config names them relative to it).
"""
import argparse
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "freeroam"))


def walks(lat, nodes, area, n_walk):
    g = np.array(lat["grid"], np.int64)
    out = []
    for a in range(int(area.max()) + 1):
        ids = np.nonzero(area == a)[0]
        xy = np.array([[nodes[i][1], nodes[i][2]] for i in ids])
        c = xy.mean(0)
        best = None
        # the longest straight row run of this area's spots near its middle
        for i in ids[np.argsort(np.hypot(*(xy - c).T))[:200]]:
            ys, xs = np.nonzero(g == i)
            y, x = int(ys[0]), int(xs[0])
            for d in (1, -1):
                run = [int(i)]
                X = x + d
                while 0 <= X < g.shape[1] and g[y, X] >= 0 and area[g[y, X]] == a and len(run) < n_walk:
                    run.append(int(g[y, X]))
                    X += d
                if best is None or len(run) > len(best[0]):
                    best = (run, d)
            if len(best[0]) >= n_walk:
                break
        run, d = best
        out.append({"area": a, "spots": run, "dir": d, "heading": 0 if d > 0 else 32})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("out")
    ap.add_argument("--walk", type=int, default=20)
    ap.add_argument("--rand", type=int, default=64)
    o = ap.parse_args()
    import rtx_meshbake as mb
    sys.modules.setdefault("rtx_bake", __import__("rtx_bake"))
    os.makedirs(o.out, exist_ok=True)
    lat = json.load(open(os.path.join(o.bake, "lattice.json")))
    nodes = mb.load_nodes(o.bake)
    area = np.load(os.path.join(o.bake, "areas.npz"))["area"]
    man = json.load(open(os.path.join(o.bake, "rtx_manifest.json")))
    soup = next(p for p in man["files"] if p.endswith(".soup"))
    cfgp = next(p for p in man["files"] if p.endswith(".json") and "scenes" in p)
    cfg = mb.load_cfg(cfgp)
    W = walks(lat, nodes, area, o.walk)
    rng = np.random.default_rng(7)
    rand = sorted(rng.choice(len(nodes), o.rand, replace=False).tolist())
    json.dump(W, open(os.path.join(o.out, "walk.json"), "w"), indent=1)
    json.dump({"spots": rand}, open(os.path.join(o.out, "rand.json"), "w"))
    t = mb.torch_tracer(soup, cfg, (), "optix")
    for name, spots in (("walk", [s for w in W for s in w["spots"]]), ("rand", rand)):
        t0 = time.time()
        arr = np.lib.format.open_memmap(os.path.join(o.out, "truth_%s.npy" % name), "w+", np.uint8,
                                        (len(spots), 64, 144, 160, 3))
        for i, s in enumerate(spots):
            arr[i] = t.node(*nodes[s][1:]).cpu().numpy()
            if i % 20 == 0:
                print("%s %d/%d %.0fs" % (name, i, len(spots), time.time() - t0), flush=True)
        arr.flush()
        del arr
    print("done")


if __name__ == "__main__":
    main()
