#!/usr/bin/env python3
"""Areas: the route split into rooms, each with its own colours and tiles.

The Game Gear holds 360 scenery tiles and two 16-colour palettes for the
whole map. Split into areas, each area gets:

  - its own first palette (CRAM 0-15), 14 colours fitted to its views plus
    the global white and sun yellow (the sky shows everywhere); the second
    palette (CRAM 16-31) stays global, because the monsters, the gun and
    their colours draw from it;
  - its own AREA_TILES tiles (VRAM slots SHARED..359), next to SHARED
    tiles that every area uses (slots 0..SHARED-1).

Between two areas lies a buffer: the spots within --buffer world units of
the border, on both sides. A buffer view is fitted with the shared tiles
only (still in its own area's palette), so while the player crosses it the
game streams the next area's tiles into VRAM unseen; the palette, 32
bytes, changes in the same blank as the view that first needs it. A view
outside the buffer waits for its area's tiles (a few frames at most, when
sprinting).

The split: a watershed on each spot's distance to the nearest wall, so
the borders fall where the walkable space is narrowest (doors, corridors,
arches); then the shallowest basins merge until at most --max areas of at
least --min-spots spots are left.

Usage (library; rtx_bake.py areas runs it):
    split(lat, nodes, max_areas, min_spots, buffer_units) -> area, buffer
    train(...)  per-area palettes and tiles from sample views
"""
import json
import os
from collections import deque

import numpy as np

NB8 = [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)]


def grid_of(lat):
    g = np.array(lat["grid"], np.int64)            # (ny, nx) node id or -1
    return g


def wall_distance(g):
    """Grid steps (8-neighbour) from each walkable cell to the nearest
    non-walkable one."""
    ny, nx = g.shape
    d = np.full(g.shape, -1, np.int32)
    q = deque()
    for y in range(ny):
        for x in range(nx):
            if g[y, x] < 0:
                continue
            for dx, dy in NB8:
                X, Y = x + dx, y + dy
                if not (0 <= X < nx and 0 <= Y < ny) or g[Y, X] < 0:
                    d[y, x] = 1
                    q.append((x, y))
                    break
    while q:
        x, y = q.popleft()
        for dx, dy in NB8:
            X, Y = x + dx, y + dy
            if 0 <= X < nx and 0 <= Y < ny and g[Y, X] >= 0 and d[Y, X] < 0:
                d[Y, X] = d[y, x] + 1
                q.append((X, Y))
    return d


