#!/usr/bin/env python3
"""Pack the free-roam panorama lattice into a GG-X data image.

Input: the lattice (tools/freeroam/lattice.py: lattice.json), its shaded
panoramas (pano-NNNNN.a.ids, 144 x 512 colour ids, column x looking along
x / 512 of a turn), the designed hardware palette and a palette pair solved
over them (tools/turntable/tt_palettes.py).

Output (OUT_DIR):
  fr_data.bin    raw data banks, to be placed at bank FR_DATA_BANK of the
                 GG-X image (ggx/build_rom.py --asset FR_DATA_BANK 0 ...)
  fr_data.h      layout constants and the CRAM for the ROM
  fr_pack.json   report

Data layout, all read through mapper slot 2 (0x8000) with 16-bit banks:

  node table    nx * ny little-endian words, row-major (y, then x): the
                node's record number, 0xFFFF where the camera may not stand.
                Starts at bank FR_TABLE_BANK.
  records       one per node, FR_REC_PER_BANK to a bank, FR_REC_BYTES each:
                64 panorama columns x (3 palette-bit bytes, bit r of the
                little-endian 24-bit value = row r uses palette 1; then 18
                tile refs, 3 bytes each, little-endian). Starts at
                FR_REC_BANK.
  tile store    every distinct tile once, row-coded as in the turntable
                (pack_turntable.encode_tile_rows), in 16 KB banks that each
                start with their own 256-row table; tiles start on even
                addresses. A tile ref is (bank - FR_STORE_BANK) << 13 |
                (address - 0x8000) >> 1. Starts at FR_STORE_BANK.

Usage: pack_freeroam.py DESIGN_JSON LOCK_JSON LATTICE_DIR PANO_DIR OUT_DIR
           [--data-bank 16] [--jobs 4]
"""
import argparse
import json
import os
import sys
from collections import Counter
from multiprocessing import Pool

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "turntable"))
import pack_turntable as pt  # noqa: E402

ROWS, PCOLS, W = 18, 64, 512
BANK = 16384
REC_BYTES = PCOLS * (3 + 3 * ROWS)          # 3648
REC_PER_BANK = BANK // REC_BYTES            # 4
TABLE_BYTES = 1024
STORE_ADDR = 0x8000

PAL = None


def init(design, lock):
    global PAL, LUT, HEROID
    PAL = pt.Palettes(design, lock)
    LUT = np.full((2, 256), -1, np.int16)
    canon = np.arange(256)
    for i, c in PAL.canon.items():
        canon[i] = c
    for p in range(2):
        for k, v in enumerate(PAL.lists[p]):
            LUT[p, v] = k
    PAL.canon_arr = canon.astype(np.uint8)


def node_cells(path):
    """One panorama -> (pal bits per column (64,), tiles (64, 18) of 32-byte
    planar tiles as bytes, nearest-colour cell count)."""
    ids = PAL.canon_arr[np.fromfile(path, np.uint8).reshape(144, W)]
    cells = ids.reshape(ROWS, 8, PCOLS, 8).transpose(2, 0, 1, 3).reshape(PCOLS, ROWS, 64)
    l0, l1 = LUT[0][cells], LUT[1][cells]
    f0, f1 = (l0 >= 0).all(2), (l1 >= 0).all(2)
    hero = (cells >= 16).any(2)
    # pack_turntable.Palettes.index_cell's choice, vectorised.
    p = np.where(hero, np.where(f0, 0, 1), np.where(f1, 1, 0))
    idx = np.where(p[..., None] == 0, l0, l1)
    odd = ~(f0 | f1)
    nearest = 0
    for c, r in zip(*np.nonzero(odd)):
        pp, ii = PAL.index_cell(cells[c, r].tolist())
        p[c, r] = pp
        idx[c, r] = ii
        nearest += 1
    idx = idx.astype(np.uint8).reshape(PCOLS, ROWS, 8, 8)
    # planar: per row y, planes 0..3, bit 7 = x 0
    planes = np.stack([(idx >> b) & 1 for b in range(4)], 3)      # c r y plane x
    tiles = np.packbits(planes, axis=-1)[..., 0]                    # c r y plane
    tiles = tiles.reshape(PCOLS, ROWS, 32)
    bits = (p.astype(np.uint32) << np.arange(ROWS, dtype=np.uint32)).sum(1)
    return bits, tiles, nearest


