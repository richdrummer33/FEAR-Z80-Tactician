#!/usr/bin/env python3
"""Perspective free-roam bake for any textured glTF level.

The fixed-tile-set perspective cart (docs/FREEROAM_PERSP.md, branch
amazing-faraday) was built around the Doomguy statue chamber and its
hand-designed palette. This driver feeds it from the panorama tracer instead
(tools/panobake/pano_trace.c, -planar mode), so a level mesh with textures,
sun shadows, AO and fog goes into the same runtime: a lattice of nodes, 64
true-perspective 160 x 144 views a node, every view drawn from one fixed set
of <= 384 tiles with an A/B temporal-dither name table pair.

  lattice  SOUP CFG OUT            walkable nodes in the config's region
  sample   SOUP CFG OUT [--nodes N]  trace a spread of nodes, keep the truth
  palette  OUT                     two 16-colour GG palettes from the sample
  train    OUT [--k 384]           the fixed tile set, from A and B phases
  bake     SOUP CFG OUT            stream every view: trace -> pair-snap,
                                   keeping only the two name tables
  preview  OUT VIEW...             PNGs: truth (if sampled), A, B, A+B average

Conventions (match src/main_fr_persp_gg.c): the lattice frame is the world
with y flipped (lattice y = -world y), so the runtime's "right = toward
increasing yaw" is a right turn; heading h looks along 2*pi*h/H clockwise
from +X (world), which is the tracer's convention. View v = node * H + h.

Everything a run makes lives in OUT: lattice.json, nodes.txt, map.png,
sample.npy, palettes.json, vocab.npy, layouts.npy, layouts_b.npy, report
json files and previews.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "freeroam"))
sys.path.insert(0, os.path.join(HERE, "..", "panobake"))
import vocab_probe as vp  # noqa: E402
from progress import step, report  # noqa: E402
import pack_pano as pp  # noqa: E402

W, H = 160, 144
VIEW = W * H * 3
LUMA = np.array([0.299, 0.587, 0.114], np.float32)


# --------------------------------------------------------------------------
# geometry (numpy ray casts against the soup, for the lattice only)

def read_soup_materials(path):
    """Each triangle's material index."""
    b = open(path, "rb").read()
    nmat, ntri = np.frombuffer(b, "<u4", 2, 8)
    off = 16
    for _ in range(nmat):
        _, _, w, h = np.frombuffer(b, "<u4", 4, off)
        off += 16 + int(w) * int(h) * 3
    t = np.frombuffer(b, np.dtype([("p", "<f4", 9), ("uv", "<f4", 6), ("m", "<u4")]), int(ntri), off)
    return t["m"].astype(np.int64)


def read_soup(path):
    b = open(path, "rb").read()
    assert b[:6] == b"PSOUP1"
    nmat, ntri = np.frombuffer(b, "<u4", 2, 8)
    off = 16
    for _ in range(nmat):
        _, _, w, h = np.frombuffer(b, "<u4", 4, off)
        off += 16 + int(w) * int(h) * 3
    t = np.frombuffer(b, np.dtype([("p", "<f4", 9), ("uv", "<f4", 6), ("m", "<u4")]), int(ntri), off)
    return t["p"].reshape(-1, 3, 3).astype(np.float64)


_CASTER = None


def _caster_part(job):
    return _CASTER._hit(*job)


