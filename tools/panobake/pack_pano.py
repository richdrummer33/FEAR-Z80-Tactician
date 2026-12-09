#!/usr/bin/env python3
"""Quantize a lattice of panoramas to Game Gear tiles and lay out the ROM data.

1. Palettes: one CRAM for the whole scene (so a dissolve between two nodes
   never needs a palette change): two 16-colour palettes of 12-bit colours.
   Every 8x8 cell uses one of them. Solved by alternating: give each cell the
   palette that draws it with least error, then refit each palette by k-means
   over the pixels of its cells, snapped to the GG's 4-bit channels.
2. Tiles: each cell -> 32 bytes of planar 4bpp. Deduplicated over the WHOLE
   scene, under horizontal and vertical flip (the name table flips for free):
   textures repeat in texture space and a repeat lands on an identical tile
   wherever the projection lines it up, from any node.
3. ROM data, appended after the 32 KB of code (bank 2 on):
     maps   per node 80 columns x 19 rows x 4 bytes, column-major:
            [bank, addr lo, addr hi, name-word high byte (flips, palette)]
            two nodes per 16 KB bank, read through mapper frame 1;
     store  the deduplicated tiles, 512 per bank, read through frame 2.
   and a C header (pano_data.h) with the CRAM, node graph and bank numbers.

Usage: pack_pano.py LATTICE_DIR OUT_DIR [--iters N] [--max-tiles N]
"""
import argparse
import json
import os

import numpy as np
from PIL import Image

W, H = 640, 152
COLS, ROWS = W // 8, H // 8
FIRST_BANK = 2                   # banks 0-1: linked code and tables
WEIGHT = np.array([1.0, 2.0, 2.0])   # Oklab L, a, b: hue errors read as speckle


def to_lab(rgb15):
    """4-bit-scale sRGB -> Oklab * 100 (distances there are perceptual)."""
    c = np.clip(rgb15 / 15.0, 0, 1)
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    l = 0.4122214708 * c[..., 0] + 0.5363325363 * c[..., 1] + 0.0514459929 * c[..., 2]
    m = 0.2119034982 * c[..., 0] + 0.6806995451 * c[..., 1] + 0.1073969566 * c[..., 2]
    s = 0.0883024619 * c[..., 0] + 0.2817188376 * c[..., 1] + 0.6299787005 * c[..., 2]
    l, m, s = np.cbrt(l), np.cbrt(m), np.cbrt(s)
    L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s
    A = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
    B = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
    return np.stack([L * 100, A * 100, B * 100], -1)


GRID = np.stack(np.meshgrid(np.arange(16), np.arange(16), np.arange(16), indexing="ij"), -1).reshape(-1, 3)
GRID_LAB = to_lab(GRID.astype(np.float64))


def snap(pal_lab):
    """Nearest GG colour to each Oklab entry, each grid colour used at most
    once (entries taken in order of how close their best match is, so a
    duplicate goes to its next-nearest free colour rather than wasting a
    slot): (k,3) rgb15, (k,3) lab."""
    d = ((pal_lab[:, None, :] - GRID_LAB[None]) ** 2).sum(-1)
    k = np.zeros(len(pal_lab), int)
    taken = set()
    for i in np.argsort(d.min(1)):
        for g in np.argsort(d[i]):
            if g not in taken:
                taken.add(g)
                k[i] = g
                break
    return GRID[k].astype(np.float64), GRID_LAB[k]


def load(lat):
    g = json.load(open(os.path.join(lat, "graph.json")))
    imgs = []
    for k in range(len(g["nodes"])):
        im = np.asarray(Image.open(os.path.join(lat, "pano", "n%03d.ppm" % k)), np.float32)
        assert im.shape == (H, W, 3), im.shape
        imgs.append(im * (15.0 / 255.0))
    return g, np.stack(imgs)


def cells_of(imgs):
    """(N,H,W,3) -> (N*COLS*ROWS, 64, 3), column-major per node."""
    n = imgs.shape[0]
    c = imgs.reshape(n, ROWS, 8, COLS, 8, 3).transpose(0, 3, 1, 2, 4, 5)
    return c.reshape(n * COLS * ROWS, 64, 3)


def err_to(px, pal):
    """px (M,64,3), pal (16,3) -> per-pixel squared error to each entry (M,64,16)."""
    d = px[:, :, None, :] - pal[None, None, :, :]
    return (d * d * WEIGHT).sum(-1)


def kmeans(px, k, iters, rng, init=None):
    if len(px) == 0:
        return np.zeros((k, 3))
    c = init if init is not None else px[rng.choice(len(px), min(k, len(px)), replace=False)]
    if len(c) < k:
        c = np.concatenate([c, np.zeros((k - len(c), 3))])
    for _ in range(iters):
        lab = np.argmin((((px[:, None] - c[None]) ** 2) * WEIGHT).sum(-1), 1)
        for j in range(k):
            sel = px[lab == j]
            if len(sel):
                c[j] = sel.mean(0)
            else:
                c[j] = px[rng.integers(len(px))]
    return c


