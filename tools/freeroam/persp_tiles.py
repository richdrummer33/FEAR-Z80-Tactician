#!/usr/bin/env python3
"""Fixed tile set for the perspective free-roam, and every view snapped to it.

  train  VIEW_DIR OUT_DIR [--k 410] [--every 4]
         Trains K tiles from the shaded views (s/view-NNNNNNN.a.ids): every
         flat (single-colour) tile that occurs is kept as is, the rest of the
         set is weighted k-means with free H/V flips (vocab_probe.train), each
         centre replaced by its medoid so every entry is a real, palette-valid
         tile. Writes OUT/vocab.npy (K x 65: palette, 64 entry indices).

  pairsnap VIEW_DIR OUT_DIR [--gain G] [--max-b N]
         Temporal dither: per cell the tile pair (A, B) whose average is
         nearest the continuous truth (s/view-NNNNNNN.truth, tt_shade
         --truth); a cell keeps B = A unless the pair lowers its error by G
         per pixel, and at most N cells a view (the largest gains) differ.
         Writes OUT/layouts.npy (A) and OUT/layouts_b.npy (B).

  snap   VIEW_DIR OUT_DIR [--views N]
         Snaps every cell of views 0..N-1 to the nearest (tile, flip) and
         writes OUT/layouts.npy: N x 360 GG name words, row-major 18 x 20,
         slot | hflip << 9 | vflip << 10 | palette << 11 (slot = vocab row).

Usage: persp_tiles.py DESIGN_JSON LOCK_JSON {train|snap} VIEW_DIR OUT_DIR ...
"""
import argparse
import glob
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vocab_probe as vp  # noqa: E402


def view_path(d, v, ph="a"):
    return os.path.join(d, "s", "view-%07d.%s.ids" % (v, ph))


def load_cells(d, views, phases="a"):
    n = len(views) * len(phases)
    P = np.zeros((n, 360), np.uint8)
    I = np.zeros((n, 360, 64), np.uint8)
    for k, (v, ph) in enumerate((v, ph) for v in views for ph in phases):
        P[k], I[k] = vp.view_tiles(view_path(d, v, ph))
    return np.concatenate([P[..., None], I], 2).reshape(-1, 65)


def view_ids(d):
    """Ids of the shaded views present (ids need not be contiguous)."""
    return sorted(int(os.path.basename(p)[5:12])
                  for p in glob.glob(os.path.join(d, "s", "view-*.a.ids")))


def count_views(d):
    return len(glob.glob(os.path.join(d, "s", "view-*.a.ids")))


def train(o):
    views = view_ids(o.view_dir)[::o.every]
    key = load_cells(o.view_dir, views, o.phases)
    uniq, cnt = np.unique(key, axis=0, return_counts=True)
    flat = (uniq[:, 1:] == uniq[:, 1:2]).all(1)
    # one flat tile per distinct colour (palette 0 and 1 can both show it)
    rgb = vp.PRGB[uniq[:, 0], uniq[:, 1]]
    seen, keep = set(), []
    for i in np.nonzero(flat)[0][np.argsort(-cnt[flat])]:
        c = tuple(rgb[i])
        if c not in seen:
            seen.add(c)
            keep.append(i)
    rest = np.nonzero(~flat)[0]
    k = o.k - len(keep)
    F = vp.features(uniq[rest, 0], uniq[rest, 1:])
    med, _ = vp.train(F, cnt[rest].astype(np.float64), k, o.iters, np.random.default_rng(1))
    vocab = np.concatenate([uniq[keep], uniq[rest[med]]])
    vocab = np.unique(vocab, axis=0)          # medoids can coincide
    os.makedirs(o.out, exist_ok=True)
    np.save(os.path.join(o.out, "vocab.npy"), vocab)
    rep = {"views": len(views), "distinct_tiles": int(len(uniq)), "flat_tiles": len(keep),
           "k": int(len(vocab))}
    json.dump(rep, open(os.path.join(o.out, "vocab.json"), "w"), indent=1)
    print(json.dumps(rep))


def snap(o):
    vocab = np.load(os.path.join(o.out, "vocab.npy"))
    K = len(vocab)
    assert K <= 448
    VF = vp.features(vocab[:, 0], vocab[:, 1:])
    cand = np.concatenate([vp.flip(VF, f) for f in range(4)])
    n = o.views or count_views(o.view_dir)
    out = np.zeros((n, 360), np.uint16)
    err = np.zeros(n, np.float32)
    exact = 0
    for a in range(0, n, o.chunk):
        views = list(range(a, min(n, a + o.chunk)))
        key = load_cells(o.view_dir, views)
        uniq, inv = np.unique(key, axis=0, return_inverse=True)
        ci, cd = vp.nearest(vp.features(uniq[:, 0], uniq[:, 1:]), cand)
        slot, f = ci % K, ci // K
        word = slot | ((f & 1) << 9) | ((f >> 1) << 10) | (vocab[slot, 0].astype(np.int64) << 11)
        out[a:a + len(views)] = word[inv].reshape(len(views), 360)
        e = (cd / 64.0)[inv].reshape(len(views), 360)
        err[a:a + len(views)] = e.mean(1)
        exact += int((e == 0).sum())
        print("snapped %d / %d" % (a + len(views), n), flush=True)
    np.save(os.path.join(o.out, "layouts.npy"), out)
    rep = {"views": n, "k": K, "mean_sq_err_per_px": float(err.mean()),
           "cells_exact_pct": 100.0 * exact / (n * 360)}
    json.dump(rep, open(os.path.join(o.out, "snap.json"), "w"), indent=1)
    print(json.dumps(rep))


