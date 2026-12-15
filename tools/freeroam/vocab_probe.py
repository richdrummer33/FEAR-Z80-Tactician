#!/usr/bin/env python3
"""Fixed tile set probe for the perspective free-roam.

Question: if the whole room is drawn from ONE fixed set of K tiles that stays
in VRAM (plus the name table's free H/V flips), how does it look, how many
name-table entries change per move / turn step, and what would the layouts
cost in ROM?

Input: perspective views baked by bake_views.sh (s/view-NNNNN.a.ids, 160 x
144 colour ids) and the poses.json from view_poses.py.

Method:
  * every 8x8 cell becomes a GG tile (palette + 64 entry indices) exactly as
    the packer does it, then a perceptual colour vector (luma weighted over
    chroma, GG 0..15 scale);
  * weighted k-means over the training views' distinct tiles, where each
    tile may match a centre in any of its four flips; each centre is then
    replaced by its medoid, a real tile, so the set is palette-valid;
  * every view is snapped cell by cell to the nearest (tile, flip).

Optionally ("regional"), cells whose snap error exceeds --tau keep their exact
tile; those would be streamed into spare VRAM slots, and the probe counts how
many are new from one step to the next.

Usage: vocab_probe.py DESIGN_JSON LOCK_JSON VIEW_DIR OUT_DIR
           [--k 128,256,380] [--tau 6] [--sheet-ids 0,100,...]
"""
import argparse
import json
import os
import sys
import zlib

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "turntable"))
import pack_turntable as pt  # noqa: E402

ROWS, COLS = 18, 20
PAL = LUT = CANON = PRGB = None
# first-palette entries the game animates (tools/meshbake/areas.py): entry
# -> k. Their features are sentinels far from every real colour, so only
# pixels baked in exactly that colour (also sentinels: rtx_meshbake.anim_truth)
# match them, and nothing else borrows them.
ANIM = None


def sentinel(k):
    return np.array([40.0 + 8.0 * k, 0.0, 0.0], np.float32)     # luma runs 0..15


def init(design, lock):
    global PAL, LUT, CANON, PRGB
    PAL = pt.Palettes(design, lock)
    LUT = np.full((2, 256), -1, np.int16)
    CANON = np.arange(256)
    for i, c in PAL.canon.items():
        CANON[i] = c
    CANON = CANON.astype(np.uint8)
    for p in range(2):
        for k, v in enumerate(PAL.lists[p]):
            LUT[p, v] = k
    PRGB = np.array([[PAL.rgb[v] for v in PAL.lists[p]] for p in range(2)], np.float32)


def view_tiles(path):
    """160x144 ids -> (360,) palette, (360, 64) entry indices, packer rules."""
    ids = CANON[np.fromfile(path, np.uint8).reshape(144, 160)]
    cells = ids.reshape(ROWS, 8, COLS, 8).transpose(0, 2, 1, 3).reshape(ROWS * COLS, 64)
    l0, l1 = LUT[0][cells], LUT[1][cells]
    f0, f1 = (l0 >= 0).all(1), (l1 >= 0).all(1)
    hero = (cells >= 16).any(1)
    p = np.where(hero, np.where(f0, 0, 1), np.where(f1, 1, 0))
    idx = np.where(p[:, None] == 0, l0, l1)
    for c in np.nonzero(~(f0 | f1))[0]:
        p[c], idx[c] = PAL.index_cell(cells[c].tolist())
    return p.astype(np.uint8), idx.astype(np.uint8)


def features(p, idx):
    """-> (n, 192) float32: per pixel luma and two half-weight chroma terms."""
    rgb = PRGB[p[:, None], idx]                                   # n 64 3
    y = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    f = np.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], 2)
    if ANIM:
        for e, k in ANIM.items():
            f[(p[:, None] == 0) & (idx == e)] = sentinel(k)
    return f.reshape(len(p), 192)


