"""Turn the baked panoramas into the Wio's two storage images.

    python wio_pack.py ROOM_DIR [--every N] [--out DIR]     (what wio_bake.py wrote)

--eyes 80,50,48 lets the picture adjust to the light, as eyes do.
--every 2 keeps every second spot each way: a quarter of the card space.
sd.bin     every panorama as 32 LZ4 tiles, each starting on a 512-byte sector:
           pixels, then the surfaces its columns cross (wio_runs_t in wio_player.h)
           each tile starts with its packed size, 2 bytes
flash.bin  the index that goes in the chip's flash: palette, tile lengths, spot grid
Derived from the Doom WAD: build output only, never committed.
"""
import argparse
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor

import cv2
import lz4.block
import numpy as np

T, H, W = 32, 240, 1024
R = W / (2 * np.pi)
RUNS = 255                                             # the most a tile can hold
LUT = None


def init(d, lut, reach):
    """reach: how far from its spot a picture is used, world units."""
    global P, LUT, S, TOL
    P, LUT, TOL = np.load(os.path.join(d, "pano.npy"), mmap_mode="r"), lut, 0.5 / (R * reach)
    z = np.load(os.path.join(d, "surf.npz"))
    S = {k: z[k] for k in z.files}


# Colours are matched by a power of their level, nearer to how the eye tells them apart:
# by the level itself, dark walls get a handful of colours and look flat
POWER = 0.7
BITS = np.round(63 * (np.arange(256) / 255) ** POWER).astype(np.int32)
MOST = 14 * 512                                        # bytes a packed tile may take


def index(img):
    p = BITS[img]                                      # 6 bits a channel into the nearest-colour table
    return LUT[(p[..., 0] << 12) | (p[..., 1] << 6) | p[..., 2]]


def merge(col, tol):
    """One column's runs (row, end, nearness at both ends, code) with neighbours
    that would move within half a pixel of each other joined, as a wall."""
    out = []
    for r0, r1, lo, hi, code in col:
        if out and max(hi, out[-1][2]) - min(lo, out[-1][1]) <= 2 * tol:
            p = out[-1]
            p[1], p[2] = min(lo, p[1]), max(hi, p[2])
            p[3] = round((p[1] + p[2]) / 2 * 2 ** 19)
        else:
            out.append([r0, lo, hi, code])
    return out


def runs(k):
    """Every tile's wio_runs_t."""
    a, b = S["first"][k], S["first"][k + 1]
    col, row, kind, val = (S[n][a:b] for n in ("col", "row", "kind", "val"))
    row = row.astype(int)
    end = np.where(np.append(col[1:] == col[:-1], False), np.append(row[1:], 0), H)
    g = np.where(kind == 1, 1 / (np.abs(np.where(kind == 1, val, 1)) * R), 0)        # floors: nearness = g * rows from eye level
    v0, v1 = np.abs(row - H / 2), np.abs(end - H / 2)
    wall = np.where(kind == 0, 1 / np.where(kind == 0, val, 1), 0)
    lo, hi = np.where(kind == 1, g * np.minimum(v0, v1), wall), np.where(kind == 1, g * np.maximum(v0, v1), wall)
    assert (wall * 2 ** 19 < 0x8000).all()              # no wall within 16 units: the player is that wide
    # a ledge less than 3 units from eye level moves a bit too little
    g15 = np.minimum(np.round(g * 2 ** 24).astype(int), 0x7FFF)
    code = np.where(kind == 1, 0x8000 | g15, np.round(wall * 2 ** 19).astype(int))
    cols = [[] for _ in range(W)]
    for c, *r in zip(col.tolist(), row.tolist(), end.tolist(), lo.tolist(), hi.tolist(), code.tolist()):
        cols[c].append(r)
    out = []
    for t in range(0, W, T):
        tol = TOL
        while True:
            m = [merge(c, tol) for c in cols[t:t + T]]
            n = np.cumsum([0] + [len(c) for c in m])
            if n[-1] <= RUNS:
                break
            tol *= 1.3
        flat = [r for c in m for r in c]
        rows, depth = np.zeros(256, np.uint8), np.zeros(256, "<u2")
        rows[:len(flat)] = [r[0] for r in flat]
        depth[:len(flat)] = [r[3] for r in flat]
        out.append((n.astype(np.uint8).tobytes() + b"\0" + rows.tobytes() + depth.tobytes(), len(flat)))
    return out