class Caster:
    def __init__(self, tris):
        self.A = tris[:, 0]
        self.E1 = tris[:, 1] - tris[:, 0]
        self.E2 = tris[:, 2] - tris[:, 0]
        n = np.cross(self.E1, self.E2)
        self.N = n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)

    def hit(self, o, d, tmax):
        """o (n,3), d (n,3) unit -> nearest t (inf if none within tmax), tri.
        Big batches are split over all cores (fork: the workers share the
        triangles)."""
        n = len(o)
        cpus = os.cpu_count() or 1
        if n < 8192 or cpus < 2 or not hasattr(os, "fork"):
            return self._hit(o, d, tmax)
        import multiprocessing as mp
        global _CASTER
        _CASTER = self
        parts = max(cpus, 1) * 4
        cuts = np.linspace(0, n, parts + 1).astype(int)
        jobs = [(o[a:b], d[a:b], tmax) for a, b in zip(cuts[:-1], cuts[1:]) if b > a]
        with mp.get_context("fork").Pool(cpus) as pool:
            res = pool.map(_caster_part, jobs)
        return np.concatenate([r[0] for r in res]), np.concatenate([r[1] for r in res])

    def _hit(self, o, d, tmax):
        ts = np.full(len(o), np.inf)
        tri = np.full(len(o), -1)
        for a in range(0, len(o), 128):
            oo, dd = o[a:a + 128, None, :], d[a:a + 128, None, :]
            pv = np.cross(dd, self.E2[None])
            det = (self.E1[None] * pv).sum(2)
            ok = np.abs(det) > 1e-9
            inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
            tv = oo - self.A[None]
            u = (tv * pv).sum(2) * inv
            qv = np.cross(tv, self.E1[None])
            v = (qv * dd).sum(2) * inv
            t = (qv * self.E2[None]).sum(2) * inv
            good = ok & (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (t > 1e-3) & (t < tmax)
            t = np.where(good, t, np.inf)
            k = t.argmin(1)
            ts[a:a + 128] = t[np.arange(len(k)), k]
            tri[a:a + 128] = np.where(np.isfinite(ts[a:a + 128]), k, -1)
        return ts, tri


def lattice(o):
    cfg = load_cfg(o.cfg)
    tris = read_soup(o.soup)
    c = Caster(tris)
    x0, y0, x1, y1 = cfg["region"]
    sp = cfg["spacing"]
    sx, sy = cfg["start"][:2]
    # grid through the start point
    xs = sx + sp * np.arange(math.ceil((x0 - sx) / sp), math.floor((x1 - sx) / sp) + 1)
    ys = sy + sp * np.arange(math.floor((y1 - sy) / sp), math.ceil((y0 - sy) / sp) - 1, -1)  # top first
    nx, ny = len(xs), len(ys)
    X, Y = np.meshgrid(xs, ys)
    pts = np.stack([X.ravel(), Y.ravel()], 1)
    m = len(pts)
    # floor: straight down from probe_z
    # Pass through the backs of ceilings (a low corridor seen from above
    # probe_z) until an up-facing floor is hit: up to 4 layers.
    pz = float(cfg["probe_z"])
    o_ = np.column_stack([pts, np.full(m, pz)])
    t = np.full(m, np.inf)
    tri = np.full(m, -1)
    todo = np.arange(m)
    for _ in range(4):
        tt, tr = c.hit(o_[todo], np.tile([0.0, 0.0, -1.0], (len(todo), 1)), 1000.0)
        t[todo], tri[todo] = tt, tr
        back = np.isfinite(tt) & (tr >= 0) & (c.N[np.maximum(tr, 0), 2] < -0.7)
        todo2 = todo[back]
        if not len(todo2):
            break
        o_[todo2, 2] = o_[todo2, 2] - t[todo2] - 0.5
        t[todo2] = np.inf
        todo = todo2
    hit_z = o_[:, 2] - t
    t = pz - hit_z
    ok = np.isfinite(t) & (tri >= 0)
    ok &= c.N[np.maximum(tri, 0), 2] > 0.7
    if cfg.get("nowalk_materials"):          # e.g. nukage: never a place to stand
        mat = read_soup_materials(o.soup)
        ok &= ~np.isin(mat[np.maximum(tri, 0)], cfg["nowalk_materials"])
    for r in cfg.get("exclude_rects", []):    # areas left out by hand
        ok &= ~((pts[:, 0] >= r[0]) & (pts[:, 0] <= r[2]) & (pts[:, 1] >= r[1]) & (pts[:, 1] <= r[3]))
    fz = cfg["probe_z"] - np.where(ok, t, 0)
    # headroom
    up, _ = c.hit(np.column_stack([pts, fz + 1]), np.tile([0.0, 0.0, 1.0], (m, 1)), 1000.0)
    ok &= up > cfg["eye"] + 6
    # clearance: 16 horizontal rays at knee and eye height
    marg = cfg["margin"]
    for zoff in (20.0, float(cfg["eye"])):
        for k in range(16):
            a = 2 * math.pi * k / 16
            d = np.tile([math.cos(a), math.sin(a), 0.0], (m, 1))
            th, _ = c.hit(np.column_stack([pts, fz + zoff]), d, marg)
            ok &= ~np.isfinite(th)
    ok = ok.reshape(ny, nx)
    fz = fz.reshape(ny, nx)
    # connected to the start, steps <= max_step, nothing between neighbours
    gi = int(round((sx - xs[0]) / sp))
    gj = int(round((ys[0] - sy) / sp))
    assert ok[gj, gi], "start position is not walkable"
    seen = np.zeros_like(ok)
    seen[gj, gi] = True
    stack = [(gj, gi)]
    while stack:
        j, i = stack.pop()
        for dj, di in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            jj, ii = j + dj, i + di
            if not (0 <= jj < ny and 0 <= ii < nx) or seen[jj, ii] or not ok[jj, ii]:
                continue
            if abs(fz[jj, ii] - fz[j, i]) > cfg["max_step"]:
                continue
            z = max(fz[jj, ii], fz[j, i]) + 20
            d = np.array([[xs[ii] - xs[i], ys[jj] - ys[j], 0.0]]) / sp
            th, _ = c.hit(np.array([[xs[i], ys[j], z]]), d, sp)
            if np.isfinite(th[0]):
                continue
            seen[jj, ii] = True
            stack.append((jj, ii))
    grid = np.full((ny, nx), -1, int)
    nodes = []
    for j in range(ny):
        for i in range(nx):
            if seen[j, i]:
                grid[j, i] = len(nodes)
                nodes.append((xs[i], ys[j], fz[j, i] + cfg["eye"]))
    os.makedirs(o.out, exist_ok=True)
    lat = {"origin": [float(xs[0]), float(-ys[0])], "spacing": sp, "nx": nx, "ny": ny,
           "nodes": len(nodes), "grid": grid.tolist(), "headings": cfg["headings"],
           "frame": "lattice y = -world y", "start_node": int(grid[gj, gi]),
           "node_floor": [round(float(z) - cfg["eye"], 2) for _, _, z in nodes]}
    json.dump(lat, open(os.path.join(o.out, "lattice.json"), "w"))
    with open(os.path.join(o.out, "nodes.txt"), "w") as f:
        for k, (x, y, z) in enumerate(nodes):
            f.write("%d %.3f %.3f %.3f\n" % (k, x, y, z))
    img = np.zeros((ny, nx, 3), np.uint8)
    img[ok] = (60, 60, 60)
    zz = fz[seen]
    img[seen] = np.stack([np.clip(140 + 3 * zz, 0, 255), np.full(len(zz), 200), np.full(len(zz), 120)], 1)
    img[gj, gi] = (255, 0, 0)
    Image.fromarray(img).resize((nx * 6, ny * 6), Image.NEAREST).save(os.path.join(o.out, "map.png"))
    rep = {"nodes": len(nodes), "grid": [nx, ny], "views": len(nodes) * cfg["headings"],
           "start_node": lat["start_node"]}
    if nx > 255 or ny > 255:
        print("note: grid %d x %d is over 255 a side; the runtime keeps grid x/y in 16 bits" % (nx, ny))
    print(json.dumps(rep))


# --------------------------------------------------------------------------
# tracer stream

def tracer_bin():
    b = os.environ.get("PANO_TRACE")
    if b:
        return b
    if os.name == "nt":
        from rtx_bake import native_c_tracer
        return str(native_c_tracer())
    out = os.path.join(ROOT, "build", "meshbake", "pano_trace")
    src = os.path.join(ROOT, "tools", "panobake", "pano_trace.c")
    if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(src):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        subprocess.check_call(["gcc", "-std=c99", "-O3", "-march=native", "-fopenmp", "-o", out, src, "-lm"])
    return out


def sky_args(cfg, soup):
    """The config's sky image (next to the config, any PIL format) as a PPM
    beside the soup, for the tracer's -sky."""
    if not cfg.get("sky_image"):
        return []
    src = os.path.join(os.path.dirname(os.path.abspath(cfg["_path"])), cfg["sky_image"])
    dst = os.path.splitext(soup)[0] + ".sky.ppm"
    if not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
        Image.open(src).convert("RGB").save(dst)
    return ["-sky", dst]


def load_cfg(path):
    c = json.load(open(path))
    c["_path"] = path
    return c


_TT = {}


def torch_tracer(soup, cfg, extra, want):
    """The GPU tracer (torch_trace.py) when want is torch/cuda, or auto and
    CUDA is there; else None (the C tracer). Cached per (soup, args)."""
    if want == "c":
        return None
    if want == "torch-cpu":          # testing the GPU code path without a GPU
        import torch
        dev = torch.device("cpu")
    else:
        dev = pick_device("auto" if want == "auto" else ("cuda" if want in ("torch", "optix") else want))
    if dev is None:
        if want != "auto":
            sys.exit("--tracer %s: no CUDA GPU for torch" % want)
        return None
    args = list(cfg["trace"]) + sky_args(cfg, soup) + list(extra)
    key = (soup, tuple(args), str(dev), want)
    if key not in _TT:
        import rtx_trace as torch_trace
        step("light cache on the CPU (C tracer), then scene to the GPU")
        t0 = time.time()
        _TT[key] = torch_trace.TorchTracer(soup, args, cfg["focal"], W, H, cfg["headings"], dev,
                                           c_tracer=tracer_bin(), backend="optix" if want == "optix" else "torch")
        print("GPU tracer on %s ready in %.1fs" % (dev, time.time() - t0), flush=True)
    return _TT[key]


def stream_views(soup, cfg, nodes, tmp, extra=(), tracer="c"):
    """nodes: [(id, x, y, z)] -> yields (node id, heading, (H,W,3) uint8).
    tracer: c (pano_trace), auto (GPU when CUDA), torch/cuda/cuda:N."""
    tt = torch_tracer(soup, cfg, extra, tracer)
    if tt is not None:
        import rtx_trace as torch_trace
        yield from torch_trace.stream_views(tt, nodes)
        return
    with open(tmp, "w") as f:
        for k, x, y, z, *pv in nodes:
            assert not pv or not any(pv[0]), "pitched views need the GPU tracer"
            f.write("%d %.3f %.3f %.3f\n" % (k, x, y, z))
    hd = cfg["headings"]
    cmd = [tracer_bin(), soup, tmp, "-", "-planar", str(cfg["focal"]), "-headings", str(hd),
           "-w", str(W), "-h", str(H)] + cfg["trace"] + sky_args(cfg, soup) + list(extra)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=VIEW * 8)
    try:
        for k, *_ in nodes:
            for h in range(hd):
                buf = p.stdout.read(VIEW)
                assert len(buf) == VIEW, "tracer ended early"
                yield k, h, np.frombuffer(buf, np.uint8).reshape(H, W, 3)
    finally:
        p.stdout.close()
        p.wait()