def assign(cells, pals, chunk=20000):
    """Best palette per cell and its error."""
    best = np.zeros(len(cells), np.int64)
    errs = np.zeros((len(cells), len(pals)))
    for s in range(0, len(cells), chunk):
        px = cells[s:s + chunk]
        for p, pal in enumerate(pals):
            errs[s:s + chunk, p] = err_to(px, pal).min(-1).sum(-1)
    best = errs.argmin(1)
    return best, errs[np.arange(len(cells)), best]


def kmeanspp(px, k, rng):
    c = [px[rng.integers(len(px))]]
    d = (((px - c[0]) ** 2) * WEIGHT).sum(-1)
    for _ in range(k - 1):
        c.append(px[rng.choice(len(px), p=d / d.sum())])
        d = np.minimum(d, (((px - c[-1]) ** 2) * WEIGHT).sum(-1))
    return np.array(c)


def solve_palettes(cells, iters, rng):
    """32 colours by k-means over the scene, split 16/16 by a swap search
    that minimises the per-cell error (each cell drawn by its better half),
    then each half refitted by k-means over its own cells, on the GG grid."""
    sample = cells[rng.choice(len(cells), min(len(cells), 3000), replace=False)].astype(np.float64)
    px = cells[rng.choice(len(cells), min(len(cells), 6000), replace=False)].reshape(-1, 3).astype(np.float64)
    try:
        from progress import step, report
    except ImportError:
        step = report = lambda *a, **k: None
    step("32-colour k-means")
    c32 = kmeans(px, 32, 15, rng, init=kmeanspp(px, 32, rng))
    c32 = snap(c32)[1]
    d = ((sample[:, :, None, :] - c32[None, None]) ** 2 * WEIGHT).sum(-1)     # (S,64,32)

    def cost(mask):
        e0 = d[:, :, ~mask].min(-1).sum(-1)
        e1 = d[:, :, mask].min(-1).sum(-1)
        return np.minimum(e0, e1).mean()
    order = np.argsort(c32[:, 0])
    mask = np.zeros(32, bool)
    mask[order[1::2]] = True          # start: alternate by lightness
    best = cost(mask)
    step("splitting 32 colours into two palettes of 16")
    for it in range(iters):
        report(it, iters, "swap pass %d / %d" % (it + 1, iters))
        improved = False
        for i in range(32):
            if mask[i]:
                continue
            for j in range(32):
                if not mask[j]:
                    continue
                m = mask.copy()
                m[i], m[j] = True, False
                c = cost(m)
                if c < best - 1e-6:
                    best, mask, improved = c, m, True
                    break
        print("  split pass %d: mean cell error %.2f" % (it, best))
        if not improved:
            break
    pals = [c32[~mask], c32[mask]]
    keep = (assign(sample, pals)[1].mean(), [p.copy() for p in pals])
    step("refitting each palette")
    for r_ in range(3):
        report(r_, 3, "refit %d / 3" % (r_ + 1))
        lab, e = assign(sample, pals)
        for p in range(2):
            ppx = sample[lab == p].reshape(-1, 3)
            if len(ppx) > 60000:
                ppx = ppx[rng.choice(len(ppx), 60000, replace=False)]
            pals[p] = snap(kmeans(ppx, 16, 6, rng, init=pals[p].copy()))[1]
        e = assign(sample, pals)[1].mean()
        print("  refit: mean cell error %.2f" % e)
        if e < keep[0]:
            keep = (e, [p.copy() for p in pals])
    return keep[1]


def snap_rgb(pal_lab):
    return snap(pal_lab)[0]


