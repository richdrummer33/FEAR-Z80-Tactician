#!/usr/bin/env python3
"""Offline feasibility test: Doom enemies drawn as background tiles, no
hardware sprites (analysis only; nothing here goes into a ROM).

Design under test: each type's frames in 5 stored rotations (6-8 are 4-2
mirrored with the name table's H flip), pre-scaled to a ladder of heights
up to 40 px. Above 40 px the enemy is drawn at 40 px and dissolves (ordered
dither) instead of zooming, gone at DISSOLVE_END px. On screen a cell the
enemy covers fully is a stored tile (no blend); a cell it covers in part is
built at run time, (enemy AND mask) OR (scenery AND NOT mask), one copy per
name table. Horizontal position snaps to 8 px (or 4 px with 2 stored
phases); the vertical phase of each rung is baked for a flat floor.

Measures on real route12 views (the playable UV pack: its lattice, views,
depth table and monster placements): cells per enemy (solid / blended),
VRAM slots per view, blended tiles rebuilt per view change while walking and
turning, Z80 lines per view change, how often 42 (or 90) slots overflow, and
the ROM size of all types' tiles. Writes stats JSON and picture sheets.

The WAD-derived pictures are private: write them outside the repository.

Usage: tile_enemy_test.py PACK_DIR BAKE_DIR DOOM_SRC OUT_DIR [--views N]
"""
import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pack_enemy as pe          # noqa: E402
from fr_persp_emu import Pack    # noqa: E402

LADDER = [6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40]
TOP = 40
DISSOLVE_END = 64                 # px: fully gone (40 px drawn at 64 px wanted = 70 world units away)
BLEND_LINES = 11.0                # measured: the edge-mask Z80 build, lines a tile (branch jxvg5n)
COPY_LINES = 4.0                  # a stored tile copied ROM -> VRAM during display (32 OUTs, estimate)
LIST_LINES = 1.0                  # a name word written / list entry, per cell (estimate)
BAYER = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])


def arr(txt, name):
    m = re.search(r"%s\[\d+\]=\{([^}]*)\}" % name, txt)
    return np.array([int(v) for v in m.group(1).split(",")])


# --------------------------------------------------------------------------
# images: type, stored rotation, frame, rung -> {(u, v): colour 1..15}

class Images:
    def __init__(self, types, pal):
        self.types, self.pal, self.cache = types, pal, {}

    def get(self, t, srot, f, H):
        key = (t, srot, f, H)
        if key not in self.cache:
            ty = self.types[t]
            rgb, mk, ax, ay = ty["rots"][srot][f]
            px = pe.scale_frame(rgb, mk, ax, ay, H / pe.REF_H / ty["px_unit"])
            if px:
                keys = np.array(list(px.keys()))
                cols = np.clip(np.array(list(px.values())) * ty["bright"] / 17.0, 0, 15)
                idx = ((cols[:, None] - self.pal[1:][None]) ** 2 * [3, 4, 2]).sum(2).argmin(1) + 1
                self.cache[key] = {tuple(k): int(i) for k, i in zip(keys, idx)}
            else:
                self.cache[key] = {}
        return self.cache[key]


def yphase(H):
    """the feet's screen y of rung H on a flat floor (eye 41 over it)."""
    return int(round(72 + H * 41 / 56.9))


def cells_of(img, xph, yph, mirror=False):
    """image placed with its anchor at (xph, yph) -> {(cx, cy): (tile 8x8 colours, mask 8x8)}"""
    out = {}
    for (u, v), c in img.items():
        if mirror:
            u = -1 - u
        X, Y = xph + u, yph + v
        k = (X >> 3, Y >> 3)
        if k not in out:
            out[k] = np.zeros((8, 8), np.uint8)
        out[k][Y & 7, X & 7] = c
    return out


# --------------------------------------------------------------------------
# ROM size

