#!/usr/bin/env python3
"""Edge masks: a cell crossed by an edge drawn from two tiles and a line.

A view is 20 x 18 cells of 8 x 8 pixels, each one tile of the area's set
(or, dithered, two that the screen averages). Where an edge (a wall
meeting the floor, a door frame) crosses a cell at some angle, the set
needs a tile for that angle, those colours and that offset, or the edge
comes out ragged. An edge cell here is instead

    tile P where the mask is set, tile Q where it is not

with the mask a straight line through the cell (one of NM, by angle and
offset), composed by the Z80 into a spare VRAM slot. P and Q share a
palette (one palette bit per name entry); either may be flipped.

This module: the masks, the fit (best P, Q, mask per cell, on the GPU),
the baseline fit (the bake's pair-snap: single tile or A/B dither pair),
and a view's choice of which cells take masks.
"""
import math

import numpy as np
import torch

LUMA = np.array([0.299, 0.587, 0.114], np.float32)


# --------------------------------------------------------------------------
# masks

def line_masks(n_angles=64, step=0.25):
    """Every straight-line split of an 8x8 cell: angles over half a turn
    (a mask and its complement are one mask, P and Q swapped), offsets in
    `step` pixels. -> (NM, 64) bool, (NM, 2) angle index and offset of the
    first line that made it, canonical (pixel 0 not set... see canon)."""
    yy, xx = np.mgrid[0:8, 0:8]
    px = (xx + 0.5 - 4.0).ravel()
    py = (yy + 0.5 - 4.0).ravel()
    seen, masks, info = set(), [], []
    for a in range(n_angles):
        th = math.pi * a / n_angles
        s = np.cos(th) * px + np.sin(th) * py
        for d in np.arange(-6.0, 6.0 + 1e-9, step):
            m = s > d
            if m.all() or not m.any():
                continue
            m = canon(m)
            k = m.tobytes()
            if k in seen:
                continue
            seen.add(k)
            masks.append(m)
            info.append((a, d))
    return np.array(masks), np.array(info, np.float32)


def canon(m):
    """A mask or its complement, whichever leaves the last pixel clear."""
    return ~m if m[-1] else m


def mask_bytes(m):
    """(NM, 64) bool -> (NM, 8) uint8: a row a byte, bit 7 = left pixel
    (the VDP's bitplane order)."""
    r = m.reshape(-1, 8, 8).astype(np.uint8)
    return (r * (1 << np.arange(7, -1, -1, dtype=np.uint8))).sum(2).astype(np.uint8)


# --------------------------------------------------------------------------
# features (as rtx_meshbake / vocab_probe: luma and half-weight chroma, 0..15)

def feat_rgb(rgb):
    """(..., 3) GG levels 0..15 -> features."""
    y = rgb @ torch.as_tensor(LUMA, device=rgb.device)
    return torch.stack([y, 0.5 * (rgb[..., 0] - y), 0.5 * (rgb[..., 2] - y)], -1)


def sentinel(k):
    return np.array([40.0 + 8.0 * k, 0.0, 0.0], np.float32)