def encode(idx):
    """(64,) palette indices -> 32 bytes GG planar."""
    rows = idx.reshape(8, 8)
    out = np.zeros((8, 4), np.uint8)
    for plane in range(4):
        bits = (rows >> plane) & 1
        out[:, plane] = np.packbits(bits, axis=1)[:, 0]
    return out.tobytes()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lattice")
    ap.add_argument("out")
    ap.add_argument("--iters", type=int, default=6)
    ap.add_argument("--max-banks", type=int, default=256)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rng = np.random.default_rng(1)
    g, imgs = load(a.lattice)
    n = len(imgs)
    cells = to_lab(cells_of(imgs).astype(np.float64)).astype(np.float32)
    print("%d nodes, %d cells" % (n, len(cells)))
    pals = solve_palettes(cells, a.iters, rng)
    lab, _ = assign(cells, pals)
    idx = np.zeros((len(cells), 64), np.uint8)
    for s in range(0, len(cells), 20000):
        px = cells[s:s + 20000]
        for p in range(2):
            m = lab[s:s + 20000] == p
            if m.any():
                idx[s:s + 20000][m] = err_to(px[m], pals[p]).argmin(-1)
    # Dedup under flips. Key: the smallest of the four flipped encodings.
    store, key_of = [], {}
    ref = np.zeros((len(cells), 2), np.int64)      # tile number, flip bits
    raw_unique = len({(int(lab[c]), idx[c].tobytes()) for c in range(len(cells))})
    for c in range(len(cells)):
        t = idx[c].reshape(8, 8)
        vars_ = [(t, 0), (t[:, ::-1], 1), (t[::-1, :], 2), (t[::-1, ::-1], 3)]
        enc = [(encode(v.ravel()), f) for v, f in vars_]
        kb, kf = min(enc)
        key = (int(lab[c]), kb)
        if key not in key_of:
            key_of[key] = len(store)
            store.append(kb)
        ref[c] = (key_of[key], kf)
    # Layout.
    map_banks = (n + 1) // 2
    store_bank0 = FIRST_BANK + map_banks
    store_banks = (len(store) + 511) // 512
    total_banks = store_bank0 + store_banks
    print("tiles: %d cells, %d unique without flips, %d with flips (%.1f%% of cells)" % (
        len(cells), raw_unique, len(store), 100.0 * len(store) / len(cells)))
    print("ROM: %d map banks + %d store banks + 2 code = %d banks (%.2f MB)" % (
        map_banks, store_banks, total_banks, total_banks * 16384 / 1048576))
    if total_banks > a.max_banks:
        raise SystemExit("does not fit %d banks" % a.max_banks)
    data = bytearray((total_banks - FIRST_BANK) * 16384)
    for k in range(n):
        base = (k // 2) * 16384 + (k % 2) * 8192
        for c in range(COLS * ROWS):
            ci = k * COLS * ROWS + c
            t, f = ref[ci]
            bank = store_bank0 + t // 512
            addr = 0x8000 + (t % 512) * 32
            hi = (0x02 if f & 1 else 0) | (0x04 if f & 2 else 0) | (0x08 if lab[ci] else 0)
            data[base + c * 4:base + c * 4 + 4] = bytes((bank, addr & 255, addr >> 8, hi))
    off = (store_bank0 - FIRST_BANK) * 16384
    for t, b in enumerate(store):
        data[off + t * 32:off + t * 32 + 32] = b
    open(os.path.join(a.out, "pano_store.bin"), "wb").write(data)
    # Quantized panoramas as shown (for the emulator check and previews).
    q = np.zeros((n, H, W, 3), np.uint8)
    cm = cells.reshape(n, COLS, ROWS, 64, 3)
    for p in range(2):
        rgb = (snap_rgb(pals[p]) * 17).astype(np.uint8)
        sel = (lab == p)
        flat = q.reshape(n, ROWS, 8, COLS, 8, 3).transpose(0, 3, 1, 2, 4, 5).reshape(-1, 64, 3)
        flat[sel] = rgb[idx[sel]]
        q[:] = flat.reshape(n, COLS, ROWS, 8, 8, 3).transpose(0, 2, 3, 1, 4, 5).reshape(n, H, W, 3)
    np.save(os.path.join(a.out, "shown.npy"), q)
    for k in range(n):
        Image.fromarray(q[k]).save(os.path.join(a.out, "q%03d.png" % k))
    # C header.
    cram = []  # ints
    for p in range(2):
        for r, gg, b in snap_rgb(pals[p]).astype(int):
            cram.append(int((b << 8) | (gg << 4) | r))
    nodes = g["nodes"]
    with open(os.path.join(a.out, "pano_data.h"), "w") as f:
        f.write("/* generated by tools/panobake/pack_pano.py */\n")
        f.write("#define PANO_NODES %du\n#define PANO_SPAWN %du\n" % (n, g["spawn"]))
        f.write("#define PANO_STEP_PX %du\n" % g["step_px"])
        f.write("#define PANO_FIRST_BANK %du\n#define PANO_BANKS %du\n" % (FIRST_BANK, total_banks))
        sp = int(round(g.get("spawn_yaw_deg", 0) / 360.0 * W)) % W
        f.write("#define PANO_SPAWN_PAN %du\n" % ((sp - 80) % W))
        f.write("static const uint16_t pano_cram[32]={%s};\n" % ",".join("0x%03X" % c for c in cram))
        f.write("/* per node: 8 neighbours (E,SE,S,SW,W,NW,N,NE; 0xFF none) */\n")
        f.write("static const uint8_t pano_nb[%d][8]={\n" % n)
        for nd in nodes:
            f.write("  {%s},\n" % ",".join(str(v if v >= 0 else 255) for v in nd["nb"]))
        f.write("};\nstatic const uint8_t pano_level[%d]={%s};\n" % (
            n, ",".join(str(nd["level"]) for nd in nodes)))
    json.dump(dict(cram=cram, nodes=n, banks=total_banks, tiles=len(store), cells=len(cells),
                   unique_noflip=raw_unique, map_banks=map_banks, store_bank0=store_bank0),
              open(os.path.join(a.out, "pack.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