def pack_store(order):
    """Distinct tiles in order -> bank images and {tile: ref}."""
    banks, ref = [], {}
    lo, n = 0, len(order)
    while lo < n:
        cnt = Counter()
        hi = lo

        def size_of(k):
            tiles = order[lo:k]
            c = Counter(row for t in tiles for row in pt.tile_rows(t))
            index = {row: i for i, (row, _) in enumerate(c.most_common(256))}
            s = TABLE_BYTES
            for t in tiles:
                e = 1 + sum(1 if r in index else 4 for r in pt.tile_rows(t))
                s += e + (e & 1)
            return s
        step = 256
        while hi < n:
            k = min(n, hi + step)
            if size_of(k) <= BANK:
                hi = k
            elif step > 1:
                step //= 2
            else:
                break
        tiles = order[lo:hi]
        table, enc = pt.bank_layout(tiles)
        img = bytearray(b"\xff" * BANK)
        for k, row in enumerate(table):
            for pl in range(4):
                img[pl * 256 + k] = row[pl]
        a = TABLE_BYTES
        b = len(banks)
        for t, e in zip(tiles, enc):
            assert a + len(e) <= BANK
            ref[t] = (b << 13) | (a >> 1)
            img[a:a + len(e)] = e
            a += len(e) + (len(e) & 1)
        banks.append(bytes(img))
        lo = hi
        del cnt
    return banks, ref


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("lock")
    ap.add_argument("lattice")
    ap.add_argument("panos")
    ap.add_argument("out")
    ap.add_argument("--data-bank", type=int, default=16)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--start", type=float, nargs=3, default=(78.0, -14.0, 90.0),
                    metavar=("X", "Y", "DEG"), help="start position and heading")
    ap.add_argument("--walk", type=float, default=8.0, help="world units / s")
    ap.add_argument("--strafe", type=float, default=6.0, help="world units / s")
    ap.add_argument("--turn", type=float, default=2.0, help="steps / frame")
    ap.add_argument("--ramp", type=int, default=10, help="frames to full speed")
    a = ap.parse_args()
    lat = json.load(open(os.path.join(a.lattice, "lattice.json")))
    nnodes = lat["nodes"]
    init(a.design, a.lock)
    paths = [os.path.join(a.panos, "pano-%05d.a.ids" % i) for i in range(nnodes)]
    with Pool(a.jobs, initializer=init, initargs=(a.design, a.lock)) as pool:
        res = pool.map(node_cells, paths, chunksize=16)
    bits = np.stack([r[0] for r in res])                     # N x 64
    T = np.stack([r[1] for r in res])                         # N x 64 x 18 x 32
    V = np.ascontiguousarray(T).reshape(-1, 32).view("V32").ravel()
    uniq, first, inv = np.unique(V, return_index=True, return_inverse=True)
    rank = np.argsort(first)            # distinct tiles in order of first use
    order = [bytes(uniq[k]) for k in rank]
    store, ref = pack_store(order)
    assert len(store) <= 2048, "store exceeds the 11-bit bank field"
    ref_u = np.zeros(len(uniq), np.uint32)
    ref_u[rank] = [ref[t] for t in order]
    cref = ref_u[inv.ravel()].reshape(nnodes, PCOLS, ROWS)
    distinct = [len(np.unique(inv.ravel().reshape(nnodes, -1)[n])) for n in range(nnodes)]
    nx, ny = lat["nx"], lat["ny"]
    table = np.full(nx * ny, 0xFFFF, np.uint16)
    for y, row in enumerate(lat["grid"]):
        for x, v in enumerate(row):
            if v >= 0:
                table[y * nx + x] = v
    tbytes = table.astype("<u2").tobytes()
    tbanks = -(-len(tbytes) // BANK)
    rec = np.zeros((nnodes, PCOLS, 1 + ROWS, 3), np.uint8)
    for k in range(3):
        rec[:, :, 0, k] = (bits >> (8 * k)) & 255
        rec[:, :, 1:, k] = (cref >> (8 * k)) & 255
    rec = rec.reshape(nnodes, REC_BYTES)
    rec_banks = []
    for n0 in range(0, nnodes, REC_PER_BANK):
        b = rec[n0:n0 + REC_PER_BANK].tobytes()
        rec_banks.append(b + b"\xff" * (BANK - len(b)))
    table_bank = a.data_bank
    rec_bank = table_bank + tbanks
    store_bank = rec_bank + len(rec_banks)
    # The boot check reads a signature from a bank above 255 (and checks the
    # bank with the same low byte differs), so it sits at bank 256 at least.
    sig_bank = max(store_bank + len(store), 256)
    end_bank = sig_bank + 1
    assert end_bank <= 4096, "data exceeds 64 MiB"
    assert max(a.walk, a.strafe) / lat["spacing"] / 60 * 256 * 127 < 32768, \
        "walk speed too fast for the ROM's 16-bit motion"
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "fr_data.bin"), "wb") as f:
        f.write(tbytes + b"\xff" * (tbanks * BANK - len(tbytes)))
        for b in rec_banks:
            f.write(b)
        for b in store:
            f.write(b)
        f.write(b"\xff" * BANK * (sig_bank - store_bank - len(store)))
        sig = b"GGX1-FREEROAM-OK" + sig_bank.to_bytes(2, "little")
        f.write(sig + b"\xff" * (BANK - len(sig)))
    # Host check: every ref decodes to its tile.
    for t in order[:: max(1, len(order) // 5000)]:
        r = ref[t]
        assert pt.decode_tile(store[r >> 13], STORE_ADDR + ((r & 0x1FFF) << 1)) == t
    cram = PAL.cram()
    ox, oy = lat["origin"]
    sp = lat["spacing"]
    hdr = ["/* GENERATED by tools/freeroam/pack_freeroam.py -- do not edit. */",
           "#ifndef FR_DATA_H", "#define FR_DATA_H",
           "#define FR_NX %du" % nx, "#define FR_NY %du" % ny,
           "#define FR_NODES %du" % nnodes,
           "/* lattice: node (gx, gy) stands at world (%.3f + %.3f gx, %.3f + %.3f gy) */"
           % (ox, sp, oy, sp),
           "#define FR_SPACING_X1000 %du" % round(sp * 1000),
           "#define FR_DATA_BANK %du" % a.data_bank,
           "#define FR_TABLE_BANK %du" % table_bank,
           "#define FR_REC_BANK %du" % rec_bank,
           "#define FR_REC_PER_BANK %du" % REC_PER_BANK,
           "#define FR_REC_BYTES %du" % REC_BYTES,
           "#define FR_COL_BYTES %du" % (3 + 3 * ROWS),
           "#define FR_STORE_BANK %du" % store_bank,
           "#define FR_SIG_BANK %du" % sig_bank,
           "#define FR_END_BANK %du" % end_bank,
           "#define FR_CRAM {%s}" % ",".join("0x%04X" % w for w in cram),
           "#endif", ""]
    open(os.path.join(a.out, "fr_data.h"), "w").write("\n".join(hdr))
    # Motion: speeds in world units are turned into lattice units here, so
    # the speed on screen does not depend on the lattice spacing.
    import math
    sx, sy, deg = a.start
    gx, gy = (sx - ox) / sp, (sy - oy) / sp
    best = min(((x, y) for y, row in enumerate(lat["grid"]) for x, v in enumerate(row) if v >= 0),
               key=lambda q: (q[0] - gx) ** 2 + (q[1] - gy) ** 2)
    if (round(gx), round(gy)) != best:
        gx, gy = best
    fwd = round(a.walk / sp / 60 * 256)
    stf = round(a.strafe / sp / 60 * 256)
    trn = round(a.turn * 128)
    mot = ["/* GENERATED by tools/freeroam/pack_freeroam.py -- do not edit. */",
           "#ifndef FR_MOTION_H", "#define FR_MOTION_H",
           "/* speeds: lattice units / frame in 1/256 (walk %.2f, strafe %.2f world"
           " units / s at spacing %.3f); turn in 1/128 step / frame */" % (a.walk, a.strafe, sp),
           "#define FR_FWD %d" % fwd, "#define FR_FWD_ACC %d" % max(1, round(fwd / a.ramp)),
           "#define FR_STRAFE %d" % stf, "#define FR_STRAFE_ACC %d" % max(1, round(stf / a.ramp)),
           "#define FR_TURN %d" % trn, "#define FR_TURN_ACC %d" % max(1, round(trn / (a.ramp * 0.8))),
           "#define FR_START_X %dL" % round(gx * 65536), "#define FR_START_Y %dL" % round(gy * 65536),
           "#define FR_START_YAW %du" % (round(deg / 360 * 512) % 512 * 128),
           "/* sin, Q7, 512 steps a turn */",
           "static const int8_t fr_sin[512]={%s};" % ",".join(
               str(round(127 * math.sin(2 * math.pi * k / 512))) for k in range(512)),
           "#endif", ""]
    open(os.path.join(a.out, "fr_motion.h"), "w").write("\n".join(mot))
    rep = {"nodes": nnodes, "nx": nx, "ny": ny, "spacing": sp,
           "distinct_tiles": len(order),
           "distinct_per_panorama": {"mean": round(float(np.mean(distinct)), 1),
                                     "max": int(max(distinct))},
           "nearest_colour_cells": int(sum(r[2] for r in res)),
           "cells": int(nnodes * PCOLS * ROWS),
           "store_banks": len(store), "record_banks": len(rec_banks),
           "table_banks": tbanks,
           "banks": {"table": table_bank, "records": rec_bank, "store": store_bank,
                     "end": end_bank},
           "data_bytes": (end_bank - table_bank) * BANK,
           "image_used_mib": round(end_bank * BANK / 2 ** 20, 2)}
    json.dump(rep, open(os.path.join(a.out, "fr_pack.json"), "w"), indent=2)
    # Shown ids per node for the emulator check (what the ROM must display).
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
