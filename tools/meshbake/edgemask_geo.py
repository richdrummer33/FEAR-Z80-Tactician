#!/usr/bin/env python3
"""Edge masks from the geometry: A/B of where the masks go.

For test spots, renders each view with the surface every pixel shows
(edgemask.node_geom) and fits it four ways: no masks, free masks (the
best line for the cell's pixels, as bake_full), geometry masks only (the
exact boundary between a cell's two surfaces), and geometry first then
free. Reports error per pixel over the view and over the cells a surface
boundary crosses, and draws a few views.

    rtx_env.bat tools/meshbake/edgemask_geo.py BAKE AREAS_BAKE MASKS.npy OUT
        [--spots N] [--pics SPOT:HEADING ...]

BAKE: the finished bake (scene, nodes); AREAS_BAKE: its areas.npz with
the edge slots taken (edgemask_testbake.py output).
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import torch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import edgemask as em  # noqa: E402

MODES = ("none", "free", "geo", "geo+free")


def fit(snap, imgs, geo, mode):
    if mode == "none":
        E = snap.E
        snap.E = 0
        r = snap.run(imgs, None, free=False)
        snap.E = E
        return r
    return snap.run(imgs, geo if "geo" in mode else None, free=mode != "geo")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("areas")
    ap.add_argument("masks")
    ap.add_argument("out")
    ap.add_argument("--spots", type=int, default=48)
    ap.add_argument("--E", type=int, default=16)
    ap.add_argument("--bonus", type=float, default=4.0)
    ap.add_argument("--pics", nargs="*", default=[])
    o = ap.parse_args()
    dev = torch.device("cuda")
    os.makedirs(o.out, exist_ok=True)
    import rtx_meshbake as mb
    sys.modules.setdefault("rtx_bake", __import__("rtx_bake"))
    man = json.load(open(os.path.join(o.bake, "rtx_manifest.json")))
    soup = next(p for p in man["files"] if p.endswith(".soup"))
    cfg = mb.load_cfg(next(p for p in man["files"] if p.endswith(".json") and "scenes" in p))
    nodes = mb.load_nodes(o.bake)
    t = mb.torch_tracer(soup, cfg, (), "optix")
    z = np.load(os.path.join(o.areas, "areas.npz"))
    masks = np.load(o.masks)
    base = len(z["shared"]) + z["own"].shape[1]
    rng = np.random.default_rng(11)
    pics = [tuple(int(v) for v in p.split(":")) for p in o.pics]
    spots = sorted(set(rng.choice(len(nodes), o.spots, replace=False).tolist()) | {s for s, _ in pics})
    snaps, acc = {}, {m: [] for m in MODES}
    cand, ongeo = [], {m: [] for m in MODES}
    shots = {}
    t0 = time.time()
    for i, s in enumerate(spots):
        a, b = int(z["area"][s]), bool(z["buffer"][s])
        if (a, b) not in snaps:
            v = z["shared"] if b else np.concatenate([z["shared"], z["own"][a]])
            ts = em.TileSet(v, z["rgb15"][a], z["anim"][a], dev)
            snaps[(a, b)] = em.EdgeSnap(ts, masks, o.E, base)
        snap = snaps[(a, b)]
        imgs, geo = em.node_geom(t, *nodes[s][1:])
        gm = snap.geo_masks(geo).reshape(64, 360).cpu().numpy()
        # cells a boundary crosses (any cell with more than one surface)
        c = geo.reshape(64, 18, 8, 20, 8).transpose(0, 1, 3, 2, 4).reshape(64, 360, 64)
        bnd = c.min(2) != c.max(2)
        cand.append(((gm >= 0).sum(1).mean(), bnd.sum(1).mean()))
        Tt = imgs.astype(np.float32)
        for m in MODES:
            wa, wb, ed, e1, err = fit(snap, imgs, geo, m)
            pic = np.stack([em.draw_words(snap.ts, wa[h], wb[h], ed[h], masks, base) for h in range(64)]).astype(np.float32)
            avg = pic.mean(1)                                                  # 64 H W 3
            d = np.abs(avg - Tt).mean(3).reshape(64, 18, 8, 20, 8).mean((2, 4)).reshape(64, 360)
            acc[m].append((d.mean(), d[bnd].mean(), d[gm >= 0].mean() if (gm >= 0).any() else 0.0))
            used = ed[..., 0] >= 0
            if used.any():
                cells = ed[..., 0][used]
                hv = np.nonzero(used)[0]
                ongeo[m].append((gm[hv, cells] >= 0).mean())
            for (ps, ph) in pics:
                if ps == s:
                    shots[(ps, ph, m)] = (avg[ph], ed[ph])
                    shots[(ps, ph, "truth")] = (imgs[ph], None)
        print("%d/%d spot %d %.0fs" % (i, len(spots), s, time.time() - t0), flush=True)
    rep = {"spots": len(spots), "geo_cells_per_view": float(np.mean([c[0] for c in cand])),
           "boundary_cells_per_view": float(np.mean([c[1] for c in cand]))}
    for m in MODES:
        a = np.array(acc[m])
        rep[m] = {"err_view": float(a[:, 0].mean()), "err_boundary_cells": float(a[:, 1].mean()),
                  "err_geo_cells": float(a[:, 2].mean()),
                  "masks_on_geo_cells": float(np.mean(ongeo[m])) if ongeo[m] else 0.0}
    json.dump(rep, open(os.path.join(o.out, "geo_report.json"), "w"), indent=1)
    print(json.dumps(rep, indent=1))
    if pics:
        from PIL import Image, ImageDraw
        S = 3
        names = ("truth",) + MODES
        titles = {"truth": "render", "none": "no masks", "free": "masks: best line (now)",
                  "geo": "masks: geometry only", "geo+free": "masks: geometry first"}
        W = Image.new("RGB", (len(names) * (160 * S + 10) + 10, len(pics) * (144 * S + 30) + 5), (22, 24, 28))
        dr = ImageDraw.Draw(W)
        for r, (ps, ph) in enumerate(pics):
            for k, nm in enumerate(names):
                im, ed = shots[(ps, ph, nm)]
                im = np.clip(im, 0, 255).astype(np.uint8).copy()
                x0, y0 = 10 + k * (160 * S + 10), 25 + r * (144 * S + 30)
                img = Image.fromarray(im).resize((160 * S, 144 * S), Image.NEAREST)
                W.paste(img, (x0, y0))
                if ed is not None:
                    for c in ed[ed[:, 0] >= 0, 0]:
                        rr, cc = divmod(int(c), 20)
                        dr.rectangle([x0 + cc * 8 * S, y0 + rr * 8 * S, x0 + (cc + 1) * 8 * S - 1, y0 + (rr + 1) * 8 * S - 1], outline=(255, 220, 0))
                dr.text((x0 + 4, y0 - 18), titles[nm], fill=(230, 230, 230))
        W.save(os.path.join(o.out, "geo_compare.png"))


if __name__ == "__main__":
    main()