def rom_size(types, ims, phases):
    """unique stored tiles (solid: 32 B; partial: 32 B colour + 8 B mask,
    H/V flips shared) and layouts (2 B a cell + 4 B a record)."""
    solid, part = set(), set()
    cells = recs = 0
    for t, ty in enumerate(types):
        nst = 5 if ty["nrot"] == 8 else 1
        for srot in range(nst):
            for f in range(len(ty["frames"])):
                if ty["nrot"] == 8 and srot > 0:
                    # a frame with one picture for all rotations (death) is stored once
                    a = ty["rots"][srot][f][0]
                    if a is ty["rots"][0][f][0]:
                        continue
                for H in LADDER:
                    img = ims.get(t, srot, f, H)
                    for ph in phases:
                        cs = cells_of(img, ph, yphase(H))
                        recs += 1
                        for k, tile in cs.items():
                            cells += 1
                            full = (tile > 0).all()
                            key = min(tile.tobytes(), tile[:, ::-1].tobytes(), tile[::-1].tobytes(),
                                      tile[::-1, ::-1].tobytes())
                            (solid if full else part).add(key)
    b = len(solid) * 32 + len(part) * 40 + cells * 2 + recs * 4
    return {"solid_tiles": len(solid), "partial_tiles": len(part), "cells": cells, "records": recs,
            "bytes": b, "kib": round(b / 1024, 1)}