def truth_cells(d, views):
    """Continuous truth -> (len(views) * 360, 192) uint8 keys (16 x level)."""
    out = np.zeros((len(views), 360, 192), np.uint8)
    for k, v in enumerate(views):
        img = np.fromfile(os.path.join(d, "s", "view-%07d.truth" % v), np.uint8).reshape(144, 160, 3)
        out[k] = img.reshape(18, 8, 20, 8, 3).transpose(0, 2, 1, 3, 4).reshape(360, 192)
    return out.reshape(-1, 192)


def rgb_features(key):
    """uint8 keys (pixel-major RGB, 16 x GG level) -> vp feature vectors."""
    rgb = key.reshape(len(key), 64, 3).astype(np.float32) / 16.0
    y = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    return np.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], 2).reshape(len(key), 192)


def pairsnap(o):
    vocab = np.load(os.path.join(o.out, "vocab.npy"))
    K = len(vocab)
    VF = vp.features(vocab[:, 0], vocab[:, 1:])
    cand = np.concatenate([vp.flip(VF, f) for f in range(4)])
    views_all = view_ids(o.view_dir)
    n = len(views_all)
    assert views_all == list(range(n))
    LA = np.zeros((n, 360), np.uint16)
    LB = np.zeros((n, 360), np.uint16)
    e1s, eps, nb = [], [], []

    def word(ci):
        slot, f = ci % K, ci // K
        return slot | ((f & 1) << 9) | ((f >> 1) << 10) | (vocab[slot, 0].astype(np.int64) << 11)

    for a0 in range(0, n, o.chunk):
        views = list(range(a0, min(n, a0 + o.chunk)))
        key = truth_cells(o.view_dir, views)
        uniq, inv = np.unique(key, axis=0, return_inverse=True)
        inv = inv.reshape(-1)
        T = rgb_features(uniq)
        s1, d1 = vp.nearest(T, cand)
        a, _ = vp.nearest(2 * T - cand[s1], cand)       # b for a = s1
        b = a
        a, _ = vp.nearest(2 * T - cand[b], cand)
        b, _ = vp.nearest(2 * T - cand[a], cand)
        dp = (((cand[a] + cand[b]) / 2 - T) ** 2).sum(1)
        e1 = d1[inv].reshape(len(views), 360) / 64.0 * 1.0
        ep = dp[inv].reshape(len(views), 360) / 64.0
        gain = e1 - ep
        use = gain >= o.gain
        # at most max_b cells a view: keep the largest gains
        for k in range(len(views)):
            idx = np.nonzero(use[k])[0]
            if len(idx) > o.max_b:
                drop = idx[np.argsort(gain[k, idx])[:len(idx) - o.max_b]]
                use[k, drop] = False
        wa = np.where(use, word(a)[inv].reshape(len(views), 360), word(s1)[inv].reshape(len(views), 360))
        wb = np.where(use, word(b)[inv].reshape(len(views), 360), wa)
        LA[views], LB[views] = wa, wb
        e1s.append(e1.mean(1))
        eps.append(np.where(use, ep, e1).mean(1))
        nb.append(use.sum(1))
        print("pair-snapped %d / %d (%d distinct cells)" % (views[-1] + 1, n, len(uniq)), flush=True)
    np.save(os.path.join(o.out, "layouts.npy"), LA)
    np.save(os.path.join(o.out, "layouts_b.npy"), LB)
    nb = np.concatenate(nb)
    rep = {"views": n, "k": K, "gain": o.gain, "max_b": o.max_b,
           "single_err_per_px": float(np.concatenate(e1s).mean()),
           "dither_err_per_px": float(np.concatenate(eps).mean()),
           "b_cells": {"mean": float(nb.mean()), "p95": int(np.percentile(nb, 95)),
                       "max": int(nb.max())}}
    json.dump(rep, open(os.path.join(o.out, "pairsnap.json"), "w"), indent=1)
    print(json.dumps(rep))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("lock")
    ap.add_argument("cmd", choices=("train", "snap", "pairsnap"))
    ap.add_argument("view_dir")
    ap.add_argument("out")
    ap.add_argument("--k", type=int, default=410)
    ap.add_argument("--every", type=int, default=4)
    ap.add_argument("--iters", type=int, default=12)
    ap.add_argument("--views", type=int, default=0)
    ap.add_argument("--chunk", type=int, default=2000)
    ap.add_argument("--gain", type=float, default=0.05,
                    help="pairsnap: min error drop per pixel for a B cell")
    ap.add_argument("--max-b", type=int, default=128,
                    help="pairsnap: most B cells a view")
    ap.add_argument("--phases", default="a",
                    help="train: shaded phases to learn from, 'a' or 'ab'")
    o = ap.parse_args()
    vp.init(o.design, o.lock)
    {"train": train, "snap": snap, "pairsnap": pairsnap}[o.cmd](o)


if __name__ == "__main__":
    main()
