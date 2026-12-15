#!/usr/bin/env python3
"""Edge-mask prototype: side-by-side pictures of a fit (edgemask_eval.py).

    python edgemask_pics.py BAKE TRUTHDIR --tag r48 --reserve 48 --E 24 VIEW...

Each picture: the true render | the ROM today (A and B averaged, as the
screen shows it) | with masked cells | where the masks went (red), at 3x.
"""
import argparse
import os
import sys

import numpy as np
import torch
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import edgemask as em  # noqa: E402
from edgemask_eval import tilesets  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("tdir")
    ap.add_argument("views", type=int, nargs="+")
    ap.add_argument("--tag", default="full")
    ap.add_argument("--reserve", type=int, default=0)
    ap.add_argument("--E", type=int, default=24)
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--out", default="png")
    o = ap.parse_args()
    dev = torch.device("cuda")
    z, full, shared = tilesets(o.bake, dev, o.reserve)
    z0, full0, shared0 = tilesets(o.bake, dev, 0)
    F = torch.load(os.path.join(o.tdir, "fit_%s.pt" % o.tag), weights_only=False)
    F0 = torch.load(os.path.join(o.tdir, "fit_full.pt"), weights_only=False)
    M = em.line_masks(256, 0.0625)[0]
    arrs = {n: np.load(os.path.join(o.tdir, "truth_%s.npy" % n), mmap_mode="r") for n in ("walk", "rand")}
    od = os.path.join(o.tdir, o.out)
    os.makedirs(od, exist_ok=True)
    for i in o.views:
        n, r, h, s, tag = F["views"][i]
        a, b = int(z["area"][s]), bool(z["buffer"][s])
        truth = np.asarray(arrs[n][r, h])
        sl = slice(i, i + 1)
        k0, _ = em.choose(F0["e1"][sl], F0["ep"][sl], F0["em"][sl], max_e=0)
        ts0 = shared0[a] if b else full0[a]
        base = em.draw(ts0, k0[0], F0["s1"][i], F0["a"][i], F0["b"][i], F0["P"][i], F0["Q"][i], F0["m"][i], M)
        k1, _ = em.choose(F["e1"][sl], F["ep"][sl], F["em"][sl], max_e=o.E)
        ts = shared[a] if b else full[a]
        mk = em.draw(ts, k1[0], F["s1"][i], F["a"][i], F["b"][i], F["P"][i], F["Q"][i], F["m"][i], M)
        avg = lambda x: ((x[0].astype(np.uint16) + x[1]) // 2).astype(np.uint8)
        where = avg(mk).copy()
        where = (where * 0.6).astype(np.uint8)
        panels = [truth, avg(base), avg(mk), where]
        S = o.scale
        im = Image.new("RGB", (4 * 160 * S + 3 * 6, 144 * S), (40, 40, 40))
        for p, x in enumerate(panels):
            im.paste(Image.fromarray(x).resize((160 * S, 144 * S), Image.NEAREST), (p * (160 * S + 6), 0))
        d = ImageDraw.Draw(im)
        ox = 3 * (160 * S + 6)
        for c in np.nonzero(k1[0].numpy() == 2)[0]:
            cy, cx = divmod(int(c), 20)
            d.rectangle([ox + cx * 8 * S, cy * 8 * S, ox + (cx + 1) * 8 * S - 1, (cy + 1) * 8 * S - 1], outline=(255, 40, 40))
        im.save(os.path.join(od, "v%04d_%s_h%02d.png" % (i, tag, h)))
        print(os.path.join(od, "v%04d_%s_h%02d.png" % (i, tag, h)))


if __name__ == "__main__":
    main()