def split(lat, max_areas=8, min_spots=500, buffer_units=48.0):
    """-> area (nodes,) int, buffer (nodes,) bool, info dict."""
    g = grid_of(lat)
    ny, nx = g.shape
    n = int(g.max()) + 1
    xy = np.zeros((n, 2), np.int64)
    ys, xs = np.nonzero(g >= 0)
    xy[g[ys, xs]] = np.stack([xs, ys], 1)
    wd = wall_distance(g)
    # local thickness: the widest disc (square, 8-neighbour steps) that
    # fits in the walkable space and covers the spot; a pillar in a room
    # leaves it high, a door or a corridor makes it low
    lt = np.zeros(g.shape, np.int32)
    for y, x in zip(*np.nonzero(g >= 0)):
        r = int(wd[y, x]) - 1
        sl = lt[max(y - r, 0):y + r + 1, max(x - r, 0):x + r + 1]
        np.maximum(sl, r + 1, out=sl)
    lt = np.where(g >= 0, lt, 0)
    w = lt[xy[:, 1], xy[:, 0]].astype(np.float64)
    # smooth a little so single-cell bumps make no basins
    nbr = [[] for _ in range(n)]
    for i in range(n):
        x, y = xy[i]
        for dx, dy in NB8:
            X, Y = x + dx, y + dy
            if 0 <= X < nx and 0 <= Y < ny and g[Y, X] >= 0:
                nbr[i].append(int(g[Y, X]))
    ws = w.copy()
    for _ in range(2):
        ws = np.array([(ws[i] * 2 + sum(ws[j] for j in nbr[i])) / (2 + len(nbr[i])) for i in range(n)])
    # watershed by flooding from the widest spots down (union-find); a spot
    # touching two basins is a saddle between them
    order = np.argsort(-ws, kind="stable")
    lab = np.full(n, -1, np.int64)
    peak, size = [], []
    saddle = {}                                  # (a, b) -> widest saddle
    for i in order:
        ls = sorted({int(lab[j]) for j in nbr[i] if lab[j] >= 0})
        if not ls:
            lab[i] = len(peak)
            peak.append(ws[i])
            size.append(1)
            continue
        best = max(ls, key=lambda r: size[r])
        lab[i] = best
        size[best] += 1
        for r in ls:
            if r != best:
                k = (min(r, best), max(r, best))
                saddle[k] = max(saddle.get(k, -1.0), ws[i])
    # region merge: lowest persistence first (peak of the lower basin minus
    # the saddle), small regions always merge
    parent = list(range(len(peak)))

    def find(r):
        while parent[r] != r:
            parent[r] = parent[parent[r]]
            r = parent[r]
        return r
    sizes = {r: s for r, s in enumerate(size)}
    peaks = {r: p for r, p in enumerate(peak)}
    edges = dict(saddle)
    while True:
        live = [r for r in sizes]
        small = [r for r in live if sizes[r] < min_spots]
        if len(live) <= max_areas and not small:
            break
        cand = []
        for (a, b), s in edges.items():
            pers = min(peaks[a], peaks[b]) - s
            forced = sizes[a] < min_spots or sizes[b] < min_spots
            cand.append((0 if forced else 1, pers if not forced else -s, min(sizes[a], sizes[b]), a, b))
        if not cand:
            break
        if not small:
            cand = [c for c in cand if c[0] == 1]
        _, _, _, a, b = min(cand)
        # merge b into a
        keep, gone = (a, b) if sizes[a] >= sizes[b] else (b, a)
        parent[gone] = keep
        sizes[keep] += sizes.pop(gone)
        peaks[keep] = max(peaks[keep], peaks.pop(gone))
        ne = {}
        for (x, y), s in edges.items():
            x2, y2 = (keep if x == gone else x), (keep if y == gone else y)
            if x2 == y2:
                continue
            k = (min(x2, y2), max(x2, y2))
            ne[k] = max(ne.get(k, -1.0), s)
        edges = ne
    roots = sorted({find(int(r)) for r in lab}, key=lambda r: -sizes[r])
    remap = {r: k for k, r in enumerate(roots)}
    area = np.array([remap[find(int(r))] for r in lab], np.int64)
    # open ground has few narrow places, so the watershed can leave fewer
    # areas than max_areas: then cut the biggest area across its long axis
    # (at the median, so the halves are even) while both halves keep
    # min_spots
    while area.max() + 1 < max_areas:
        cnt = np.bincount(area)
        big = int(cnt.argmax())
        if cnt[big] < 2 * min_spots:
            break
        idx = np.nonzero(area == big)[0]
        p = xy[idx].astype(np.float64)
        p -= p.mean(0)
        ax = np.linalg.svd(p, full_matrices=False)[2][0]
        proj = p @ ax
        area[idx[proj > np.median(proj)]] = area.max() + 1
    order_ = np.argsort(-np.bincount(area), kind="stable")
    area = np.argsort(order_)[area]
    # buffer: geodesic distance from the border, within buffer_units
    steps = buffer_units / float(lat["spacing"])
    dist = np.full(n, np.inf)
    q = deque()
    for i in range(n):
        if any(area[j] != area[i] for j in nbr[i]):
            dist[i] = 0.0
            q.append(i)
    while q:
        i = q.popleft()
        for j in nbr[i]:
            if area[j] != area[i]:
                continue
            dd = dist[i] + (1.4142 if (xy[j] - xy[i]).all() else 1.0)
            if dd < dist[j] and dd <= steps:
                dist[j] = dd
                q.append(j)
    buffer = dist <= steps
    pairs = sorted({(int(min(area[i], area[j])), int(max(area[i], area[j])))
                    for i in range(n) for j in nbr[i] if area[i] != area[j]})
    info = {"areas": int(area.max()) + 1, "spots": np.bincount(area).tolist(),
            "buffer_spots": int(buffer.sum()), "borders": pairs,
            "border_width": {"%d-%d" % p: int(sum(1 for i in range(n) if area[i] == p[0] and
                                                   any(area[j] == p[1] for j in nbr[i]))) for p in pairs}}
    return area, buffer, info


# --------------------------------------------------------------------------
# training: per-area palettes and tiles

def _pal_lab(pp, rgb):
    return pp.to_lab(np.asarray(rgb, np.float64))