def sprite_rom_today(pack_dir):
    j = json.load(open(os.path.join(pack_dir, "fr_enemy.json")))
    b = j["banks"]
    return {"records": j["records"], "banks": b["records"] + (j["records"] * 4 + 16383) // 16384}


# --------------------------------------------------------------------------
# projection (main_fr_persp_gg.c en_project / en_place, in floats)

class World:
    def __init__(self, pack_dir, bake_dir):
        txt = open(os.path.join(pack_dir, "fr_enemy.h")).read()
        self.etype = arr(txt, "fr_en_type")
        self.ex = arr(txt, "fr_en_x0") / 64.0
        self.ey = arr(txt, "fr_en_y0") / 64.0
        self.eyaw = arr(txt, "fr_en_yaw0")
        self.atan = arr(txt, "fr_en_atan")
        lat = json.load(open(os.path.join(bake_dir, "lattice.json")))
        self.sp = lat["spacing"]
        grid = np.array(lat["grid"])
        self.grid = grid
        gyx = np.argwhere(grid >= 0)
        self.nxy = np.zeros((lat["nodes"], 2), int)
        self.nxy[grid[gyx[:, 0], gyx[:, 1]]] = gyx[:, ::-1]
        self.zq = arr(open(os.path.join(bake_dir, "pack", "fr_data.h")).read(), "fr_zq")
        self.depth = np.load(os.path.join(pack_dir, "depth.npy"))
        en = [(int(round(x)), int(round(y))) for x, y in zip(self.ex, self.ey)]
        self.ez = np.array([self.zq[grid[y, x]] for x, y in en])
        self.cdir = [((self.atan[c * 8 + 4] + 1) >> 1) for c in range(20)]

    def project(self, node, head):
        """-> list of dicts for the enemies on screen in view (node, head)."""
        vx, vy = self.nxy[node]
        th = head << 3
        a = 2 * math.pi * th / 512
        cs, sn = math.cos(a), math.sin(a)
        out = []
        for i in range(len(self.ex)):
            rx, ry = self.ex[i] - vx, self.ey[i] - vy
            f = rx * cs + ry * sn
            r = ry * cs - rx * sn
            if f < 3 / 16 or abs(r) > 1.5 * f:
                continue
            ln = math.hypot(rx, ry)
            if ln * 64 >= 3840:
                continue
            x = 80 + 80 * r / f
            h = 80 * 56 / (f * self.sp)
            if h < 4:
                continue
            ez = 41 + 2 * (int(self.zq[node]) - int(self.ez[i]))
            vyf = 72 + h * ez / 56.9
            bear = math.atan2(-ry, -rx) / (2 * math.pi) * 512
            d = (self.eyaw[i] - bear) % 512
            d = d - 512 if d >= 256 else d
            rot = int((d + 32 + 512) // 64) & 7
            # columns behind a nearer wall
            dw = ln * self.sp - 24
            dw8 = 0 if dw <= 0 else min(255, int(dw) >> 3)
            vis = []
            for c in range(20):
                vis.append(int(self.depth[node, (th // 2 + self.cdir[c]) & 255]) >= dw8)
            out.append({"i": i, "type": int(self.etype[i]), "x": x, "h": h, "vyf": vyf, "rot": rot,
                        "f": f, "vis": vis, "dz": ez - 41})
        return out


def place_tile(e, ims, frame, xstep):
    """the tile version of enemy e: {(cx, cy): (tile colours, mask)} in screen cells, plus info"""
    h = e["h"]
    H = min(LADDER, key=lambda L: abs(math.log(L / h))) if h <= TOP else TOP
    k = e["rot"] if ims.types[e["type"]]["nrot"] == 8 else 0
    srot, mirror = (k, False) if k < 5 else (8 - k, True)
    img = ims.get(e["type"], srot, frame, H)
    xs = int(round(e["x"] / xstep)) * xstep
    if h <= TOP:
        # the rung's baked phase on a flat floor, the step (floor difference) to 8 px
        dy = e["vyf"] - yphase(H)
        ys = yphase(H) + int(round(dy / 8)) * 8
        keep = 1.0
    else:
        # drawn at 40 px, its middle where the real one's is, snapped to 8
        mid = e["vyf"] - h / 2
        ys = int(round((mid + TOP / 2 - yphase(TOP)) / 8)) * 8 + yphase(TOP)
        keep = max(0.0, 1 - (h - TOP) / (DISSOLVE_END - TOP))
    cs = cells_of(img, xs, ys, mirror)
    if keep < 1:
        thr = keep * 16
        for (cx, cy), tile in cs.items():
            for y in range(8):
                for x in range(8):
                    if BAYER[(cy * 8 + y) & 3, (cx * 8 + x) & 3] >= thr:
                        tile[y, x] = 0
    out = {}
    for (cx, cy), tile in cs.items():
        if 0 <= cx < 20 and 0 <= cy < 18 and e["vis"][cx] and tile.any():
            out[(cx, cy)] = tile
    return out, {"rung": H, "keep": keep, "xs": xs, "ys": ys, "img": img, "mirror": mirror}


def view_cells(es, ims, frames, xstep):
    """all enemies of a view: cell -> composite tile (nearest drawn last); per enemy solid/blend counts"""
    comp, owner = {}, {}
    per = []
    for e in sorted(es, key=lambda e: -e["f"]):
        cs, info = place_tile(e, ims, frames[e["i"]], xstep)
        e["tile"] = info
        for k, t in cs.items():
            if k in comp:
                m = t > 0
                comp[k] = np.where(m, t, comp[k])
            else:
                comp[k] = t.copy()
            owner.setdefault(k, []).append(e["i"])
        per.append((e, cs))
    out = []
    for e, cs in per:
        sol = sum(1 for k in cs if (comp[k] > 0).all() and owner[k] == [e["i"]])
        out.append({"i": e["i"], "type": e["type"], "h": round(e["h"], 1), "rung": e["tile"]["rung"],
                    "keep": e["tile"]["keep"], "cells": len(cs), "solid": sol, "blend": len(cs) - sol})
    return comp, out


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pack")
    ap.add_argument("bake")
    ap.add_argument("doom")
    ap.add_argument("out")
    ap.add_argument("--views", type=int, default=4000, help="views sampled for the walk / turn rebuild test")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rng = np.random.default_rng(a.seed)

    txt = open(os.path.join(a.pack, "fr_enemy.h")).read()
    cram = [int(w, 16) for w in re.search(r"FR_EN_CRAM \{([^}]*)\}", txt).group(1).split(",")]
    pal = np.array([[c & 15, (c >> 4) & 15, (c >> 8) & 15] for c in cram[16:32]], float)
    rgb = np.array([[(w & 15) * 17, (w >> 4 & 15) * 17, (w >> 8 & 15) * 17] for w in cram], np.uint8)

    import doom_wad
    wad = doom_wad.Wad(a.doom)
    types = [pe.doom_type(wad, p) for p in ("POSS", "SPOS", "TROO", "BAL1")]
    ims = Images(types, pal)
    W = World(a.pack, a.bake)
    pack = Pack(a.pack)
    pack.rgb = rgb
    res = {}

    # ---- ROM
    print("rom ...", flush=True)
    res["rom_8px"] = rom_size(types, ims, [0])
    res["rom_4px"] = rom_size(types, ims, [0, 4])
    res["rom_sprites_today"] = sprite_rom_today(a.pack)
    print(json.dumps({k: res[k] for k in ("rom_8px", "rom_4px", "rom_sprites_today")}), flush=True)

    # ---- views with 1-3 enemies on screen
    print("views ...", flush=True)
    nn = len(W.nxy)
    # quick pre-filter: nodes within 3840/64 = 60 cells of any enemy
    ex, ey = W.ex, W.ey
    d2 = ((W.nxy[:, None, 0] - ex[None]) ** 2 + (W.nxy[:, None, 1] - ey[None]) ** 2).min(1)
    near = np.where(d2 < 60 ** 2)[0]
    cand = [(int(n), h) for n in near for h in range(64)]
    rng.shuffle(cand)
    views = []
    for n, h in cand:
        es = [e for e in W.project(n, h) if any(e["vis"][max(0, int((e["x"] - e["h"] / 2) // 8)):
                                                         min(20, int((e["x"] + e["h"] / 2) // 8) + 1)])]
        if 1 <= len(es) <= 3:
            views.append((n, h, len(es)))
        if len(views) >= a.views:
            break
    print("views: %d sampled of %d candidates (nodes near enemies x 64 headings); by count %s"
          % (len(views), len(cand), dict(Counter(v[2] for v in views))), flush=True)

    def frames_for(seed):
        r = np.random.default_rng(seed)
        return {i: int(r.integers(0, 6)) if W.etype[i] != 3 else 0 for i in range(len(W.ex))}   # walk A-D, attack E-F

    def scen(node, head, ph):
        return np.array(pack.words(node, head, ph)).reshape(18, 20)

    def blend_keys(comp, wa, wb):
        """the built tiles a view needs: (scenery word, enemy tile) per table, and the stored solid tiles"""
        bk, sk = set(), set()
        for (cx, cy), t in comp.items():
            if (t > 0).all():
                sk.add(t.tobytes())
            else:
                bk.add(("A", int(wa[cy, cx]), t.tobytes()))
                bk.add(("B", int(wb[cy, cx]), t.tobytes()))
        return bk, sk

    for xstep in (8, 4):
        tag = "%dpx" % xstep
        stats = []
        per_enemy = []
        trans = {k: [] for k in ("anim", "walk", "turn", "walk_turn", "walk_turn_anim", "enemies_walk")}
        for vi, (n, h, ne) in enumerate(views):
            fr = frames_for(vi)
            es = W.project(n, h)
            es = [e for e in es if any(e["vis"])]
            comp, pe_ = view_cells(es, ims, fr, xstep)
            if not comp:
                continue
            wa, wb = scen(n, h, 0), scen(n, h, 1)
            bk, sk = blend_keys(comp, wa, wb)
            nb_a = sum(1 for k in bk if k[0] == "A")
            shared_ab = len({(k[1], k[2]) for k in bk})
            per_enemy += pe_
            stats.append({"n": n, "h": h, "enemies": len(pe_), "cells": len(comp),
                          "solid": len(sk), "solid_cells": sum(1 for t in comp.values() if (t > 0).all()),
                          "blend": nb_a, "blend_copies": len(bk), "blend_copies_ab_shared": shared_ab,
                          "slots": len(sk) + len(bk), "slots_strict": 2 * len(sk) + len(bk),
                          "dissolving": sum(1 for p in pe_ if p["keep"] < 1)})
            # transitions: turn one heading, walk one cell ahead, the enemies' frame changes
            a0 = 2 * math.pi * (h << 3) / 512
            gx, gy = W.nxy[n]
            tx, ty = int(round(gx + math.cos(a0))), int(round(gy + math.sin(a0)))
            nxt = W.grid[ty, tx] if 0 <= ty < W.grid.shape[0] and 0 <= tx < W.grid.shape[1] else -1
            h1 = (h + (1 if vi & 1 else -1)) & 63
            fr2 = {i: (v + 1) % 4 if v < 4 else v for i, v in fr.items()}
            # standing still, the enemies' frames change
            moves = [("anim", n, h, fr2, None)]
            moves.append(("turn", n, h1, fr, None))
            if nxt >= 0 and nxt != n:
                moves.append(("walk", int(nxt), h, fr, None))
                moves.append(("walk_turn", int(nxt), h1, fr, None))
                moves.append(("walk_turn_anim", int(nxt), h1, fr2, None))
            # standing still, the enemies walk: a quarter cell (3 units) along their heading, next frame
            ang = 2 * math.pi * W.eyaw / 512
            moves.append(("enemies_walk", n, h, fr2, (W.ex + 0.25 * np.cos(ang), W.ey + 0.25 * np.sin(ang))))
            for kind, n2, h2, f2, pos in moves:
                if pos is not None:
                    keep_xy = W.ex, W.ey
                    W.ex, W.ey = pos
                es2 = [e for e in W.project(n2, h2) if any(e["vis"])]
                if pos is not None:
                    W.ex, W.ey = keep_xy
                comp2, _ = view_cells(es2, ims, f2, xstep)
                if (n2, h2) == (n, h):
                    wa2, wb2 = wa, wb
                else:
                    wa2, wb2 = scen(n2, h2, 0), scen(n2, h2, 1)
                bk2, sk2 = blend_keys(comp2, wa2, wb2)
                new_b = len(bk2 - bk)
                new_s = len(sk2 - sk)
                lines = new_b * BLEND_LINES + new_s * COPY_LINES + len(comp2) * 2 * LIST_LINES
                trans[kind].append({"blend_total": len(bk2), "blend_new": new_b, "solid_new": new_s,
                                    "lines": lines, "slots_during": len(sk | sk2) + len(bk | bk2)})
            if vi % 500 == 0:
                print("%s: view %d / %d" % (tag, vi, len(views)), flush=True)

        def summ(xs):
            xs = np.array(xs, float)
            return {"mean": round(float(xs.mean()), 1), "p50": float(np.percentile(xs, 50)),
                    "p90": float(np.percentile(xs, 90)), "max": float(xs.max())} if len(xs) else {}
        S = {"views": len(stats)}
        for k in ("cells", "solid", "blend", "blend_copies", "blend_copies_ab_shared", "slots", "slots_strict"):
            S[k] = summ([s[k] for s in stats])
        for lim in (42, 60, 90):
            S["over_%d" % lim] = round(100 * float(np.mean([s["slots"] > lim for s in stats])), 1)
            S["over_%d_strict" % lim] = round(100 * float(np.mean([s["slots_strict"] > lim for s in stats])), 1)
        S["by_enemies"] = {}
        for c in (1, 2, 3):
            sub = [s for s in stats if s["enemies"] == c]
            if sub:
                S["by_enemies"][c] = {"views": len(sub), "slots": summ([s["slots"] for s in sub]),
                                      "over_42": round(100 * float(np.mean([s["slots"] > 42 for s in sub])), 1),
                                      "over_90": round(100 * float(np.mean([s["slots"] > 90 for s in sub])), 1)}
        # per enemy by height band
        bands = [(0, 10), (10, 16), (16, 22), (22, 28), (28, 34), (34, 40.01), (40.01, 52), (52, 64)]
        S["per_enemy_by_height"] = {}
        for lo, hi in bands:
            sub = [p for p in per_enemy if lo <= p["h"] < hi]
            if sub:
                S["per_enemy_by_height"]["%g-%g" % (lo, round(hi))] = {
                    "n": len(sub), "cells": round(float(np.mean([p["cells"] for p in sub])), 1),
                    "solid": round(float(np.mean([p["solid"] for p in sub])), 1),
                    "blend": round(float(np.mean([p["blend"] for p in sub])), 1)}
        for k, v in trans.items():
            for lim in (42, 60, 90):
                S["%s_over_%d_during_swap" % (k, lim)] = round(100 * float(np.mean([t["slots_during"] > lim for t in v])), 1)
            S["%s_over_200_lines" % k] = round(100 * float(np.mean([t["lines"] > 200 for t in v])), 1)
        S["transitions"] = {k: {kk: summ([t[kk] for t in v]) for kk in ("blend_new", "solid_new", "lines",
                                                                      "slots_during")} | {"n": len(v)}
                            for k, v in trans.items()}
        res[tag] = S
        print(tag, json.dumps(S, indent=1), flush=True)
        json.dump(stats, open(os.path.join(a.out, "views_%s.json" % tag), "w"))

    json.dump(res, open(os.path.join(a.out, "results.json"), "w"), indent=1)
    sheets(a, W, ims, types, pack, rgb, views, frames_for)


# --------------------------------------------------------------------------
# pictures

def sprite_today(e, ims, frame, lods_today):
    """today's ROM: rung by lodsel (top 28, zoom x2 above), exact x, feet at vyf (middle kept above 2x top)"""
    h = e["h"]
    top = lods_today[-1]
    zoom = h > top
    want = h / 2 if zoom else h
    H = min(lods_today, key=lambda L: abs(math.log(L / max(want, 1))))
    k = e["rot"] if ims.types[e["type"]]["nrot"] == 8 else 0
    srot, mirror = (k, False) if k < 5 else (8 - k, True)
    img = ims.get(e["type"], srot, frame, H)
    vyf = e["vyf"]
    if h > 2 * top:
        vyf -= (h - 2 * top) / 2
    out = {}
    z = 2 if zoom else 1
    for (u, v), c in img.items():
        if mirror:
            u = -1 - u
        for dy in range(z):
            for dx in range(z):
                out[(int(round(e["x"])) + u * z + dx, int(round(vyf)) + v * z + dy)] = c
    return out


def screen(pack, n, h):
    a = pack.view(n, h, 0, 0).astype(np.uint16)
    b = pack.view(n, h, 0, 1).astype(np.uint16)
    return ((a + b) // 2).astype(np.uint8)


def draw_sprite(img, px, rgb, vis):
    for (x, y), c in px.items():
        if 0 <= x < 160 and 0 <= y < 144 and vis[x >> 3]:
            img[y, x] = rgb[16 + c]


def draw_cells(img, comp, rgb, grid=False):
    for (cx, cy), t in comp.items():
        for y in range(8):
            for x in range(8):
                if t[y, x]:
                    img[cy * 8 + y, cx * 8 + x] = rgb[16 + t[y, x]]
        if grid:
            solid = (t > 0).all()
            col = (0, 255, 0) if solid else (255, 200, 0)
            for i in range(8):
                for (yy, xx) in ((cy * 8, cx * 8 + i), (cy * 8 + 7, cx * 8 + i), (cy * 8 + i, cx * 8),
                                 (cy * 8 + i, cx * 8 + 7)):
                    if (i & 1) == 0:
                        img[yy, xx] = col


def label(im, text):
    from PIL import ImageDraw
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, im.width, 13], fill=(0, 0, 0))
    d.text((3, 1), text, fill=(255, 255, 255))
    return im


def sheets(a, W, ims, types, pack, rgb, views, frames_for):
    S = 3
    lods_today = json.load(open(os.path.join(a.pack, "fr_enemy.json")))["types"][0]["lods"]
    # pick views: varied heights, 1-3 enemies, all on screen
    picks = []
    seen = set()
    for vi, (n, h, ne) in enumerate(views):
        es = [e for e in W.project(n, h) if any(e["vis"])]
        if not es:
            continue
        hmax = max(e["h"] for e in es)
        band = (len(es), int(hmax // 9))
        if band in seen or hmax > TOP or len(es) > 3:
            continue
        seen.add(band)
        picks.append((vi, n, h))
    picks = sorted(picks, key=lambda p: p[0])[:8]
    rows = []
    for vi, n, h in picks:
        fr = frames_for(vi)
        es = [e for e in W.project(n, h) if any(e["vis"])]
        base = screen(pack, n, h)
        A = base.copy()
        for e in sorted(es, key=lambda e: -e["f"]):
            draw_sprite(A, sprite_today(e, ims, fr[e["i"]], lods_today), rgb, e["vis"])
        comp, pe_ = view_cells(es, ims, fr, 8)
        B = base.copy()
        draw_cells(B, comp, rgb)
        C = base.copy()
        draw_cells(C, comp, rgb, grid=True)
        sol = sum(p["solid"] for p in pe_)
        bl = sum(p["blend"] for p in pe_)
        hs = ",".join("%.0f" % p["h"] for p in pe_)
        ims3 = [label(Image.fromarray(x).resize((160 * S, 144 * S), Image.NEAREST), t) for x, t in (
            (A, "today: hardware sprites (h %s px)" % hs),
            (B, "tiles, 8 px snap"),
            (C, "cells: green solid %d, amber blended %d" % (sol, bl)))]
        row = Image.new("RGB", (160 * S * 3 + 8, 144 * S), (20, 20, 20))
        for k, im in enumerate(ims3):
            row.paste(im, (k * (160 * S + 4), 0))
        rows.append(row)
    sheet = Image.new("RGB", (rows[0].width, sum(r.height + 6 for r in rows)), (20, 20, 20))
    y = 0
    for r in rows:
        sheet.paste(r, (0, y))
        y += r.height + 6
    sheet.save(os.path.join(a.out, "sheet_sprite_vs_tile.png"))

    # dissolve: one enemy approached head-on in a real view (walk the view node toward it)
    best = None
    for vi, (n, h, ne) in enumerate(views):
        es = [e for e in W.project(n, h) if all(e["vis"][max(0, int(e["x"] // 8) - 2):int(e["x"] // 8) + 3])]
        for e in es:
            if 18 < e["h"] < 26 and abs(e["x"] - 80) < 12 and W.etype[e["i"]] != 3:
                best = (n, h, e["i"])
                break
        if best:
            break
    n0, h0, ei = best
    th = 2 * math.pi * (h0 << 3) / 512
    gx, gy = W.nxy[n0]
    tiles_row = []
    for want in (24, 32, 40, 46, 52, 58):
        # the node on the way to the enemy where it is ~want px tall
        bestn = None
        for s in np.arange(0, 60, 0.5):
            tx, ty = int(round(gx + math.cos(th) * s)), int(round(gy + math.sin(th) * s))
            if not (0 <= ty < W.grid.shape[0] and 0 <= tx < W.grid.shape[1]) or W.grid[ty, tx] < 0:
                continue
            es = [e for e in W.project(int(W.grid[ty, tx]), h0) if e["i"] == ei]
            if es and (bestn is None or abs(es[0]["h"] - want) < abs(bestn[1] - want)):
                bestn = (int(W.grid[ty, tx]), es[0]["h"])
        n = bestn[0]
        es = [e for e in W.project(n, h0) if e["i"] == ei]
        for e in es:
            e["vis"] = [True] * 20
        fr = {ei: 0}
        base = screen(pack, n, h0)
        comp, pe_ = view_cells(es, ims, fr, 8)
        B = base.copy()
        draw_cells(B, comp, rgb)
        p = pe_[0]
        tiles_row.append(label(Image.fromarray(B).resize((160 * S, 144 * S), Image.NEAREST),
                               "wants %.0f px: %s, %d cells" % (p["h"], "full" if p["keep"] >= 1 else
                                                               "%.0f%% kept" % (100 * p["keep"]), p["cells"])))
    sheet = Image.new("RGB", (3 * (160 * S + 4), 2 * (144 * S + 4)), (20, 20, 20))
    for k, im in enumerate(tiles_row):
        sheet.paste(im, ((k % 3) * (160 * S + 4), (k // 3) * (144 * S + 4)))
    sheet.save(os.path.join(a.out, "sheet_dissolve.png"))
    print("sheets written", flush=True)


if __name__ == "__main__":
    main()
