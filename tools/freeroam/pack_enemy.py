#!/usr/bin/env python3
"""One enemy for the perspective free-roam ROM (main_fr_persp_gg.c, FR_ENEMY).

Takes a finished pack (pack_persp.py: fr_data.bin, fr_data.h, fr_motion.h)
and writes a new pack directory with the enemy's data appended after the
view data, plus fr_enemy.h. Nothing in the bake is redone.

What it adds:

  depth      for every node, the distance to the first wall along 256
             horizontal directions (1 byte, 8 world units a count), at the
             eye and 24 units above it (the farther of the two, so a stair
             riser or a door lintel alone does not hide the enemy). The ROM
             hides each 8-pixel column of the enemy that stands behind a
             nearer wall, and uses the same table for line of sight.
  node xy    each node's grid x, y (the ROM projects the enemy from the
             spot on screen, so it stays put against the background).
  sprites    the sheet (magenta = transparent) cut into its rotations 1-5
             and frames A-F (walk A-D, aim E, fire F), rotations 6-8 the
             mirror of 4-2 (the VDP cannot flip a sprite), each pre-scaled
             to a ladder of heights and cut into 8x16 hardware sprites.
             The VDP's sprite zoom doubles the top rungs for close range.
  palette    sprites draw from the second palette, which the scenery also
             uses. A few of its entries that the scenery barely uses are
             merged into their nearest neighbour in the tile set, and take
             the enemy's own colours instead.

VRAM: the 384 scenery tiles fill 0x0000-0x2FFF; the two name tables use
rows 2-21 only. The sprite patterns (register 6 -> 0x2000) go in the rows
the screen never shows (0-1 and 22-27 of both tables), 0x3700-0x37FF and the
SAT's unused 64 bytes: 21 pairs of tiles. They are used as two sets of 10
(the runtime shows one set while the next frame uploads into the other, a few
pairs a blank), so a frame here is held to SPR_MAX = 10 sprites.

Usage: pack_enemy.py PACK_IN PACK_OUT --bake BAKE_DIR --soup SOUP --sheet PNG
"""
import argparse
import json
import math
import os
import re
import shutil

import numpy as np
from PIL import Image

BANK = 16384
# sprite pattern pairs (index of the top tile, sprite base 0x2000), in
# upload order; see the docstring
PAIRS = ([172 + 2 * i for i in range(10)] + [128, 130, 192, 194]
         + [236 + 2 * i for i in range(6)] + [250])
SPR_MAX = 10            # 8x16 sprites a frame: one of two sets of 10 pairs
FRAMES = 6              # A B C D (walk) E (aim) F (fire)
EYE = 41.0              # Doom eye height over the floor
EN_H = 56.0             # the sergeant's height, world units
REF_PX = 55.0           # its standing frame's height on the sheet
LADDER = [6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40]


def defines(path):
    d = {}
    for m in re.finditer(r"#define (\w+) (-?\d+)[uL]*\b", open(path).read()):
        d[m.group(1)] = int(m.group(2))
    return d


# --------------------------------------------------------------------------
# depth

def bake_depth(soup, nodes, device):
    import torch
    import sys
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
    """-> [rot 0..4][frame 0..5] (rgb uint8 HxWx3, mask HxW, anchor x, anchor y)."""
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
        assert len(g) == FRAMES, (y0, len(g))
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
    v0 = math.floor(-ay * s)
    px = {}
    for v in range(v0, 0):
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


def gg(c):
    return np.clip(np.round(np.asarray(c, float) / 17.0), 0, 15)


