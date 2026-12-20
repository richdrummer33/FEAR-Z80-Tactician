"""Steady tiles: refit a box of a finished bake so that a cell keeps its
neighbour spots' tiles whenever they are nearly as good.

The fitter (PairSnap) picks every view's tiles on its own, so two views 12 units
apart differ in ~70% of their name-table cells even where they look the same.
Here each cell (per heading, over the spot grid) minimises
    error(tile pair) + lam * (neighbour spots showing another pair)
by sweeps over the grid: the choices are its own best pair and the pairs its
8 neighbours show now. lam is in the fitter's error unit (per pixel).

  steady.py render --from BAKE --work DIR --box GX0,GY0,GX1,GY1   (lattice cells)
  steady.py fine   --from BAKE --work DIR --depth D.npy --near 44  (spots by walls: four quarter views)
  steady.py fit    --from BAKE --work DIR --lam 0.1,0.3,1         (measures only)
  steady.py fit    --from BAKE --work DIR --lam 0.3 --out NEWBAKE (and writes it)
  steady.py map    --from BAKE --work DIR --depth D.npy --fine-spots 1300 --lam .. --lam-floor .. --out NEWBAKE
                   (the whole bake, area by area; resumable: run it again; --only 7 one area, no NEWBAKE)
"""
import argparse, json, os, shutil, sys, time
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "freeroam")]
NB = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1)]


def spots_in(src, box):
    g = np.array(json.load(open(src / "lattice.json"))["grid"])
    x0, y0, x1, y1 = box
    s = g[y0:y1 + 1, x0:x1 + 1]
    return g, np.sort(s[s >= 0])


def render(o, mb, src, work):
    cfg = mb.load_cfg(o.cfg)
    nodes = mb.load_nodes(str(src))
    _, ids = spots_in(src, [int(v) for v in o.box.split(",")])
    hd = cfg["headings"]
    work.mkdir(parents=True, exist_ok=True)
    V = np.lib.format.open_memmap(str(work / "views.npy"), mode="w+", dtype=np.uint8, shape=(len(ids), hd, 144, 160, 3))
    at = {int(k): i for i, k in enumerate(ids)}
    H = np.load(src / "view_hash.npy", mmap_mode="r")
    t0, same = time.time(), 0
    print("rendering %d spots x %d views" % (len(ids), hd), flush=True)
    for k, h, img in mb.stream_views(o.soup, cfg, [nodes[i] for i in ids], str(work / "nodes.txt"), tracer="optix"):
        V[at[k], h] = img
        same += bool(mb.view_hash(img) == H[k * hd + h])
        if h == hd - 1 and (at[k] + 1) % 25 == 0:
            n = at[k] + 1
            print("spot %d / %d  eta %.1f min" % (n, len(ids), (time.time() - t0) / n * (len(ids) - n) / 60), flush=True)
    V.flush()
    np.save(work / "ids.npy", ids)
    print("done: %d of %d views match the finished bake's pixels" % (same, len(ids) * hd), flush=True)