def heading_pitch_px(card, headings, px):
    """A node's four cardinal pitch steps (signed, for headings 0, H/4, H/2,
    3H/4) -> each heading's pitch in px (+ up). The Game Gear runtime's
    pitch_px() (src/main_fr_persp_gg.c) is the same integer formula."""
    q = headings // 4
    sh = q.bit_length() - 1
    assert 1 << sh == q, "headings must be 4 x a power of two"
    out = []
    for h in range(headings):
        seg, f = h // q, h % q
        t = card[seg] * (q - f) + card[(seg + 1) % 4] * f
        out.append(((t + q // 2) >> sh) * px)
    return out


def load_nodes(out, pitch=False):
    """[(id, x, y, z)], or with pitch and a lattice with node_pitch
    (asylum/lattice.py) [(id, x, y, z, per-heading pitch px)]."""
    nodes = [(int(a), float(b), float(c), float(d))
             for a, b, c, d in (l.split() for l in open(os.path.join(out, "nodes.txt")))]
    if pitch:
        lat = json.load(open(os.path.join(out, "lattice.json")))
        if lat.get("node_pitch"):
            hd, px = lat["headings"], lat["pitch_px"]
            nodes = [n + (heading_pitch_px(c, hd, px),) for n, c in zip(nodes, lat["node_pitch"])]
    return nodes


def sample(o):
    cfg = load_cfg(o.cfg)
    nodes = load_nodes(o.out, pitch=True)
    pick = np.unique(np.linspace(0, len(nodes) - 1, min(o.nodes, len(nodes))).round().astype(int))
    sel = [nodes[i] for i in pick]
    hd = cfg["headings"]
    arr = np.zeros((len(sel) * hd, H, W, 3), np.uint8)
    ids = np.zeros(len(sel) * hd, np.int64)
    t0 = time.time()
    step("light cache + tracer start-up")
    for n, (k, h, img) in enumerate(stream_views(o.soup, cfg, sel, os.path.join(o.out, "sample_nodes.txt"),
                                                    tracer=o.tracer)):
        if n == 0:
            step("rendering %d sample views (%d spots x %d headings)" % (len(arr), len(sel), hd))
        arr[n] = img
        ids[n] = k * hd + h
        report(n + 1, len(arr), "spot %d / %d" % (n // hd + 1, len(sel)))
    np.save(os.path.join(o.out, "sample.npy"), arr)
    np.save(os.path.join(o.out, "sample_ids.npy"), ids)
    print(json.dumps({"sample_nodes": len(sel), "views": len(arr), "seconds": round(time.time() - t0, 1)}))


# --------------------------------------------------------------------------
# palettes, phases, features

def set_palettes(out):
    pal = json.load(open(os.path.join(out, "palettes.json")))
    vp.PRGB = np.array(pal["rgb15"], np.float32)          # (2, 16, 3) GG levels


def palette(o):
    step("reading sample views")
    arr = np.load(os.path.join(o.out, "sample.npy"), mmap_mode="r")
    rng = np.random.default_rng(1)
    pick = rng.choice(len(arr), min(len(arr), 600), replace=False)
    imgs = arr[np.sort(pick)].astype(np.float32) * (15.0 / 255.0)
    cells = imgs.reshape(len(imgs), 18, 8, 20, 8, 3).transpose(0, 1, 3, 2, 4, 5).reshape(-1, 64, 3)
    lab = pp.to_lab(cells.astype(np.float64)).astype(np.float32)
    pals = pp.solve_palettes(lab, 6, rng)
    step("neutral highlights, white sun, sort")
    rgb = [pp.snap_rgb(p).astype(int) for p in pals]
    # Highlights neutral, and a white for the sun disc: the sky and the sun
    # are a few cells of the sample, so k-means otherwise tints them (a pink
    # sky) or drops the white. The three lightest entries of each palette
    # whose channels are within 3 levels become grey; the lightest entry of
    # the lighter palette becomes white.
    for r in rgb:
        for i in np.argsort(-(r @ np.array([0.299, 0.587, 0.114])))[:3]:
            if r[i].max() - r[i].min() <= 3:
                r[i] = int(round(r[i].mean()))
    hi = max(range(2), key=lambda q: rgb[q].sum(1).max())
    rgb[hi][rgb[hi].sum(1).argmax()] = 15
    if getattr(o, "sun", ""):
        # the sun's yellow: a few pixels of the sample, so k-means drops it;
        # it takes the place of the lighter palette's entry nearest to it
        # (not the white)
        sun = np.array([int(v) for v in o.sun.split(",")])
        dist = np.abs(rgb[hi] - sun).sum(1)
        dist[rgb[hi].sum(1).argmax()] = 99
        rgb[hi][dist.argmin()] = sun
    for r in rgb:                      # keep entries distinct
        seen = set()
        for i in range(len(r)):
            while tuple(r[i]) in seen:
                r[i] = np.maximum(r[i] - 1, 0)
            seen.add(tuple(r[i]))
    # darkest first in each palette (entry 0 is also the backdrop colour)
    rgb = [r[np.argsort(r @ np.array([0.299, 0.587, 0.114]))] for r in rgb]
    cram = [int((b << 8) | (g << 4) | r) for p in rgb for r, g, b in p]
    json.dump({"rgb15": [r.tolist() for r in rgb], "cram": cram},
              open(os.path.join(o.out, "palettes.json"), "w"), indent=1)
    print("palettes:", [[tuple(int(x) for x in c) for c in r] for r in rgb])


def anim_of(rgb15, entries):
    """areas.npz anim row -> {entry: k} and [(GG rgb, k)] for vp.ANIM / anim_truth."""
    ent = {int(e): k for k, e in enumerate(entries) if e >= 0}
    return ent, [(np.asarray(rgb15[0][e], np.float32), k) for e, k in ent.items()]


ANIM_RGB = None     # [(GG rgb, k)]: the animated colours of the palettes in use (vp.ANIM)


def truth_features(imgs, anim=None):
    """(n, H, W, 3) uint8 -> (n*360, 192) float32 vp features, cell-major.
    Pixels in an animated colour exactly get its sentinel (vp.ANIM)."""
    anim = ANIM_RGB if anim is None else anim
    n = len(imgs)
    rgb = imgs.reshape(n, 18, 8, 20, 8, 3).transpose(0, 1, 3, 2, 4, 5).reshape(n * 360, 64, 3)
    rgb = rgb.astype(np.float32) * (1.0 / 17.0)
    y = rgb @ LUMA
    f = np.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], 2)
    for c, k in anim or ():
        f[(np.abs(rgb - c) < 1e-3).all(-1)] = vp.sentinel(k)
    return f.reshape(n * 360, 192)


def pal_features():
    """(2, 16, 3) feature vector of each palette entry."""
    rgb = vp.PRGB
    y = rgb @ LUMA
    f = np.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], -1)
    for e, k in (vp.ANIM or {}).items():
        f[0, e] = vp.sentinel(k)
    return f


def phases(T):
    """Truth features (m,192) -> A and B keys (m,65) each: per cell the
    palette whose nearest-entry error is least; A = nearest entry per pixel,
    B = the entry whose average with A is nearest the truth."""
    PF = pal_features()
    t = T.reshape(-1, 64, 1, 3)
    keys = []
    best = None
    for p in range(2):
        d = ((t - PF[p][None, None]) ** 2).sum(-1)              # m 64 16
        a = d.argmin(-1)
        ea = d.min(-1).sum(-1)
        mix = (PF[p][a][:, :, None, :] + PF[p][None, None]) * 0.5
        b = ((mix - t) ** 2).sum(-1).argmin(-1)
        if best is None:
            best = (ea, np.zeros(len(T), np.uint8), a, b)
        else:
            w = ea < best[0]
            best = (np.where(w, ea, best[0]), np.where(w, 1, best[1]).astype(np.uint8),
                    np.where(w[:, None], a, best[2]), np.where(w[:, None], b, best[3]))
    _, p, a, b = best
    for e in (a, b):
        keys.append(np.concatenate([p[:, None], e.astype(np.uint8)], 1))
    return keys


def train(o):
    set_palettes(o.out)
    arr = np.load(os.path.join(o.out, "sample.npy"), mmap_mode="r")
    rng = np.random.default_rng(2)
    pick = np.sort(rng.choice(len(arr), min(len(arr), o.views), replace=False))
    keys = []
    step("A/B dither keys for %d views" % len(pick))
    for a in range(0, len(pick), 200):
        ka, kb = phases(truth_features(arr[pick[a:a + 200]]))
        keys += [ka, kb]
        report(min(a + 200, len(pick)), len(pick))
    step("counting distinct tiles")
    key = np.concatenate(keys)
    uniq, cnt = np.unique(key, axis=0, return_counts=True)
    flat = (uniq[:, 1:] == uniq[:, 1:2]).all(1)
    rgb = vp.PRGB[uniq[:, 0], uniq[:, 1]]
    seen, keep = set(), []
    for i in np.nonzero(flat)[0][np.argsort(-cnt[flat])]:
        c = tuple(rgb[i])
        if c not in seen:
            seen.add(c)
            keep.append(i)
    keep = keep[:o.max_flat]
    rest = np.nonzero(~flat)[0]
    F = vp.features(uniq[rest, 0], uniq[rest, 1:])
    w = cnt[rest].astype(np.float64)
    if len(rest) > o.max_train:              # weighted subsample for speed
        s = rng.choice(len(rest), o.max_train, replace=False, p=w / w.sum())
        rest, F, w = rest[s], F[s], np.ones(len(s))
    med, _ = vp.train(F, w, o.k - len(keep), o.iters, np.random.default_rng(1))
    vocab = np.unique(np.concatenate([uniq[keep], uniq[rest[med]]]), axis=0)
    np.save(os.path.join(o.out, "vocab.npy"), vocab)
    rep = {"views": len(pick), "cells": int(len(key)), "distinct_tiles": int(len(uniq)),
           "flat_tiles": len(keep), "k": int(len(vocab))}
    json.dump(rep, open(os.path.join(o.out, "vocab.json"), "w"), indent=1)
    print(json.dumps(rep))


# --------------------------------------------------------------------------
# streamed pair-snap

def keep_top(use, gain, max_b):
    """Per view (row), keep only the max_b used cells with the most gain."""
    g = np.where(use, gain, -np.inf)
    order = np.argsort(-g, 1, kind="stable")
    rank = np.empty_like(order)
    np.put_along_axis(rank, order, np.arange(use.shape[1])[None].repeat(len(use), 0), 1)
    return use & (rank < max_b)


def pick_device(want):
    """"cpu" -> None (numpy); "cuda"/"auto" -> a torch device when there is
    one. auto falls back to numpy quietly; cuda insists."""
    if want == "cpu":
        return None
    try:
        import torch
    except ImportError:
        if want == "auto":
            return None
        sys.exit("--device %s: PyTorch is not installed (see tools/meshbake/LOCAL_GPU.md)" % want)
    if want == "auto":
        return torch.device("cuda") if torch.cuda.is_available() else None
    if want.startswith("cuda") and not torch.cuda.is_available():
        sys.exit("--device %s: torch sees no CUDA GPU" % want)
    return torch.device(want)


class PairSnap:
    def __init__(self, out, gain, max_b, device=None, vocab=None, prgb=None, anim=None):
        """vocab, prgb: a tile set and palettes of its own (areas.py), not OUT's;
        anim: its palette's animated entries (areas.npz anim row)."""
        if prgb is not None:
            vp.PRGB = np.asarray(prgb, np.float32)
        else:
            set_palettes(out)
        vp.ANIM, self.anim = anim_of(prgb, anim) if (anim is not None and prgb is not None) else (None, None)
        self.vocab = np.load(os.path.join(out, "vocab.npy")) if vocab is None else np.asarray(vocab)
        self.K = len(self.vocab)
        assert self.K <= 384, "dither needs VRAM 0x3000 for the B table"
        VF = vp.features(self.vocab[:, 0], self.vocab[:, 1:])
        vp.ANIM = None
        self.cand = np.concatenate([vp.flip(VF, f) for f in range(4)]).astype(np.float32)
        self.gain, self.max_b = gain, max_b
        self.dev = device
        if device is not None:
            self._torch_init()

    # -- torch path (GPU): same maths as run(), everything stays on device --
    def _torch_init(self):
        import torch
        self.torch = torch
        d = self.dev
        self.tc = torch.from_numpy(self.cand).to(d)
        self.tcn = (self.tc * self.tc).sum(1)
        self.twords = torch.from_numpy(self.word(np.arange(4 * self.K)).astype(np.int32)).to(d)
        self.tluma = torch.from_numpy(LUMA).to(d)

    def _tnear(self, x):
        d = self.tcn[None, :] - 2.0 * (x @ self.tc.T)
        dm, i = d.min(1)
        return i, (dm + (x * x).sum(1)).clamp_min(0)

    def _run_torch(self, imgs):
        torch = self.torch
        n = len(imgs)
        x = torch.from_numpy(np.array(imgs, copy=True)).to(self.dev, non_blocking=True)
        rgb = x.reshape(n, 18, 8, 20, 8, 3).permute(0, 1, 3, 2, 4, 5).reshape(n * 360, 64, 3)
        rgb = rgb.float() * (1.0 / 17.0)
        y = rgb @ self.tluma
        T = torch.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], 2)
        for cc, k in self.anim or ():
            hit = ((rgb - torch.from_numpy(cc).to(self.dev)).abs() < 1e-3).all(-1)
            T[hit] = torch.from_numpy(vp.sentinel(k)).to(self.dev)
        T = T.reshape(n * 360, 192)
        c = self.tc
        s1, d1 = self._tnear(T)
        a, _ = self._tnear(2 * T - c[s1])
        b = a
        a, _ = self._tnear(2 * T - c[b])
        b, _ = self._tnear(2 * T - c[a])
        dp = (((c[a] + c[b]) * 0.5 - T) ** 2).sum(1)
        e1 = (d1 / 64.0).reshape(n, 360)
        ep = (dp / 64.0).reshape(n, 360)
        gain = e1 - ep
        use = gain >= self.gain
        g = torch.where(use, gain, torch.full_like(gain, -float("inf")))
        order = torch.argsort(-g, dim=1, stable=True)
        rank = torch.empty_like(order)
        rank.scatter_(1, order, torch.arange(360, device=self.dev).expand(n, 360).contiguous())
        use &= rank < self.max_b
        wa = torch.where(use, self.twords[a].reshape(n, 360), self.twords[s1].reshape(n, 360))
        wb = torch.where(use, self.twords[b].reshape(n, 360), wa)
        pe = torch.where(use, ep, e1).mean(1)
        out = [t.cpu().numpy() for t in (wa, wb, e1.mean(1), pe, use.sum(1))]
        return out[0].astype(np.uint16), out[1].astype(np.uint16), out[2], out[3], out[4]

    def word(self, ci):
        slot, f = ci % self.K, ci // self.K
        return (slot | ((f & 1) << 9) | ((f >> 1) << 10) |
                (self.vocab[slot, 0].astype(np.int64) << 11)).astype(np.uint16)

    def run(self, imgs):
        """(n,H,W,3) uint8 -> A words (n,360), B words, single err, pair err."""
        if self.dev is not None:
            return self._run_torch(imgs)
        n = len(imgs)
        T = truth_features(imgs, self.anim or [])
        cand = self.cand
        s1, d1 = vp.nearest(T, cand)
        a, _ = vp.nearest(2 * T - cand[s1], cand)
        b = a
        a, _ = vp.nearest(2 * T - cand[b], cand)
        b, _ = vp.nearest(2 * T - cand[a], cand)
        dp = (((cand[a] + cand[b]) * 0.5 - T) ** 2).sum(1)
        e1 = (d1 / 64.0).reshape(n, 360)
        ep = (dp / 64.0).reshape(n, 360)
        gain = e1 - ep
        use = keep_top(gain >= self.gain, gain, self.max_b)
        wa = np.where(use, self.word(a).reshape(n, 360), self.word(s1).reshape(n, 360))
        wb = np.where(use, self.word(b).reshape(n, 360), wa)
        return wa, wb, e1.mean(1), np.where(use, ep, e1).mean(1), use.sum(1)