def area_palette(pp, cells, gpal, rng, iters=4, extra=()):
    """First palette for one area: colours fitted to the area's cells
    (Oklab, each cell drawn by its better palette, the second palette held
    at the global one), plus the global first palette's white and sun
    yellow (its two lightest entries) and `extra`, exact colours the game
    animates (the poison's and the lamps', when the area shows them).
    -> (16, 3) rgb15, darkest first."""
    g0, g1 = np.asarray(gpal[0], np.float64), np.asarray(gpal[1], np.float64)
    luma = np.array([0.299, 0.587, 0.114])
    fixed_i = np.argsort(-(g0 @ luma))[:2]
    fixed = np.concatenate([g0[fixed_i], np.asarray(extra, np.float64).reshape(-1, 3)])
    free = np.delete(g0, fixed_i, 0)
    free = free[np.argsort(-(free @ luma))][:16 - len(fixed)]
    L1 = _pal_lab(pp, g1)
    Lf = _pal_lab(pp, fixed)
    Lfree = _pal_lab(pp, free)
    for _ in range(iters):
        L0 = np.concatenate([Lfree, Lf])
        lab, _ = pp.assign(cells, [L0, L1])
        px = cells[lab == 0].reshape(-1, 3)
        if len(px) < 64:
            break
        if len(px) > 80000:
            px = px[rng.choice(len(px), 80000, replace=False)]
        # pixels the fixed colours already draw well stay with them
        df = ((px[:, None] - Lf[None]) ** 2 * pp.WEIGHT).sum(-1).min(1)
        dv = ((px[:, None] - Lfree[None]) ** 2 * pp.WEIGHT).sum(-1).min(1)
        px = px[dv <= df]
        Lfree = pp.kmeans(px, len(Lfree), 6, rng, init=Lfree.copy())
    rgb_free = pp.snap(Lfree)[0]
    seen = set(tuple(f) for f in fixed)          # distinct entries; the fixed ones stay exact
    for i in range(len(rgb_free)):
        while tuple(rgb_free[i]) in seen:
            rgb_free[i] = np.maximum(rgb_free[i] - 1, 0)
            if not rgb_free[i].any() and tuple(rgb_free[i]) in seen:
                rgb_free[i] = rng.integers(0, 4, 3)
        seen.add(tuple(rgb_free[i]))
    rgb = np.concatenate([rgb_free, fixed])
    return rgb[np.argsort(rgb @ luma, kind="stable")].astype(int)


def anim_colours(cfg_trace):
    """The exact colours of the scene's -poison (4) and -lamp (2), GG levels."""
    import torch_trace as tt
    o = tt.parse_args(list(cfg_trace))
    pz = np.array(o["poison"][3:15], int).reshape(4, 3) if o["poison"] else np.zeros((0, 3), int)
    lm = np.array(o["lamp"][2:8], int).reshape(2, 3) if o["lamp"] else np.zeros((0, 3), int)
    return pz, lm


def shows(views, cols, min_px=40):
    """Do these views have at least min_px pixels of every colour in cols?"""
    if len(cols) == 0:
        return False
    v = views.reshape(-1, 3)
    return all(int((v == (c * 17)).all(1).sum()) >= min_px for c in cols)


def cram_of(rgb):
    return [int((b << 8) | (g << 4) | r) for p in rgb for r, g, b in np.asarray(p, int)]