class TileSet:
    """One area's tile set and palettes, as candidates (every flip)."""

    def __init__(self, vocab, rgb15, anim_entries, dev):
        self.vocab = np.asarray(vocab)                         # (K, 65)
        self.rgb15 = np.asarray(rgb15, np.float32)             # (2, 16, 3)
        self.K = len(self.vocab)
        self.anim = {int(e): k for k, e in enumerate(anim_entries) if e >= 0}
        self.dev = dev
        p, idx = self.vocab[:, 0], self.vocab[:, 1:]
        rgb = self.rgb15[p[:, None], idx]                      # K 64 3
        f = feat_rgb(torch.from_numpy(rgb)).numpy()
        for e, k in self.anim.items():
            f[(p[:, None] == 0) & (idx == e)] = sentinel(k)
        base = f.reshape(-1, 8, 8, 3)
        cands, crgb = [], []
        for fl in range(4):
            t, r = base, rgb.reshape(-1, 8, 8, 3)
            if fl & 1:
                t, r = t[:, :, ::-1], r[:, :, ::-1]
            if fl & 2:
                t, r = t[:, ::-1], r[:, ::-1]
            cands.append(t.reshape(-1, 64, 3))
            crgb.append(r.reshape(-1, 64, 3))
        self.C = torch.from_numpy(np.ascontiguousarray(np.concatenate(cands))).float().to(dev)   # 4K 64 3
        self.Crgb = np.concatenate(crgb)                                                     # 4K 64 3, 0..15
        self.pal = torch.from_numpy(np.tile(p, 4).astype(np.int64)).to(dev)
        self.Cf = self.C.reshape(len(self.C), 192)
        self.Cn = (self.Cf * self.Cf).sum(1)
        # anim colours in the truth: GG rgb -> sentinel
        self.anim_rgb = [(self.rgb15[0][e], k) for e, k in self.anim.items()]

    def truth(self, imgs):
        """(n, 144, 160, 3) uint8 -> (n*360, 64, 3) features, cell-major."""
        n = len(imgs)
        x = torch.from_numpy(np.ascontiguousarray(imgs)).to(self.dev)
        rgb = x.reshape(n, 18, 8, 20, 8, 3).permute(0, 1, 3, 2, 4, 5).reshape(n * 360, 64, 3).float() / 17.0
        T = feat_rgb(rgb)
        for c, k in self.anim_rgb:
            hit = ((rgb - torch.from_numpy(c).to(self.dev)).abs() < 1e-3).all(-1)
            T[hit] = torch.from_numpy(sentinel(k)).to(self.dev)
        return T

    def word(self, ci):
        """candidate index -> (slot, flip, palette)"""
        ci = np.asarray(ci)
        slot, f = ci % self.K, ci // self.K
        return slot, f, self.vocab[slot, 0]


# --------------------------------------------------------------------------
# fits

def near(ts, X):
    """X (m, 192) -> nearest candidate, squared distance."""
    d = ts.Cn[None, :] - 2.0 * (X @ ts.Cf.T)
    dm, i = d.min(1)
    return i, (dm + (X * X).sum(1)).clamp_min(0)


def pair_fit(ts, T):
    """The bake's pair-snap per cell: single tile s1 (err e1) and dither pair
    a, b (err ep), errors per pixel (sum over the cell / 64)."""
    X = T.reshape(len(T), 192)
    c = ts.Cf
    s1, d1 = near(ts, X)
    a, _ = near(ts, 2 * X - c[s1])
    b = a
    a, _ = near(ts, 2 * X - c[b])
    b, _ = near(ts, 2 * X - c[a])
    dp = (((c[a] + c[b]) * 0.5 - X) ** 2).sum(1)
    return s1, d1 / 64.0, a, b, dp / 64.0


def mask_fit(ts, T, M, chunk=24, same_flip=False):
    """Best (P, Q, mask) per cell: P on the mask's pixels, Q off them, one
    palette (and with same_flip, one flip: the name entry flips the built
    tile, so the Z80 never flips a tile itself). T (n, 64, 3), M (NM, 64)
    bool tensor. -> P, Q, m, err/px."""
    Mf = M.float().T.contiguous()                    # 64 NM
    n = len(T)
    outP = torch.empty(n, dtype=torch.long, device=T.device)
    outQ = torch.empty_like(outP)
    outM = torch.empty_like(outP)
    outE = torch.empty(n, device=T.device)
    fl = torch.arange(len(ts.C), device=T.device) // ts.K
    if same_flip:
        pals = [torch.nonzero((ts.pal == p) & (fl == f)).squeeze(1) for p in range(2) for f in range(4)]
    else:
        pals = [torch.nonzero(ts.pal == p).squeeze(1) for p in range(2)]
    for s in range(0, n, chunk):
        t = T[s:s + chunk]                                       # c 64 3
        best = None
        for sel in pals:
            if not len(sel):
                continue
            C = ts.C[sel]                                        # k 64 3
            E = ((t[:, None] - C[None]) ** 2).sum(-1)            # c k 64
            D1 = E @ Mf                                          # c k NM
            D0 = E.sum(-1, keepdim=True) - D1
            v1, i1 = D1.min(1)                                   # c NM
            v0, i0 = D0.min(1)
            tot = v1 + v0
            e, m = tot.min(1)                                    # c
            P = sel[i1.gather(1, m[:, None]).squeeze(1)]
            Q = sel[i0.gather(1, m[:, None]).squeeze(1)]
            if best is None:
                best = [e, P, Q, m]
            else:
                w = e < best[0]
                best = [torch.where(w, e, best[0]), torch.where(w, P, best[1]),
                        torch.where(w, Q, best[2]), torch.where(w, m, best[3])]
        outE[s:s + chunk], outP[s:s + chunk], outQ[s:s + chunk], outM[s:s + chunk] = best[0] / 64.0, best[1], best[2], best[3]
    return outP, outQ, outM, outE


