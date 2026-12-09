#!/usr/bin/env python3
"""Temporal-dither experiments for the perspective free-roam, on a small bake
(a straight walk, every node at all 256 yaws; every 4th yaw is a baked
heading, the three between are the truth the hardware scroll stands in for).

Each frame alternates two name tables, A and B; the eye (and the GG's slow
LCD) sees roughly their average. Methods, all chosen offline:

  single   today: one tile per cell, nearest to the shaded (5-stop) image
  pair     per cell the tile pair (a, b) whose average is nearest the
           continuous truth: a = nearest(T), b = nearest(2T - a), then a
           re-fit to 2T - b; b = a where the pair gains less than --gain
  lut      zero data: b = partner[a], one partner per tile (and flip),
           fitted on the training views so (a + partner) / 2 is nearest the
           truth of the cells that chose a

Errors are mean squared per pixel in the snap's feature space (luma plus
half-weight chroma) against the continuous truth. Turning: the nearest
heading's (perceived) image, scrolled like the ROM does, against the truth
rendered at the in-between yaw.

Usage: dither_eval.py DESIGN LOCK BAKE_DIR VOCAB_NPY OUT_DIR [--gain G]
"""
import argparse
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vocab_probe as vp  # noqa: E402

YAWS = 256


def truth_rgb(d, v):
    return np.fromfile(os.path.join(d, "s", "view-%07d.truth" % v), np.uint8).reshape(
        144, 160, 3).astype(np.float32) / 16.0          # GG levels 0-15


def rgb_feat(rgb):
    """(..., 3) RGB -> (..., 3) feature, as vp.features."""
    y = rgb @ np.array([0.299, 0.587, 0.114], np.float32)
    return np.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], -1)


def cells(img):
    """144x160xC -> 360 x (64*C), row-major cells, pixel-major like vp."""
    c = img.shape[-1]
    return img.reshape(18, 8, 20, 8, c).transpose(0, 2, 1, 3, 4).reshape(360, 64 * c)


def uncells(x):
    c = x.shape[-1] // 64
    return x.reshape(18, 20, 8, 8, c).transpose(0, 2, 1, 3, 4).reshape(144, 160, c)