def spot(k):
    r, out = runs(k), []
    for i, b in enumerate(r):
        a, step = P[k][:, i * T:i * T + T], 1
        while True:
            z = lz4.block.compress(index(a).T.tobytes() + b[0], mode="high_compression", compression=12, store_size=False)
            if len(z) + 2 <= MOST or step == 32:
                break
            step *= 2                                  # too much detail to fit: round its colours first
            a = np.minimum(P[k][:, i * T:i * T + T] // step * step + step // 2, 255).astype(np.uint8)
        out.append(z)
    return out, [b[1] for b in r]


def main():
    t0 = time.time()
    ap = argparse.ArgumentParser()
    ap.add_argument("room")
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--out")
    ap.add_argument("--eyes", help="KEY,STRENGTH,MOST: brighten or darken each view towards the level KEY (0-255)\n"
                    "by STRENGTH percent (of the ratio, as a power), at most MOST sixteenths")
    o = ap.parse_args()
    D, out = o.room, o.out or o.room
    os.makedirs(out, exist_ok=True)
    P = np.load(os.path.join(D, "pano.npy"), mmap_mode="r")
    J = json.load(open(os.path.join(D, "spots.json")))
    n = len(P)
    J["spots"] = [tuple(s) for s in J["spots"]]
    assert n == len(J["spots"]), "partial bake"
    rng = np.random.default_rng(0)
    s = np.concatenate([P[k].reshape(-1, 3)[rng.integers(0, W * H, 1500)] for k in range(0, n, max(1, n // 200))])
    cv2.setRNGSeed(1)
    s = (s / 255) ** POWER
    _, _, pal = cv2.kmeans(s.astype(np.float32), 256, None, (3, 20, 1e-4), 1, cv2.KMEANS_PP_CENTERS)
    pal = pal.clip(0) ** (1 / POWER) * 255
    # the LCD shows 5-6-5 bits: round first, so colours are matched to what is really shown.
    # With --eyes the player rounds, after it has set the brightness
    q = np.array([255, 255, 255]) if o.eyes else np.array([31, 63, 31])
    rgb = np.unique(np.round(pal / 255 * q).astype(int), axis=0) / q * 255
    rgb = rgb[np.argsort(rgb @ [0.3, 0.6, 0.1])]
    g = (np.arange(64) / 63).astype(np.float32)
    cube = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)
    from scipy.spatial import cKDTree
    lut = cKDTree((rgb / 255) ** POWER).query(cube, workers=8)[1].astype(np.uint8)
    # the spots kept, and for every cell of the walking grid the nearest of them
    grid = np.array(J["grid"])
    cell = np.array([np.argwhere(grid == k)[0][::-1] for k in range(n)])
    keep = np.nonzero((cell % o.every == 0).all(1))[0]
    d, near = cKDTree(cell[keep]).query(cell)
    grid = np.where(grid < 0, 0xFFFF, near[grid]).astype("<u2")
    reach = (d.max() + 0.7071) * J["spacing"]
    init(D, lut, reach)
    err = np.mean([np.mean((rgb[index(P[k])] - P[k]) ** 2) for k in range(0, n, 100)])
    n = len(keep)
    sizes, sector, pos, count = np.zeros((n, W // T), np.uint16), np.zeros(n, np.uint32), 0, []
    with open(os.path.join(out, "sd.bin"), "wb") as f, \
            ProcessPoolExecutor(12, initializer=init, initargs=(D, lut, reach)) as ex:
        for k, (tiles, m) in enumerate(ex.map(spot, keep.tolist(), chunksize=16)):
            sector[k] = pos
            count += m
            for i, b in enumerate(tiles):
                b = len(b).to_bytes(2, "little") + b
                assert len(b) <= MOST, len(b)
                sizes[k, i] = len(b)
                f.write(b + bytes(-len(b) % 512))
                pos += (len(b) + 511) // 512
    v = np.zeros((256, 4), np.uint8)
    v[:len(rgb), :3] = np.round(rgb)
    eyes = [int(a) for a in o.eyes.split(",")] + [0] if o.eyes else [0] * 4
    length = ((sizes + 511) // 512).astype(np.uint8)   # sectors a tile, 1 to 14
    head = np.array([J["nx"], J["ny"], n, int(J["spacing"])], np.uint16)
    flash = b"WIO5" + head.tobytes() + bytes(eyes) + v.tobytes() + sector.tobytes() + (length[:, ::2] | length[:, 1::2] << 4).tobytes() \
        + np.column_stack([cell[keep], np.round([J["spots"][k][2] for k in keep])]).astype("<u2").tobytes() + grid.tobytes()
    open(os.path.join(out, "flash.bin"), "wb").write(flash)
    if out != D:
        json.dump(dict(J, room=os.path.abspath(D), spots=[J["spots"][k] for k in keep]), open(os.path.join(out, "spots.json"), "w"))
    r = {"spots": n, "farthest from a spot": round(float(reach), 1), "surfaces_per_column": round(float(np.mean(count)) / T, 2),
         "surfaces_per_tile_max": max(count), "colours": len(rgb), "psnr_db": round(10 * np.log10(255 ** 2 / err), 1),
         "sd_mb": round(pos * 512 / 1e6, 1), "flash_kb": round(len(flash) / 1024, 1),
         "tile_bytes_mean": round(float(sizes.mean())), "tile_bytes_max": int(sizes.max()),
         "kb_per_spot": round(pos * 512 / n / 1000, 1), "seconds": round(time.time() - t0, 1)}
    json.dump(r, open(os.path.join(out, "pack.json"), "w"))
    print(r)


if __name__ == "__main__":
    main()