def fine(o, mb, src, work):
    """The spots of WORK with a wall within --near units in their worst heading
    (the nearest tenth of any 90 degree view) get four views more, one for each
    quarter of their cell, 3 units from its middle each way: half the spacing.
    Order: x left / right, then lattice y up / down (world y is minus lattice y)."""
    cfg = mb.load_cfg(o.cfg)
    nodes = mb.load_nodes(str(src)); ids = np.load(work / "ids.npy"); hd = cfg["headings"]
    D = np.load(o.depth, mmap_mode="r")[ids].astype(np.float32) * 8 + 4
    view = (np.arange(64)[:, None] * 4 + np.arange(-32, 32)) % 256
    near = np.stack([np.partition(d[view], 6, axis=1)[:, 6].min() for d in D])
    F = ids[near <= o.near]
    q = cfg["spacing"] / 4
    todo = [(4 * i + k, nodes[c][1] + (q if k & 1 else -q), nodes[c][2] - (q if k & 2 else -q), nodes[c][3])
            for i, c in enumerate(F) for k in range(4)]
    print("%d of %d spots are fine: %d views more" % (len(F), len(ids), len(todo) * hd), flush=True)
    V = np.lib.format.open_memmap(str(work / "views_fine.npy"), mode="w+", dtype=np.uint8, shape=(len(todo), hd, 144, 160, 3))
    t0 = time.time()
    for k, h, img in mb.stream_views(o.soup, cfg, todo, str(work / "nodes.txt"), tracer="optix"):
        V[k, h] = img
        if h == hd - 1 and (k + 1) % 25 == 0:
            print("view spot %d / %d  eta %.1f min" % (k + 1, len(todo), (time.time() - t0) / (k + 1) * (len(todo) - k - 1) / 60), flush=True)
    V.flush()
    mb._TT.clear()
    import torch
    torch.cuda.empty_cache()
    fitters, fit_of, _ = mb.fitters_for(argparse.Namespace(out=str(src), gain=.05, max_b=o.max_b), torch.device("cuda"))
    A, B = np.empty((2, len(todo), hd, 360), np.uint16)
    for i, c in enumerate(F):
        for k in range(4 * i, 4 * i + 4):
            A[k], B[k] = fitters[fit_of[c]].run(np.array(V[k]))[:2]
    np.save(work / "fine_ab.npy", np.stack([A, B])); np.save(work / "fine.npy", F)
    print("done", flush=True)


def need(depth):
    """Per spot, the nearest wall of its worst heading (the nearest tenth of a
    90 degree view, units), then the mean over its 16 worst headings (for ties)."""
    view = (np.arange(64)[:, None] * 4 + np.arange(-32, 32)) % 256
    a = np.concatenate([np.partition((depth[i:i + 512].astype(np.float32) * 8 + 4)[:, view], 6, axis=2)[:, :, 6]
                        for i in range(0, len(depth), 512)])
    return a.min(1), np.sort(a, 1)[:, :16].mean(1)