def scroll(img, d):
    """The ROM's view of a heading scrolled by d px (edges repeat)."""
    if d == 0:
        return img
    out = np.roll(img, d, axis=1)
    if d > 0:
        out[:, :d] = img[:, :1]
    else:
        out[:, d:] = img[:, -1:]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("lock")
    ap.add_argument("bake")
    ap.add_argument("vocab")
    ap.add_argument("out")
    ap.add_argument("--gain", type=float, default=0.0,
                    help="min per-pixel error drop for a cell to get its own B")
    o = ap.parse_args()
    vp.init(o.design, o.lock)
    os.makedirs(o.out, exist_ok=True)
    vocab = np.load(o.vocab)
    K = len(vocab)
    VF = vp.features(vocab[:, 0], vocab[:, 1:])
    cand = np.concatenate([vp.flip(VF, f) for f in range(4)])          # 4K x 192
    nodes = len(json.load(open(os.path.join(o.bake, "line.json"))))
    heads = [(n, y) for n in range(nodes) for y in range(0, YAWS, 4)]

    def view(n, y):
        return n * YAWS + y

    # per heading: truth features, single snap, pair, plus cell keys for the LUT
    T, S1, PA, PB = {}, {}, {}, {}
    for n, y in heads:
        v = view(n, y)
        t = cells(rgb_feat(truth_rgb(o.bake, v)))
        p, idx = vp.view_tiles(os.path.join(o.bake, "s", "view-%07d.a.ids" % v))
        s1, _ = vp.nearest(vp.features(p, idx), cand)
        a, _ = vp.nearest(t, cand)
        b, _ = vp.nearest(2 * t - cand[a], cand)
        a, _ = vp.nearest(2 * t - cand[b], cand)
        b, _ = vp.nearest(2 * t - cand[a], cand)
        T[n, y], S1[n, y], PA[n, y], PB[n, y] = t, s1, a, b

    def err(x, t):
        return float(((x - t) ** 2).mean() * 3)         # per pixel, 3 terms

    # LUT: partner per candidate (tile, flip) from every heading's pair fit
    acc = np.zeros((4 * K, 192))
    cnt = np.zeros(4 * K)
    for k in heads:
        np.add.at(acc, PA[k], 2 * T[k] - cand[PA[k]])
        np.add.at(cnt, PA[k], 1)
    want = acc / np.maximum(cnt, 1)[:, None]
    partner, _ = vp.nearest(want.astype(np.float32), cand)
    partner[cnt == 0] = np.arange(4 * K)[cnt == 0]

    res = {m: [] for m in ("single", "pair", "pair_gated", "lut", "lut_on_single")}
    bcells = []
    perceived = {}
    for k in heads:
        t = T[k]
        e1 = ((cand[S1[k]] - t) ** 2).mean(1)
        pa, pb = cand[PA[k]], cand[PB[k]]
        ep = (((pa + pb) / 2 - t) ** 2).mean(1)
        ea = ((pa - t) ** 2).mean(1)
        gate = (ea - ep) * 3 >= o.gain
        gb = np.where(gate, PB[k], PA[k])
        eg = np.where(gate, ep, ea)
        el = (((pa + cand[partner[PA[k]]]) / 2 - t) ** 2).mean(1)
        els = (((cand[S1[k]] + cand[partner[S1[k]]]) / 2 - t) ** 2).mean(1)
        res["single"].append(e1.mean() * 3)
        res["pair"].append(ep.mean() * 3)
        res["pair_gated"].append(eg.mean() * 3)
        res["lut"].append(el.mean() * 3)
        res["lut_on_single"].append(els.mean() * 3)
        bcells.append(int((gb != PA[k]).sum()))
        perceived[k] = {"single": (cand[S1[k]], cand[S1[k]]),
                        "pair": (pa, cand[gb]),
                        "lut": (pa, cand[partner[PA[k]]])}

    # turning: yaw y between headings shows heading round(y/4)*4 scrolled
    turn = {m: [] for m in ("single", "pair", "lut")}
    for n in range(nodes):
        for y in range(YAWS):
            if y % 4 == 0:
                continue
            h = (y + 2) // 4 * 4 % YAWS
            dq = ((y - h + 128) % 256) - 128           # in 1/256 turns
            d = -int(round(dq * 0.98 * 2))             # 2 ROM steps per bake step
            d = max(-8, min(8, d))
            t = rgb_feat(truth_rgb(o.bake, view(n, y)))
            for m in turn:
                a, b = perceived[n, h][m]
                img = uncells(((a + b) / 2).reshape(360, 192))
                turn[m].append(float(((scroll(img, d) - t) ** 2).mean() * 3))

    rep = {"vocab_k": K, "headings_evaluated": len(heads), "gain": o.gain,
           "heading_err": {m: float(np.mean(v)) for m, v in res.items()},
           "turn_err": {m: float(np.mean(v)) for m, v in turn.items()},
           "b_cells_per_view_gated": float(np.mean(bcells)),
           "b_cells_pct": 100 * float(np.mean(bcells)) / 360}
    json.dump(rep, open(os.path.join(o.out, "eval.json"), "w"), indent=1)
    print(json.dumps(rep, indent=1))
    np.save(os.path.join(o.out, "partner.npy"), partner)

    # pictures: truth | single | pair A | pair B | pair avg  for a few views
    sel = [(n, y) for n in (0, nodes // 2, nodes - 1) for y in (64, 100)]
    rows = []
    feat2rgb = np.linalg.inv(np.array([[0.299, 0.587, 0.114],
                                       [0.5 * 0.701, -0.5 * 0.587, -0.5 * 0.114],
                                       [-0.5 * 0.299, -0.5 * 0.587, 0.5 * 0.886]], np.float32))

    def to_rgb(f):
        return np.clip(uncells(f.reshape(360, 192)) @ feat2rgb.T * 17, 0, 255).astype(np.uint8)

    for k in sel:
        a, b = perceived[k]["pair"]
        s, _ = perceived[k]["single"]
        rows.append(np.concatenate([np.clip(truth_rgb(o.bake, view(*k)) * 17, 0, 255).astype(np.uint8), to_rgb(s),
                                    to_rgb(a), to_rgb(b), to_rgb((a + b) / 2)], 1))
    from PIL import Image
    Image.fromarray(np.concatenate(rows, 0)).resize((800 * 2, 144 * 2 * len(sel)),
                                                     Image.NEAREST).save(
        os.path.join(o.out, "compare.png"))
    # a 60 fps clip alternating A and B, walking the line at heading 64
    import subprocess
    frames = []
    for n in range(nodes):
        a, b = perceived[n, 64]["pair"]
        s, _ = perceived[n, 64]["single"]
        fa, fb, fs = to_rgb(a), to_rgb(b), to_rgb(s)
        for i in range(30):
            frames.append(np.concatenate([fs, fa if i & 1 == 0 else fb], 1))
    p = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt",
                          "rgb24", "-s", "320x144", "-r", "60", "-i", "-", "-vf",
                          "scale=1280:576:flags=neighbor", "-c:v", "libx264", "-pix_fmt",
                          "yuv420p", "-crf", "12", os.path.join(o.out, "single_vs_pair_60fps.mp4")],
                         stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(f.tobytes())
    p.stdin.close()
    p.wait()


if __name__ == "__main__":
    main()