def fit_palette(pal1, free, pixels, iters=30):
    """pal1 (16, 3) in 0..15; the free entries move to fit the sprite's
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
    vmin = keys[:, 1].min()
    sprites = []
    top = -16 * math.ceil(-vmin / 16)
    for by in range(top, 0, 16):
        for bx in range(umin, umax + 1, 8):
            blk = [[img.get((bx + x, by + y), 0) for x in range(8)] for y in range(16)]
            if any(any(r) for r in blk):
                sprites.append((bx, by, encode_tile(blk[:8]) + encode_tile(blk[8:])))
    return sprites


def build_sprites(sheet, pal1, free, bright):
    cut = cut_sheet(sheet)
    # rotations 1..8 (index 0..7): 0-4 the rows, 5-7 rows 3, 2, 1 mirrored
    rots = []
    for k in range(8):
        r = k if k < 5 else 8 - k
        row = []
        for rgb, mk, ax, ay in cut[r]:
            if k >= 5:
                rgb, mk, ax = rgb[:, ::-1], mk[:, ::-1], mk.shape[1] - ax
            row.append((rgb, mk, ax, ay))
        rots.append(row)
    pixels = np.concatenate([(rgb[mk] * bright) / 17.0 for row in cut for rgb, mk, _, _ in row])
    pixels = np.clip(pixels, 0, 15)
    pal = fit_palette(pal1, free, pixels[::3])
    lods, recs = [], []
    for H in LADDER:
        s = H / REF_PX
        lod = []
        ok = True
        for k in range(8):
            for f in range(FRAMES):
                rgb, mk, ax, ay = rots[k][f]
                px = scale_frame(rgb, mk, ax, ay, s)
                px = {q: np.clip(c * bright / 17.0, 0, 15) for q, c in px.items()}
                spr = pack_frame(px, pal)
                if len(spr) > SPR_MAX:
                    ok = False
                lod.append(spr)
        if not ok:
            print("sprites: height %d needs over %d sprites a frame: ladder ends at %d" % (H, SPR_MAX, lods[-1]))
            break
        lods.append(H)
        recs.append(lod)
    return lods, recs, pal


def lod_select(lods):
    """desired height in px (0..127) -> lod | zoom << 7 (0xFF: too small)."""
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


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pack_in")
    ap.add_argument("pack_out")
    ap.add_argument("--bake", required=True, help="bake dir: lattice.json, nodes.txt, palettes.json, vocab.npy")
    ap.add_argument("--soup", required=True)
    ap.add_argument("--sheet", required=True)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--free", default="5,8,15", help="second-palette entries given to the enemy")
    ap.add_argument("--bright", type=float, default=0.85, help="sprite brightness against the sheet")
    ap.add_argument("--start-ahead", type=float, default=300, help="enemy start: world units ahead of the player")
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

    os.makedirs(a.pack_out, exist_ok=True)
    dpath = os.path.join(a.pack_out, "depth.npy")
    if os.path.exists(dpath):
        depth = np.load(dpath)
    else:
        depth = bake_depth(a.soup, nodes, a.device)
        np.save(dpath, depth)
    print("depth: median %.0f units, %.1f%% open past 2000" % (np.median(depth) * 8, 100 * (depth == 255).mean()))

    # palette: the second palette's free entries go to the enemy
    pals = json.load(open(os.path.join(a.bake, "palettes.json")))
    cram = list(pals["cram"])
    pal1 = np.array([[c & 15, (c >> 4) & 15, (c >> 8) & 15] for c in cram[16:32]], float)
    free = [int(x) for x in a.free.split(",")]
    vocab = np.load(os.path.join(a.bake, "vocab.npy"))
    keep = [i for i in range(1, 16) if i not in free]
    remap = list(range(16))
    for i in free:
        remap[i] = min(keep, key=lambda j: ((pal1[j] - pal1[i]) ** 2).sum())
    lods, recs, pal = build_sprites(a.sheet, pal1, free, a.bright)
    for i in free:
        cram[16 + i] = int(pal[i][0]) | int(pal[i][1]) << 4 | int(pal[i][2]) << 8
    print("palette: entries %s -> %s (scenery remapped to %s); colours %s" % (
        free, [tuple(int(v) for v in pal[i]) for i in free], [remap[i] for i in free],
        [tuple(int(v) for v in p) for p in pal[1:]]))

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
    print("tiles: %d of the second palette's changed" % npal1)

    # banks after the pack's own
    b0 = D["FR_END_BANK"]
    assert len(data) == (b0 - base) * BANK, (len(data), b0, base)
    extra = bytearray()
    depth_bank = b0
    dbytes = depth.tobytes()
    extra += dbytes + b"\xff" * (-len(dbytes) % BANK)
    xy_bank = b0 + len(extra) // BANK
    xyb = b"".join(int(x).to_bytes(2, "little") + int(y).to_bytes(2, "little") for x, y in nxy)
    extra += xyb + b"\xff" * (-len(xyb) % BANK)
    idx_bank = b0 + len(extra) // BANK
    nrec = len(lods) * 8 * FRAMES
    ibytes = bytearray()
    rbanks, cur = [], bytearray()
    rec_bank0 = idx_bank + 1
    assert nrec * 4 <= BANK
    maxn = 0
    for lod in recs:
        for spr in lod:
            maxn = max(maxn, len(spr))
            r = bytes([len(spr)]) + b"".join(bytes([dx & 255, dy & 255]) for dx, dy, _ in spr) \
                + b"".join(t for _, _, t in spr)
            if len(cur) + len(r) > BANK:
                rbanks.append(bytes(cur) + b"\xff" * (BANK - len(cur)))
                cur = bytearray()
            bk = rec_bank0 + len(rbanks)
            ibytes += bytes((bk & 255, bk >> 8, (0x8000 + len(cur)) & 255, (0x8000 + len(cur)) >> 8))
            cur += r
    if cur:
        rbanks.append(bytes(cur) + b"\xff" * (BANK - len(cur)))
    extra += bytes(ibytes) + b"\xff" * (BANK - len(ibytes))
    for rb in rbanks:
        extra += rb
    end = b0 + len(extra) // BANK
    cart = json.load(open(os.path.join(a.pack_in, "fr_pack.json")))["cart_mib"]
    assert end <= cart * 2 ** 20 // BANK, "enemy data past the cart"
    open(os.path.join(a.pack_out, "fr_data.bin"), "wb").write(bytes(data) + bytes(extra))
    for f in ("fr_data.h", "fr_motion.h", "fr_pack.json"):
        shutil.copy(os.path.join(a.pack_in, f), os.path.join(a.pack_out, f))

    # start: on the start node's line of sight, ahead, facing away
    sx, sy, syaw = M["FR_START_X"] / 65536, M["FR_START_Y"] / 65536, (M["FR_START_YAW"] >> 7) & 511
    sp = lat["spacing"]
    ang = 2 * math.pi * syaw / 512
    best = None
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
        sn = grid[int(round(sy)), int(round(sx))]
        dk = int(round(b / (2 * math.pi) * 256)) % 256
        if int(depth[sn, dk]) * 8 < dist:
            continue
        score = abs(dist - a.start_ahead) + 300 * off
        if best is None or score < best[0]:
            best = (score, k, gx, gy, dist)
    assert best, "no start spot for the enemy in view of the player's start"
    _, ek, egx, egy, edist = best
    print("enemy start: node %d (%d, %d), %.0f units ahead" % (ek, egx, egy, edist))

    lsel = lod_select(lods)
    # atan of each view column's centre, 1/512 of a turn (focal 80, 160 px)
    atan = [round(math.atan(((x + 0.5) - 80) / 80) / (2 * math.pi) * 512) for x in range(160)]
    h = ["/* GENERATED by tools/freeroam/pack_enemy.py -- do not edit. */",
         "#ifndef FR_ENEMY_H", "#define FR_ENEMY_H",
         "/* depth: node n, direction d (1/256 turn): bank FR_EN_DEPTH_BANK + n/64, byte"
         " (n%64)*256 + d, 8 world units a count */",
         "#define FR_EN_DEPTH_BANK %du" % depth_bank,
         "/* node grid x, y: bank FR_EN_XY_BANK + n/4096, 4 bytes at (n%4096)*4 */",
         "#define FR_EN_XY_BANK %du" % xy_bank,
         "/* frames: (lod * 8 + rotation) * 6 + frame -> bank lo hi, address lo hi */",
         "#define FR_EN_IDX_BANK %du" % idx_bank,
         "#define FR_EN_LODS %du" % len(lods),
         "#define FR_EN_SPR_MAX %du" % maxn,
         "#define FR_EN_END_BANK %du" % end,
         "#define FR_EN_START_X %d" % (egx * 64), "#define FR_EN_START_Y %d" % (egy * 64),
         "#define FR_EN_START_YAW %du" % syaw,
         "/* sprite pattern pairs (top tile, sprite base 0x2000) */",
         "static const uint8_t fr_en_pair[%d]={%s};" % (len(PAIRS), ",".join(map(str, PAIRS))),
         "/* wanted height in px -> lod | zoom << 7, 0xFF too small */",
         "static const uint8_t fr_en_lodsel[128]={%s};" % ",".join(map(str, lsel)),
         "/* view column -> angle off the view's heading, 1/512 turn */",
         "static const int8_t fr_en_atan[160]={%s};" % ",".join(map(str, atan)),
         "/* forward distance f in 1/16 cell -> height px (56 units at focal 80) */",
         "static const uint16_t fr_en_ht[128]={%s};" % ",".join(str(min(65535, round(5973 / max(f, 1)))) for f in range(128)),
         "/* quarter squares: a b = q[|a + b|] - q[|a - b|] for |a| + |b| < 512 */",
         "static const uint16_t fr_en_qsq[512]={%s};" % ",".join(str(i * i // 4) for i in range(512)),
         "#define FR_EN_CRAM {%s}" % ",".join("0x%04X" % c for c in cram),
         "#endif", ""]
    open(os.path.join(a.pack_out, "fr_enemy.h"), "w").write("\n".join(h))
    rep = {"lods": lods, "max_sprites": maxn, "records": nrec, "banks": {"depth": depth_bank, "xy": xy_bank,
           "index": idx_bank, "records": len(rbanks), "end": end}, "start_node": int(ek)}
    json.dump(rep, open(os.path.join(a.pack_out, "fr_enemy.json"), "w"), indent=2)
    print(json.dumps(rep))
    # a preview of the ladder's top rung, all rotations x frames
    prev = Image.new("RGB", (FRAMES * 64, 8 * 64), (255, 0, 255))
    for k in range(8):
        for f in range(FRAMES):
            for dx, dy, t in recs[-1][k * FRAMES + f]:
                for half in range(2):
                    tb = t[32 * half:32 * half + 32]
                    for y in range(8):
                        for x in range(8):
                            c = sum(((tb[4 * y + p] >> (7 - x)) & 1) << p for p in range(4))
                            if c:
                                col = tuple(int(v * 17) for v in pal[c])
                                prev.putpixel((f * 64 + 32 + dx + x, k * 64 + 56 + dy + 8 * half + y), col)
    prev = prev.resize((prev.width * 3, prev.height * 3), Image.NEAREST)
    prev.save(os.path.join(a.pack_out, "enemy_preview.png"))


if __name__ == "__main__":
    main()