def save_atomic(path, a):
    """np.save to a temp file, then rename over: a crash leaves the old file or the new one."""
    tmp = path + ".tmp.npy"
    np.save(tmp, a)
    os.replace(tmp, path)


def save_progress(prog, nd):
    """The resume point, written last and atomically: everything before it
    (layouts flushed, stats saved) is on disk first, so a crash anywhere
    (Ctrl+C, a driver reset, power) resumes from the last whole checkpoint."""
    tmp = prog + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"nodes_done": nd}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, prog)


def view_hash(img):
    """64-bit hash of a rendered view's pixels."""
    import hashlib
    return int.from_bytes(hashlib.blake2b(np.ascontiguousarray(img).tobytes(), digest_size=8).digest(), "little")


def tileset_key(out, gain, max_b):
    """What a view's tile fit depends on besides its pixels."""
    import hashlib
    h = hashlib.sha1()
    for f in ("vocab.npy", "palettes.json"):
        h.update(open(os.path.join(out, f), "rb").read())
    h.update(("%r %r" % (gain, max_b)).encode())
    return h.hexdigest()


class BakeCache:
    """The tile fit of every view of the last complete bake (OUT/cache),
    looked up by the view's pixels: a view that renders the same as one
    then (same tile set) takes its fit, not a new one. Changing the sun,
    say, re-fits only the views it changed."""

    def __init__(self, out, key):
        self.dir = os.path.join(out, "cache")
        self.key, self.hit = key, 0
        self.ok = False
        m = os.path.join(self.dir, "meta.json")
        if os.path.exists(m) and json.load(open(m)).get("tileset") == key:
            H = np.load(os.path.join(self.dir, "hashes.npy"))
            self.order = np.argsort(H, kind="stable")
            self.sh = H[self.order]
            self.LA = np.load(os.path.join(self.dir, "layouts.npy"), mmap_mode="r")
            self.LB = np.load(os.path.join(self.dir, "layouts_b.npy"), mmap_mode="r")
            self.ST = np.load(os.path.join(self.dir, "bake_stats.npy"))
            self.ok = True

    def get(self, h):
        if not self.ok:
            return None
        i = np.searchsorted(self.sh, np.uint64(h))
        if i < len(self.sh) and self.sh[i] == np.uint64(h):
            j = self.order[i]
            self.hit += 1
            return self.LA[j], self.LB[j], self.ST[j]
        return None

    @staticmethod
    def save(out, key, LA, LB, ST, H):
        d = os.path.join(out, "cache")
        os.makedirs(d, exist_ok=True)
        m = os.path.join(d, "meta.json")
        if os.path.exists(m):
            os.remove(m)                         # half-written arrays are never taken
        for name, a in (("layouts.npy", LA), ("layouts_b.npy", LB), ("bake_stats.npy", ST), ("hashes.npy", H)):
            np.save(os.path.join(d, name + ".tmp.npy"), np.asarray(a))
            os.replace(os.path.join(d, name + ".tmp.npy"), os.path.join(d, name))
        json.dump({"tileset": key, "views": int(len(H))}, open(m, "w"))