def choose(e1, ep, em, max_b=64, max_e=24, gain=0.05, mgain=0.05, weight=None):
    """Per view (rows of 360): which cells are single (0), a dither pair (1)
    or masked (2). Masks go first to the cells they help most (against the
    cell's best without them, times weight if given); the dither budget then goes to the rest, as
    the bake does. -> kind (n, 360) uint8, err (n, 360)."""
    n = e1.shape[0]
    base = torch.minimum(e1, torch.where(e1 - ep >= gain, ep, e1))
    g = base - em
    kind = torch.zeros(e1.shape, dtype=torch.uint8, device=e1.device)
    if max_e:
        gm = torch.where(g >= mgain, g if weight is None else g * weight, torch.full_like(g, -float("inf")))
        r = torch.argsort(torch.argsort(-gm, dim=1, stable=True), dim=1)
        kind[(gm > -float("inf")) & (r < max_e)] = 2
    gp = torch.where((kind == 0) & (e1 - ep >= gain), e1 - ep, torch.full_like(e1, -float("inf")))
    r = torch.argsort(torch.argsort(-gp, dim=1, stable=True), dim=1)
    kind[(gp > -float("inf")) & (r < max_b)] = 1
    err = torch.where(kind == 2, em, torch.where(kind == 1, ep, e1))
    return kind, err


# --------------------------------------------------------------------------
# drawing

def draw(ts, kind, s1, a, b, P, Q, m, M):
    """One view's fit -> the two dither phases' RGB (2, 144, 160, 3) uint8."""
    Crgb = ts.Crgb
    Mn = M.cpu().numpy() if torch.is_tensor(M) else M
    kind, s1, a, b, P, Q, m = [x.cpu().numpy() if torch.is_tensor(x) else x for x in (kind, s1, a, b, P, Q, m)]
    out = np.zeros((2, 360, 64, 3), np.float32)
    for ph in range(2):
        t = np.where(kind[:, None] == 1, (a if ph == 0 else b)[:, None], s1[:, None])
        out[ph] = Crgb[t[:, 0]]
        mk = kind == 2
        mm = Mn[m[mk]][..., None]
        out[ph][mk] = np.where(mm, Crgb[P[mk]], Crgb[Q[mk]])
    img = out.reshape(2, 18, 20, 8, 8, 3).transpose(0, 1, 3, 2, 4, 5).reshape(2, 144, 160, 3)
    return (img * 17).round().clip(0, 255).astype(np.uint8)


# --------------------------------------------------------------------------
# the bake's fit with masks (what the ROM shows)

def flip_cells(T, f):
    """(n, 64, 3) -> the cells flipped (bit 0 horizontal, bit 1 vertical)."""
    t = T.reshape(-1, 8, 8, T.shape[-1])
    if f & 1:
        t = t.flip(2)
    if f & 2:
        t = t.flip(1)
    return t.reshape(T.shape)


