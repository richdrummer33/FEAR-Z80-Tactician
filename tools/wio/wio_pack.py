"""Turn the baked panoramas into the Wio's two storage images.

    python wio_pack.py ROOM_DIR      (what wio_bake.py wrote)

ROOM_DIR/sd.bin     every panorama as 32 LZ4 tiles, each starting on a 512-byte sector
ROOM_DIR/flash.bin  the index the player keeps in external flash: palette, sizes, spot grid
Derived from the Doom WAD: build output only, never committed.
"""
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import cv2
import lz4.block
import numpy as np

T, H, W = 32, 240, 1024
D = sys.argv[1] if len(sys.argv) > 1 else "."
LUT = None


def init(path, lut):
    global P, LUT
    P, LUT = np.load(path, mmap_mode="r"), lut


def index(img):
    p = (img >> 2).astype(np.int32)                    # 6 bits a channel into the nearest-colour table
    return LUT[(p[..., 0] << 12) | (p[..., 1] << 6) | p[..., 2]]


def spot(k):
    t = index(P[k]).T.reshape(W // T, T * H)
    return [lz4.block.compress(a.tobytes(), mode="high_compression", compression=12, store_size=False) for a in t]


def main():
    t0 = time.time()
    path = os.path.join(D, "pano.npy")
    P = np.load(path, mmap_mode="r")
    J = json.load(open(os.path.join(D, "spots.json")))
    n = len(P)
    assert n == len(J["spots"]), "partial bake"
    rng = np.random.default_rng(0)
    s = np.concatenate([P[k].reshape(-1, 3)[rng.integers(0, W * H, 1500)] for k in range(0, n, max(1, n // 200))])
    cv2.setRNGSeed(1)
    _, _, pal = cv2.kmeans(s.astype(np.float32), 256, None, (3, 20, 1), 1, cv2.KMEANS_PP_CENTERS)
    # the LCD shows 5-6-5 bits: round first, so colours are matched to what is really shown
    q = np.array([31, 63, 31])
    c565 = np.unique(np.round(pal / 255 * q).astype(int), axis=0)
    c565 = c565[np.argsort(c565 / q @ [0.3, 0.6, 0.1])]
    rgb = c565 / q * 255
    g = (np.arange(64) * 4 + 1.5).astype(np.float32)
    cube = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)
    from scipy.spatial import cKDTree
    lut = cKDTree(rgb).query(cube, workers=8)[1].astype(np.uint8)
    init(path, lut)
    err = np.mean([np.mean((rgb[index(P[k])] - P[k]) ** 2) for k in range(0, n, 100)])
    sizes, sector, pos = np.zeros((n, W // T), np.uint16), np.zeros(n, np.uint32), 0
    with open(os.path.join(D, "sd.bin"), "wb") as f, \
            ProcessPoolExecutor(8, initializer=init, initargs=(path, lut)) as ex:
        for k, tiles in enumerate(ex.map(spot, range(n), chunksize=16)):
            sector[k] = pos
            for i, b in enumerate(tiles):
                assert len(b) <= 16 * 512
                sizes[k, i] = len(b)
                f.write(b + bytes(-len(b) % 512))
                pos += (len(b) + 511) // 512
    v = (c565[:, 0] << 11) | (c565[:, 1] << 5) | c565[:, 2]
    pal16 = np.zeros(256, np.uint16)
    pal16[:len(v)] = v
    grid = np.array(J["grid"], np.int16)
    head = np.array([J["nx"], J["ny"], n, int(J["spacing"])], np.uint16)
    flash = b"WIO1" + head.tobytes() + pal16.byteswap().tobytes() + sector.tobytes() + sizes.tobytes() + grid.tobytes()
    open(os.path.join(D, "flash.bin"), "wb").write(flash)
    r = {"spots": n, "colours": len(v), "psnr_db": round(10 * np.log10(255 ** 2 / err), 1),
         "sd_mb": round(pos * 512 / 1e6, 1), "flash_kb": round(len(flash) / 1024, 1),
         "tile_bytes_mean": round(float(sizes.mean())), "tile_bytes_max": int(sizes.max()),
         "kb_per_spot": round(pos * 512 / n / 1000, 1), "seconds": round(time.time() - t0, 1)}
    json.dump(r, open(os.path.join(D, "pack.json"), "w"))
    print(r)


if __name__ == "__main__":
    main()