def bake(o):
    cfg = load_cfg(o.cfg)
    nodes = load_nodes(o.out, pitch=True)
    hd = cfg["headings"]
    nv = len(nodes) * hd
    dev = pick_device(o.device)
    print("pair-snap on", dev if dev is not None else "cpu (numpy)", flush=True)
    import areas as areas_mod
    ar = areas_mod.load(o.out)
    if ar is None:
        ps = PairSnap(o.out, o.gain, o.max_b, dev)
        fit_of = None
    else:
        # one fitter per area, and one per area for its buffer views (shared tiles only)
        na = len(ar["own"])
        an = ar["anim"] if "anim" in ar else [None] * na
        fitters = [PairSnap(o.out, o.gain, o.max_b, dev, areas_mod.vocab_of(ar, a), ar["rgb15"][a], an[a])
                   for a in range(na)]
        fitters += [PairSnap(o.out, o.gain, o.max_b, dev, ar["shared"], ar["rgb15"][a], an[a]) for a in range(na)]
        fit_of = (ar["area"].astype(np.int64) + na * ar["buffer"].astype(np.int64))
        ps = fitters[0]
        print("areas: %d, %d buffer spots" % (na, int(ar["buffer"].sum())), flush=True)
    pa, pb = os.path.join(o.out, "layouts.npy"), os.path.join(o.out, "layouts_b.npy")
    ph = os.path.join(o.out, "view_hash.npy")
    prog = os.path.join(o.out, "bake_progress.json")
    done = 0
    if os.path.exists(prog) and os.path.exists(pa):
        done = json.load(open(prog))["nodes_done"]
        LA = np.lib.format.open_memmap(pa, mode="r+")
        LB = np.lib.format.open_memmap(pb, mode="r+")
        ST = np.load(os.path.join(o.out, "bake_stats.npy"))
    else:
        LA = np.lib.format.open_memmap(pa, mode="w+", dtype=np.uint16, shape=(nv, 360))
        LB = np.lib.format.open_memmap(pb, mode="w+", dtype=np.uint16, shape=(nv, 360))
        ST = np.zeros((nv, 3), np.float32)
    if os.path.exists(ph) and done:
        H = np.lib.format.open_memmap(ph, mode="r+")
    else:
        H = np.lib.format.open_memmap(ph, mode="w+", dtype=np.uint64, shape=(nv,))
    key = tileset_key(o.out, o.gain, o.max_b)
    cache = BakeCache(o.out, key) if not o.no_cache else None
    if cache is not None:
        print("bake cache: %s" % ("%d views" % len(cache.sh) if cache.ok else "none for this tile set"), flush=True)
    todo = nodes[done:]
    if o.limit:
        todo = todo[:o.limit]
    keep_truth = set(o.keep_truth or [])
    tdir = os.path.join(o.out, "truth")
    os.makedirs(tdir, exist_ok=True)
    t0 = time.time()
    batch, bid = [], []
    nd = done
    step("light cache + tracer start-up")
    first = True

    def flush():
        nonlocal batch, bid
        if not batch:
            return
        ids = np.array(bid)
        if fit_of is None:
            groups = [(ps, np.arange(len(ids)))]
        else:
            f = fit_of[ids // hd]
            groups = [(fitters[k], np.nonzero(f == k)[0]) for k in np.unique(f)]
        imgs = np.stack(batch)
        for fp, sel in groups:
            wa, wb, e1, ep, nb = fp.run(imgs[sel])
            LA[ids[sel]], LB[ids[sel]] = wa, wb
            ST[ids[sel]] = np.stack([e1, ep, nb], 1)
        batch, bid = [], []

    for k, h, img in stream_views(o.soup, cfg, todo, os.path.join(o.out, "bake_nodes.txt"),
                                  tracer=o.tracer):
        v = k * hd + h
        if first:
            first = False
            step("tracing + tile-fitting, %d headings a spot%s" % (
                hd, " (resumed at spot %d)" % (done + 1) if done else ""))
            t0 = time.time()
        if v in keep_truth:
            Image.fromarray(img).save(os.path.join(tdir, "view-%07d.png" % v))
        hv = view_hash(img)
        H[v] = hv
        got = cache.get(hv) if cache is not None else None
        if got is not None:
            LA[v], LB[v], ST[v] = got
        else:
            batch.append(img)
            bid.append(v)
        if len(batch) >= o.batch:
            flush()
        if h == hd - 1:
            nd += 1
            el = time.time() - t0
            rate = (nd - done) * hd / max(el, 1e-6)
            report(nd, len(nodes), "spot %d / %d  ·  %.0f views/s%s" % (
                nd, len(nodes), rate, "  ·  %d from the cache" % cache.hit if cache is not None and cache.ok else ""))
            if nd % 25 == 0 or nd == len(nodes):
                flush()
                LA.flush()
                LB.flush()
                H.flush()
                save_atomic(os.path.join(o.out, "bake_stats.npy"), ST)
                save_progress(prog, nd)
                el = time.time() - t0
                rate = (nd - done) * hd / max(el, 1e-6)
                print("node %d / %d  %.1f views/s  eta %.1f min" % (
                    nd, len(nodes), rate, (len(nodes) - nd) * hd / max(rate, 1e-6) / 60), flush=True)
    flush()
    LA.flush()
    LB.flush()
    H.flush()
    save_atomic(os.path.join(o.out, "bake_stats.npy"), ST)
    save_progress(prog, nd)
    if nd == len(nodes) and not o.no_cache:
        step("saving the bake cache")
        BakeCache.save(o.out, key, LA, LB, ST, H)
    if nd == len(nodes):
        rep = {"views": nv, "k": ps.K, "gain": o.gain, "max_b": o.max_b,
               "single_err_per_px": float(ST[:, 0].mean()), "dither_err_per_px": float(ST[:, 1].mean()),
               "b_cells": {"mean": float(ST[:, 2].mean()), "p95": int(np.percentile(ST[:, 2], 95)),
                           "max": int(ST[:, 2].max())},
               "bake_seconds": round(time.time() - t0, 1),
               "from_cache": cache.hit if cache is not None else 0}
        json.dump(rep, open(os.path.join(o.out, "pairsnap.json"), "w"), indent=1)
        print(json.dumps(rep))


def rebake(o):
    """Redo some spots of a finished bake in place (o.out holds a copy of
    it): o.only, the spot ids. A view whose pixels hash as before keeps its
    layout; the rest are fitted again. Resumable: redo_progress.json counts
    the spots of o.only done."""
    cfg = load_cfg(o.cfg)
    nodes = load_nodes(o.out, pitch=True)
    hd = cfg["headings"]
    dev = pick_device(o.device)
    ps = PairSnap(o.out, o.gain, o.max_b, dev)
    LA = np.lib.format.open_memmap(os.path.join(o.out, "layouts.npy"), mode="r+")
    LB = np.lib.format.open_memmap(os.path.join(o.out, "layouts_b.npy"), mode="r+")
    H = np.lib.format.open_memmap(os.path.join(o.out, "view_hash.npy"), mode="r+")
    ST = np.load(os.path.join(o.out, "bake_stats.npy"))
    prog = os.path.join(o.out, "redo_progress.json")
    done = json.load(open(prog))["done"] if os.path.exists(prog) else 0
    only = list(o.only)
    todo = [nodes[i] for i in only[done:]]
    if getattr(o, "limit", 0):
        todo = todo[:o.limit]
    batch, bid = [], []
    refit = same = 0
    step("light cache + tracer start-up")
    t0, first, nd = time.time(), True, done

    def flush():
        nonlocal batch, bid
        if batch:
            wa, wb, e1, ep, nb = ps.run(np.stack(batch))
            ids = np.array(bid)
            LA[ids], LB[ids] = wa, wb
            ST[ids] = np.stack([e1, ep, nb], 1)
            batch, bid = [], []

    def checkpoint():
        flush()
        LA.flush(); LB.flush(); H.flush()
        save_atomic(os.path.join(o.out, "bake_stats.npy"), ST)
        tmp = prog + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"done": nd, "of": len(only)}, f)
            f.flush(); os.fsync(f.fileno())
        os.replace(tmp, prog)

    for k, h, img in stream_views(o.soup, cfg, todo, os.path.join(o.out, "bake_nodes.txt"), tracer=o.tracer):
        if first:
            first = False
            step("re-tracing %d spots, re-fitting the views that changed%s" % (
                len(only), " (resumed at %d)" % done if done else ""))
            t0 = time.time()
        v = k * hd + h
        hv = view_hash(img)
        if hv == H[v]:
            same += 1
        else:
            H[v] = hv
            batch.append(img); bid.append(v); refit += 1
            if len(batch) >= o.batch:
                flush()
        if h == hd - 1:
            nd += 1
            el = time.time() - t0
            rate = (nd - done) / max(el, 1e-6)
            report(nd, len(only), "spot %d / %d  ·  %d views re-fitted, %d unchanged" % (nd, len(only), refit, same))
            if nd % 25 == 0 or nd == len(only):
                checkpoint()
                print("spot %d / %d  %.1f spots/s  eta %.1f min  (%d views re-fitted, %d unchanged)" % (
                    nd, len(only), rate, (len(only) - nd) / max(rate, 1e-6) / 60, refit, same), flush=True)
    checkpoint()
    print("rebake: %d spots, %d views re-fitted, %d unchanged, %.1f min" % (
        len(only) - done, refit, same, (time.time() - t0) / 60), flush=True)
    return nd == len(only)