def mask_fit_tile(ts, T, M, chunk=32):
    """Best (P, Q, mask, flip) per cell with P and Q flipped alike, in tile
    space: the cell flipped by f is fitted with unflipped tiles, so the
    mask is the one the Z80 uses as it is and the name entry's flip f puts
    the built tile right. -> P slot, Q slot, mask, flip, err/px."""
    Mf = M.float().T.contiguous()
    n = len(T)
    best = [torch.full((n,), float("inf"), device=T.device)] + [torch.zeros(n, dtype=torch.long, device=T.device) for _ in range(4)]
    base = torch.arange(ts.K, device=T.device)
    pals = [base[ts.pal[:ts.K] == p] for p in range(2)]
    for f in range(4):
        Tf = flip_cells(T, f)
        for sel in pals:
            if not len(sel):
                continue
            C = ts.C[sel]
            for s in range(0, n, chunk):
                t = Tf[s:s + chunk]
                E = ((t[:, None] - C[None]) ** 2).sum(-1)
                D1 = E @ Mf
                D0 = E.sum(-1, keepdim=True) - D1
                v1, i1 = D1.min(1)
                v0, i0 = D0.min(1)
                e, m = (v1 + v0).min(1)
                P = sel[i1.gather(1, m[:, None]).squeeze(1)]
                Q = sel[i0.gather(1, m[:, None]).squeeze(1)]
                b = [x[s:s + chunk] for x in best]
                w = e < b[0]
                for x, y in zip(b, (e, P, Q, m, torch.full_like(m, f))):
                    x.copy_(torch.where(w, y, x))
    e, P, Q, m, f = best
    return P, Q, m, f, e / 64.0


class EdgeSnap:
    """The bake's pair-snap plus masked cells: at most E a view, slots
    base + k in the name words (k in cell order), never in the B patches."""

    def __init__(self, ts, masks, E=16, base=312, gain=0.05, max_b=64, pre=48):
        self.ts, self.E, self.base, self.gain, self.max_b, self.pre = ts, E, base, gain, max_b, pre
        self.M = torch.as_tensor(masks, device=ts.dev)
        self.lut = MaskLut(masks)
        K = ts.K
        ci = np.arange(4 * K)
        slot, f = ci % K, ci // K
        self.words = torch.from_numpy((slot | ((f & 1) << 9) | ((f >> 1) << 10) |
                                       (ts.vocab[slot, 0].astype(np.int64) << 11)).astype(np.int64)).to(ts.dev)

    def run(self, imgs, geo=None, free=True, bonus=4.0):
        """(n, H, W, 3) uint8 -> A words (n, 360), B words, edges (n, E, 4)
        int16 (cell, P, Q, mask; -1 unused), single err, err per view.
        geo: (n, H, W) surface ids (node_geom): a cell split by a straight
        boundary between two surfaces takes exactly that line (fitted with
        it alone) and goes ahead of the rest (its gain times bonus); free:
        other cells may still take the best line for their pixels."""
        ts, n = self.ts, len(imgs)
        T = ts.truth(imgs)
        s1, e1, a, b, ep = pair_fit(ts, T)
        e1, ep = e1.reshape(n, 360), ep.reshape(n, 360)
        base = torch.where(e1 - ep >= self.gain, ep, e1)
        em = torch.full_like(e1, float("inf")).reshape(-1)
        cP = torch.zeros(n * 360, dtype=torch.long, device=ts.dev)
        cQ, cm, cf = cP.clone(), cP.clone(), cP.clone()
        rank = None
        if free:
            # only the worst cells can take free masks: fit those
            top = torch.topk(base, min(self.pre, 360), 1).indices                 # n pre
            rows = (torch.arange(n, device=ts.dev)[:, None] * 360 + top).reshape(-1)
            P, Q, m, f, em_ = mask_fit_tile(ts, T[rows], self.M)
            em[rows] = em_
            cP[rows], cQ[rows], cm[rows], cf[rows] = P, Q, m, f
        if geo is not None:
            gm = self.geo_masks(geo)                                              # n*360, -1 none
            rows = torch.nonzero(gm >= 0).squeeze(1)
            if len(rows):
                P, Q, m, f, eg = mask_fit_fixed(ts, T[rows], self.M, gm[rows], self.lut)
                ok = eg < float("inf")
                rows, P, Q, m, f, eg = rows[ok], P[ok], Q[ok], m[ok], f[ok], eg[ok]
                em[rows] = eg
                cP[rows], cQ[rows], cm[rows], cf[rows] = P, Q, m, f
                rank = torch.zeros(n * 360, device=ts.dev)
                rank[rows] = 1.0
                rank = rank.reshape(n, 360)
        em = em.reshape(n, 360)
        kind, err = choose(e1, ep, em, self.max_b, self.E, self.gain, self.gain,
                           None if rank is None else 1.0 + (bonus - 1.0) * rank)
        W = self.words
        wa = torch.where(kind == 1, W[a].reshape(n, 360), W[s1].reshape(n, 360))
        wb = torch.where(kind == 1, W[b].reshape(n, 360), wa)
        edges = torch.full((n, self.E, 4), -1, dtype=torch.int32, device=ts.dev)
        mk = kind == 2
        k = (torch.cumsum(mk.int(), 1) - 1).clamp_min(0)
        pal = torch.from_numpy(ts.vocab[:, 0].astype(np.int64)).to(ts.dev)[cP.reshape(n, 360)]
        cf2 = cf.reshape(n, 360)
        wm = (self.base + k) | ((cf2 & 1) << 9) | ((cf2 >> 1) << 10) | (pal << 11)
        wa = torch.where(mk, wm, wa)
        wb = torch.where(mk, wm, wb)
        vi, ci = torch.nonzero(mk, as_tuple=True)
        kk = k[vi, ci]
        edges[vi, kk] = torch.stack([ci, cP.reshape(n, 360)[vi, ci], cQ.reshape(n, 360)[vi, ci],
                                     cm.reshape(n, 360)[vi, ci]], 1).int()
        return (wa.cpu().numpy().astype(np.uint16), wb.cpu().numpy().astype(np.uint16),
                edges.cpu().numpy().astype(np.int16), e1.mean(1).cpu().numpy(), err.mean(1).cpu().numpy())

    def geo_masks(self, geo):
        """(n, H, W) surface ids -> per cell (n*360) the table mask of the
        boundary between its two surfaces (pixel centres), -1 if the cell
        has one surface, more than two, or a split no table line gives."""
        g = torch.as_tensor(np.ascontiguousarray(geo), device=self.ts.dev).long()
        n = len(g)
        c = g.reshape(n, 18, 8, 20, 8).permute(0, 1, 3, 2, 4).reshape(n * 360, 64)
        lo, hi = c.min(1).values, c.max(1).values
        two = (lo != hi) & ((c == lo[:, None]) | (c == hi[:, None])).all(1)
        out = torch.full((n * 360,), -1, dtype=torch.long, device=c.device)
        rows = torch.nonzero(two).squeeze(1)
        if len(rows):
            out[rows] = self.lut.find(c[rows] == hi[rows, None])
        return out


