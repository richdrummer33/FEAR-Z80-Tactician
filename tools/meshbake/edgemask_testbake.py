#!/usr/bin/env python3
"""Edge masks: a test bake made from a finished areas bake, without baking.

Every area gives up its least used own tiles for the built tiles' slots
(their cells take the nearest kept tile, any flip), and the views of the
spots near CENTER are fitted again from fresh renders, with masked cells.
The rest of the map shows as before (less the dropped tiles), without
masks. For a runtime test (pack_persp.py with --edges), not for a ROM to
keep: the real bake fits every view (rtx_meshbake.py bake --edges).

    rtx_env.bat tools/meshbake/edgemask_testbake.py BAKE OUT MASKS.npy
        [--center GX GY] [--radius 10] [--E 16] [--all] [--geo BONUS]

MASKS.npy: (n, 64) bool, the mask table (edgemask_masks.py).
"""
import argparse
import json
import os
import shutil
import sys
import time

import numpy as np
import torch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "freeroam"))
import edgemask as em  # noqa: E402
from edgemask_eval import usage  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("out")
    ap.add_argument("masks")
    ap.add_argument("--center", type=int, nargs=2, default=(150, 206))
    ap.add_argument("--radius", type=int, default=10)
    ap.add_argument("--E", type=int, default=16)
    ap.add_argument("--all", action="store_true", help="refit every spot (the full bake)")
    ap.add_argument("--geo", type=float, default=0.0,
                    help="geometry first: cells split by a surface boundary take its exact line, gain times GEO")
    o = ap.parse_args()
    dev = torch.device("cuda")
    os.makedirs(o.out, exist_ok=True)
    for f in ("lattice.json", "nodes.txt", "palettes.json", "map.png"):
        shutil.copy(os.path.join(o.bake, f), os.path.join(o.out, f))
    z = dict(np.load(os.path.join(o.bake, "areas.npz")))
    na, nsh, nown = z["own"].shape[0], len(z["shared"]), z["own"].shape[1]
    slots = 3 * o.E
    keep_n = nown - slots
    base = nsh + keep_n
    print("areas %d, shared %d, own %d -> %d, built tiles at %d..%d" % (na, nsh, nown, keep_n, base, base + slots - 1))
    u = usage(o.bake, z)
    lut_s = np.tile(np.arange(512), (na, 1))
    lut_f = np.zeros((na, 512), np.int64)
    own2 = []
    for a in range(na):
        order = np.argsort(-u[a, nsh:nsh + nown], kind="stable")
        keep = np.sort(order[:keep_n])
        drop = np.sort(order[keep_n:])
        own2.append(z["own"][a][keep])
        newv = np.concatenate([z["shared"], z["own"][a][keep]])
        ts_new = em.TileSet(newv, z["rgb15"][a], z["anim"][a], dev)
        ts_old = em.TileSet(np.concatenate([z["shared"], z["own"][a]]), z["rgb15"][a], z["anim"][a], dev)
        for i, k in enumerate(keep):
            lut_s[a, nsh + k] = nsh + i
        X = ts_old.Cf[nsh + drop]                                     # dropped, unflipped
        d = ts_new.Cn[None] - 2 * X @ ts_new.Cf.T
        pal_ok = ts_new.pal[None] == torch.from_numpy(z["own"][a][drop, 0].astype(np.int64)).to(dev)[:, None]
        ci = torch.where(pal_ok, d, torch.full_like(d, float("inf"))).argmin(1).cpu().numpy()
        lut_s[a, nsh + drop] = ci % ts_new.K
        lut_f[a, nsh + drop] = ci // ts_new.K
    z["own"] = np.stack(own2)
    np.savez(os.path.join(o.out, "areas.npz"), **z)
    lat = json.load(open(os.path.join(o.out, "lattice.json")))
    sa = int(z["area"][lat["start_node"]])
    np.save(os.path.join(o.out, "vocab.npy"), np.concatenate([z["shared"], z["own"][sa]]))
    # remap every view's words
    t0 = time.time()
    for name in ("layouts.npy", "layouts_b.npy"):
        L = np.load(os.path.join(o.bake, name), mmap_mode="r")
        N = np.lib.format.open_memmap(os.path.join(o.out, name), "w+", np.uint16, L.shape)
        for s in range(0, len(L), 64 * 4096):
            w = np.asarray(L[s:s + 64 * 4096]).astype(np.int64)
            a = z["area"][np.arange(s, s + len(w)) // 64][:, None]
            sl = w & 0x1FF
            N[s:s + len(w)] = ((w & ~0x1FF) ^ (lut_f[a, sl] << 9) | lut_s[a, sl]).astype(np.uint16)
        N.flush()
        del N
        print("remapped %s %.0fs" % (name, time.time() - t0), flush=True)
    # the views near CENTER: fresh renders, masked cells
    g = np.array(lat["grid"])
    cx, cy = o.center
    R = o.radius
    spots = sorted(int(v) for v in g[max(cy - R, 0):cy + R + 1, max(cx - R, 0):cx + R + 1].ravel() if v >= 0)
    if o.all:
        spots = list(range(len(z["area"])))
    print("refitting %d spots round (%d, %d)" % (len(spots), cx, cy), flush=True)
    import rtx_meshbake as mb
    sys.modules.setdefault("rtx_bake", __import__("rtx_bake"))
    man = json.load(open(os.path.join(o.bake, "rtx_manifest.json")))
    soup = next(p for p in man["files"] if p.endswith(".soup"))
    cfg = mb.load_cfg(next(p for p in man["files"] if p.endswith(".json") and "scenes" in p))
    nodes = mb.load_nodes(o.out)
    t = mb.torch_tracer(soup, cfg, (), "optix")
    masks = np.load(o.masks)
    snaps = {}
    LA = np.load(os.path.join(o.out, "layouts.npy"), mmap_mode="r+")
    LB = np.load(os.path.join(o.out, "layouts_b.npy"), mmap_mode="r+")
    edges = np.lib.format.open_memmap(os.path.join(o.out, "edges.npy"), "w+", np.int16, (len(LA), o.E, 4))
    edges[:] = -1
    stats = []
    for i, s in enumerate(spots):
        a, b = int(z["area"][s]), bool(z["buffer"][s])
        if (a, b) not in snaps:
            v = z["shared"] if b else np.concatenate([z["shared"], z["own"][a]])
            snaps[(a, b)] = em.EdgeSnap(em.TileSet(v, z["rgb15"][a], z["anim"][a], dev), masks, o.E, base)
        if o.geo:
            imgs, geo = em.node_geom(t, *nodes[s][1:])
            wa, wb, ed, e1, err = snaps[(a, b)].run(imgs, geo, bonus=o.geo)
        else:
            imgs = t.node(*nodes[s][1:]).cpu().numpy()
            wa, wb, ed, e1, err = snaps[(a, b)].run(imgs)
        LA[s * 64:(s + 1) * 64] = wa
        LB[s * 64:(s + 1) * 64] = wb
        edges[s * 64:(s + 1) * 64] = ed
        stats.append((float(e1.mean()), float(err.mean()), float((ed[..., 0] >= 0).sum(1).mean())))
        if i % 50 == 0:
            print("%d/%d %.0fs" % (i, len(spots), time.time() - t0), flush=True)
    LA.flush()
    LB.flush()
    edges.flush()
    np.save(os.path.join(o.out, "edge_masks.npy"), masks)
    st = np.array(stats)
    rep = {"E": o.E, "geo": o.geo, "base": base, "slots": slots, "masks": len(masks), "spots": spots,
           "single_err": float(st[:, 0].mean()), "err": float(st[:, 1].mean()), "masked_per_view": float(st[:, 2].mean())}
    json.dump(rep, open(os.path.join(o.out, "edges.json"), "w"))
    print(json.dumps({k: v for k, v in rep.items() if k != "spots"}))


if __name__ == "__main__":
    main()