def whole_map(o, mb, src, work):
    """Every area: its spots and its fine spots' quarters rendered to disk (4 bits a
    channel), then fitted together (cells only follow neighbours of their own area)."""
    import torch
    cfg = mb.load_cfg(o.cfg); hd = cfg["headings"]; q = cfg["spacing"] / 4
    nodes = mb.load_nodes(str(src))
    area = np.load(src / "areas.npz")["area"]
    w, tie = need(np.load(o.depth))
    F = np.sort(np.lexsort((tie, w))[:o.fine_spots])
    H = np.load(src / "view_hash.npy", mmap_mode="r")
    parts = [(a, work / ("area%d" % a)) for a in np.argsort(np.bincount(area)) if o.only < 0 or a == o.only]
    plan = {a: (np.nonzero(area == a)[0], F[area[F] == a]) for a, _ in parts}
    total = sum(len(i) + 4 * len(f) for i, f in plan.values())
    print("%d spots, %d of them fine (walls within %.0f units): %d view spots" % (
        sum(len(i) for i, _ in plan.values()), sum(len(f) for _, f in plan.values()), w[F].max(), total), flush=True)
    t0, shot = time.time(), 0
    left = sum(len(plan[a][0]) + 4 * len(plan[a][1]) for a, d in parts if not (d / "rendered.json").exists())
    for a, d in parts:
        ids, f = plan[a]
        if (d / "rendered.json").exists():
            assert np.array_equal(np.load(d / "ids.npy"), ids) and np.array_equal(np.load(d / "fine.npy"), f), "another plan: use a new --work"
            continue
        d.mkdir(parents=True, exist_ok=True)
        np.save(d / "ids.npy", ids); np.save(d / "fine.npy", f)
        todo = [(i, *nodes[c][1:]) for i, c in enumerate(ids)]
        todo += [(len(ids) + 4 * i + k, nodes[c][1] + (q if k & 1 else -q), nodes[c][2] - (q if k & 2 else -q), nodes[c][3])
                 for i, c in enumerate(f) for k in range(4)]
        same = 0
        V = np.lib.format.open_memmap(str(d / "v16.npy"), mode="w+", dtype=np.uint16, shape=(len(todo), hd, 144, 160))
        for k, h, img in mb.stream_views(o.soup, cfg, todo, str(d / "nodes.txt"), tracer="optix"):
            p = (img.astype(np.uint16) + 8) // 17  # round, not floor (floor darkens ~half a step)
            V[k, h] = p[..., 0] | p[..., 1] << 4 | p[..., 2] << 8
            if k < len(ids):
                same += bool(mb.view_hash(img) == H[ids[k] * hd + h])
            if h == hd - 1:
                shot += 1
                if shot % 50 == 0:
                    print("1/2 rendering area %d: %d / %d  eta %.0f min" % (a, shot, left, (time.time() - t0) / shot * (left - shot) / 60), flush=True)
        V.flush(); del V
        print("area %d: %d of %d views match the old bake's pixels" % (a, same, len(ids) * hd), flush=True)
        json.dump({"same": same}, open(d / "rendered.json", "w"))
    mb._TT.clear(); torch.cuda.empty_cache()
    for a, d in parts:
        if not (d / "fit.npy").exists():
            print("2/2 fitting area %d (%d spots)" % (a, len(plan[a][0]) + 4 * len(plan[a][1])), flush=True)
            fit(o, mb, src, d, part=True)
            torch.cuda.empty_cache()
    if o.only >= 0:
        return
    out = Path(o.out); out.mkdir(parents=True, exist_ok=True)
    from rtx_bake import REDO_FILES
    for f in REDO_FILES:
        if (src / f).is_file() and not f.startswith("layouts"):
            shutil.copy2(src / f, out / f)
    order = np.concatenate([plan[a][1] for a, _ in parts])
    for j, f in enumerate(("layouts.npy", "layouts_b.npy")):
        L = np.empty((len(area) + 4 * len(order), hd, 360), np.uint16)
        at = len(area)
        for a, d in parts:
            R = np.load(d / "fit.npy", mmap_mode="r")[j]
            ids, fi = plan[a]
            L[ids] = R[:len(ids)]
            L[at:at + 4 * len(fi)] = R[len(ids):]; at += 4 * len(fi)
        np.save(out / f, L.reshape(-1, 360))
    np.save(out / "fine.npy", order)
    print("wrote", out, flush=True)