class MaskLut:
    """Table masks by their bits: find(mask) -> index, or -1 (either
    polarity: the table keeps one of a mask and its complement)."""

    def __init__(self, masks):
        m = torch.as_tensor(np.asarray(masks)).bool()
        self.keys, self.idx = torch.sort(self.key(m))

    @staticmethod
    def key(m):
        m = m.bool()
        m = torch.where(m[:, -1:], ~m, m)                     # canon: last pixel clear
        w = (1 << torch.arange(63, dtype=torch.int64, device=m.device))
        return (m[:, :63].long() * w).sum(1)

    def find(self, m):
        k = self.key(m)
        keys, idx = self.keys.to(k.device), self.idx.to(k.device)
        j = torch.searchsorted(keys, k).clamp_max(len(keys) - 1)
        return torch.where(keys[j] == k, idx[j], torch.full_like(k, -1))


def mask_fit_fixed(ts, T, M, mi, lut, chunk=256):
    """Best P, Q per cell for its given mask (table index mi, screen space),
    over the four flips (the flipped cell takes the flipped mask, if the
    table has it). -> P, Q, mask index (tile space), flip, err/px (inf: no
    flip had its mask)."""
    n = len(T)
    best = [torch.full((n,), float("inf"), device=T.device)] + [torch.zeros(n, dtype=torch.long, device=T.device) for _ in range(4)]
    base = torch.arange(ts.K, device=T.device)
    pals = [base[ts.pal[:ts.K] == p] for p in range(2)]
    Ms = M[mi].float()
    for f in range(4):
        Tf = flip_cells(T, f)
        mf = lut.find(flip_cells(Ms[..., None], f)[..., 0] > 0.5)
        okf = mf >= 0
        Mt = M[mf.clamp_min(0)].float()                          # the table's polarity
        for sel in pals:
            if not len(sel):
                continue
            C = ts.C[sel]
            for s in range(0, n, chunk):
                t, mm = Tf[s:s + chunk], Mt[s:s + chunk]
                E = ((t[:, None] - C[None]) ** 2).sum(-1)        # c k 64
                D1 = (E * mm[:, None]).sum(-1)
                D0 = E.sum(-1) - D1
                v1, i1 = D1.min(1)
                v0, i0 = D0.min(1)
                e = torch.where(okf[s:s + chunk], v1 + v0, torch.full_like(v1, float("inf")))
                b = [x[s:s + chunk] for x in best]
                w = e < b[0]
                for x, y in zip(b, (e, sel[i1], sel[i0], mf[s:s + chunk], torch.full_like(i1, f))):
                    x.copy_(torch.where(w, y, x))
    e, P, Q, m, f = best
    return P, Q, m, f, e / 64.0


