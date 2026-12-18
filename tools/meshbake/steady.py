"""Steady tiles: refit a box of a finished bake so that a cell keeps its
neighbour spots' tiles whenever they are nearly as good.

The fitter (PairSnap) picks every view's tiles on its own, so two views 12 units
apart differ in ~70% of their name-table cells even where they look the same.
Here each cell (per heading, over the spot grid) minimises
    error(tile pair) + lam * (neighbour spots showing another pair)
by sweeps over the grid: the choices are its own best pair and the pairs its
8 neighbours show now. lam is in the fitter's error unit (per pixel).

  steady.py render --from BAKE --work DIR --box GX0,GY0,GX1,GY1   (lattice cells)
  steady.py fit    --from BAKE --work DIR --lam 0.1,0.3,1         (measures only)
  steady.py fit    --from BAKE --work DIR --lam 0.3 --out NEWBAKE (and writes it)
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


def fit(o, mb, src, work):
    import torch
    dev = torch.device("cuda")
    ids = np.load(work / "ids.npy")
    V = np.load(work / "views.npy", mmap_mode="r")
    g = np.array(json.load(open(src / "lattice.json"))["grid"])
    hd, n = V.shape[1], len(ids)
    LA, LB = (np.load(src / f, mmap_mode="r") for f in ("layouts.npy", "layouts_b.npy"))
    fitters, fit_of, _ = mb.fitters_for(argparse.Namespace(out=str(src), gain=.05, max_b=o.max_b), dev)
    na = len(fitters) // 2
    fo = fit_of[ids]
    at = np.full(g.max() + 2, -1); at[ids] = np.arange(n)
    pos = {int(g[y, x]): (x, y) for y, x in zip(*np.nonzero(g >= 0))}
    xy = np.array([pos[int(k)] for k in ids])
    # neighbours inside the box (free to change) and outside (fixed); same area only,
    # since a slot number means another tile elsewhere
    nb = np.full((n, 8), -1)
    for j, (dx, dy) in enumerate(NB):
        x, y = xy[:, 0] + dx, xy[:, 1] + dy
        ok = (x >= 0) & (y >= 0) & (x < g.shape[1]) & (y < g.shape[0])
        q = np.where(ok, g[y.clip(0, g.shape[0] - 1), x.clip(0, g.shape[1] - 1)], -1)
        nb[:, j] = np.where((q >= 0) & (fit_of[q] % na == fo % na), q, -1)
    ext = np.unique(nb[(nb >= 0)]); ext = ext[at[ext] < 0]
    at[ext] = n + np.arange(len(ext))
    allid = np.concatenate([ids, ext])
    nbi = torch.from_numpy(np.where(nb >= 0, at[nb], -1)).to(dev)
    wt = torch.tensor([1., 1, 1, 1, .7, .7, .7, .7], device=dev) * (nbi >= 0)
    colour = torch.from_numpy((xy[:, 0] & 1) + 2 * (xy[:, 1] & 1)).to(dev)
    cand = [torch.from_numpy(f.cand).to(dev) for f in fitters]
    K = [f.K for f in fitters]
    lams = [float(v) for v in o.lam.split(",")]
    FL = floor_cells(np.load(o.depth, mmap_mode="r")[ids], hd) if o.lam_floor else None
    rep = {l: np.zeros(6) for l in [0.] + lams}
    outA = {l: np.empty((n, hd, 360), np.uint16) for l in lams}
    outB = {l: np.empty((n, hd, 360), np.uint16) for l in lams}

    def index(w, k):                        # a name word -> candidate row (slot + flips), -1 when not this fitter's
        s = w & 511
        return torch.where(s < K[k], s + K[k] * ((w >> 9) & 3), -1)

    groups = [(k, torch.from_numpy(np.nonzero(fo == k)[0]).to(dev)) for k in np.unique(fo)]
    t0 = time.time()
    hs = range(0, hd, o.every)
    assert not o.out or o.every == 1
    for h in hs:
        T = torch.empty((n, 360, 192), device=dev)
        for k, sel in groups:
            T[sel] = torch.from_numpy(mb.truth_features(np.array(V[sel.cpu().numpy(), h]), fitters[k].anim or [])).to(dev).reshape(-1, 360, 192)

        def err(sel, k, wa, wb):            # (m, 360) words -> error per pixel
            ia, ib = index(wa, k), index(wb, k)
            e = torch.empty(wa.shape, device=dev)
            for q in range(0, len(sel), 256):
                s = slice(q, q + 256)
                d = (cand[k][ia[s].clamp_min(0)] + cand[k][ib[s].clamp_min(0)]) * .5 - T[sel[s]]
                e[s] = (d * d).sum(-1) / 64
            return torch.where((ia < 0) | (ib < 0), float("inf"), e)

        A0 = torch.from_numpy(np.array(LA[allid * hd + h]).astype(np.int64)).to(dev)
        B0 = torch.from_numpy(np.array(LB[allid * hd + h]).astype(np.int64)).to(dev)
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
                for c in range(4):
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
            outA[l][:, h] = A[:n].cpu().numpy(); outB[l][:, h] = B[:n].cpu().numpy()
        if h % 8 == 7:
            print("heading %d / %d  %.0fs" % (h + 1, hd, time.time() - t0), flush=True)
    print("   lam  err/px  A changed  B changed  either  B patches  p99 view err rise")
    for l, r in rep.items():
        print("%6.2f  %6.3f  %8.1f%%  %8.1f%%  %5.1f%%  %9.1f  %6.3f" % (l, r[0], 100 * r[1], 100 * r[2], 100 * r[3], r[4], r[5]))
    json.dump({str(l): r.tolist() for l, r in rep.items()}, open(work / "report.json", "w"))
    if o.out:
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
            m[v] = a.reshape(-1, 360); m.flush()
        print("wrote", out, "lam", l)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["render", "fit"])
    p.add_argument("--from", dest="src", required=True); p.add_argument("--work", required=True)
    p.add_argument("--box", default=""); p.add_argument("--lam", default="0.1,0.3,1"); p.add_argument("--out", default="")
    p.add_argument("--lam-floor", type=float, default=0, help="fit: the most lam a floor cell gets (needs --depth)")
    p.add_argument("--depth", default="", help="depth.npy of a pack with monsters")
    p.add_argument("--every", type=int, default=1, help="fit: measure every Nth heading only")
    p.add_argument("--sweeps", type=int, default=10); p.add_argument("--max-b", type=int, default=64)
    p.add_argument("--cfg", default=str(HERE / "scenes/e1m1_route12.json")); p.add_argument("--soup", default="")
    o = p.parse_args()
    from rtx_bake import SCENES, ROOT
    o.soup = o.soup or str(ROOT / "build/meshbake" / SCENES["route12"][0])
    os.chdir(ROOT)
    import rtx_meshbake as mb
    (render if o.mode == "render" else fit)(o, mb, Path(o.src).resolve(), Path(o.work).resolve())


if __name__ == "__main__":
    main()