def flip(f, k):
    """Flip feature tiles: k bit 0 = horizontal, bit 1 = vertical."""
    t = f.reshape(-1, 8, 8, 3)
    if k & 1:
        t = t[:, :, ::-1]
    if k & 2:
        t = t[:, ::-1]
    return t.reshape(len(f), 192)


def nearest(x, cand, chunk=8192):
    """x (n,192), cand (m,192) -> index, squared distance."""
    cn = (cand * cand).sum(1)
    out_i = np.empty(len(x), np.int64)
    out_d = np.empty(len(x), np.float32)
    for a in range(0, len(x), chunk):
        xa = x[a:a + chunk]
        d = cn[None, :] - 2.0 * xa @ cand.T
        i = d.argmin(1)
        out_i[a:a + chunk] = i
        out_d[a:a + chunk] = np.maximum(d[np.arange(len(xa)), i] + (xa * xa).sum(1), 0)
    return out_i, out_d


def train(x, w, k, iters, rnd):
    """Weighted k-means with flip-invariant assignment; returns medoid rows."""
    try:
        from progress import step, report
    except ImportError:
        step = report = lambda *a, **k: None
    step("seeding %d tile centres (k-means++)" % k)
    # k-means++ seeding on a weighted sample
    s = rnd.choice(len(x), size=min(len(x), 20000), replace=False, p=w / w.sum())
    xs = x[s]
    c = [xs[rnd.integers(len(xs))]]
    d = ((xs - c[0]) ** 2).sum(1)
    for _ in range(1, k):
        c.append(xs[rnd.choice(len(xs), p=d / d.sum())])
        d = np.minimum(d, ((xs - c[-1]) ** 2).sum(1))
        report(len(c), k)
    c = np.array(c, np.float32)
    step("k-means over %d tiles, %d passes" % (len(x), iters))
    for it in range(iters):
        report(it, iters, "pass %d / %d" % (it + 1, iters))
        cand = np.concatenate([flip(c, f) for f in range(4)])
        i, _ = nearest(x, cand)
        kk, ff = i % k, i // k
        acc = np.zeros_like(c)
        tot = np.zeros(k, np.float64)
        for f in range(4):
            m = ff == f
            np.add.at(acc, kk[m], flip(x[m], f) * w[m, None])
            np.add.at(tot, kk[m], w[m])
        live = tot > 0
        c[live] = acc[live] / tot[live, None]
        dead = np.nonzero(~live)[0]
        if len(dead):           # reseed dead centres on the worst-fit tiles
            _, dd = nearest(x, np.concatenate([flip(c, f) for f in range(4)]))
            c[dead] = x[np.argsort(-dd * w)[:len(dead)]]
    report(iters, iters)
    step("picking real tiles (medoids)")
    # medoids: the real tile (in its matching flip) nearest each centre
    cand = np.concatenate([flip(c, f) for f in range(4)])
    i, _ = nearest(x, cand)
    kk, ff = i % k, i // k
    med = np.zeros(k, np.int64)
    medf = np.zeros(k, np.int64)
    for j in range(k):
        m = np.nonzero(kk == j)[0]
        if not len(m):
            med[j] = 0
            continue
        best, bf, bd = m[0], 0, 1e30
        for f in range(4):
            mm = m[ff[m] == f]
            if not len(mm):
                continue
            dd = ((flip(x[mm], f) - c[j]) ** 2).sum(1)
            a = dd.argmin()
            if dd[a] < bd:
                best, bf, bd = mm[a], f, dd[a]
        med[j], medf[j] = best, bf
    return med, medf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("lock")
    ap.add_argument("views")
    ap.add_argument("out")
    ap.add_argument("--k", default="128,256,380")
    ap.add_argument("--tau", type=float, default=6.0,
                    help="regional: mean squared per-pixel error above which a cell keeps its exact tile")
    ap.add_argument("--iters", type=int, default=12)
    ap.add_argument("--sheet", type=int, default=8)
    o = ap.parse_args()
    init(o.design, o.lock)
    os.makedirs(o.out, exist_ok=True)
    meta = json.load(open(os.path.join(o.views, "poses.json")))
    n = len(meta["poses"])
    rnd = np.random.default_rng(1)

    # Every view's cells as ids into one table of distinct tiles.
    P = np.zeros((n, 360), np.uint8)
    I = np.zeros((n, 360, 64), np.uint8)
    for v in range(n):
        P[v], I[v] = view_tiles(os.path.join(o.views, "s", "view-%07d.a.ids" % v))
    key = np.concatenate([P[..., None], I], 2).reshape(n * 360, 65)
    uniq, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(n, 360)
    F = features(uniq[:, 0], uniq[:, 1:])
    train_ids = np.array(meta["seqs"]["train"])
    tw = np.bincount(inv[train_ids].ravel(), minlength=len(uniq)).astype(np.float64)
    tr = np.nonzero(tw)[0]
    print("views=%d distinct_tiles=%d (training %d)" % (n, len(uniq), len(tr)), flush=True)
    report = {"views": n, "distinct_tiles": int(len(uniq)),
              "distinct_tiles_training": int(len(tr)), "k": {}}

    def entries_exact():
        return inv                                        # tile identity per cell

    def seq_pairs(kind, m):
        out = []
        for s in meta["seqs"][kind]:
            for a in range(0, len(s) - m, m):
                out.append((s[a], s[a + m]))
        return out

    def step_stats(ent, extra=None):
        """Changed name entries per step (and new extra tiles) by kind/stride."""
        r = {}
        for kind, strides in (("walk", (1, 2, 4)), ("strafe", (1, 2, 4)), ("turn", (1, 2, 4))):
            for m in strides:
                pr = seq_pairs(kind, m)
                ch = np.array([(ent[a] != ent[b]).sum() for a, b in pr])
                e = {"mean": float(ch.mean()), "p95": float(np.percentile(ch, 95)),
                     "max": int(ch.max())}
                if extra is not None:
                    nw = np.array([len(extra[b] - extra[a]) for a, b in pr])
                    e["new_tiles_mean"] = float(nw.mean())
                    e["new_tiles_p95"] = float(np.percentile(nw, 95))
                    e["new_tiles_max"] = int(nw.max())
                r["%s/%d" % (kind, m)] = e
        return r

    def rom_stats(ent):
        """Layout cost along walk lines at stride 2 (0.5 units): distinct
        18-entry columns per view not in the previous view, and zlib size."""
        newc, zb = [], []
        for s in meta["seqs"]["walk"] + meta["seqs"]["strafe"]:
            s = s[::2]
            lay = [ent[v].reshape(ROWS, COLS) for v in s]
            cols = [set(tuple(l[:, c]) for c in range(COLS)) for l in lay]
            newc += [len(cols[i] - cols[i - 1]) for i in range(1, len(s))]
            raw = np.stack(lay).astype(np.uint16).tobytes()
            zb.append(len(zlib.compress(raw, 9)) / len(s))
        return {"new_columns_per_view": float(np.mean(newc)),
                "zlib_bytes_per_view_in_sequence": float(np.mean(zb))}

    exact_extra = [set(inv[v].tolist()) for v in range(n)]
    report["exact"] = {"steps": step_stats(entries_exact(), exact_extra),
                       "rom": rom_stats(entries_exact())}
    print("exact done", flush=True)

    # sheet views: spread over the training set
    sheet = train_ids[np.linspace(0, len(train_ids) - 1, o.sheet).astype(int)]

    def render(v, tile_of_cell):
        """tile_of_cell: (360,) -> (palette, 64 idx) arrays; returns RGB."""
        p, idx = tile_of_cell
        rgb = (PRGB[p[:, None], idx] * 17).astype(np.uint8)        # 360 64 3
        return rgb.reshape(ROWS, COLS, 8, 8, 3).transpose(0, 2, 1, 3, 4).reshape(144, 160, 3)

    def flip_idx(idx, f):
        t = idx.reshape(-1, 8, 8)
        if f & 1:
            t = t[:, :, ::-1]
        if f & 2:
            t = t[:, ::-1]
        return t.reshape(-1, 64)

    images = {"exact": [render(v, (uniq[inv[v], 0], uniq[inv[v], 1:])) for v in sheet]}
    for k in [int(s) for s in o.k.split(",")]:
        med, medf = train(F[tr], tw[tr], k, o.iters, rnd)
        vocab = tr[med]                                    # rows of uniq
        vf = F[vocab]                      # stored as baked; flips are free
        cand = np.concatenate([flip(vf, f) for f in range(4)])
        ci, cd = nearest(F, cand)
        tile_k, tile_f = ci % k, ci // k
        err = cd / 64.0                                    # mean sq per pixel
        ent = tile_k * 4 + tile_f
        e_view = err[inv]                                  # n 360
        res = {"vocab_used": int(len(np.unique(tile_k[inv]))),
               "mean_sq_err_per_px": float(e_view.mean()),
               "cells_exact_pct": float(100 * (e_view == 0).mean()),
               "steps": step_stats(ent[inv]), "rom": rom_stats(ent[inv])}
        # regional: over-tau cells keep their exact tile
        over = e_view > o.tau
        reg = [set(inv[v][over[v]].tolist()) for v in range(n)]
        ent_r = np.where(over, -1 - inv, ent[inv])
        res["regional"] = {"tau": o.tau, "cells_over_pct": float(100 * over.mean()),
                           "regional_tiles_per_view_mean": float(np.mean([len(r) for r in reg])),
                           "steps": step_stats(ent_r, reg)}
        report["k"][k] = res
        print("k=%d err=%.2f exact=%.1f%% over_tau=%.1f%%" % (
            k, res["mean_sq_err_per_px"], res["cells_exact_pct"], res["regional"]["cells_over_pct"]), flush=True)

        def snapped(v, regional):
            t = tile_k[inv[v]]
            f = tile_f[inv[v]]
            p = uniq[vocab[t], 0]
            idx = flip_idx(uniq[vocab[t], 1:], 0)
            idx = np.stack([flip_idx(idx[c:c + 1], f[c])[0] for c in range(360)])
            if regional:
                m = over[v]
                p = np.where(m, uniq[inv[v], 0], p)
                idx = np.where(m[:, None], uniq[inv[v], 1:], idx)
            return p, idx
        images["K=%d" % k] = [render(v, snapped(v, False)) for v in sheet]
        images["K=%d+regional" % k] = [render(v, snapped(v, True)) for v in sheet]
        np.save(os.path.join(o.out, "vocab-%d.npy" % k), uniq[vocab])
        np.save(os.path.join(o.out, "layout-%d.npy" % k), ent[inv].astype(np.int32))
        np.save(os.path.join(o.out, "err-%d.npy" % k), e_view.astype(np.float32))

    # contact sheet: rows = views, columns = variants, 2x scale
    names = list(images)
    pad = 6
    W, H = 320, 288
    sheet_img = Image.new("RGB", (len(names) * (W + pad) + pad, len(sheet) * (H + pad) + pad + 20), (40, 40, 40))
    from PIL import ImageDraw
    dr = ImageDraw.Draw(sheet_img)
    for c, nm in enumerate(names):
        dr.text((pad + c * (W + pad), 4), nm, fill=(255, 255, 255))
        for r in range(len(sheet)):
            im = Image.fromarray(images[nm][r]).resize((W, H), Image.NEAREST)
            sheet_img.paste(im, (pad + c * (W + pad), 20 + pad + r * (H + pad)))
    sheet_img.save(os.path.join(o.out, "contact-sheet.png"))
    for nm in names:   # per-variant strips too
        strip = np.concatenate(images[nm], 1)
        Image.fromarray(strip).resize((strip.shape[1] * 2, 288), Image.NEAREST).save(
            os.path.join(o.out, "strip-%s.png" % nm.replace("=", "").replace("+", "_")))
    json.dump(report, open(os.path.join(o.out, "report.json"), "w"), indent=1)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