def train(mb, cfg_path, soup, out, area, buffer, shared, spots_per_area=24, heading_step=2,
          iters=10, max_train=150000, max_flat=24, seed=1):
    """Sample views per area, then per-area first palettes, SHARED tiles
    every area uses and 360 - SHARED tiles of each area's own. Writes
    OUT/areas.npz and OUT/areas.json."""
    import time
    import vocab_probe as vp
    import pack_pano as pp
    from progress import step as _step, report
    t0 = time.time()

    def step(text):                    # also plainly in the bake's window (progress.py only speaks to bake_ui)
        _step(text)
        print("  [areas %4.0fs] %s" % (time.time() - t0, text), flush=True)
    rng = np.random.default_rng(seed)
    cfg = mb.load_cfg(cfg_path)
    nodes = mb.load_nodes(out)
    hd = cfg["headings"]
    na = int(area.max()) + 1
    gp = json.load(open(os.path.join(out, "palettes.json")))
    grgb = np.array(gp["rgb15"], np.float64)
    # sample spots: evenly over each area's spots (buffer spots included)
    sel, lab = [], []
    for a in range(na):
        ids = np.nonzero(area == a)[0]
        pick = ids[np.unique(np.linspace(0, len(ids) - 1, min(spots_per_area, len(ids))).round().astype(int))]
        sel += [nodes[i] for i in pick]
        lab += [a] * len(pick)
    # and the spots nearest a mirror, every heading: the player's reflection
    # needs tiles of its own to be recognisable
    import torch_trace as tt
    mo = tt.parse_args(list(cfg["trace"]))["mirror"]
    near = set()
    if mo:
        _, P, _, M = tt.read_soup(soup)
        cen = P[np.isin(M, mo[0])].mean(1)
        xy = np.array([(x, y) for _, x, y, _ in nodes])
        d = np.min(np.hypot(xy[:, None, 0] - cen[None, :, 0], xy[:, None, 1] - cen[None, :, 1]), 1)
        near = set(int(i) for i in np.argsort(d)[:12] if d[i] < 160)
        sel += [nodes[i] for i in sorted(near) if nodes[i] not in sel]
    views = [[] for _ in range(na)]
    step("rendering sample views of %d areas (%d spots, %d by a mirror)" % (na, len(sel), len(near)))
    for n, (k, h, img) in enumerate(mb.stream_views(soup, cfg, sel, os.path.join(out, "area_nodes.txt"),
                                                    tracer="optix")):
        if h % heading_step == 0 or k in near:
            for _ in range(4 if k in near else 1):          # the reflection weighs more
                views[int(area[k])].append(img)
        report(n + 1, len(sel) * hd)
        if (n + 1) % (len(sel) * hd // 10) == 0:
            print("  [areas %4.0fs] rendered %d of %d sample views" % (time.time() - t0, n + 1, len(sel) * hd), flush=True)
    views = [np.stack(v) for v in views]
    # palettes, with the animated colours where the area shows them
    pz, lm = anim_colours(cfg["trace"])
    rgbs, anim = [], np.full((na, 6), -1, np.int64)      # palette entries: poison 0-3, lamp core, glow
    for a in range(na):
        step("area %d / %d: palette" % (a + 1, na))
        hp, hl = shows(views[a], pz), shows(views[a], lm)
        extra = [c for c, on in ((pz, hp), (lm, hl)) if on]
        extra = np.concatenate(extra) if extra else np.zeros((0, 3), int)
        im = views[a].astype(np.float32) * (15.0 / 255.0)
        cells = im.reshape(len(im), 18, 8, 20, 8, 3).transpose(0, 1, 3, 2, 4, 5).reshape(-1, 64, 3)
        cells = cells[rng.choice(len(cells), min(len(cells), 6000), replace=False)]
        p0 = area_palette(pp, pp.to_lab(cells.astype(np.float64)), grgb, rng, extra=extra)
        find = lambda c: int(np.nonzero((p0 == c).all(1))[0][0])
        if hp:
            anim[a, :4] = [find(c) for c in pz]
        if hl:
            anim[a, 4:] = [find(c) for c in lm]
        rgbs.append(np.stack([p0, grgb[1].astype(int)]))
    # keys and features per area, in the area's colours
    K, F, W, A = [], [], [], []
    for a in range(na):
        step("area %d / %d: tile keys" % (a + 1, na))
        vp.PRGB = rgbs[a].astype(np.float32)
        vp.ANIM, mb.ANIM_RGB = mb.anim_of(rgbs[a], anim[a])
        ka, kb = [], []
        for s in range(0, len(views[a]), 200):
            x, y = mb.phases(mb.truth_features(views[a][s:s + 200]))
            ka.append(x)
            kb.append(y)
        keys = np.concatenate(ka + kb)
        uniq, cnt = np.unique(keys, axis=0, return_counts=True)
        K.append(uniq)
        W.append(cnt.astype(np.float64) / cnt.sum())       # each area weighs the same
        F.append(vp.features(uniq[:, 0], uniq[:, 1:]))
        A.append(np.full(len(uniq), a))
    vp.ANIM, mb.ANIM_RGB = None, None
    Kc, Fc, Wc, Ac = np.concatenate(K), np.concatenate(F), np.concatenate(W), np.concatenate(A)
    # shared tiles: the most used flat colours, then k-means over every area
    flat = (Kc[:, 1:] == Kc[:, 1:2]).all(1)
    fk = {}
    for i in np.nonzero(flat)[0]:
        t = tuple(Kc[i])
        fk[t] = fk.get(t, 0.0) + Wc[i]
    flats = [np.array(t, Kc.dtype) for t, _ in sorted(fk.items(), key=lambda kv: -kv[1])[:max_flat]]
    rest = np.nonzero(~flat)[0]
    w = Wc[rest]
    if len(rest) > max_train:
        s = rng.choice(len(rest), max_train, replace=False, p=w / w.sum())
        rest, w = rest[s], np.ones(len(s))
    step("shared tiles: %d" % shared)
    med, _ = vp.train(Fc[rest], w, shared - len(flats), iters, np.random.default_rng(seed))
    sh = np.unique(np.concatenate([np.stack(flats), Kc[rest[med]]]), axis=0)
    while len(sh) < shared:                      # duplicates: top up with the next most used
        extra = Kc[rest[np.argsort(-w)]]
        for e in extra:
            if not (sh == e).all(1).any():
                sh = np.concatenate([sh, e[None]])
                break
    # each area's own tiles: k-means weighted by how badly the shared ones fit
    own = []
    na_t = 360 - shared
    for a in range(na):
        step("area %d / %d: own tiles: %d" % (a + 1, na, na_t))
        vp.PRGB = rgbs[a].astype(np.float32)
        vp.ANIM = mb.anim_of(rgbs[a], anim[a])[0]
        cand = np.concatenate([vp.flip(vp.features(sh[:, 0], sh[:, 1:]), f) for f in range(4)])
        _, d = vp.nearest(F[a].astype(np.float32), cand.astype(np.float32))
        wa = W[a] * (d + 1e-3)
        Fa, Ka = F[a], K[a]
        if len(Ka) > max_train:
            s = rng.choice(len(Ka), max_train, replace=False, p=wa / wa.sum())
            Fa, Ka, wa = Fa[s], Ka[s], np.ones(len(s))
        med, _ = vp.train(Fa, wa, na_t, iters, np.random.default_rng(seed + a))
        t = Ka[med]
        if len(np.unique(t, axis=0)) < na_t:
            t = np.unique(t, axis=0)
            t = np.concatenate([t, np.repeat(t[:1], na_t - len(t), 0)])
        own.append(t)
    vp.ANIM = None
    sh = sh[:shared].astype(np.uint8)
    own = np.stack(own).astype(np.uint8)
    rgbs = np.stack(rgbs).astype(np.int64)
    np.savez(os.path.join(out, "areas.npz"), area=area.astype(np.uint8), buffer=buffer.astype(np.uint8),
             shared=sh, own=own, rgb15=rgbs, cram=np.array([cram_of(r) for r in rgbs], np.int64), anim=anim)
    info = {"areas": na, "shared": int(shared), "own": int(na_t), "sample_views": [len(v) for v in views],
            "palettes": [r[0].tolist() for r in rgbs], "anim_entries": anim.tolist()}
    json.dump(info, open(os.path.join(out, "areas.json"), "w"), indent=1)
    # hand the GPU back before the bake builds its own tracer: what the sample
    # views' tracer left cached otherwise spills the bake into system memory
    import gc
    del views
    getattr(mb, "_TT", {}).clear()          # meshbake caches its tracers
    gc.collect()
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass
    return info


def load(out):
    """-> dict: area, buffer, shared, own, rgb15, cram (OUT/areas.npz), or None."""
    p = os.path.join(out, "areas.npz")
    if not os.path.exists(p):
        return None
    z = np.load(p)
    return {k: z[k] for k in z.files}


def vocab_of(ar, a):
    """Area a's 360 tiles: shared, then its own."""
    return np.concatenate([ar["shared"], ar["own"][a]])


COLS = np.array([[230, 80, 80], [80, 200, 90], [80, 120, 240], [230, 200, 60], [200, 90, 220],
                 [60, 210, 210], [240, 140, 50], [160, 160, 160], [120, 60, 200], [60, 140, 60]], np.uint8)


def draw(lat, area, buffer, path, scale=4):
    from PIL import Image
    g = grid_of(lat)
    im = np.full(g.shape + (3,), 24, np.uint8)
    ys, xs = np.nonzero(g >= 0)
    ids = g[ys, xs]
    c = COLS[area[ids] % len(COLS)].astype(np.int32)
    c = np.where(buffer[ids][:, None], c // 2 + 40, c)
    im[ys, xs] = c
    s = lat["start_node"]
    sy, sx = np.argwhere(g == s)[0]
    im[max(sy - 1, 0):sy + 2, max(sx - 1, 0):sx + 2] = 255
    Image.fromarray(im).resize((g.shape[1] * scale, g.shape[0] * scale), Image.NEAREST).save(path)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("--max", type=int, default=8)
    ap.add_argument("--min-spots", type=int, default=500)
    ap.add_argument("--buffer", type=float, default=48.0)
    ap.add_argument("--png", default="")
    a = ap.parse_args()
    lat = json.load(open(os.path.join(a.bake, "lattice.json")))
    area, buf, info = split(lat, a.max, a.min_spots, a.buffer)
    print(json.dumps(info))
    if a.png:
        draw(lat, area, buf, a.png)
