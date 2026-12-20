"""Hot slots: quality-scored tile swapping, the bake side (one box of a bake).

Today every view of an area draws from one fixed set of 360 tiles: 200
shared, 160 the area's own. Here 64 of the area's own slots become HOT: what
they hold depends on where the player stands and looks. The other 296 stay
put and every view's base layout uses only them. A ROM pool of better tiles
feeds the hot slots:

  pain     every cell of every view: the base fit's error x importance
           (edges and texture detail of the true render, nearness, a little
           screen-centre weight)
  pool     --pool tiles from k-means over the painful cells (weighted by pain)
  gains    per spot and 45 degree sector: how much pain each pool tile takes
           away, summed over the sector's 8 headings; then blurred over the
           spot grid so neighbours want the same tiles (tiles pile up as you
           walk toward a wall)
  homes    every pool tile gets one home slot (0..63): tiles that two spots'
           lists both want rank against each other, a greedy colouring that
           keeps strong co-listed tiles apart
  lists    per spot+sector: the best tile of each home slot, best first: the
           runtime's wish list (it writes the first ones not loaded)
  upgrades per view: up to --cap cells that a listed tile fixes best, as a
           name word on the hot slot (same word in A and B, no dither there)

The runtime shows an upgrade only once its tile is in its home slot, and
writes a slot only when what it holds is not on the current list, so a swap
never changes a cell on screen.

  hotswap.py render --from BAKE --work DIR --box X0,Y0,X1,Y1
  hotswap.py fit    --from BAKE --work DIR --depth D.npy [--pool 1024 --cap 32]
  hotswap.py sim    --from BAKE --work DIR --depth D.npy --path P.json [--video OUT.mp4]

Everything a run makes stays in --work: v16.npy (views, 4 bits a channel),
ids.npy, base_ab.npy, today_ab.npy, pool.npy, homes.npy, lists.npy,
upgrades.npz, report.json, sheet.png.
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "freeroam")]
HOT = 64
SECT = 8


# ---------------------------------------------------------------- helpers
def grid_of(src):
    return np.array(json.load(open(src / "lattice.json"))["grid"])


def spots_in(src, box):
    g = grid_of(src)
    x0, y0, x1, y1 = box
    s = g[y0:y1 + 1, x0:x1 + 1]
    return np.sort(s[s >= 0])


def rgb_of(v16):
    return (np.stack([v16 & 15, v16 >> 4 & 15, v16 >> 8 & 15], -1) * 17).astype(np.uint8)


def importance(img, dist):
    """(n,144,160,3) uint8 truth, (n,360) distance units -> (n,360) weight."""
    y = img.astype(np.float32) @ np.array([.299, .587, .114], np.float32) / 17.0
    gx = np.abs(np.diff(y, axis=2, append=y[:, :, -1:]))
    gy = np.abs(np.diff(y, axis=1, append=y[:, -1:, :]))
    g = (gx + gy).reshape(len(y), 18, 8, 20, 8).mean((2, 4)).reshape(len(y), 360)   # luma steps a pixel
    detail = 1.0 + np.minimum(g / 1.5, 2.0)                       # flat 1 .. busy/edgy 3
    near = np.clip(96.0 / np.maximum(dist, 1.0), 0.5, 3.0)        # a wall 32 units away counts 3x
    rr = np.hypot(*np.meshgrid((np.arange(20) - 9.5) / 10, (np.arange(18) - 8.5) / 9)).reshape(1, 360)
    centre = 1.0 + 0.25 * (1 - np.clip(rr, 0, 1))
    return (detail * near * centre).astype(np.float32)


def cell_dist(depth, hd):
    """depth: (spots, 256) distance / 8 to the first wall at eye height ->
    (spots, hd, 360) distance of what each cell shows (wall, or floor/ceiling
    by its row). Same geometry as steady.floor_cells."""
    x = np.arange(20) * 8 + 4 - 80
    a = np.arctan2(x, 80)
    k = (np.arange(hd)[:, None] * (256 // hd) + np.round(a / (2 * np.pi) * 256).astype(int)) % 256
    z = (depth[:, k].astype(np.float32) * 8 + 4) * np.cos(a)        # spots, hd, 20
    v = np.abs(np.arange(18) * 8 + 4 - 72)
    zf = 80 * 41 / np.maximum(v, 1)                                  # floor / ceiling distance by row
    return np.minimum(zf[None, None, :, None], z[:, :, None, :]).reshape(len(depth), hd, 360)


def load_mb():
    from rtx_bake import ROOT
    os.chdir(ROOT)
    import rtx_meshbake as mb
    return mb


# ---------------------------------------------------------------- render
def render(o, src, work):
    mb = load_mb()
    from rtx_bake import SCENES, ROOT
    soup = o.soup or str(ROOT / "build/meshbake" / SCENES["route12"][0])
    cfg = mb.load_cfg(o.cfg)
    hd = cfg["headings"]
    nodes = mb.load_nodes(str(src))
    ids = spots_in(src, [int(v) for v in o.box.split(",")])
    work.mkdir(parents=True, exist_ok=True)
    if (work / "rendered.json").exists():
        print("already rendered", flush=True)
        return
    np.save(work / "ids.npy", ids)
    json.dump({"box": o.box}, open(work / "box.json", "w"))
    V = np.lib.format.open_memmap(str(work / "v16.npy"), mode="w+", dtype=np.uint16, shape=(len(ids), hd, 144, 160))
    H = np.load(src / "view_hash.npy", mmap_mode="r")
    at = {int(k): i for i, k in enumerate(ids)}
    t0, same, done = time.time(), 0, 0
    print("rendering %d spots x %d headings" % (len(ids), hd), flush=True)
    for k, h, img in mb.stream_views(soup, cfg, [nodes[i] for i in ids], str(work / "nodes.txt"), tracer="optix"):
        p = (img.astype(np.uint16) + 8) // 17  # round, not floor: floor darkened every target by ~half a step
        V[at[k], h] = p[..., 0] | p[..., 1] << 4 | p[..., 2] << 8
        same += bool(mb.view_hash(img) == H[k * hd + h])
        if h == hd - 1:
            done += 1
            if done % 50 == 0:
                print("spot %d / %d  eta %.1f min" % (done, len(ids), (time.time() - t0) / done * (len(ids) - done) / 60), flush=True)
    V.flush()
    json.dump({"same": same, "views": len(ids) * hd}, open(work / "rendered.json", "w"))
    print("done: %d of %d views match the bake's pixels" % (same, len(ids) * hd), flush=True)


# ---------------------------------------------------------------- fit
def fit(o, src, work):
    import torch
    mb = load_mb()
    vp = mb.vp
    import areas as A
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    t0 = time.time()

    def say(s):
        print("[%5.0fs] %s" % (time.time() - t0, s), flush=True)
    ids = np.load(work / "ids.npy")
    V = np.load(work / "v16.npy", mmap_mode="r")
    n, hd = V.shape[:2]
    ar = A.load(str(src))
    area = ar["area"][ids]
    a = int(np.bincount(area).argmax())
    assert (area == a).all() and not ar["buffer"][ids].any(), "the box must lie inside one area, off its buffer"
    rgb, anim = ar["rgb15"][a], ar["anim"][a]
    full = A.vocab_of(ar, a)                                  # (360, 65): VRAM slots 0..359
    LA, LB = (np.load(src / f, mmap_mode="r") for f in ("layouts.npy", "layouts_b.npy"))
    rows = (ids[:, None] * hd + np.arange(hd)).reshape(-1)
    TA, TB = np.array(LA[rows]).reshape(n, hd, 360), np.array(LB[rows]).reshape(n, hd, 360)
    np.save(work / "today_ab.npy", np.stack([TA, TB]))

    # which 64 of the area's own slots go hot: the least used ones, over the whole area
    allsp = np.nonzero(ar["area"] == a)[0]
    use = np.zeros(512, np.int64)
    for q in range(0, len(allsp), 256):
        r = (allsp[q:q + 256, None] * hd + np.arange(hd)).reshape(-1)
        for L in (LA, LB):
            use += np.bincount(np.array(L[r]).reshape(-1) & 511, minlength=512)
    own = np.arange(200, 360)
    hot_slots = np.sort(own[np.argsort(use[own], kind="stable")[:HOT]])
    static = np.setdiff1d(np.arange(360), hot_slots)
    say("area %d; hot slots: the %d least used of its own (%.1f%% of its cells today)" % (
        a, HOT, 100 * use[hot_slots].sum() / max(use[:360].sum(), 1)))

    # the base: PairSnap on the 296 static tiles, words back on their VRAM slots
    ps = mb.PairSnap(str(src), .05, o.max_b, dev, full[static], rgb, anim)
    remap = np.zeros(512, np.int64)
    remap[:len(static)] = static

    def back(w):
        w = w.astype(np.int64)
        return ((w & ~511) | remap[w & 511]).astype(np.uint16)
    # the full set's features: error of any word (A, B) against the truth
    vp.PRGB = np.asarray(rgb, np.float32)
    vp.ANIM, mb.ANIM_RGB = mb.anim_of(rgb, anim)
    FF = vp.features(full[:, 0], full[:, 1:])
    cand = torch.from_numpy(np.concatenate([vp.flip(FF, f) for f in range(4)]).astype(np.float32)).to(dev)

    def ci(w):                                  # name word -> row of cand
        w = w.long()
        return (w & 511) + 360 * ((w >> 9) & 3)

    def err(T, wa, wb):                         # T (m,192), words (m,) -> per pixel error
        d = (cand[ci(wa)] + cand[ci(wb)]) * .5 - T
        return (d * d).sum(1) / 64

    depth = np.load(o.depth, mmap_mode="r")
    dist = cell_dist(np.array(depth[ids]), hd)                   # n hd 360
    BA, BB = np.empty((2, n, hd, 360), np.uint16)
    E = np.empty((4, n, hd, 360), np.float16)                    # today, base, pain, importance
    keys, kw = [], []
    rng = np.random.default_rng(1)
    say("base fit on %d static tiles, pain map: %d views" % (len(static), n * hd))
    for i in range(n):
        img = rgb_of(np.array(V[i]))
        wa, wb = ps.run(img)[:2]
        BA[i], BB[i] = back(wa), back(wb)
        T = torch.from_numpy(mb.truth_features(img)).to(dev)
        et = err(T, torch.from_numpy(TA[i].reshape(-1).astype(np.int64)).to(dev), torch.from_numpy(TB[i].reshape(-1).astype(np.int64)).to(dev))
        eb = err(T, torch.from_numpy(BA[i].reshape(-1).astype(np.int64)).to(dev), torch.from_numpy(BB[i].reshape(-1).astype(np.int64)).to(dev))
        imp = importance(img, dist[i])
        pain = eb.cpu().numpy().reshape(hd, 360) * imp
        E[0, i], E[1, i], E[2, i], E[3, i] = et.cpu().numpy().reshape(hd, 360), eb.cpu().numpy().reshape(hd, 360), pain, imp
        # training cells for the pool: a pain-weighted sample
        p = pain.reshape(-1).astype(np.float64)
        k = rng.choice(len(p), size=min(len(p), o.sample), replace=False, p=p / p.sum()) if p.sum() > 0 else np.zeros(0, int)
        if len(k):
            Tk = T[torch.from_numpy(k).to(dev)].cpu().numpy()
            keys.append(mb.phases(Tk)[0]); kw.append(p[k])
        if (i + 1) % 100 == 0:
            say("spot %d / %d" % (i + 1, n))
    np.save(work / "base_ab.npy", np.stack([BA, BB])); np.save(work / "err.npy", E)
    keys, kw = np.concatenate(keys), np.concatenate(kw)

    # the pool: k-means over the painful cells' own tiles
    say("pool: k-means of %d tiles over %d painful cells" % (o.pool, len(keys)))
    uk, inv = np.unique(keys, axis=0, return_inverse=True)
    w = np.bincount(inv.reshape(-1), weights=kw)
    if len(uk) > o.max_train:
        s = rng.choice(len(uk), o.max_train, replace=False, p=w / w.sum())
        uk, w = uk[s], w[s]
    med, _ = vp.train(vp.features(uk[:, 0], uk[:, 1:]), w, o.pool, o.iters, np.random.default_rng(2))
    pool = np.unique(uk[med], axis=0)
    P = len(pool)
    np.save(work / "pool.npy", pool.astype(np.uint8))
    PF = vp.features(pool[:, 0], pool[:, 1:])
    pc = torch.from_numpy(np.concatenate([vp.flip(PF, f) for f in range(4)]).astype(np.float32)).to(dev)
    pcn = (pc * pc).sum(1)

    # gains: per spot, sector and pool tile
    say("gains of %d pool tiles over every view" % P)
    G = torch.zeros((n, SECT, P), dtype=torch.float32, device=dev)
    for i in range(n):
        img = rgb_of(np.array(V[i]))
        T = torch.from_numpy(mb.truth_features(img)).to(dev)
        d = pcn[None] - 2 * T @ pc.T
        dm, j = d.min(1)
        dm = (dm + (T * T).sum(1)).clamp_min(0) / 64
        eb = torch.from_numpy(E[1, i].reshape(-1).astype(np.float32)).to(dev)
        imp = torch.from_numpy(E[3, i].reshape(-1).astype(np.float32)).to(dev)
        g = (eb - dm).clamp_min(0) * imp
        sect = torch.arange(hd, device=dev).repeat_interleave(360) // (hd // SECT)
        G[i].view(-1).index_add_(0, sect * P + (j % P), g)
    G = G.cpu().numpy()

    # neighbours on the spot grid: blur the gains so lists agree along a walk
    g2 = grid_of(src)
    pos = {int(g2[y, x]): (x, y) for y, x in zip(*np.nonzero(g2 >= 0))}
    at = {int(c): i for i, c in enumerate(ids)}
    nb = np.full((n, 8), -1)
    for i, c in enumerate(ids):
        x, y = pos[int(c)]
        q = [at.get(int(g2[y + dy, x + dx]), -1) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx or dy)]
        nb[i] = q
    Gs = G.copy()
    for _ in range(o.blur):
        acc = Gs.copy()
        for k in range(8):
            m = nb[:, k] >= 0
            acc[m] += o.lam * Gs[nb[m, k]]
        Gs = acc / (1 + o.lam * (nb >= 0).sum(1))[:, None, None]
    Gs = 0.5 * Gs + 0.5 * G                     # keep each spot's own needs

    # homes: greedy colouring; co-listed strong tiles go to different slots
    say("home slots for %d tiles" % P)
    top = np.argsort(-Gs, axis=2)[:, :, :HOT * 2]           # what each list would like
    M = np.zeros((n * SECT, P), np.float32)
    r = np.repeat(np.arange(n * SECT), HOT * 2)
    M[r, top.reshape(-1)] = np.take_along_axis(Gs, top, 2).reshape(-1)
    M = np.sqrt(M)
    C = M.T @ M                                              # co-listing weight
    np.fill_diagonal(C, 0)
    tot = Gs.sum((0, 1))
    home = np.full(P, -1)
    load = np.zeros((HOT, P), np.float32)                    # per slot: co-listing with its tiles
    cnt = np.zeros(HOT)
    for t in np.argsort(-tot):
        s = int(np.argmin(load[:, t] + 1e-9 * cnt))
        home[t] = s
        load[s] += C[t]; cnt[s] += 1
    np.save(work / "homes.npy", home)

    # lists: per spot+sector, the best tile of every slot, best first
    say("wish lists")
    LST = np.full((n, SECT, HOT), -1, np.int16)
    for i in range(n):
        for s in range(SECT):
            v = Gs[i, s]
            best = np.full(HOT, -1); bv = np.zeros(HOT)
            for t in np.argsort(-v):
                if v[t] <= o.min_gain:
                    break
                if best[home[t]] < 0:
                    best[home[t]] = t; bv[home[t]] = v[t]
            o_ = np.argsort(-bv)
            sel = best[o_][bv[o_] > 0]
            LST[i, s, :len(sel)] = sel
    np.save(work / "lists.npy", LST)

    # upgrades: per view, the cells a listed tile fixes best
    say("upgrades, at most %d cells a view" % o.cap)
    UC = np.full((n, hd, o.cap), 0xFFFF, np.uint16)
    UW = np.zeros((n, hd, o.cap), np.uint16)
    UT = np.full((n, hd, o.cap), -1, np.int16)
    eh = np.empty((n, hd, 360), np.float16)
    hot_word = hot_slots[home]                                 # pool tile -> VRAM slot
    for i in range(n):
        img = rgb_of(np.array(V[i]))
        Tall = torch.from_numpy(mb.truth_features(img)).to(dev).reshape(hd, 360, 192)
        imp = E[3, i].astype(np.float32)
        for h in range(hd):
            lt = LST[i, h // (hd // SECT)]
            lt = lt[lt >= 0]
            eb = E[1, i, h].astype(np.float32)
            if not len(lt):
                eh[i, h] = eb
                continue
            c = torch.from_numpy(np.concatenate([vp.flip(PF[lt], f) for f in range(4)]).astype(np.float32)).to(dev)
            T = Tall[h]
            d = ((c * c).sum(1)[None] - 2 * T @ c.T)
            dm, j = d.min(1)
            dm = ((dm + (T * T).sum(1)).clamp_min(0) / 64).cpu().numpy()
            j = j.cpu().numpy()
            gain = (eb - dm) * imp[h]
            ok = (eb - dm > o.min_cell) & (gain > 0)
            order = np.argsort(-np.where(ok, gain, -1))[:o.cap]
            order = order[ok[order]]
            order = np.sort(order)                              # cells in screen order (gap coding)
            UC[i, h, :len(order)] = order
            tt, ff = lt[j[order] % len(lt)], j[order] // len(lt)
            UT[i, h, :len(order)] = tt
            UW[i, h, :len(order)] = (hot_word[tt] | ((ff & 1) << 9) | ((ff >> 1) << 10) | (pool[tt, 0].astype(np.int64) << 11))
            e2 = eb.copy(); e2[order] = dm[order]
            eh[i, h] = e2
    np.savez(work / "upgrades.npz", cell=UC, word=UW, tile=UT, hot_slots=hot_slots, static=static, area=a)

    # report
    pain_w = E[3].astype(np.float32)                                                  # importance
    rep = {
        "area": a, "spots": int(n), "views": int(n * hd), "pool": int(P), "hot": HOT, "cap": o.cap,
        "err_today": float(E[0].astype(np.float32).mean()), "err_base296": float(E[1].astype(np.float32).mean()),
        "err_hot_converged": float(eh.astype(np.float32).mean()),
        "pain_today": float((E[0].astype(np.float32) * pain_w).mean()),
        "pain_base296": float(E[2].astype(np.float32).mean()),
        "pain_hot_converged": float((eh.astype(np.float32) * pain_w).mean()),
        "p95_view_pain_today": float(np.quantile((E[0].astype(np.float32) * pain_w).mean(2), .95)),
        "p95_view_pain_hot": float(np.quantile((eh.astype(np.float32) * pain_w).mean(2), .95)),
        "upgrades_per_view": float((UC != 0xFFFF).sum(2).mean()),
        "list_len_mean": float((LST >= 0).sum(2).mean()),
        "rom_bytes": {"pool": int(P * 32), "lists": int((LST >= 0).sum() + n * SECT),
                      "upgrades": int(2 * (UC != 0xFFFF).sum() + n * hd)},
        "secs": round(time.time() - t0)}
    rb = rep["rom_bytes"]
    rep["rom_bytes_per_view"] = round(sum(rb.values()) / (n * hd), 1)
    rep["rom_full_map_estimate_MiB"] = round(rep["rom_bytes_per_view"] * 734016 / 2 ** 20, 1)
    json.dump(rep, open(work / "report.json", "w"), indent=1)
    np.save(work / "err_hot.npy", eh)
    for k, v in rep.items():
        print("  %-28s %s" % (k, v), flush=True)
    sheet(o, src, work, mb, full, pool, hot_slots, home, rgb)


def words_hot(BA, BB, cell, word, loaded_slots, slot_of_word):
    """Apply the upgrades whose slot is loaded with their tile."""
    A, B = BA.copy(), BB.copy()
    for c, w in zip(cell, word):
        if c == 0xFFFF:
            break
        if loaded_slots(w):
            A[c] = B[c] = w
    return A, B


def vram_vocab(full, pool, hot_slots, resident):
    """The 512-entry tile table as VRAM holds it: full set, hot slots from the pool."""
    v = np.zeros((512, 65), np.uint8)
    v[:360] = full
    for s, t in enumerate(resident):
        if t >= 0:
            v[hot_slots[s]] = pool[t]
    return v


def lcd(mb, words_a, words_b, vocab, prgb):
    a = mb.render_words(words_a, vocab, prgb).astype(np.uint16)
    b = mb.render_words(words_b, vocab, prgb).astype(np.uint16)
    return ((a + b) // 2).astype(np.uint8)


def sheet(o, src, work, mb, full, pool, hot_slots, home, rgb):
    """A contact sheet: truth | today | base (296) | hot slots full, for a few views."""
    from PIL import Image, ImageDraw
    V = np.load(work / "v16.npy", mmap_mode="r")
    TAB = np.load(work / "today_ab.npy", mmap_mode="r"); BAB = np.load(work / "base_ab.npy", mmap_mode="r")
    U = dict(np.load(work / "upgrades.npz")); LST = np.load(work / "lists.npy")
    E = np.load(work / "err.npy", mmap_mode="r")
    n, hd = V.shape[:2]
    prgb = np.asarray(rgb, np.float32)
    pv = (E[2].astype(np.float32).mean(2))                          # view pain
    pick = np.argsort(-pv.reshape(-1))[:: max(1, n * hd // 40)][:6]
    rowsimg = []
    for p in pick:
        i, h = divmod(int(p), hd)
        lt = LST[i, h // (hd // SECT)]
        res = np.full(HOT, -1)
        for t in lt[lt >= 0]:
            res[home[t]] = t
        voc = vram_vocab(full, pool, hot_slots, res)
        A, B = words_hot(BAB[0, i, h], BAB[1, i, h], U["cell"][i, h], U["word"][i, h], lambda w: True, None)
        ims = [rgb_of(np.array(V[i, h])), lcd(mb, TAB[0, i, h], TAB[1, i, h], vram_vocab(full, pool, hot_slots, np.full(HOT, -1)), prgb),
               lcd(mb, BAB[0, i, h], BAB[1, i, h], voc, prgb), lcd(mb, A, B, voc, prgb)]
        rowsimg.append(np.concatenate([np.pad(x, ((2, 2), (2, 2), (0, 0))) for x in ims], 1))
    im = Image.fromarray(np.concatenate(rowsimg, 0)).resize((4 * 164 * 2, len(rowsimg) * 148 * 2), Image.NEAREST)
    top = Image.new("RGB", (im.width, 28), (20, 20, 20))
    d = ImageDraw.Draw(top)
    for k, s in enumerate(["true render", "today (360 tiles)", "base (296 static)", "hot slots loaded"]):
        d.text((k * 328 + 8, 8), s, fill=(230, 230, 230))
    out = Image.new("RGB", (im.width, im.height + 28)); out.paste(top, (0, 0)); out.paste(im, (0, 28))
    out.save(work / "sheet.png")
    print("wrote", work / "sheet.png", flush=True)


# ---------------------------------------------------------------- sim
def sim(o, src, work):
    """The runtime's swap schedule replayed along a scripted walk: what the LCD
    shows each frame, today vs hot slots, side by side, into an mp4."""
    from PIL import Image, ImageDraw
    mb = load_mb()
    import areas as A
    ids = np.load(work / "ids.npy"); V = np.load(work / "v16.npy", mmap_mode="r")
    n, hd = V.shape[:2]
    TAB = np.load(work / "today_ab.npy", mmap_mode="r"); BAB = np.load(work / "base_ab.npy", mmap_mode="r")
    U = dict(np.load(work / "upgrades.npz")); LST = np.load(work / "lists.npy"); home = np.load(work / "homes.npy")
    pool = np.load(work / "pool.npy")
    ar = A.load(str(src)); a = int(U["area"]); rgb = ar["rgb15"][a]; full = A.vocab_of(ar, a)
    hot_slots = U["hot_slots"]; prgb = np.asarray(rgb, np.float32)
    nodes = mb.load_nodes(str(src)); xy = {k: (x, y) for k, x, y, _ in nodes}
    g = grid_of(src); at = {int(c): i for i, c in enumerate(ids)}
    depth = np.load(o.depth, mmap_mode="r")
    # heading convention, checked against the depth table: heading h looks along
    # angle sgn * 2 pi h / hd (world)
    path = json.load(open(o.path))

    def node_xy(gx, gy):
        return xy[int(g[gy, gx])]
    script = path["script"]
    start = path["start"]
    first = next(st[1] for st in script if st[0] == "walk")
    (x0, y0), (x1, y1) = node_xy(*start), node_xy(*first)
    want = np.hypot(x1 - x0, y1 - y0)
    miss = {}
    for s_ in (1, -1):
        hh = int(round(s_ * np.arctan2(y1 - y0, x1 - x0) / (2 * np.pi) * 256)) % 256
        dd = float(depth[int(g[start[1], start[0]]), hh]) * 8 + 4
        miss[s_] = abs(dd - want) if dd < want + 40 else 1e9 + dd
        print("heading sign %+d: wall ahead at %.0f units; the first walk is %.0f" % (s_, dd, want), flush=True)
    sgn = path.get("sign") or min(miss, key=miss.get)
    print("heading sign", sgn, flush=True)
    fps = 60
    frames = []                                                 # (x, y, yaw in heading terms)
    x, y = x0, y0
    yaw = np.arctan2(y1 - y0, x1 - x0) * sgn
    for st in script:
        if st[0] == "hold":
            frames += [(x, y, yaw)] * int(st[1])
        elif st[0] == "walk":
            tx, ty = node_xy(*st[1])
            v = (st[2] if len(st) > 2 else 128.0) / fps
            L = np.hypot(tx - x, ty - y)
            yaw = np.arctan2(ty - y, tx - x) * sgn
            for k in range(int(L / v)):
                frames.append((x + (tx - x) * k * v / L, y + (ty - y) * k * v / L, yaw))
            x, y = tx, ty
        elif st[0] == "turn":
            deg, rate = st[1], st[2]
            m = int(abs(deg) / rate * fps)
            for k in range(m):
                frames.append((x, y, yaw + np.radians(deg) * k / m))
            yaw += np.radians(deg)

    # replay
    resident = np.full(HOT, -1)
    voc_today = vram_vocab(full, pool, hot_slots, resident)
    shown, landed, last_pos = None, -99, None
    stats = []
    tmp = work / "sim_frames"
    tmp.mkdir(exist_ok=True)
    for old in tmp.glob("f*.png"):
        old.unlink()
    for f, (px, py, yw) in enumerate(frames):
        # nearest spot of the box
        best, bd = None, 1e18
        for c in ids:
            cx, cy = xy[int(c)]
            d = (cx - px) ** 2 + (cy - py) ** 2
            if d < bd:
                best, bd = int(c), d
        h = int(round(yw / (2 * np.pi) * hd)) % hd
        view = (best, h)
        moving = last_pos is not None and (abs(px - last_pos[0]) + abs(py - last_pos[1]) > 1e-6 or view != shown)
        last_pos = (px, py)
        if view != shown:
            shown, landed = view, f
        i = at[best]
        lt = LST[i, h // (hd // SECT)]
        lt = lt[lt >= 0]
        # the blank's swap budget: none while a name table goes out (this blank and
        # the next: A then B), a trickle while moving, lots at rest
        budget = 0 if f - landed < 2 else (o.walk_budget if moving else o.idle_budget)
        for t in lt:
            if budget <= 0:
                break
            if resident[home[t]] != t:
                resident[home[t]] = t
                budget -= 1
        listed = set(int(t) for t in lt)
        res_ok = {int(hot_slots[s]): int(t) for s, t in enumerate(resident) if t >= 0 and int(t) in listed}
        slot_tile = {int(hot_slots[home[t]]): int(t) for t in lt}

        def ok(w):
            s = int(w) & 511
            return res_ok.get(s, -2) == slot_tile.get(s, -3)
        voc = vram_vocab(full, pool, hot_slots, resident)
        Ah, Bh = words_hot(BAB[0, i, h], BAB[1, i, h], U["cell"][i, h], U["word"][i, h], ok, None)
        up = int(sum(1 for c, w in zip(U["cell"][i, h], U["word"][i, h]) if c != 0xFFFF and ok(w)))
        today = lcd(mb, TAB[0, i, h], TAB[1, i, h], voc_today, prgb)
        hot = lcd(mb, Ah, Bh, voc, prgb)
        truth = rgb_of(np.array(V[i, h]))
        loaded = len(listed & set(int(t) for t in resident if t >= 0))
        stats.append((f, best, h, loaded, len(lt), up))
        row = np.concatenate([np.pad(z, ((2, 2), (2, 2), (0, 0))) for z in (today, hot, truth)], 1)
        im = Image.fromarray(row).resize((row.shape[1] * 3, row.shape[0] * 3), Image.NEAREST)
        canvas = Image.new("RGB", (im.width, im.height + 40), (16, 16, 16))
        canvas.paste(im, (0, 40))
        d = ImageDraw.Draw(canvas)
        d.text((10, 6), "TODAY (360 fixed tiles)", fill=(235, 235, 235))
        d.text((im.width // 3 + 10, 6), "HOT SLOTS: %d/%d loaded, %d cells upgraded" % (loaded, len(lt), up), fill=(255, 220, 120))
        d.text((2 * im.width // 3 + 10, 6), "TRUE RENDER (target)", fill=(235, 235, 235))
        d.text((10, 22), "frame %d   spot %d heading %d   %s" % (f, best, h, "moving" if moving else "still"), fill=(160, 160, 160))
        canvas.save(tmp / ("f%05d.png" % f))
        if f % 120 == 0:
            print("frame %d / %d" % (f, len(frames)), flush=True)
    json.dump(stats, open(work / "sim_stats.json", "w"))
    if o.video:
        cmd = [o.ffmpeg, "-y", "-framerate", "60", "-i", str(tmp / "f%05d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", o.video]
        print(" ".join(cmd), flush=True)
        try:
            subprocess.run(cmd, check=True)
            print("wrote", o.video, flush=True)
        except (OSError, subprocess.CalledProcessError) as e:
            print("no video (%s): the frames are in %s" % (e, tmp), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["render", "fit", "sim"])
    p.add_argument("--from", dest="src", required=True); p.add_argument("--work", required=True)
    p.add_argument("--box", default="")
    p.add_argument("--depth", default="", help="depth.npy of the bake's pack (pack_enemy's wall distances)")
    p.add_argument("--pool", type=int, default=1000); p.add_argument("--cap", type=int, default=31)
    p.add_argument("--max-b", type=int, default=64); p.add_argument("--sample", type=int, default=400)
    p.add_argument("--max-train", type=int, default=150000); p.add_argument("--iters", type=int, default=8)
    p.add_argument("--blur", type=int, default=2); p.add_argument("--lam", type=float, default=0.6)
    p.add_argument("--min-gain", type=float, default=0.0); p.add_argument("--min-cell", type=float, default=0.02)
    p.add_argument("--path", default=""); p.add_argument("--video", default=""); p.add_argument("--ffmpeg", default="ffmpeg")
    p.add_argument("--walk-budget", type=int, default=3); p.add_argument("--idle-budget", type=int, default=25)
    p.add_argument("--cfg", default=str(HERE / "scenes/e1m1_route12.json")); p.add_argument("--soup", default="")
    o = p.parse_args()
    src, work = Path(o.src).resolve(), Path(o.work).resolve()
    for k in ("depth", "path", "video", "cfg", "soup"):          # load_mb() moves to the checkout root
        if getattr(o, k):
            setattr(o, k, str(Path(getattr(o, k)).resolve()))
    {"render": render, "fit": fit, "sim": sim}[o.mode](o, src, work)


if __name__ == "__main__":
    main()
