#!/usr/bin/env python3
"""Enemies for the perspective free-roam ROM (main_fr_persp_gg.c, FR_ENEMY).

Takes a finished pack (pack_persp.py: fr_data.bin, fr_data.h, fr_motion.h)
and writes a new pack directory with the enemies' data appended after the
view data, plus fr_enemy.h. Nothing in the bake is redone.

Two sources of enemies:

  --doom SOURCE  a Doom map's monsters (doom_place.py): every monster of the
                 map on that skill (default E1M1, skill 3 "Hurt Me Plenty")
                 that has a walkable node of the bake at its spot, facing
                 its THINGS angle, ambush flag and all, with the sprites of
                 each type ripped from the same WAD (or its taken-out lumps,
                 see doom_wad.py) with Doom's offsets. An imp also brings its
                 fireball. Nothing from the WAD goes into the repository.
  --sheet PNG    one Zombie Sergeant from a magenta-keyed sheet (rotations
                 1-5 by rows, frames A-F), ahead of the player's start: the
                 first single-enemy build.

What it adds:

  depth      for every node, the distance to the first wall along 256
             horizontal directions (1 byte, 8 world units a count), at the
             eye and 24 units above it (the farther of the two, so a stair
             riser or a door lintel alone does not hide an enemy). The ROM
             hides each 8-pixel column of an enemy that stands behind a
             nearer wall, and uses the same table for line of sight.
  node xy    each node's grid x, y (the ROM projects the enemies from the
             spot on screen, so they stay put against the background).
  sprites    each type's frames in its eight rotations (the VDP cannot flip
             a sprite, so mirrored rotations are stored), each pre-scaled
             to a ladder of heights and cut into 8x16 hardware sprites. The
             VDP's sprite zoom doubles the top rungs for close range.
  palette    sprites draw from the second palette, which the scenery also
             uses. A few of its entries that the scenery uses least are
             merged into their nearest neighbour in the tile set, and take
             the enemies' own colours instead (all types share them).
  table      the enemies: type, start spot, heading, ambush, sound zone.

VRAM: the 384 scenery tiles fill 0x0000-0x2FFF; the two name tables use
rows 2-21 only. The sprite patterns (register 6 -> 0x2000) go in the rows
the screen never shows (0-1 and 22-27 of both tables), 0x3700-0x37FF and the
SAT's unused 64 bytes: 21 pairs of tiles. They are used as two sets of 10
(the runtime shows one set while the next frame uploads into the other, a few
pairs a blank), so a frame here is held to SPR_MAX = 10 sprites, shared by
all the enemies on screen.

Usage: pack_enemy.py PACK_IN PACK_OUT --bake BAKE_DIR --soup SOUP (--doom SRC | --sheet PNG)
"""
import argparse
import json
import math
import os
import re
import shutil
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BANK = 16384
# sprite pattern pairs (index of the top tile, sprite base 0x2000), in
# upload order; see the docstring
PAIRS = ([172 + 2 * i for i in range(10)] + [128, 130, 192, 194]
         + [236 + 2 * i for i in range(6)] + [250])
SPR_MAX = 10            # 8x16 sprites a frame: one of two sets of 10 pairs
EYE = 41.0              # Doom eye height over the floor
REF_H = 56.0            # the ladder's heights are those of 56 world units
LADDER = [6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40]
# ROM type kinds (main_fr_persp_gg.c's AI tables): Doom sprite, frames
# (walk A-D, attack E F (imp E-G), then pain and death: G, H-L; imp H, I-M)
KINDS = {"POSS": (0, "ABCDEFGHIJKL"), "SPOS": (1, "ABCDEFGHIJKL"), "TROO": (2, "ABCDEFGHIJKLM"), "BAL1": (3, "ABCDE")}
AMBUSH, PERCH = 1, 2


def defines(path):
    d = {}
    for m in re.finditer(r"#define (\w+) (-?\d+)[uL]*\b", open(path).read()):
        d[m.group(1)] = int(m.group(2))
    return d


def int_array(path, name):
    m = re.search(r"%s\[\d+\]=\{([^}]*)\}" % name, open(path).read())
    return np.array([int(v) for v in m.group(1).split(",")])


# --------------------------------------------------------------------------
# depth