def graph(g, ids, F, allow):
    """Neighbours of the views shown side by side: (n + 4 len(F), 8) indices
    into ids + fine views + the spots outside (returned too), and weights."""
    pos = {int(g[y, x]): (4 * x, 4 * y) for y, x in zip(*np.nonzero(g >= 0))}
    isf = set(int(c) for c in F)
    spot, xy, kind = [], [], []                  # kind: 0 a spot, 1 a quarter, 2 a fine spot's middle (steps only)
    for c in ids:
        spot.append(int(c)); xy.append(pos[int(c)]); kind.append(2 if int(c) in isf else 0)
    for c in F:
        for k in range(4):
            x, y = pos[int(c)]
            spot.append(int(c)); xy.append((x + (1 if k & 1 else -1), y + (1 if k & 2 else -1))); kind.append(1)
    inside, ext = set(int(c) for c in ids), []
    for c in ids:
        x, y = pos[int(c)]
        for dy in range(-1, 2):
            for dx in range(-1, 2):
                q = (y // 4 + dy, x // 4 + dx)
                if 0 <= q[0] < g.shape[0] and 0 <= q[1] < g.shape[1]:
                    q = int(g[q])
                    if q >= 0 and q not in inside:
                        inside.add(q); ext.append(q); spot.append(q); xy.append(pos[q]); kind.append(0)
    m = len(spot)
    at = {}
    for i, p in enumerate(xy):
        at.setdefault(p, i)
    reach = {(0, 0): 4, (0, 1): 3, (1, 0): 3, (1, 1): 2, (2, 1): 1, (1, 2): 1}
    nb, wt = np.full((m, 8), -1), np.zeros((m, 8), np.float32)
    for i in range(m):
        c = []
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                j = at.get((xy[i][0] + dx, xy[i][1] + dy))
                if j is None or j == i or max(abs(dx), abs(dy)) > reach.get((kind[i], kind[j]), 0) or not allow(spot[i], spot[j]):
                    continue
                c.append((abs(dx) + abs(dy), j, 1. if min(abs(dx), abs(dy)) <= 1 and (dx, dy) != (1, 1) else .7))
        for k, (_, j, w) in enumerate(sorted(c)[:8]):
            nb[i, k], wt[i, k] = j, w
    col = np.full(m, -1)                         # no two neighbours change in one step
    back = [[] for _ in range(m)]
    for i in range(m):
        for j in nb[i][nb[i] >= 0]:
            back[j].append(i)
    for i in range(m):
        used = {col[j] for j in list(nb[i][nb[i] >= 0]) + back[i]}
        col[i] = next(c for c in range(99) if c not in used)
    return np.array(spot), np.array(ext, int), nb, wt, col


def floor_cells(depth, hd):
    """(spots, headings, 360) bool: the cells that show floor. depth: pack_enemy's
    table, the distance / 8 to the first wall along 256 directions at eye height."""
    x = np.arange(20) * 8 + 4 - 80
    a = np.arctan2(x, 80)
    k = (np.arange(hd)[:, None] * (256 // hd) + np.round(a / (2 * np.pi) * 256).astype(int)) % 256
    z = (depth[:, k].astype(np.float32) * 8 + 4) * np.cos(a)         # spots, headings, 20: along the view
    v = np.arange(18) * 8 + 4 - 72
    zf = np.where(v > 0, 80 * 41 / np.maximum(v, 1), 1e9)            # the floor's distance on each row
    return (zf[None, None, :, None] < z[:, :, None, :]).reshape(len(depth), hd, 360)


def fit(o, mb, src, work, part=False):
    import torch
    dev = torch.device("cuda")
    ids = np.load(work / "ids.npy")
    V = np.load(work / "v16.npy") if part else np.load(work / "views.npy", mmap_mode="r")
    g = np.array(json.load(open(src / "lattice.json"))["grid"])
    hd, n = V.shape[1], len(ids)
    LA, LB = (np.load(src / f, mmap_mode="r") for f in ("layouts.npy", "layouts_b.npy"))
    fitters, fit_of, _ = mb.fitters_for(argparse.Namespace(out=str(src), gain=.05, max_b=o.max_b), dev)
    na = len(fitters) // 2
    F = np.load(work / "fine.npy") if o.fine or part else np.zeros(0, np.int64)
    spot, ext, nb, wt, col = graph(g, ids, F, lambda i, j: fit_of[i] % na == fit_of[j] % na)
    if part and len(F):                          # the quarters' own best tiles
        FA, FB = np.empty((2, 4 * len(F), hd, 360), np.int64)
        for k in range(4 * len(F)):
            p = V[len(ids) + k]
            FA[k], FB[k] = fitters[fit_of[F[k // 4]]].run((np.stack([p & 15, p >> 4 & 15, p >> 8], -1) * 17).astype(np.uint8))[:2]
    elif len(F):
        V = [V, np.load(work / "views_fine.npy", mmap_mode="r")]
        FA, FB = np.load(work / "fine_ab.npy").astype(np.int64)
    n0, n = n, n + 4 * len(F)
    sp = spot[:n]
    fo = fit_of[sp]
    nbi = torch.from_numpy(nb[:n]).to(dev)
    wt = torch.from_numpy(wt[:n]).to(dev)
    colour = torch.from_numpy(col[:n]).to(dev)

    def images(sel, h):
        if not len(F):
            return np.array(V[sel, h])
        return np.concatenate([np.array(V[0][sel[sel < n0], h]), np.array(V[1][sel[sel >= n0] - n0, h])])
    luma = torch.tensor(mb.LUMA, device=dev)

    def truth(sel, h, k):                        # mb.truth_features on the GPU, from the 4-bit views
        out = []
        for q in range(0, len(sel), 256):
            p = torch.from_numpy(V[sel[q:q + 256], h].astype(np.int32)).to(dev)
            rgb = torch.stack([p & 15, p >> 4 & 15, p >> 8], -1).float()
            rgb = rgb.reshape(-1, 18, 8, 20, 8, 3).permute(0, 1, 3, 2, 4, 5).reshape(-1, 64, 3)
            y = rgb @ luma
            f = torch.stack([y, .5 * (rgb[..., 0] - y), .5 * (rgb[..., 2] - y)], 2)
            for c, e in fitters[k].anim or []:
                f[((rgb - torch.from_numpy(c).to(dev)).abs() < 1e-3).all(-1)] = torch.from_numpy(mb.vp.sentinel(e)).to(dev)
            out.append(f.reshape(-1, 360, 192))
        return torch.cat(out)
    cand = [torch.from_numpy(f.cand).to(dev) for f in fitters]
    K = [f.K for f in fitters]
    lams = [float(v) for v in o.lam.split(",")]
    FL = floor_cells(np.load(o.depth, mmap_mode="r")[sp], hd) if o.lam_floor else None
    rep = {l: np.zeros(6) for l in [0.] + lams}
    outA = {lams[-1]: np.empty((n, hd, 360), np.uint16)}
    outB = {lams[-1]: np.empty((n, hd, 360), np.uint16)}

    def index(w, k):                        # a name word -> candidate row (slot + flips), -1 when not this fitter's
        s = w & 511
        return torch.where(s < K[k], s + K[k] * ((w >> 9) & 3), -1)

    groups = [(k, torch.from_numpy(np.nonzero(fo == k)[0]).to(dev)) for k in np.unique(fo)]
    t0 = time.time()
    hs = range(0, hd, o.every)
    assert part or not o.out or o.every == 1
    for h in hs:
        T = torch.empty((n, 360, 192), device=dev)
        for k, sel in groups:
            T[sel] = truth(sel.cpu().numpy(), h, k) if part else torch.from_numpy(mb.truth_features(images(sel.cpu().numpy(), h), fitters[k].anim or [])).to(dev).reshape(-1, 360, 192)

        def err(sel, k, wa, wb):            # (m, 360) words -> error per pixel
            ia, ib = index(wa, k), index(wb, k)
            e = torch.empty(wa.shape, device=dev)
            for q in range(0, len(sel), 256):
                s = slice(q, q + 256)
                d = (cand[k][ia[s].clamp_min(0)] + cand[k][ib[s].clamp_min(0)]) * .5 - T[sel[s]]
                e[s] = (d * d).sum(-1) / 64
            return torch.where((ia < 0) | (ib < 0), float("inf"), e)

        A0, B0 = [torch.from_numpy(np.concatenate([np.array(L[ids * hd + h]).astype(np.int64)] + ([X[:, h]] if len(F) else []) +
                                                  [np.array(L[ext * hd + h]).astype(np.int64)])).to(dev)
                  for L, X in ((LA, FA if len(F) else None), (LB, FB if len(F) else None))]
        e0 = torch.empty((n, 360), device=dev)
        for k, sel in groups:
            e0[sel] = err(sel, k, A0[sel], B0[sel])

        # the best single tile, the choice that costs no B patch
        S = torch.empty((n, 360), dtype=torch.int64, device=dev); eS = torch.empty((n, 360), device=dev)
        for k, sel in groups:
            w = torch.from_numpy(fitters[k].word(np.arange(4 * K[k])).astype(np.int64)).to(dev)
            cn = (cand[k] ** 2).sum(1)
            for q in range(0, len(sel), 64):
                t = T[sel[q:q + 64]].reshape(-1, 192)
                S[sel[q:q + 64]] = w[(cn - 2 * t @ cand[k].T).argmin(1)].reshape(-1, 360)
            eS[sel] = err(sel, k, S[sel], S[sel])

        def measure(l, A, B, e):
            m = nbi[:, :4]; ok = (m >= 0) & (m < n)
            cA = (A[m.clamp_min(0)] != A[:n, None]).float().mean(-1)[ok].mean()
            cB = (B[m.clamp_min(0)] != B[:n, None]).float().mean(-1)[ok].mean()
            either = ((A[m.clamp_min(0)] != A[:n, None]) | (B[m.clamp_min(0)] != B[:n, None])).float().mean(-1)[ok].mean()
            rep[l] += np.array([float(v) for v in (e.mean(), cA, cB, either, (A[:n] != B[:n]).sum(1).float().mean(),
                                                  torch.quantile((e.mean(1) - e0.mean(1)), .99))]) / len(hs)
        measure(0., A0, B0, e0)
        A, B, e = A0.clone(), B0.clone(), e0.clone()
        fl = torch.from_numpy(FL[:, h]).to(dev) if o.lam_floor else None
        mu = torch.full((n, 1), .05, device=dev)    # a view's price of a B patch, raised until max_b fit
        for l in sorted(lams):              # each step starts from the last one's answer
            lc = torch.full((n, 360), l, device=dev)
            if fl is not None:
                lc = torch.where(fl, min(l, o.lam_floor), lc)
            for sweep in range(o.sweeps):
                for c in range(int(col.max()) + 1):
                    for k, gs in groups:
                        sel = gs[colour[gs] == c]
                        if not len(sel):
                            continue
                        N = nbi[sel]; w = wt[sel]
                        PA, PB = A[N.clamp_min(0)], B[N.clamp_min(0)]        # m 8 360
                        key = PA * 65536 + PB

                        def cost(wa, wb, er):
                            q = (wa * 65536 + wb)[:, None]
                            return er + mu[sel] * (wa != wb) + lc[sel] * ((key != q) * w[..., None]).sum(1)
                        best = cost(A[sel], B[sel], e[sel]); bA, bB, be = A[sel].clone(), B[sel].clone(), e[sel].clone()
                        for wa, wb, er in [(A0[sel], B0[sel], e0[sel]), (S[sel], S[sel], eS[sel]), (A[sel], A[sel], None)] + [(PA[:, j], PB[:, j], None) for j in range(8)]:
                            if er is None:
                                er = err(sel, k, wa, wb)
                            q = cost(wa, wb, er)
                            m = q < best - 1e-6
                            best = torch.where(m, q, best); be = torch.where(m, er, be)
                            bA = torch.where(m, wa, bA); bB = torch.where(m, wb, bB)
                        A[sel], B[sel], e[sel] = bA, bB, be
                nb_ = (A[:n] != B[:n]).sum(1, keepdim=True)
                mu = torch.where(nb_ > o.max_b, mu * 1.35, torch.where(nb_ < .9 * o.max_b, (mu * .9).clamp_min(.05), mu))
            # what is still over the limit: the patches that help least become single tiles
            for k, sel in groups:
                eA = err(sel, k, A[sel], A[sel]); one = eA <= eS[sel]
                wS, e1 = torch.where(one, A[sel], S[sel]), torch.where(one, eA, eS[sel])
                two = A[sel] != B[sel]
                rank = torch.where(two, e1 - e[sel], -float("inf")).argsort(1, descending=True).argsort(1)
                cut = two & (rank >= o.max_b)
                A[sel], B[sel], e[sel] = torch.where(cut, wS, A[sel]), torch.where(cut, wS, B[sel]), torch.where(cut, e1, e[sel])
            measure(l, A, B, e)
            if l in outA:
                outA[l][:, h] = A[:n].cpu().numpy(); outB[l][:, h] = B[:n].cpu().numpy()
        if h % 8 == 7:
            print("heading %d / %d  %.0fs" % (h + 1, hd, time.time() - t0), flush=True)
    print("   lam  err/px  A changed  B changed  either  B patches  p99 view err rise")
    for l, r in rep.items():
        print("%6.2f  %6.3f  %8.1f%%  %8.1f%%  %5.1f%%  %9.1f  %6.3f" % (l, r[0], 100 * r[1], 100 * r[2], 100 * r[3], r[4], r[5]))
    json.dump({str(l): r.tolist() for l, r in rep.items()}, open(work / "report.json", "w"))
    if part:
        np.save(work / "fit.tmp.npy", np.stack([outA[lams[-1]], outB[lams[-1]]]))
        os.replace(work / "fit.tmp.npy", work / "fit.npy")
    elif o.out:
        out = Path(o.out); l = lams[-1]
        assert out.resolve() != src.resolve()
        if not out.exists():
            out.mkdir(parents=True)
            from rtx_bake import REDO_FILES
            for f in REDO_FILES:
                if (src / f).is_file():
                    shutil.copy2(src / f, out / f)
        v = (ids[:, None] * hd + np.arange(hd)).reshape(-1)
        for f, a in (("layouts.npy", outA[l]), ("layouts_b.npy", outB[l])):
            m = np.lib.format.open_memmap(str(out / f), mode="r+")
            m[v] = a[:n0].reshape(-1, 360); m.flush()
            if len(F):                           # the quarter views follow the spots' own
                m = np.concatenate([np.array(m), a[n0:].reshape(-1, 360)])
                np.save(out / ("fine_" + f), m); del m
        if len(F):
            for f in ("layouts.npy", "layouts_b.npy"):
                os.replace(out / ("fine_" + f), out / f)
            np.save(out / "fine.npy", F)
        print("wrote", out, "lam", l)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["render", "fine", "fit", "map"])
    p.add_argument("--from", dest="src", required=True); p.add_argument("--work", required=True)
    p.add_argument("--box", default=""); p.add_argument("--lam", default="0.1,0.3,1"); p.add_argument("--out", default="")
    p.add_argument("--lam-floor", type=float, default=0, help="fit: the most lam a floor cell gets (needs --depth)")
    p.add_argument("--depth", default="", help="depth.npy of a pack with monsters")
    p.add_argument("--near", type=float, default=44, help="fine: a wall this near makes a spot fine (units)")
    p.add_argument("--fine", action="store_true", help="fit: with the fine mode's quarter views")
    p.add_argument("--fine-spots", type=int, default=1300, help="map: how many spots, tightest first, get half spacing")
    p.add_argument("--only", type=int, default=-1, help="map: one area only")
    p.add_argument("--every", type=int, default=1, help="fit: measure every Nth heading only")
    p.add_argument("--sweeps", type=int, default=10); p.add_argument("--max-b", type=int, default=64)
    p.add_argument("--cfg", default=str(HERE / "scenes/e1m1_route12.json")); p.add_argument("--soup", default="")
    o = p.parse_args()
    from rtx_bake import SCENES, ROOT
    o.soup = o.soup or str(ROOT / "build/meshbake" / SCENES["route12"][0])
    os.chdir(ROOT)
    import rtx_meshbake as mb
    {"render": render, "fine": fine, "fit": fit, "map": whole_map}[o.mode](o, mb, Path(o.src).resolve(), Path(o.work).resolve())


if __name__ == "__main__":
    main()