# --------------------------------------------------------------------------
# previews

def render_words(words, vocab, prgb):
    """360 name words -> (H,W,3) uint8 as the GG shows them."""
    out = np.zeros((18, 20, 8, 8, 3), np.uint8)
    for c, w in enumerate(words):
        w = int(w)
        t = vocab[w & 511]
        img = prgb[(w >> 11) & 1][t[1:]].reshape(8, 8, 3)
        if w & (1 << 9):
            img = img[:, ::-1]
        if w & (1 << 10):
            img = img[::-1]
        out[c // 20, c % 20] = (img * 17).astype(np.uint8)
    return out.transpose(0, 2, 1, 3, 4).reshape(H, W, 3)


def preview(o):
    pal = json.load(open(os.path.join(o.out, "palettes.json")))
    prgb = np.array(pal["rgb15"], np.float32)
    vocab = np.load(os.path.join(o.out, "vocab.npy"))
    LA = np.load(os.path.join(o.out, "layouts.npy"), mmap_mode="r")
    LB = np.load(os.path.join(o.out, "layouts_b.npy"), mmap_mode="r")
    import areas as areas_mod
    ar = areas_mod.load(o.out)            # --areas: each view in its own area's tiles and palette
    hd = json.load(open(os.path.join(o.out, "lattice.json")))["headings"] if ar is not None else 1
    pdir = os.path.join(o.out, "preview")
    os.makedirs(pdir, exist_ok=True)
    rows = []
    step("drawing %d preview views" % len(o.views))
    for n_, v in enumerate(o.views):
        report(n_, len(o.views))
        voc, pr = vocab, prgb
        if ar is not None:
            k = int(ar["area"][v // hd])
            voc, pr = areas_mod.vocab_of(ar, k), np.array(ar["rgb15"][k], np.float32)
        a = render_words(LA[v], voc, pr)
        b = render_words(LB[v], voc, pr)
        avg = ((a.astype(np.uint16) + b) // 2).astype(np.uint8)
        tp = os.path.join(o.out, "truth", "view-%07d.png" % v)
        truth = np.asarray(Image.open(tp)) if os.path.exists(tp) else np.zeros_like(a)
        row = np.concatenate([truth, a, b, avg], 1)
        rows.append(row)
        Image.fromarray(row).resize((row.shape[1] * 2, H * 2), Image.NEAREST).save(
            os.path.join(pdir, "view-%07d.png" % v))
    sheet = np.concatenate(rows, 0)
    Image.fromarray(sheet).resize((sheet.shape[1] * 2, sheet.shape[0] * 2), Image.NEAREST).save(
        os.path.join(pdir, o.name))
    print(os.path.join(pdir, o.name))


def trim_b(o):
    """Cap the B patches a view at --max-b without re-tracing: keep the
    cells where A and B differ most. A and B were chosen so (A + B) / 2 is
    nearest the truth, so dropping B costs a cell about |A - B|^2 / 4."""
    set_palettes(o.out)
    vocab = np.load(os.path.join(o.out, "vocab.npy"))
    K = len(vocab)
    VF = vp.features(vocab[:, 0], vocab[:, 1:])
    cand = np.concatenate([vp.flip(VF, f) for f in range(4)])

    def feat(w):
        w = w.astype(np.int64)
        return cand[(w & 511) + K * (((w >> 9) & 1) | (((w >> 10) & 1) << 1))]
    pa, pb = os.path.join(o.out, "layouts.npy"), os.path.join(o.out, "layouts_b.npy")
    full = os.path.join(o.out, "layouts_b_full.npy")
    if not os.path.exists(full):
        os.replace(pb, full)
    LA = np.load(pa, mmap_mode="r")
    LBF = np.load(full, mmap_mode="r")
    LB = np.lib.format.open_memmap(pb, mode="w+", dtype=np.uint16, shape=LA.shape)
    kept = 0
    for a in range(0, len(LA), 4096):
        la, lb = np.asarray(LA[a:a + 4096]), np.asarray(LBF[a:a + 4096]).copy()
        diff = la != lb
        d = np.zeros(la.shape, np.float32)
        r, c = np.nonzero(diff)
        d[r, c] = ((feat(la[r, c]) - feat(lb[r, c])) ** 2).sum(1)
        if o.max_b <= 0:
            drop = diff
        else:
            thr = -np.sort(-d, 1)[:, o.max_b - 1:o.max_b]      # n-th largest per view
            drop = diff & ((d < thr) | ((d == thr) & (np.cumsum(d == thr, 1) > 1)))
        n = diff.sum(1) - drop.sum(1)
        over = np.nonzero(n > o.max_b)[0]
        for k in over:                                          # ties: exact cut
            idx = np.nonzero(diff[k] & ~drop[k])[0]
            drop[k, idx[np.argsort(d[k, idx])[:len(idx) - o.max_b]]] = True
        lb[drop] = la[drop]
        LB[a:a + 4096] = lb
        kept += int((lb != la).sum())
    LB.flush()
    print(json.dumps({"max_b": o.max_b, "b_cells_mean": kept / len(LA)}))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("lattice"); s.add_argument("soup"); s.add_argument("cfg"); s.add_argument("out")
    s = sub.add_parser("sample"); s.add_argument("soup"); s.add_argument("cfg"); s.add_argument("out")
    s.add_argument("--nodes", type=int, default=48)
    s.add_argument("--tracer", default="auto", help="auto (GPU tracer if CUDA), c, torch, optix")
    s = sub.add_parser("palette"); s.add_argument("out")
    s.add_argument("--sun", default="", help="R,G,B (0..15): the sun's colour, kept in the lighter palette")
    s = sub.add_parser("train"); s.add_argument("out")
    s.add_argument("--k", type=int, default=384)
    s.add_argument("--views", type=int, default=1500)
    s.add_argument("--iters", type=int, default=12)
    s.add_argument("--max-flat", type=int, default=24)
    s.add_argument("--max-train", type=int, default=200000)
    s = sub.add_parser("bake"); s.add_argument("soup"); s.add_argument("cfg"); s.add_argument("out")
    s.add_argument("--gain", type=float, default=0.05)
    s.add_argument("--max-b", type=int, default=128)
    s.add_argument("--batch", type=int, default=64)
    s.add_argument("--limit", type=int, default=0, help="nodes this run (0 = all left)")
    s.add_argument("--keep-truth", type=int, nargs="*", help="view ids whose truth PNG to keep")
    s.add_argument("--no-cache", action="store_true",
                   help="neither take tile fits from OUT/cache nor save this bake's there")
    s.add_argument("--device", default="auto", help="pair-snap on: auto (CUDA if torch sees one), cpu, cuda, cuda:N")
    s.add_argument("--tracer", default="auto", help="views from: auto (GPU tracer if CUDA), c, torch, optix, cuda:N")
    s = sub.add_parser("trim-b"); s.add_argument("out"); s.add_argument("--max-b", type=int, default=64)
    s = sub.add_parser("preview"); s.add_argument("out"); s.add_argument("views", type=int, nargs="+")
    s.add_argument("--name", default="sheet.png")
    o = ap.parse_args()
    {"lattice": lattice, "sample": sample, "palette": palette, "train": train,
     "bake": bake, "preview": preview, "trim-b": trim_b}[o.cmd](o)


if __name__ == "__main__":
    main()
