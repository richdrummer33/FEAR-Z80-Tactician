#!/usr/bin/env python3
"""Edge-mask prototype, step 2: measure it against the bake's own fit.

    python edgemask_eval.py BAKE TRUTHDIR [--masks N] [--fit FILE]

Per test view (edgemask_truth.py): the bake's pair-snap (single tile or A/B
dither pair, at most 64 pairs a view) on the area's tile set, and the best
(P, Q, mask) of every cell. Then, for a budget of E masked cells a view,
the error, how many cells take masks, and along each walk and turn how
many masked tiles are new from one view to the next (what the Z80 must
compose and upload) with a cache of D VRAM slots. Writes TRUTHDIR/fit.pt
(the per-cell fits) and eval.json, and pictures in TRUTHDIR/png.
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import torch
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import edgemask as em  # noqa: E402


def usage(bake, z):
    """How often each area's views name each tile slot, from the bake's A
    layouts (every 7th view) -> (areas, 360)."""
    L = np.load(os.path.join(bake, "layouts.npy"), mmap_mode="r")
    na = len(z["own"])
    u = np.zeros((na, 360), np.int64)
    vs = np.arange(0, len(L), 7)
    sp = vs // 64
    for s in range(0, len(vs), 20000):
        w = np.asarray(L[vs[s:s + 20000]]) & 0x1FF
        a = z["area"][sp[s:s + 20000]]
        for k in range(na):
            u[k] += np.bincount(w[a == k].ravel(), minlength=360)[:360]
    return u


def tilesets(bake, dev, reserve=0):
    """Each area's set; reserve > 0 drops that many of its own tiles, the
    least used, for the slots the masked tiles go in."""
    z = np.load(os.path.join(bake, "areas.npz"))
    na = len(z["own"])
    own = list(z["own"])
    if reserve:
        u = usage(bake, z)
        for a in range(na):
            keep = np.sort(np.argsort(-u[a, 200:], kind="stable")[:160 - reserve])
            own[a] = own[a][keep]
    full = [em.TileSet(np.concatenate([z["shared"], own[a]]), z["rgb15"][a], z["anim"][a], dev) for a in range(na)]
    shared = [em.TileSet(z["shared"], z["rgb15"][a], z["anim"][a], dev) for a in range(na)]
    return z, full, shared


def view_list(tdir):
    """-> [(array name, spot row, heading, spot id, tag)]"""
    W = json.load(open(os.path.join(tdir, "walk.json")))
    R = json.load(open(os.path.join(tdir, "rand.json")))["spots"]
    out = []
    row = 0
    for w in W:
        h0 = w["heading"]
        for i, s in enumerate(w["spots"]):
            for dh in (0, 16, 32, 48):
                out.append(("walk", row + i, (h0 + dh) % 64, s, "walk%d_%d" % (w["area"], dh)))
            if i == 0:
                for h in range(64):
                    out.append(("walk", row, h, s, "turn%d" % w["area"]))
        row += len(w["spots"])
    for i, s in enumerate(R):
        for h in range(0, 64, 4):
            out.append(("rand", i, h, s, "rand"))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("tdir")
    ap.add_argument("--masks", type=int, default=0, help="keep the N most used masks of the full fit (0: all)")
    ap.add_argument("--tag", default="full")
    ap.add_argument("--same-flip", action="store_true", help="P and Q flipped alike")
    ap.add_argument("--reserve", type=int, default=0, help="slots taken from each area's own tiles")
    o = ap.parse_args()
    dev = torch.device("cuda")
    torch.backends.cuda.matmul.allow_tf32 = False
    z, full, shared = tilesets(o.bake, dev, o.reserve)
    area, buf = z["area"], z["buffer"]
    M, minfo = em.line_masks(256, 0.0625)
    if o.masks:
        use = torch.load(os.path.join(o.tdir, "fit_full.pt"), weights_only=False)["use"]
        keep = np.sort(np.argsort(-use)[:o.masks])
        M, minfo = M[keep], minfo[keep]
    Mt = torch.from_numpy(M).to(dev)
    arrs = {n: np.load(os.path.join(o.tdir, "truth_%s.npy" % n), mmap_mode="r") for n in ("walk", "rand")}
    V = view_list(o.tdir)
    keys = ("s1", "e1", "a", "b", "ep", "P", "Q", "m", "em")
    res = {k: [] for k in keys}
    t0 = time.time()
    # group views by tile set so each batch shares one
    for vi in range(0, len(V), 32):
        grp = V[vi:vi + 32]
        imgs = np.stack([arrs[n][r, h] for n, r, h, _, _ in grp])
        parts = {k: [None] * len(grp) for k in keys}
        sets = {}
        for j, (_, _, _, s, _) in enumerate(grp):
            sets.setdefault((int(area[s]), bool(buf[s])), []).append(j)
        for (a, b), js in sets.items():
            ts = shared[a] if b else full[a]
            T = ts.truth(imgs[js])
            s1, e1, pa, pb, ep = em.pair_fit(ts, T)
            P, Q, m, e = em.mask_fit(ts, T, Mt, chunk=48, same_flip=o.same_flip)
            out = dict(zip(keys, (s1, e1, pa, pb, ep, P, Q, m, e)))
            for k in keys:
                x = out[k].reshape(len(js), 360).cpu()
                for q, j in enumerate(js):
                    parts[k][j] = x[q]
        for k in keys:
            res[k] += parts[k]
        if vi % 320 == 0:
            print("%d/%d views %.0fs" % (vi, len(V), time.time() - t0), flush=True)
    res = {k: torch.stack(v) for k, v in res.items()}
    use = np.bincount(res["m"].reshape(-1).numpy(), minlength=len(M)).astype(np.int64)
    torch.save({"views": V, "use": use, "minfo": minfo, **res}, os.path.join(o.tdir, "fit_%s.pt" % o.tag))
    print("fit saved, %.0fs" % (time.time() - t0))


if __name__ == "__main__":
    main()