def bake_depth(soup, nodes, device):
    import torch
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "meshbake"))
    import meshbake
    dev = torch.device(device if (device != "cuda" or torch.cuda.is_available()) else "cpu")
    P = torch.as_tensor(meshbake.read_soup(soup), dtype=torch.float32, device=dev)
    A, E1, E2 = P[:, 0], P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]
    nd = 256
    a = 2 * math.pi * (np.arange(nd) + 0.0) / nd
    # lattice forward (cos, sin) is world (cos, -sin)
    dirs = torch.as_tensor(np.stack([np.cos(a), -np.sin(a), np.zeros(nd)], 1), dtype=torch.float32, device=dev)
    out = np.zeros((len(nodes), nd), np.uint8)
    xyz = torch.as_tensor(nodes, dtype=torch.float32, device=dev)
    chunk = 64
    for c0 in range(0, len(nodes), chunk):
        best = None
        for dz in (0.0, 24.0):
            o = xyz[c0:c0 + chunk].clone()
            o[:, 2] += dz
            O = o[:, None, :].expand(-1, nd, -1).reshape(-1, 3)
            D = dirs[None].expand(len(o), -1, -1).reshape(-1, 3)
            t = torch.full((len(O),), 1e9, device=dev)
            for t0 in range(0, len(A), 256):
                e1, e2, aa = E1[t0:t0 + 256], E2[t0:t0 + 256], A[t0:t0 + 256]
                pv = torch.cross(D[:, None, :].expand(-1, len(e2), -1), e2[None].expand(len(D), -1, -1), dim=2)
                det = (e1[None] * pv).sum(2)
                ok = det.abs() > 1e-9
                inv = 1.0 / torch.where(ok, det, torch.ones_like(det))
                tv = O[:, None, :] - aa[None]
                u = (tv * pv).sum(2) * inv
                qv = torch.cross(tv, e1[None].expand(len(O), -1, -1), dim=2)
                v = (qv * D[:, None, :]).sum(2) * inv
                tt = (qv * e2[None]).sum(2) * inv
                good = ok & (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (tt > 1e-3)
                tt = torch.where(good, tt, torch.full_like(tt, 1e9))
                t = torch.minimum(t, tt.min(1).values)
            best = t if best is None else torch.maximum(best, t)
        out[c0:c0 + chunk] = (best / 8).clamp(0, 255).floor().to(torch.uint8).cpu().numpy().reshape(-1, nd)
        if c0 % (chunk * 40) == 0:
            print("depth: node %d / %d" % (c0, len(nodes)), flush=True)
    return out


# --------------------------------------------------------------------------
# sprites

def cut_sheet(path):
    """The sergeant sheet -> [rot 0..4][frame 0..5] (rgb uint8 HxWx3, mask
    HxW, anchor x, anchor y), the anchor under the feet."""
    im = np.array(Image.open(path).convert("RGB")).astype(int)
    m = np.abs(im - [255, 0, 255]).sum(2) > 0
    m[:, 345:] = False            # the credit text
    rows = m.any(1)
    bands, s = [], None
    for y, v in enumerate(list(rows) + [False]):
        if v and s is None:
            s = y
        if not v and s is not None:
            bands.append((s, y))
            s = None
    out = []
    for y0, y1 in bands[:5]:
        cols = m[y0:y1].any(0)
        g, s = [], None
        for x, v in enumerate(list(cols) + [False]):
            if v and s is None:
                s = x
            if not v and s is not None:
                g.append((s, x))
                s = None
        assert len(g) == 6, (y0, len(g))
        row = []
        for x0, x1 in g:
            sub = m[y0:y1, x0:x1]
            ys = np.where(sub.any(1))[0]
            a, b = y0 + ys[0], y0 + ys[-1] + 1
            mk = m[a:b, x0:x1]
            rgb = im[a:b, x0:x1].astype(np.uint8)
            h = b - a
            # anchor: under the feet, x at the middle of the legs (the lowest
            # quarter), so the gun swinging out does not move the body
            low = mk[int(h * 0.75):]
            xs = np.where(low)[1]
            ax = float(np.median(xs)) + 0.5
            row.append((rgb, mk, ax, float(h)))
        out.append(row)
    return out


def sheet_type(path):
    """-> rots[k 0..7][frame] for the sheet; 1 sheet px = 56/55 world units."""
    cut = cut_sheet(path)
    rots = []
    for k in range(8):
        r = k if k < 5 else 8 - k
        row = []
        for rgb, mk, ax, ay in cut[r]:
            if k >= 5:
                rgb, mk, ax = rgb[:, ::-1], mk[:, ::-1], mk.shape[1] - ax
            row.append((rgb, mk, ax, ay))
        rots.append(row)
    return {"name": "SPOS", "kind": 1, "nrot": 8, "frames": "ABCDEF", "rots": rots, "px_unit": 55.0 / 56.0,
            "bright": 0.85}


def doom_type(wad, prefix):
    """-> the type's frames from the WAD: rots[k][frame], Doom's offsets as
    the anchor (1 px = 1 world unit). A rotation-0 sprite (the fireball) has
    one rotation."""
    kind, letters = KINDS[prefix]
    fr = wad.frames(prefix, letters)
    assert fr, "no %s sprites in %s" % (prefix, wad.path)
    nrot = 1 if all(fr[(f, 1)][0] is fr[(f, 2)][0] for f in letters if (f, 2) in fr) else 8
    rots = []
    for k in range(nrot):
        row = []
        for f in letters:
            rgb, mk, left, top = fr[(f, k + 1)]
            row.append((rgb, mk, float(left), float(top)))
        rots.append(row)
    return {"name": prefix, "kind": kind, "nrot": nrot, "frames": letters, "rots": rots, "px_unit": 1.0,
            "bright": 1.0}


def scale_frame(rgb, mk, ax, ay, s):
    """Area-average to scale s about the anchor -> dict {(u, v): rgb} of the
    opaque target pixels; u, v from the anchor (v < 0 above the feet)."""
    h, w = mk.shape
    S = 8
    up_m = np.repeat(np.repeat(mk.astype(np.float64), S, 0), S, 1)
    up_c = np.repeat(np.repeat(rgb.astype(np.float64) * mk[..., None], S, 0), S, 1)
    im = np.zeros((up_m.shape[0] + 1, up_m.shape[1] + 1))
    ic = np.zeros((up_c.shape[0] + 1, up_c.shape[1] + 1, 3))
    im[1:, 1:] = up_m.cumsum(0).cumsum(1)
    ic[1:, 1:] = up_c.cumsum(0).cumsum(1)
    u0, u1 = math.floor(-ax * s), math.ceil((w - ax) * s)
    v0, v1 = math.floor(-ay * s), math.ceil((h - ay) * s)
    px = {}
    for v in range(v0, v1):
        sy0 = int(round((ay + v / s) * S)); sy1 = int(round((ay + (v + 1) / s) * S))
        sy0, sy1 = max(0, sy0), min(h * S, sy1)
        if sy1 <= sy0:
            continue
        for u in range(u0, u1):
            sx0 = int(round((ax + u / s) * S)); sx1 = int(round((ax + (u + 1) / s) * S))
            sx0, sx1 = max(0, sx0), min(w * S, sx1)
            if sx1 <= sx0:
                continue
            area = (sy1 - sy0) * (sx1 - sx0)
            cov = im[sy1, sx1] - im[sy0, sx1] - im[sy1, sx0] + im[sy0, sx0]
            if cov < 0.5 * area:
                continue
            c = ic[sy1, sx1] - ic[sy0, sx1] - ic[sy1, sx0] + ic[sy0, sx0]
            px[(u, v)] = c / cov
    return px


def fit_palette(pal1, free, pixels, iters=30):
    """pal1 (16, 3) in 0..15; the free entries move to fit the sprites'
    pixels (N, 3 in 0..15) with the rest held. -> new pal1."""
    pal = pal1.astype(float).copy()
    fixed = [i for i in range(1, 16) if i not in free]
    rng = np.random.default_rng(1)
    # start: the pixels worst served by the fixed colours
    d = ((pixels[:, None] - pal[fixed][None]) ** 2).sum(2).min(1)
    for i in free:
        k = rng.choice(len(pixels), p=d / d.sum()) if d.sum() > 0 else 0
        pal[i] = pixels[k]
        d = np.minimum(d, ((pixels - pal[i]) ** 2).sum(1))
    for _ in range(iters):
        idx = ((pixels[:, None] - pal[1:][None]) ** 2).sum(2).argmin(1) + 1
        for i in free:
            sel = pixels[idx == i]
            if len(sel):
                pal[i] = sel.mean(0)
    pal[free] = np.clip(np.round(pal[free]), 0, 15)
    return pal


def fit_error(pal, pixels):
    return float(np.sqrt(((pixels[:, None] - pal[1:][None]) ** 2).sum(2).min(1).mean()))


def encode_tile(rows):
    """8 rows of 8 colour indices -> 32 bytes, GG planar 4bpp."""
    out = bytearray()
    for r in rows:
        for p in range(4):
            b = 0
            for x in range(8):
                if (r[x] >> p) & 1:
                    b |= 0x80 >> x
            out.append(b)
    return bytes(out)


def pack_frame(px, pal):
    """{(u, v): rgb 0..15} -> (list of (dx, dy, 64 tile bytes))."""
    if not px:
        return []
    keys = np.array(list(px.keys()))
    cols = np.array(list(px.values()))
    idx = ((cols[:, None] - pal[1:][None]) ** 2 * [3, 4, 2]).sum(2).argmin(1) + 1
    img = {tuple(k): int(i) for k, i in zip(keys, idx)}
    umin, umax = keys[:, 0].min(), keys[:, 0].max()
    vmin, vmax = keys[:, 1].min(), keys[:, 1].max()
    sprites = []
    top = -16 * math.ceil(-vmin / 16) if vmin < 0 else 16 * (vmin // 16)
    for by in range(top, vmax + 1, 16):
        for bx in range(umin, umax + 1, 8):
            blk = [[img.get((bx + x, by + y), 0) for x in range(8)] for y in range(16)]
            if any(any(r) for r in blk):
                sprites.append((bx, by, encode_tile(blk[:8]) + encode_tile(blk[8:])))
    return sprites


def type_pixels(t):
    return np.concatenate([(rgb[mk] * t["bright"]) / 17.0 for row in t["rots"] for rgb, mk, _, _ in row])


def build_type(t, pal):
    """-> lods (heights), recs[lod][rot * nfr + frame] for a type."""
    lods, recs = [], []
    nfr = len(t["frames"])
    for H in LADDER:
        s = H / REF_H / t["px_unit"]
        lod = []
        ok = True
        for k in range(t["nrot"]):
            for f in range(nfr):
                rgb, mk, ax, ay = t["rots"][k][f]
                px = scale_frame(rgb, mk, ax, ay, s)
                px = {q: np.clip(c * t["bright"] / 17.0, 0, 15) for q, c in px.items()}
                spr = pack_frame(px, pal)
                if len(spr) > SPR_MAX:
                    ok = False
                lod.append(spr)
        if not ok:
            print("sprites %s: height %d needs over %d sprites a frame: ladder ends at %d"
                  % (t["name"], H, SPR_MAX, lods[-1]))
            break
        lods.append(H)
        recs.append(lod)
    return lods, recs


# ---- the player's shotgun (Doom's psprites), drawn at the bottom of the view
GUN_S = 0.4             # the GG view (160 x 144) of Doom's 320 x 200
GUN_PAT0 = 104          # sprite patterns 104-127: tiles 360-383, free with 360 scenery tiles
GUN_PUFF_PAIR = 250     # the enemy pairs' spare: the wall puff
GUN_BRIGHT = 1.6        # Doom's gun is near black metal: lifted to read on the GG


def gun_blocks(px, pal, u_lim=None):
    """{(u, v): rgb} -> [(u, v, 64 tile bytes)] 8x16 blocks of the image,
    rows from its bottom up (a gun's top row is the narrow one)."""
    keys = np.array(list(px.keys()))
    cols = np.clip(np.array(list(px.values())), 0, 15)
    idx = ((cols[:, None] - pal[1:][None]) ** 2 * [3, 4, 2]).sum(2).argmin(1) + 1
    img = {tuple(k): int(i) for k, i in zip(keys, idx)}
    u0, u1 = keys[:, 0].min(), keys[:, 0].max()
    if u_lim:
        u1 = min(u1, u0 + u_lim - 1)
    v0, v1 = keys[:, 1].min(), keys[:, 1].max()
    out = []
    vb = v1 + 1
    while vb > v0:
        for bu in range(u0, u1 + 1, 8):
            blk = [[img.get((bu + x, vb - 16 + y), 0) if bu + x <= u1 else 0 for x in range(8)] for y in range(16)]
            if any(any(r) for r in blk):
                out.append((int(bu), int(vb - 16), pe_tile(blk)))
        vb -= 16
    return out


def pe_tile(blk):
    return encode_tile(blk[:8]) + encode_tile(blk[8:])


def build_gun(wad, pal):
    """-> (pattern bytes, pieces {name: [(x, y, pattern)]}, puff tile, puff y):
    the shotgun SHTG A and its flash SHTF A at GUN_S, and both at half that
    for frames with the sprite zoom on (it doubles every sprite), and a wall
    puff (PUFF B). x, y: GG screen position of the sprite's top left."""
    def frame(pre, f):
        return wad.frames(pre, f)[(f, 1)]
    # a psprite's offsets put its anchor at Doom's (1, 32) of the 320 x 200
    # screen (no status bar): the GG's x 80 + (1 - 160) s, y 144 - (200 - 32) s
    pat = bytearray()
    pieces = {}
    for name, (pre, f, s, ulim) in (("gun", ("SHTG", "A", GUN_S, None)), ("flash", ("SHTF", "A", GUN_S, None)),
                                     ("hgun", ("SHTG", "A", GUN_S / 2, None)), ("hflash", ("SHTF", "A", GUN_S / 2, 8))):
        rgb, mk, l, t = frame(pre, f)
        px = scale_frame(rgb, mk, l, t, s)
        px = {q: c * GUN_BRIGHT / 17.0 for q, c in px.items()}
        z = GUN_S / s                                  # drawn at z x (the zoom)
        ax, ay = 80 + (1 - 160) * GUN_S, 144 - (200 - 32) * GUN_S
        lst = []
        for u, v, tt in gun_blocks(px, pal, ulim):
            lst.append((int(round(ax + u * z)), int(round(ay + v * z)), GUN_PAT0 + len(pat) // 32))
            pat += tt
        pieces[name] = lst
    assert len(pat) <= (128 - GUN_PAT0) * 32, "the gun needs %d patterns" % (len(pat) // 32)
    rgb, mk, l, t = frame("PUFF", "B")
    px = scale_frame(rgb, mk, l, t, 0.6)
    px = {(u + 3, v + 3): c / 17.0 for (u, v), c in px.items()}     # into the pair's top tile
    keys = np.array(list(px.keys()))
    cols = np.clip(np.array(list(px.values())), 0, 15)
    idx = ((cols[:, None] - pal[1:][None]) ** 2 * [3, 4, 2]).sum(2).argmin(1) + 1
    img = {tuple(k): int(i) for k, i in zip(keys, idx)}
    blk = [[img.get((x, y), 0) for x in range(8)] for y in range(16)]
    return bytes(pat), pieces, pe_tile(blk)


def gun_pixels(wad):
    out = []
    for pre, f in (("SHTG", "A"), ("SHTF", "A"), ("PUFF", "B")):
        rgb, mk, _, _ = wad.frames(pre, f)[(f, 1)]
        out.append(rgb[mk] * GUN_BRIGHT / 17.0)
    return np.concatenate(out)


def lod_select(lods):
    """wanted height in px (0..127) -> lod | zoom << 7 (0xFF: too small)."""
    t = []
    top = lods[-1]
    for h in range(128):
        if h < lods[0] - 2:
            t.append(0xFF)
            continue
        if h <= top:
            best = min(range(len(lods)), key=lambda i: abs(math.log(lods[i] / max(h, 1))))
            t.append(best)
        else:
            want = h / 2
            best = min(range(len(lods)), key=lambda i: abs(math.log(lods[i] / want)))
            t.append(best | 0x80)
    return t


# ---- enemies as background tiles (--tiles): no sprites at all
LADDER_T = [6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40]
DIS_END = 64            # px wanted: above the top rung the enemy dissolves, gone here
BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


def yphase(H):
    """the feet's view y of rung H on the view's own floor (eye 41): the ROM's vyf"""
    return int(round(72 + H * 41 / 56.9))


def tile_cells(img, yph):
    """{(u, v): colour} with the anchor at x 0 of a cell, the feet at y yph of
    one -> [(dx, dy, 32 colour bytes, 8 mask bytes)]: the 8x8 cells it touches"""
    cells = {}
    for (u, v), c in img.items():
        Y = yph + v
        k = (u >> 3, Y >> 3)
        cells.setdefault(k, [[0] * 8 for _ in range(8)])[Y & 7][u & 7] = c
    out = []
    for (dx, dy), rows in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        mask = bytes(sum(0x80 >> x for x in range(8) if r[x]) for r in rows)
        out.append((dx, dy, encode_tile(rows), mask))
    return out


def build_type_tiles(t, pal):
    """-> lods, recs[lod][rot * nfr + frame] of record bytes: cells n, the
    feet's y phase, n (dx, dy) pairs (cells from the anchor's), then n times
    32 colour bytes (planar, 0 where see-through) and 8 mask bytes"""
    lods, recs = [], []
    nfr = len(t["frames"])
    for H in LADDER_T:
        s = H / REF_H / t["px_unit"]
        yph = yphase(H) & 7
        lod = []
        for k in range(t["nrot"]):
            for f in range(nfr):
                rgb, mk, ax, ay = t["rots"][k][f]
                px = scale_frame(rgb, mk, ax, ay, s)
                img = {}
                if px:
                    keys = np.array(list(px.keys()))
                    cols = np.clip(np.array(list(px.values())) * t["bright"] / 17.0, 0, 15)
                    idx = ((cols[:, None] - pal[1:][None]) ** 2 * [3, 4, 2]).sum(2).argmin(1) + 1
                    img = {tuple(int(v) for v in q): int(i) for q, i in zip(keys, idx)}
                cells = tile_cells(img, yph)
                assert len(cells) < 256
                r = bytes([len(cells), yph]) + b"".join(bytes([dx & 255, dy & 255]) for dx, dy, _, _ in cells) \
                    + b"".join(c + m for _, _, c, m in cells)
                lod.append(r)
        lods.append(H)
        recs.append(lod)
    return lods, recs


def lod_select_tiles(lods):
    """wanted height px -> lod, | 0x80 above the top rung (dissolving), 0xFF none"""
    t = []
    for h in range(128):
        if h < lods[0] - 2 or h >= DIS_END:
            t.append(0xFF)
        elif h <= lods[-1]:
            t.append(min(range(len(lods)), key=lambda i: abs(math.log(lods[i] / max(h, 1)))))
        else:
            t.append((len(lods) - 1) | 0x80)
    return t


def dissolve_levels(top):
    """wanted height px -> how much is kept, 0..16 (16 whole)"""
    return [16 if h <= top else max(0, min(16, int(round(16 * (1 - (h - top) / (DIS_END - top))))))
            for h in range(128)]


# The far fade by distance. FOG_RANGE: units where a monster stops showing at
# all (a 56-unit monster is ~HK / units px tall: measured h * len in the ROM,
# ~24000 with len in 1/64 cell of ~12 units). FOG_FRAC: fractions of that range
# where it goes from nothing to A frame only at 25%, to A only whole, to both.
FOG_RANGE = 900.0
FOG_FRAC = (0.90, 0.75, 0.66)
HK = 4500.0


def fog_levels(rng=FOG_RANGE, frac=FOG_FRAC):
    """wanted height px -> 0 not drawn, 1 A frame only at half its pixels, 2 A only, 3 both frames"""
    out = []
    for h in range(128):
        d = HK / h if h else 1e9
        out.append(0 if d > frac[0] * rng else 1 if d > frac[1] * rng else 2 if d > frac[2] * rng else 3)
    return out


def dither_rows():
    """level L 0..16, row y & 3 -> the mask byte of the pixels kept"""
    return [sum(0x80 >> x for x in range(8) if BAYER[y & 3][x & 3] < L) for L in range(17) for y in range(8)]


def recolour_record(r, cmap):
    """a --tiles record with its colour bytes mapped through cmap (index -> index)"""
    n = r[0]
    out = bytearray(r[:2 + 2 * n])
    for k in range(n):
        o = 2 + 2 * n + 40 * k
        c = r[o:o + 32]
        rows = [[sum(((c[4 * y + p] >> (7 - x)) & 1) << p for p in range(4)) for x in range(8)] for y in range(8)]
        out += encode_tile([[cmap[v] for v in row] for row in rows]) + r[o + 32:o + 40]
    return bytes(out)


def scenery_variants(vocab, remap, pal0, pal1, free, n):
    """the scenery tiles as a blended cell needs them: second palette, no
    flips. Variant v = name word bits 9-11 (H flip, V flip, palette): bank v
    holds tile t at 32 t. A first-palette cell stays in the first palette: the
    enemy's record has a copy in those colours (FR_ENT_P0_OFF)."""
    out = bytearray()
    for v in range(8):
        hf, vf, p1 = v & 1, (v >> 1) & 1, (v >> 2) & 1
        bank = bytearray()
        for t in range(n):
            row = vocab[t]
            pix = np.array([remap[int(x)] if row[0] == 1 else int(x) for x in row[1:]]).reshape(8, 8)
            if not p1:
                pix = np.array([int(x) for x in row[1:]]).reshape(8, 8)   # the cell keeps the first palette
            if hf:
                pix = pix[:, ::-1]
            if vf:
                pix = pix[::-1]
            bank += encode_tile([list(r) for r in pix])
        out += bank + b"\xff" * (BANK - len(bank))
    return bytes(out)


def pick_free(pal1, vocab, bake, n, rng_seed=0):
    """The n second-palette entries whose loss costs the scenery least:
    screen pixels using the entry (a sample of the views) times the
    distance to the nearest entry kept. The two brightest are never taken:
    the white and the sun's colour (meshbake palette --sun), a few pixels of
    the views that the eye goes to first."""
    lum = pal1 @ np.array([0.299, 0.587, 0.114])
    protect = set(int(i) for i in np.argsort(-lum)[:2])
    use = np.zeros(16)
    w = np.ones(len(vocab))
    try:
        lay = np.load(os.path.join(bake, "layouts.npy"), mmap_mode="r")
        idx = np.random.default_rng(rng_seed).choice(len(lay), min(3000, len(lay)), replace=False)
        cnt = np.bincount((np.asarray(lay[np.sort(idx)]) & 0x1FF).ravel(), minlength=len(vocab))[:len(vocab)]
        w = cnt.astype(float)
    except (OSError, ValueError):
        pass
    for t, row in enumerate(vocab):
        if row[0] == 1:
            use += np.bincount(row[1:], minlength=16) * w[t]
    chosen = []
    for _ in range(n):
        best = None
        for i in range(1, 16):
            if i in chosen or i in protect:
                continue
            keep = [j for j in range(1, 16) if j not in chosen and j != i]
            cost = use[i] * min(((pal1[j] - pal1[i]) ** 2).sum() for j in keep) ** 0.5
            if best is None or cost < best[0]:
                best = (cost, i)
        chosen.append(best[1])
    frac = use[chosen].sum() / max(use[1:].sum(), 1)
    return sorted(chosen), frac


# --------------------------------------------------------------------------
# sound zones

def sound_zones(m, sectors, open_sectors):
    """Sectors joined by two-sided lines with an opening (a door shut in
    the WAD but opened in the bake counts as open; a sound-blocking line is
    a wall here) -> zone id per sector."""
    se = m["sectors"]
    par = list(range(len(se)))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a
    for L in m["lines"]:
        if L["left"] == 0xFFFF or L["right"] == 0xFFFF or (int(L["flags"]) & 0x40):
            continue
        a, b = int(m["sides"][L["right"]]["sector"]), int(m["sides"][L["left"]]["sector"])
        gap = min(int(se[a]["ceil"]), int(se[b]["ceil"])) - max(int(se[a]["floor"]), int(se[b]["floor"]))
        if gap > 0 or a in open_sectors or b in open_sectors:
            par[find(a)] = find(b)
    ids = {}
    return [ids.setdefault(find(s), len(ids)) if s is not None else 0 for s in sectors]


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pack_in")
    ap.add_argument("pack_out")
    ap.add_argument("--bake", required=True, help="bake dir: lattice.json, nodes.txt, palettes.json, vocab.npy")
    ap.add_argument("--soup", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--doom", help="Doom IWAD/PWAD, or a folder of its lumps (doom_wad.py)")
    src.add_argument("--sheet", help="one sergeant from this magenta-keyed sheet")
    ap.add_argument("--map", default="E1M1")
    ap.add_argument("--skill", type=int, default=3, help="Doom skill 1-5 (3: Hurt Me Plenty)")
    ap.add_argument("--open-doors", default="-1544,2496;-3008,4024;-3008,4640",
                    help="soup x,y of the doors the bake opened (sound passes them)")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--gun", choices=["auto", "on", "off"], default="auto",
                    help="the player's shotgun (--doom): auto when the bake has at most 360 tiles;"
                         " on draws it over the scenery's last 24 tiles (a test)")
    ap.add_argument("--free", default="auto:4",
                    help="second-palette entries given to the enemies: a list (5,8,15) or auto:N")
    ap.add_argument("--start-ahead", type=float, default=300, help="--sheet: world units ahead of the player")
    ap.add_argument("--png", help="top-down check picture (--doom)")
    ap.add_argument("--tiles", action="store_true",
                    help="enemies as background tiles built by the Z80, no sprites (the gun stays one, half size)")
    a = ap.parse_args()
    D = defines(os.path.join(a.pack_in, "fr_data.h"))
    M = defines(os.path.join(a.pack_in, "fr_motion.h"))
    lat = json.load(open(os.path.join(a.bake, "lattice.json")))
    nn = lat["nodes"]
    grid = np.array(lat["grid"])
    gyx = np.argwhere(grid >= 0)
    nxy = np.zeros((nn, 2), int)
    nxy[grid[gyx[:, 0], gyx[:, 1]]] = gyx[:, ::-1]
    nodes = np.loadtxt(os.path.join(a.bake, "nodes.txt"))[:, 1:4]
    assert len(nodes) == nn
    zq = int_array(os.path.join(a.pack_in, "fr_data.h"), "fr_zq")

    os.makedirs(a.pack_out, exist_ok=True)
    dpath = os.path.join(a.pack_out, "depth.npy")
    if os.path.exists(dpath):
        depth = np.load(dpath)
    else:
        depth = bake_depth(a.soup, nodes, a.device)
        np.save(dpath, depth)
    print("depth: median %.0f units, %.1f%% open past 2000" % (np.median(depth) * 8, 100 * (depth == 255).mean()))
    sp = lat["spacing"]

    # ---- the enemies and their types
    report = {}
    if a.doom:
        import doom_wad
        import doom_place
        wad = doom_wad.Wad(a.doom)
        m, _, _, placed, dropped = doom_place.place(a.doom, a.bake, a.map, a.skill)
        if a.png:
            doom_place.render(m, lat, nxy, placed, dropped, doom_wad.player_start(m), a.png)
        opened = []
        for xy in a.open_doors.split(";"):
            if xy:
                x, y = (float(v) for v in xy.split(","))
                opened.append(doom_place.sector_at(m, -x, -y))
        zones = sound_zones(m, [d["sector"] for d in placed], set(opened))
        prefixes = sorted({d["sprite"] for d in placed}, key=lambda p: KINDS[p][0])
        if "TROO" in prefixes:
            prefixes.append("BAL1")
        types = [doom_type(wad, p) for p in prefixes]
        tix = {t["name"]: i for i, t in enumerate(types)}
        ents = [{"type": tix[d["sprite"]], "gx": d["node_x"], "gy": d["node_y"], "yaw": d["yaw512"],
                 "flags": AMBUSH if d["ambush"] else 0, "zone": zones[i], "node": d["node"],
                 "doom": d} for i, d in enumerate(placed)]
        for e in ents:
            d = e["doom"]
            print("enemy: #%d %s doom (%d, %d) angle %d%s -> node %d (%d, %d), heading %d/512, zone %d"
                  % (d["index"], d["name"], d["x"], d["y"], d["angle"], " ambush" if d["ambush"] else "",
                     e["node"], e["gx"], e["gy"], e["yaw"], e["zone"]))
        for d in dropped:
            print("dropped: #%d %s doom (%d, %d): %s" % (d["index"], d["name"], d["x"], d["y"], d["why"]))
        report["placed"] = [{k: e["doom"][k] for k in ("index", "name", "x", "y", "angle", "ambush", "node", "snap")}
                            | {"zone": e["zone"]} for e in ents]
        report["dropped"] = [{k: d[k] for k in ("index", "name", "x", "y", "angle", "why")} for d in dropped]
    else:
        types = [sheet_type(a.sheet)]
        ents = []

    # ---- palette: the second palette's free entries go to the enemies
    pals = json.load(open(os.path.join(a.bake, "palettes.json")))
    cram = list(pals["cram"])
    pal1 = np.array([[c & 15, (c >> 4) & 15, (c >> 8) & 15] for c in cram[16:32]], float)
    vocab = np.load(os.path.join(a.bake, "vocab.npy"))
    ar = None
    if D.get("FR_AREAS", 0):
        # areas (tools/meshbake/areas.py): VRAM boots with the start area's
        # tiles and first palette; every area's second-palette tiles take the remap
        z = np.load(os.path.join(a.bake, "areas.npz"))
        ar = {k: z[k] for k in z.files}
        vocab = np.concatenate([ar["shared"], ar["own"][D["FR_AREA_START"]]])
        cram[:16] = [int(c) for c in ar["cram"][D["FR_AREA_START"]][:16]]
    if a.free.startswith("auto:"):
        free, frac = pick_free(pal1, vocab, a.bake, int(a.free[5:]))
    else:
        free = [int(x) for x in a.free.split(",")]
        frac = None
    keep = [i for i in range(1, 16) if i not in free]
    remap = list(range(16))
    for i in free:
        remap[i] = min(keep, key=lambda j: ((pal1[j] - pal1[i]) ** 2).sum())
    # each type weighs the same (the fireball's few bright pixels count as
    # much as a monster's many)
    rng = np.random.default_rng(0)
    srcs = [np.clip(type_pixels(t), 0, 15) for t in types]
    gun = bool(a.doom) and (a.gun == "on" or (a.gun == "auto" and D.get("FR_TILES", 384) <= 360))
    if gun:
        srcs.append(np.clip(gun_pixels(wad), 0, 15))     # the shotgun's colours count as a type's
    pixels = np.concatenate([px[rng.choice(len(px), 20000)] for px in srcs])
    pal = fit_palette(pal1, free, pixels)
    for i in free:
        cram[16 + i] = int(pal[i][0]) | int(pal[i][1]) << 4 | int(pal[i][2]) << 8
    err0 = fit_error(np.where(np.isin(np.arange(16), free)[:, None], 0, pal1), pixels)
    print("palette: entries %s -> %s (scenery remapped to %s%s); sprite colour error %.2f (%.2f with no entries"
          " of their own); colours %s" % (
              free, [tuple(int(v) for v in pal[i]) for i in free], [remap[i] for i in free],
              ", %.1f%% of the second palette's screen pixels" % (100 * frac) if frac is not None else "",
              fit_error(pal, pixels), err0, [tuple(int(v) for v in p) for p in pal[1:]]))
    report["palette"] = {"free": free, "scenery_remapped_to": [remap[i] for i in free],
                         "scenery_pixel_share": frac, "sprite_rms_error": fit_error(pal, pixels)}

    data = bytearray(open(os.path.join(a.pack_in, "fr_data.bin"), "rb").read())
    base = D["FR_DATA_BANK"]
    # tiles of the second palette: the free entries become their neighbours
    t0 = (D["FR_TILE_BANK"] - base) * BANK
    npal1 = 0
    for t, row in enumerate(vocab):
        if row[0] != 1:
            continue
        pix = [remap[int(v)] for v in row[1:]]
        if pix != list(row[1:]):
            data[t0 + 32 * t:t0 + 32 * t + 32] = encode_tile([pix[8 * y:8 * y + 8] for y in range(8)])
            npal1 += 1
    if ar is not None:
        for k, own in enumerate(ar["own"]):
            t1 = (D["FR_AREA_BANK"] + 1 + k - base) * BANK
            for t, row in enumerate(own):
                if row[0] != 1:
                    continue
                pix = [remap[int(v)] for v in row[1:]]
                if pix != list(row[1:]):
                    data[t1 + 32 * t:t1 + 32 * t + 32] = encode_tile([pix[8 * y:8 * y + 8] for y in range(8)])
                    npal1 += 1
    print("tiles: %d of the second palette's changed" % npal1)
    report["palette"]["tiles_changed"] = npal1

    # ---- sprites of every type
    built = []
    for t in types:
        lods, recs = build_type_tiles(t, pal) if a.tiles else build_type(t, pal)
        built.append((lods, recs))
        print("sprites %s: %d rotations x %d frames, ladder %s" % (t["name"], t["nrot"], len(t["frames"]), lods))

    # ---- banks after the pack's own
    b0 = D["FR_END_BANK"]
    assert len(data) == (b0 - base) * BANK, (len(data), b0, base)
    extra = bytearray()
    depth_bank = b0
    dbytes = depth.tobytes()
    extra += dbytes + b"\xff" * (-len(dbytes) % BANK)
    xy_bank = b0 + len(extra) // BANK
    xyb = b"".join(int(x).to_bytes(2, "little") + int(y).to_bytes(2, "little") for x, y in nxy)
    extra += xyb + b"\xff" * (-len(xyb) % BANK)
    # grid rows: (bank, index in the bank) of row y's first cell in the
    # pack's node table (8192 two-byte entries a bank), so the ROM finds a
    # node without a 32-bit multiply
    row_bank = b0 + len(extra) // BANK
    rowb = b"".join((y * lat["nx"] >> 13).to_bytes(2, "little") + (y * lat["nx"] & 0x1FFF).to_bytes(2, "little")
                    for y in range(lat["ny"]))
    extra += rowb + b"\xff" * (-len(rowb) % BANK)
    # each node's walkable neighbours: bit k for the cell in Doom's direction
    # k (east, north-east, ... in the lattice's frame), a step of at most 24
    # units up or down away (the ROM's P_Move checks this, not the table)
    nbr_bank = b0 + len(extra) // BANK
    dcell = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
    nbr = np.zeros(nn, np.uint8)
    H, Wd = grid.shape
    for k, (cx, cy) in enumerate(dcell):
        x2, y2 = nxy[:, 0] + cx, nxy[:, 1] + cy
        ok = (x2 >= 0) & (x2 < Wd) & (y2 >= 0) & (y2 < H)
        m = np.full(nn, -1)
        m[ok] = grid[y2[ok], x2[ok]]
        good = m >= 0
        good[good] &= np.abs(zq[m[good]].astype(int) - zq[good].astype(int)) <= 12
        nbr |= (good.astype(np.uint8) << k)
    nb = nbr.tobytes()
    extra += nb + b"\xff" * (-len(nb) % BANK)
    # each node's floor (fr_zq), banked: the fixed 32 KiB has no room for
    # its 11 KiB once the shotgun's code is in (fr_data.h's copy is dropped)
    zq_bank = b0 + len(extra) // BANK
    zb = bytes(int(v) for v in zq)
    extra += zb + b"\xff" * (-len(zb) % BANK)
    idx_bank = b0 + len(extra) // BANK
    ibytes = bytearray()
    rbanks, cur = [], bytearray()
    rbanks0, cur0 = [], bytearray()     # --tiles: the same records in the first palette's colours
    p0map = None
    if a.tiles:
        pal0 = np.array([[c & 15, (c >> 4) & 15, (c >> 8) & 15] for c in cram[:16]], float)
        p0map = [int(((pal0 - pal[i]) ** 2 * [3, 4, 2]).sum(1).argmin()) for i in range(16)]
    nrec = sum(len(l) * t["nrot"] * len(t["frames"]) for t, (l, _) in zip(types, built))
    nidx = (nrec * 4 + BANK - 1) // BANK
    rec_bank0 = idx_bank + nidx
    maxn = 0
    tbase = []
    for t, (lods, recs) in zip(types, built):
        tbase.append(len(ibytes) // 4)
        for lod in recs:
            for spr in lod:
                if a.tiles:
                    r = spr
                    maxn = max(maxn, r[0])
                else:
                    maxn = max(maxn, len(spr))
                    r = bytes([len(spr)]) + b"".join(bytes([dx & 255, dy & 255]) for dx, dy, _ in spr) \
                        + b"".join(tt for _, _, tt in spr)
                if len(cur) + len(r) > BANK:
                    rbanks.append(bytes(cur) + b"\xff" * (BANK - len(cur)))
                    cur = bytearray()
                    if a.tiles:
                        rbanks0.append(bytes(cur0) + b"\xff" * (BANK - len(cur0)))
                        cur0 = bytearray()
                bk = rec_bank0 + len(rbanks)
                ibytes += bytes((bk & 255, bk >> 8, (0x8000 + len(cur)) & 255, (0x8000 + len(cur)) >> 8))
                cur += r
                if a.tiles:
                    cur0 += recolour_record(r, p0map)
    if cur:
        rbanks.append(bytes(cur) + b"\xff" * (BANK - len(cur)))
        if a.tiles:
            rbanks0.append(bytes(cur0) + b"\xff" * (BANK - len(cur0)))
    extra += bytes(ibytes) + b"\xff" * (nidx * BANK - len(ibytes))
    n_rbanks = len(rbanks)
    for rb in rbanks + rbanks0:
        extra += rb
    scn_bank = None
    if a.tiles:
        assert ar is None, "--tiles: areas not supported yet"
        scn_bank = b0 + len(extra) // BANK
        extra += scenery_variants(vocab, remap, pal0, pal, free, D.get("FR_TILES", 384))
    end = b0 + len(extra) // BANK
    cart = json.load(open(os.path.join(a.pack_in, "fr_pack.json")))["cart_mib"]
    assert end <= cart * 2 ** 20 // BANK, "enemy data past the cart"
    open(os.path.join(a.pack_out, "fr_data.bin"), "wb").write(bytes(data) + bytes(extra))
    for f in ("fr_data.h", "fr_motion.h", "fr_pack.json"):
        shutil.copy(os.path.join(a.pack_in, f), os.path.join(a.pack_out, f))
    fdh = os.path.join(a.pack_out, "fr_data.h")
    txt = open(fdh).read()
    txt2 = re.sub(r"static const uint8_t fr_zq\[\d+\]=\{[^}]*\};",
                  "#define FR_ZQ_BANKED 1   /* fr_zq: in bank FR_ZQ_BANK (fr_enemy.h) */", txt)
    assert txt2 != txt, "no fr_zq in fr_data.h"
    open(fdh, "w").write(txt2)

    if a.sheet:
        # start: on the start node's line of sight, ahead, facing away
        sx, sy, syaw = M["FR_START_X"] / 65536, M["FR_START_Y"] / 65536, (M["FR_START_YAW"] >> 7) & 511
        ang = 2 * math.pi * syaw / 512
        best = None
        sn = grid[int(round(sy)), int(round(sx))]
        for k in range(nn):
            gx, gy = nxy[k]
            dx, dy = gx - sx, gy - sy
            dist = math.hypot(dx, dy) * sp
            if dist < 64:
                continue
            b = math.atan2(dy, dx)
            off = abs((b - ang + math.pi) % (2 * math.pi) - math.pi)
            if off > math.radians(30):
                continue
            dk = int(round(b / (2 * math.pi) * 256)) % 256
            if int(depth[sn, dk]) * 8 < dist:
                continue
            score = abs(dist - a.start_ahead) + 300 * off
            if best is None or score < best[0]:
                best = (score, k, gx, gy, dist)
        assert best, "no start spot for the enemy in view of the player's start"
        _, ek, egx, egy, edist = best
        print("enemy start: node %d (%d, %d), %.0f units ahead" % (ek, egx, egy, edist))
        ents = [{"type": 0, "gx": egx, "gy": egy, "yaw": syaw, "flags": 0, "zone": 0, "node": int(ek)}]
        report["start_node"] = int(ek)

    def arr(ctype, name, vals):
        return "static const %s %s[%d]={%s};" % (ctype, name, len(vals), ",".join(str(int(v)) for v in vals))

    # ---- the shotgun (only where 360 scenery tiles leave patterns 104-127)
    gun_h = []
    if gun:
        gpat, gp, gpuff = build_gun(wad, pal)
        print("gun: %d patterns; %s" % (len(gpat) // 32, {k: len(v) for k, v in gp.items()}))
        flat = lambda k: [v for e in gp[k] for v in e]
        gun_h = ["/* the player's shotgun: sprite patterns from FR_GUN_PAT (tiles past the"
                 " scenery's), each piece x, y (GG screen, top left), pattern */",
                 "#define FR_GUN 1",
                 "#define FR_GUN_PAT %du" % GUN_PAT0,
                 arr("uint8_t", "fr_gun_tiles", list(gpat)),
                 "#define FR_GUN_N %du" % len(gp["gun"]), arr("uint8_t", "fr_gun_spr", flat("gun")),
                 "#define FR_FLASH_N %du" % len(gp["flash"]), arr("uint8_t", "fr_flash_spr", flat("flash")),
                 "/* the same at half size, for frames with the sprite zoom on */",
                 "#define FR_HGUN_N %du" % len(gp["hgun"]), arr("uint8_t", "fr_hgun_spr", flat("hgun")),
                 "#define FR_HFLASH_N %du" % len(gp["hflash"]), arr("uint8_t", "fr_hflash_spr", flat("hflash")),
                 "/* the wall puff: one pair, the image in its top tile, centred at (3, 3) */",
                 "#define FR_PUFF_PAIR %du" % GUN_PUFF_PAIR, arr("uint8_t", "fr_puff_tile", list(gpuff))]
        report["gun"] = {k: len(v) for k, v in gp.items()}

    tiles_h = []
    if a.tiles:
        # slots: the sprite pairs' tiles (not the puff's), and the full-size
        # gun's patterns 104-121 (the gun is drawn half size, zoomed)
        slots = [256 + p + k for p in PAIRS if p != GUN_PUFF_PAIR for k in (0, 1)]
        if gun:
            slots += [256 + GUN_PAT0 + k for k in range(18)]
        tiles_h = ["/* enemies as background tiles (pack_enemy.py --tiles): records are cells n, feet y phase,",
                   " n (dx, dy), n x (32 colour + 8 mask bytes); the scenery as a blend needs it: bank",
                   " FR_ENT_SCN_BANK + (name word >> 9 & 7), tile t at 32 t */",
                   "#define FR_EN_TILES 1",
                   "#define FR_ENT_SCN_BANK %du" % scn_bank,
                   "/* a record's copy in the first palette's colours: its bank + this */",
                   "#define FR_ENT_P0_OFF %du" % n_rbanks,
                   "#define FR_ENT_NSLOT %du" % len(slots),
                   arr("uint16_t", "fr_ent_slot", slots),
                   "/* wanted height px -> kept 0..16 (dissolve) */",
                   arr("uint8_t", "fr_en_dis", dissolve_levels(LADDER_T[-1])),
                   "/* wanted height px -> far fade: 0 none, 1 A frame only at half, 2 A only, 3 both */",
                   arr("uint8_t", "fr_en_fog", fog_levels()),
                   "/* level * 8 + row -> mask of the pixels kept */",
                   arr("uint8_t", "fr_ent_dith", dither_rows())]
        report["tiles"] = {"slots": len(slots), "scenery_bank": scn_bank}

    # ---- fr_enemy.h
    ball = next((i for i, t in enumerate(types) if t["name"] == "BAL1"), 255)
    nball = min(2, sum(1 for e in ents if types[e["type"]]["name"] == "TROO"))   # fireballs in flight at once
    lsel = [v for (lods, _) in built for v in (lod_select_tiles(lods) if a.tiles else lod_select(lods))]
    # atan of each view column's centre, 1/512 of a turn (focal 80, 160 px)
    atan = [round(math.atan(((x + 0.5) - 80) / 80) / (2 * math.pi) * 512) for x in range(160)]

    nz = max([e["zone"] for e in ents] + [0]) + 1
    h = ["/* GENERATED by tools/freeroam/pack_enemy.py -- do not edit. */",
         "#ifndef FR_ENEMY_H", "#define FR_ENEMY_H",
         "/* depth: node n, direction d (1/256 turn): bank FR_EN_DEPTH_BANK + n/64, byte"
         " (n%64)*256 + d, 8 world units a count */",
         "#define FR_EN_DEPTH_BANK %du" % depth_bank,
         "/* node grid x, y: bank FR_EN_XY_BANK + n/4096, 4 bytes at (n%4096)*4 */",
         "#define FR_EN_XY_BANK %du" % xy_bank,
         "/* each node's floor, 2 units a count (fr_zq): bank FR_ZQ_BANK + n/16384 */",
         "#define FR_ZQ_BANK %du" % zq_bank,
         "/* grid row y: bank FR_EN_ROW_BANK + y/4096, 4 bytes at (y%4096)*4: node table bank, index */",
         "#define FR_EN_ROW_BANK %du" % row_bank,
         "/* node n's walkable neighbours (bit k: Doom direction k): bank FR_EN_NBR_BANK + n/16384 */",
         "#define FR_EN_NBR_BANK %du" % nbr_bank,
         "/* frame records: index r = fr_en_tbase[type] + (lod * nrot + rotation) * nfr + frame"
         " -> bank lo hi, address lo hi at bank FR_EN_IDX_BANK + r/4096 */",
         "#define FR_EN_IDX_BANK %du" % idx_bank,
         "#define FR_EN_SPR_MAX %du" % maxn,
         "#define FR_EN_END_BANK %du" % end,
         "/* types: %s */" % ", ".join("%d %s" % (i, t["name"]) for i, t in enumerate(types)),
         "#define FR_EN_TYPES %du" % len(types),
         arr("uint16_t", "fr_en_tbase", tbase),
         "/* Doom kind (the AI tables): 0 zombieman, 1 shotgun sergeant, 2 imp, 3 imp fireball */",
         arr("uint8_t", "fr_en_tkind", [t["kind"] for t in types]),
         arr("uint8_t", "fr_en_tnrot", [t["nrot"] for t in types]),
         arr("uint8_t", "fr_en_tnfr", [len(t["frames"]) for t in types]),
         arr("uint8_t", "fr_en_tlods", [len(l) for l, _ in built]),
         "#define FR_EN_BALL_TYPE %du" % ball,
         "/* the enemies, then FR_EN_BALLS fireball slots */",
         "#define FR_EN_N %du" % len(ents),
         "#define FR_EN_BALLS %du" % nball,
         "#define FR_EN_ZONES %du" % nz,
         arr("uint8_t", "fr_en_type", [e["type"] for e in ents]),
         "/* start: 1/64 cell */",
         arr("int16_t", "fr_en_x0", [e["gx"] * 64 for e in ents]),
         arr("int16_t", "fr_en_y0", [e["gy"] * 64 for e in ents]),
         "/* heading 1/512 turn (lattice: 180 - Doom angle) */",
         arr("uint16_t", "fr_en_yaw0", [e["yaw"] for e in ents]),
         "/* 1 ambush (Doom's deaf flag) */",
         arr("uint8_t", "fr_en_flags0", [e["flags"] for e in ents]),
         "/* sound zone (sectors joined by open two-sided lines) */",
         arr("uint8_t", "fr_en_zone", [e["zone"] for e in ents]),
         "/* sprite pattern pairs (top tile, sprite base 0x2000) */",
         arr("uint8_t", "fr_en_pair", PAIRS),
         "/* type t, wanted height in px h -> [t * 128 + h]: lod | zoom << 7, 0xFF too small */",
         arr("uint8_t", "fr_en_lodsel", lsel),
         "/* view column -> angle off the view's heading, 1/512 turn */",
         arr("int8_t", "fr_en_atan", atan),
         "/* its inverse: angle off the heading a (1/512 turn, -96..96) -> view x,"
         " [a + FR_EN_TANX_HALF] (the turn update of a projection) */",
         "#define FR_EN_TANX_HALF 96",
         arr("int16_t", "fr_en_tanx", [round(80 * math.tan(a / 512 * 2 * math.pi) + 79.5) for a in range(-96, 97)]),
         "/* type t's top rung, px (it is drawn at most twice that, zoomed) */",
         arr("uint8_t", "fr_en_ttop", [l[-1] for l, _ in built]),
         "/* forward distance f in 1/16 cell -> height px (56 units at focal 80) */",
         arr("uint16_t", "fr_en_ht", [min(65535, round(80 * REF_H / (f * sp / 16))) if f else 65535 for f in range(128)]),
         "/* quarter squares: a b = q[|a + b|] - q[|a - b|] for |a| + |b| < 512 */",
         arr("uint16_t", "fr_en_qsq", [i * i // 4 for i in range(512)]),
         "#define FR_EN_CRAM {%s}" % ",".join("0x%04X" % c for c in cram)] + gun_h + tiles_h + ["#endif", ""]
    open(os.path.join(a.pack_out, "fr_enemy.h"), "w").write("\n".join(h))
    report.update({"types": [{"name": t["name"], "lods": l, "nrot": t["nrot"], "frames": t["frames"]}
                             for t, (l, _) in zip(types, built)],
                   "max_sprites": maxn, "records": nrec,
                   "banks": {"depth": depth_bank, "xy": xy_bank, "index": idx_bank, "records": len(rbanks), "end": end}})
    json.dump(report, open(os.path.join(a.pack_out, "fr_enemy.json"), "w"), indent=2)
    print(json.dumps({k: report[k] for k in ("max_sprites", "records", "banks")}))
    # a preview of each type's top rung, all rotations x frames
    for t, (lods, recs) in zip(types, built if not a.tiles else []):
        nfr = len(t["frames"])
        prev = Image.new("RGB", (nfr * 64, t["nrot"] * 72), (255, 0, 255))
        for k in range(t["nrot"]):
            for f in range(nfr):
                for dx, dy, tt in recs[-1][k * nfr + f]:
                    for half in range(2):
                        tb = tt[32 * half:32 * half + 32]
                        for y in range(8):
                            for x in range(8):
                                c = sum(((tb[4 * y + p] >> (7 - x)) & 1) << p for p in range(4))
                                if c:
                                    col = tuple(int(v * 17) for v in pal[c])
                                    prev.putpixel((f * 64 + 32 + dx + x, k * 72 + 56 + dy + 8 * half + y), col)
        prev = prev.resize((prev.width * 3, prev.height * 3), Image.NEAREST)
        prev.save(os.path.join(a.pack_out, "enemy_preview_%s.png" % t["name"]))


if __name__ == "__main__":
    main()