# --------------------------------------------------------------------------
# geometry: which surface each pixel shows

def surface_ids(t):
    """Per triangle of the tracer's scene: a surface id, one per plane and
    material (a wall, a floor, a door, a texture strip of its own)."""
    if getattr(t, "_em_sid", None) is None:
        P = t.P.double()
        nrm = torch.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0], dim=1)
        nrm = nrm / nrm.norm(dim=1, keepdim=True).clamp_min(1e-12)
        first = torch.gather(nrm, 1, (nrm.abs() > 1e-6).float().argmax(1, keepdim=True))
        nrm = torch.where(first < 0, -nrm, nrm)
        d = (nrm * P[:, 0]).sum(1)
        key = torch.cat([(nrm * 1000).round(), (d * 4).round()[:, None], t.M.double()[:, None]], 1)
        _, sid = torch.unique(key, dim=0, return_inverse=True)
        t._em_sid = torch.cat([sid, sid.new_tensor([-1])])     # tri -1 (nothing hit) -> last
    return t._em_sid


@torch.no_grad()
def node_geom(t, x, y, z, render=True):
    """The tracer's node() (64 headings) and the surface id each pixel's
    samples mostly hit. -> (64, H, W, 3) uint8 or None, (64, H, W) int64."""
    if getattr(t, "sunsteps", None):
        t._sun_for(float(x))
    o = torch.tensor([x, y, z], dtype=torch.float32, device=t.dev)
    if getattr(t, "ps", None) is not None:
        t._ps_node(o)
    d = t.directions()
    tri, tuv = t.optix_hits(o, d)
    img = t.render_hits(o, d, tri, tuv).cpu().numpy() if render else None
    S = t.SS
    sid = surface_ids(t)[tri]
    sid = sid.reshape(t.NH, t.H, S, t.W, S).permute(0, 1, 3, 2, 4).reshape(t.NH, t.H, t.W, S * S)
    return img, torch.mode(sid, 3).values.cpu().numpy()


def draw_words(ts, wa, wb, edges, masks, base=312):
    """Host model of the screen: A and B words (+ built tiles) -> (2, 144,
    160, 3) uint8, palette levels x17."""
    out = np.zeros((2, 360, 64, 3), np.float32)
    built = {}
    for k, (c, P, Q, m) in enumerate(edges):
        if c < 0:
            continue
        pr, qr = ts.rgb15[ts.vocab[P, 0]][ts.vocab[P, 1:]], ts.rgb15[ts.vocab[Q, 0]][ts.vocab[Q, 1:]]
        built[base + k] = np.where(masks[m][:, None], pr, qr)
    for ph, w in enumerate((wa, wb)):
        w = np.asarray(w).astype(np.int64)
        slot, f = w & 0x1FF, (w >> 9) & 3
        for c in range(360):
            if slot[c] in built:
                t = built[slot[c]]
            else:
                t = ts.rgb15[ts.vocab[slot[c], 0]][ts.vocab[slot[c], 1:]]
            t = t.reshape(8, 8, 3)
            if f[c] & 1:
                t = t[:, ::-1]
            if f[c] & 2:
                t = t[::-1]
            out[ph, c] = t.reshape(64, 3)
    img = out.reshape(2, 18, 20, 8, 8, 3).transpose(0, 1, 3, 2, 4, 5).reshape(2, 144, 160, 3)
    return (img * 17).round().clip(0, 255).astype(np.uint8)
