#!/usr/bin/env python3
"""A storm-cloud sky for the Asylum bake, after the Asylum renderer's
procedural sky (post.py): layered value-noise clouds, a blue-grey gradient,
a warm halo round the sun and bright cloud edges near it. Theirs is painted
in screen space for one still; this one is a cylindrical skybox (the
tracers' -sky: column = yaw clockwise from +X, row = v0 - elevation/span),
so the sun and clouds stay put in the world as you turn.

Usage: make_sky.py OUT.png --sun AZ,EL [--w 2048 --h 512 --v0 0.6 --span 150]
"""
import argparse
import math

import numpy as np
from PIL import Image


def noise(w, h, nx, ny, rng):
    """Value noise, smooth, wrapping in x (the sky goes all the way round)."""
    g = rng.random((ny + 1, nx), dtype=np.float32)
    x = np.arange(w) * nx / w
    y = np.arange(h) * ny / h
    x0 = np.floor(x).astype(int); fx = x - x0
    y0 = np.floor(y).astype(int); fy = y - y0
    sx = fx * fx * (3 - 2 * fx); sy = fy * fy * (3 - 2 * fy)
    a = g[y0][:, x0 % nx]; b = g[y0][:, (x0 + 1) % nx]
    c = g[y0 + 1][:, x0 % nx]; d = g[y0 + 1][:, (x0 + 1) % nx]
    top = a + (b - a) * sx[None]; bot = c + (d - c) * sx[None]
    return top + (bot - top) * sy[:, None]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--sun", default="346,30")
    ap.add_argument("--w", type=int, default=2048)
    ap.add_argument("--h", type=int, default=512)
    ap.add_argument("--v0", type=float, default=0.6)
    ap.add_argument("--span", type=float, default=150)
    ap.add_argument("--seed", type=int, default=610)
    a = ap.parse_args()
    w, h = a.w, a.h
    rng = np.random.default_rng(a.seed)
    n = np.zeros((h, w), np.float32)
    for nx, ny, amp in [(10, 3, .39), (22, 5, .25), (50, 10, .16), (106, 21, .10),
                        (220, 40, .06), (460, 80, .03), (900, 150, .01)]:
        n += amp * noise(w, h, nx, ny, rng)
    az = (np.arange(w) + .5) / w * 2 * math.pi
    el = np.radians((a.v0 - (np.arange(h) + .5) / h) * a.span)
    saz, sel = (math.radians(float(v)) for v in a.sun.split(","))
    # direction cosines (clockwise yaw: y = -sin)
    dx = np.cos(el)[:, None] * np.cos(az)[None]; dy = -np.cos(el)[:, None] * np.sin(az)[None]
    dz = np.sin(el)[:, None] * np.ones((1, w))
    s = np.array([math.cos(sel) * math.cos(saz), -math.cos(sel) * math.sin(saz), math.sin(sel)])
    ang = np.arccos(np.clip(dx * s[0] + dy * s[1] + dz * s[2], -1, 1))   # radians from the sun
    halo = np.exp(-(ang / 0.55) ** 2)
    core = np.exp(-(ang / 0.10) ** 2)
    cloud = np.clip((n - .34) * 3.1, 0, 1)
    cloud = np.clip(cloud - .34 * halo, 0, 1)
    t = np.clip(1 - np.sin(el), 0, 1)[:, None]        # 0 overhead, 1 at the horizon and below
    sky = np.array([.095, .15, .19]) + t[..., None] * np.array([.12, .15, .17])
    sky = sky + (1 - cloud[..., None]) * np.array([.12, .15, .18])
    # bright rims where cloud thins, near the sun
    k = 9
    pad = np.pad(cloud, ((k, k), (0, 0)), mode="edge")
    blur = np.zeros_like(cloud)
    for dyy in range(-k, k + 1, 3):
        for dxx in range(-k, k + 1, 3):
            blur += np.roll(pad, dxx, 1)[k + dyy:k + dyy + h]
    blur /= ((2 * k) // 3 + 1) ** 2
    edge = np.maximum(blur - cloud, 0)
    sky = sky + halo[..., None] * (1 - cloud[..., None]) ** 2 * np.array([.87, .61, .30])
    sky = sky + edge[..., None] * halo[..., None] * np.array([1.4, 1.05, .55])
    sky = sky + core[..., None] * np.array([1, .85, .55])
    Image.fromarray((np.clip(sky, 0, 1) * 255 + .5).astype(np.uint8)).save(a.out)


if __name__ == "__main__":
    main()
