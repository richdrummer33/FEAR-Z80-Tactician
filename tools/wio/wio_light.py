"""Bounced light for the panorama bake: sun, sky and the map's lamps, traced.

light(T, box, ...) gives the tracer T (wio_bake.Pano) a light map and makes its
shading use it in place of the flat fill light:
 1. every surface of the map gets a coarse grid of points. Each point looks out
    along a few hundred rays and adds up what they hit: sky, lamps, and surfaces
    lit by the sun or by the bounce before. Repeated once per bounce.
 2. surfaces near `box` get a fine grid that gathers from the coarse one.
Light is summed in linear units, like Bakery in a linear project; the textures
are display values, so the light goes back through GAMMA before it meets them.
"""
import inspect
import math
import os
import textwrap
import time
import types

import torch
import torch_trace

GAMMA = 2.2
SHOW = float(os.environ.get("WIO_SHOW", 1.7))     # light to display values; under GAMMA it falls off faster on screen
SUN = 1.5                       # linear light of the baker's sun, for each unit of its
# The screen stops at white, so the sun is far weaker against the rest than a real one. What it
# passes on is this much stronger than what it shows (Bakery's indirect intensity)
INDIRECT = float(os.environ.get("WIO_INDIRECT", 2.5))
SKY = (1.10, 1.25, 1.50)        # linear light of an open sky
LEAST = 0.005                   # light in the open, so nothing is quite black; less in a corner
FADE = float(os.environ.get("WIO_FADE", 0.4))       # how dark the most indoor air makes a surface
# the tracing darkens corners by itself; this adds to it close by, for show
AO = float(os.environ.get("WIO_AO", 0.9))           # how much darker with everything near
AO_REACH = 72.0                 # units
OUTSIDE = 0.65                  # what is out of doors shows this much of its light: daylight is all white otherwise
OPEN = 160.0                    # units of free space around a point that count as open
BOOST = 1.6                     # surfaces reflect this much more than their texture says
# and to this power: Doom's textures are painted dark, at 0.02 to 0.1 of the light where real
# concrete, metal and carpet pass on 0.1 to 0.4. Under 1 it lifts the dark ones most
AIR = float(os.environ.get("WIO_AIR", 1.0))         # light from sunlit dust, 1 being as bright as it looks
SPREAD = float(os.environ.get("WIO_SPREAD", 0.6))
# lamps by material: the light a whole panel gives off, averaged over it. Not worked out from
# the texels: TLITE6_5 is a few red dots, yet the map sets the floor below it to full brightness
LAMPS = {53: (1.45, 1.27, 1.10), 54: (1.45, 1.27, 1.10),        # TLITE6_1, TLITE6_4: a white diamond
         55: (3.60, 2.60, 1.95), 56: (3.60, 2.60, 1.95),        # TLITE6_5, TLITE6_6: dots
         20: (5.0, 5.0, 5.0), 36: (3.0, 3.0, 3.0)}              # light walls
FOCUS = {55: 2.0, 56: 2.0}      # pot lights: this power of the cosine more light straight ahead
INSET = 0.75                    # units
LIT = 0.5                       # a lamp's texel is lit above this brightness


class Grid:
    """Points on every triangle, laid out as the baker's light cache:
    two faces of (n+1)^2 over the barycentric u, v."""

    def __init__(self, T, texel, reach=None):
        P = T.P
        edge = torch.stack([(P[:, i] - P[:, j]).norm(dim=1) for i, j in ((1, 0), (2, 0), (2, 1))]).amax(0)
        n = (edge / texel).ceil().clamp(1, 512).long()
        if reach is not None:           # only triangles that touch the box
            x0, y0, x1, y1 = reach
            lo, hi = P[..., :2].amin(1), P[..., :2].amax(1)
            n[~((hi[:, 0] > x0) & (lo[:, 0] < x1) & (hi[:, 1] > y0) & (lo[:, 1] < y1))] = 0
        n[T.mfb[T.M] | T.msky[T.M]] = 0
        self.n = n
        size = torch.where(n > 0, 2 * (n + 1) ** 2, torch.zeros_like(n))
        self.off = torch.cumsum(size, 0) - size
        self.count = int(size.sum())
        area = torch.cross(T.E1, T.E2, dim=1).norm(dim=1)
        side = torch.stack([(P[:, 2] - P[:, 1]).norm(dim=1), T.E2.norm(dim=1), T.E1.norm(dim=1)], 1)
        self.rim = (INSET * side / area.clamp_min(1e-6)[:, None]).clamp_max(0.25)       # as barycentrics
        self.L = torch.zeros((self.count, 3), device=P.device)

    def points(self, T, a, b):
        i = torch.arange(a, b, device=T.P.device)
        own = torch.nonzero(self.n > 0).squeeze(1)
        tri = own[torch.searchsorted(self.off[own], i, right=True) - 1]
        n = self.n[tri]
        k = i - self.off[tri]
        m = (n + 1) ** 2
        face, k = k // m, k % m
        u, v = (k % (n + 1)) / n, (k // (n + 1)) / n
        s = (u + v).clamp_min(1)
        u, v = u / s, v / s
        # keep off the edges: a point on one sees round the corner, out of the map
        w = torch.stack([1 - u - v, u, v], 1)
        w = torch.maximum(w, self.rim[tri])
        w = w / w.sum(1, keepdim=True)
        u, v = w[:, 1], w[:, 2]
        N = T.N[tri] * (1 - 2 * face)[:, None]
        return T.P[tri, 0] + T.E1[tri] * u[:, None] + T.E2[tri] * v[:, None] + N * 0.1, N

    def at(self, tri, u, v, face, L=None):
        n = self.n[tri]
        has = n > 0
        n = n.clamp_min(1)
        fu, fv = u * n, v * n
        a = torch.minimum(fu.long().clamp_min(0), n - 1)
        b = torch.minimum(fv.long().clamp_min(0), n - 1)
        wu, wv = (fu - a).clamp(0, 1)[:, None], (fv - b).clamp(0, 1)[:, None]
        g = self.off[tri] + face * (n + 1) ** 2 + b * (n + 1) + a
        g = torch.where(has, g, torch.zeros_like(g))
        r = torch.where(has, n + 1, torch.zeros_like(n))
        o = has.long()
        L = self.L if L is None else L
        return ((L[g] * (1 - wu) + L[g + o] * wu) * (1 - wv) + (L[g + r] * (1 - wu) + L[g + r + o] * wu) * wv) * has[:, None]


def sunlight(T, to, rays=64, batch=1 << 22):
    """The sun on every point, a disc of -sunsoft degrees radius: soft shadow edges.
    Not the baker's cache: that has points right on the edges, and the little sun
    they catch past a wall shows as a bright line where only faint light falls."""
    dev = T.P.device
    s, soft = T.sund, math.tan(math.radians(T.o_sunsoft))
    k = torch.arange(rays, device=dev) + 0.5
    r, th = soft * (k / rays).sqrt(), k * 2.39996323
    x = torch.nn.functional.normalize(torch.cross(torch.tensor([0., 0, 1], device=dev), s, dim=0), dim=0)
    d = torch.nn.functional.normalize(s + (r * th.cos())[:, None] * x + (r * th.sin())[:, None] * torch.cross(s, x, dim=0), dim=1)
    to.sun = torch.zeros((to.count, 1), device=dev)
    for a in range(0, to.count, batch):
        b = min(a + batch, to.count)
        p, n = to.points(T, a, b)
        cos = n @ s
        i = torch.nonzero(cos > 0).squeeze(1)
        for j in i.split(batch // rays):
            tri, _ = T.optix_hits(p[j].repeat_interleave(rays, 0), d.repeat(len(j), 1))
            free = (tri < 0) | T.msky[T.M[tri.clamp_min(0)]]
            to.sun[a + j, 0] = free.reshape(-1, rays).float().mean(1) * cos[j] * T.o["sun"][2]


def gather(T, to, frm, rays, batch=1 << 22, ao=0.0):
    """Fill grid `to` with what its points see, surfaces being lit as in `frm`."""
    dev = T.P.device
    k = torch.arange(rays, device=dev) + 0.5
    r, th = (k / rays).sqrt(), k * 2.39996323
    disc = torch.stack([r * th.cos(), r * th.sin(), (1 - r * r).sqrt()], 1)     # even over the cosine: a plain mean
    out = torch.empty_like(to.L)
    sky = torch.tensor(SKY, device=dev)
    step = batch // rays
    for a in range(0, to.count, step):
        b = min(a + step, to.count)
        p, n = to.points(T, a, b)
        up = torch.where(n[:, 2:].abs() < 0.9, torch.tensor([0., 0, 1], device=dev), torch.tensor([1., 0, 0], device=dev))
        x = torch.nn.functional.normalize(torch.cross(up, n, dim=1), dim=1)
        y = torch.cross(n, x, dim=1)
        d = (disc[None, :, :1] * x[:, None] + disc[None, :, 1:2] * y[:, None] + disc[None, :, 2:] * n[:, None]).reshape(-1, 3)
        tri, tuv = T.optix_hits(p.repeat_interleave(rays, 0), d)
        hit = tri >= 0
        tri = tri.clamp_min(0)
        m = T.M[tri]
        face = ((T.N[tri] * d).sum(1) > 0).long()
        u, v = tuv[:, 1], tuv[:, 2]
        E = frm.at(tri, u, v, face) + frm.at(tri, u, v, face, frm.sun) * T.msun[m][:, None] * T.suncol * SUN * INDIRECT
        f = T.focus[m]
        beam = (T.N[tri] * d).sum(1).abs().clamp_min(1e-4) ** f * (f + 2) / 2       # as much light in all
        c = T.albedo[m] * E + T.glow[m] * beam[:, None]
        c = torch.where((hit & ~T.msky[m])[:, None], c, sky * ((d[:, 2:] > 0) | hit[:, None]))
        # the same everywhere, it would paint corners and dark rooms one flat tone
        free = torch.where(hit, (tuv[:, 0] / OPEN).clamp(0, 1), torch.ones_like(u)).reshape(b - a, rays).mean(1)
        out[a:b] = c.reshape(b - a, rays, 3).mean(1) + LEAST * free[:, None]
        if ao:
            near = torch.where(hit, (tuv[:, 0] / AO_REACH).clamp(0, 1), torch.ones_like(u)).reshape(b - a, rays).mean(1)
            out[a:b] *= (1 - ao * (1 - near))[:, None]
    to.L = out


def airlight(T, to, rays=96, steps=24, reach=1400.0, batch=1 << 21):
    """Light on each point of a grid from the sunlit dust itself: what _shafts() paints over
    the picture, seen from there and turned back into light. Dust out of doors does not count."""
    dev = T.P.device
    out = torch.zeros((to.count, 3), device=dev)
    if T.shaft is None or AIR <= 0:
        return out
    g, lo, hi = T.shaft
    lo_t = torch.tensor(lo, device=dev)
    span = torch.tensor(hi, device=dev) - lo_t
    a_, b_, pw = T.o["shaftphase"]
    k_ = T.o["shaft"][7] if len(T.o["shaft"]) > 7 else 0.3
    k = torch.arange(rays, device=dev) + 0.5
    r, th = (k / rays).sqrt(), k * 2.39996323
    disc = torch.stack([r * th.cos(), r * th.sin(), (1 - r * r).sqrt()], 1)
    for a in range(0, to.count, batch // rays):
        b = min(a + batch // rays, to.count)
        p, n = to.points(T, a, b)
        up = torch.where(n[:, 2:].abs() < 0.9, torch.tensor([0., 0, 1], device=dev), torch.tensor([1., 0, 0], device=dev))
        x = torch.nn.functional.normalize(torch.cross(up, n, dim=1), dim=1)
        y = torch.cross(n, x, dim=1)
        d = (disc[None, :, :1] * x[:, None] + disc[None, :, 1:2] * y[:, None] + disc[None, :, 2:] * n[:, None]).reshape(-1, 3)
        q = p.repeat_interleave(rays, 0)
        tri, tuv = T.optix_hits(q, d)
        t = torch.where(tri >= 0, tuv[:, 0], torch.full_like(tuv[:, 0], reach)).clamp_max(reach)
        acc = torch.zeros_like(t)
        for i in range(steps):
            at = q + d * (t * ((i + 0.5) / steps))[:, None]
            v = torch.nn.functional.grid_sample(g, ((at - lo_t) / span * 2 - 1)[None, None, None], align_corners=True,
                                                padding_mode="zeros")[0, 0, 0, 0]
            lit_ = (v > 0).nonzero()[:, 0]
            v[lit_[outdoors(T, at[lit_])]] = 0
            acc += v
        glow = acc / steps * t / 1000.0 * k_ * (a_ + b_ * (d @ T.sund).clamp_min(0) ** pw)
        glow = (glow[:, None] * T.suncol).clamp(0, 1) ** SHOW / T.lexp * AIR
        out[a:b] = glow.reshape(b - a, rays, 3).mean(1)
    return out


def light(T, box, sunsoft=6.0, bounces=4, texel=4.0, rays=512, exposure=2.1, margin=250):
    """bounces: how often light is passed on before the last gather."""
    t0 = time.time()
    dev = T.P.device
    T.o_sunsoft = sunsoft
    T.albedo, T.glow = torch.zeros((T.nmat, 3), device=dev), torch.zeros((T.nmat, 3), device=dev)
    T.lampk = torch.zeros(T.nmat, device=dev)
    T.focus = torch.zeros(T.nmat, device=dev)
    for i in range(T.nmat):
        o, w, h = int(T.loff[i, 0]), int(T.lw[i, 0]), int(T.lh[i, 0])
        px = T.atlas[o:o + w * h]
        lin = px ** GAMMA
        a = lin.mean(0) * BOOST
        a = a * 0.85 + a.amax() * 0.15                  # some light glances off undyed
        y = a.mean().clamp_min(1e-4)                    # by the brightness, so the hue stays
        T.albedo[i] = (a * y ** (SPREAD - 1)).clamp_max(0.85)
        if i in LAMPS:
            T.lampk[i] = 1
            T.focus[i] = FOCUS.get(i, 0)
            T.glow[i] = torch.tensor(LAMPS[i], device=dev)
    coarse = Grid(T, 24.0)
    sunlight(T, coarse, 256)
    T.lexp = exposure
    air = airlight(T, coarse)
    print("sunlit air: mean light %.4f, %.1f s" % (air.mean(), time.time() - t0), flush=True)
    for k in range(bounces):
        gather(T, coarse, coarse, 256)
        coarse.L += air
        print("bounce %d: %d points, mean light %.4f, %.1f s" % (k + 1, coarse.count, coarse.L.mean(), time.time() - t0), flush=True)
    if os.environ.get("WIO_DEBUG"):
        c = T.P.mean(1)
        here = (c[:, 0] > -1500) & (c[:, 0] < -800) & (c[:, 1] > 2500) & (c[:, 1] < 3650)
        ar = torch.cross(T.E1, T.E2, dim=1).norm(dim=1) / 2 * here
        by = torch.zeros(T.nmat, device=dev).index_add_(0, T.M, ar)
        for i in by.argsort(descending=True)[:12].tolist():
            print("material %d: %.0f%% of the area, passes on %s" % (i, 100 * by[i] / ar.sum(), " ".join("%.2f" % v for v in T.albedo[i])), flush=True)
    x0, y0, x1, y1 = box
    T.lmap = Grid(T, texel, (x0 - margin, y0 - margin, x1 + margin, y1 + margin))
    gather(T, T.lmap, coarse, rays, ao=AO)
    sunlight(T, T.lmap)
    T.lfar = Grid(T, 16.0)              # beyond the fine grid
    gather(T, T.lfar, coarse, 256, ao=AO)
    sunlight(T, T.lfar)
    print("fine: %d points, %.1f s, %.0f million rays" % (T.lmap.count, time.time() - t0,
          (coarse.count * 256 * bounces + T.lmap.count * rays) / 1e6), flush=True)
    T.lair = Grid(T, 24.0)              # soft, so the coarse grid will do
    T.lair.L = air
    use(T)


def lit(T, tri, u, v, face, m, px):
    """What multiplies the texture: light on the surface, back in display values."""
    near = T.lmap.n[tri] > 0
    E = torch.where(near[:, None], T.lmap.at(tri, u, v, face), T.lfar.at(tri, u, v, face))
    sun = torch.where(near[:, None], T.lmap.at(tri, u, v, face, T.lmap.sun), T.lfar.at(tri, u, v, face, T.lfar.sun))[:, 0] * T.msun[m]
    E = E + T.lair.at(tri, u, v, face)
    L = ((E + sun[:, None] * T.suncol * SUN) * T.lexp).clamp_min(0) ** (1 / SHOW)
    lamp = (T.lampk[m] > 0) & (px.amax(1) > LIT)
    return torch.where(lamp[:, None], L.clamp_min(1.3), L)


def outdoors(T, p):
    """Is there sky straight above these points?"""
    if not len(p):
        return torch.zeros(0, dtype=torch.bool, device=p.device)
    tri, _ = T.optix_hits(p, torch.tensor([0.0, 0.0, 1.0], device=p.device).expand(len(p), 3))
    return (tri < 0) | T.msky[T.M[tri.clamp_min(0)]]


def indoors(T, o, d, t, looks=8, far=1400.0):
    """How much of each ray, from the eye to its hit at t, is under a roof: up to where it
    first comes out. The air outside is clear."""
    te = t.clamp_max(far)
    lo, hi = torch.zeros_like(te), te.clone()       # under a roof at lo; out, or at its end, at hi
    left = torch.arange(len(te), device=te.device)
    for i in range(looks):
        s = te[left] * ((i + 1) / looks) - 0.5
        out = outdoors(T, o + d[left] * s[:, None])
        hi[left[out]] = s[out]
        left = left[~out]
        lo[left] = s[~out]
    k = (hi < te).nonzero()[:, 0]                   # those that come out: just where
    for _ in range(7):
        s = (lo[k] + hi[k]) / 2
        out = outdoors(T, o + d[k] * s[:, None])
        hi[k] = torch.where(out, s, hi[k])
        lo[k] = torch.where(out, lo[k], s)
    if bool(outdoors(T, o[None])):
        return torch.zeros_like(te)
    return torch.where(hi < te, hi, te)


def use(T):
    """The baker's _shade() with that light in place of its own."""
    s = textwrap.dedent(inspect.getsource(torch_trace.TorchTracer._shade))
    old = "L = A[:, None] * self.ambcol + (Sn * self.msun[m])[:, None] * self.suncol"
    assert s.count(old) == 1
    # the haze is light scattered on the way: none where it is dark. The baker adds it
    # everywhere, 20 of 255 at 1000 units, more than a dark room itself has
    haze = "c = c + (self.lfcol - c) * lf[:, None]"
    assert s.count(haze) == 1
    s = s.replace(haze, "c = c + (self.lfcol * L.mean(1, keepdim=True).clamp_max(1) - c) * lf[:, None]")
    # The baker also mixes everything towards one dark grey: half at 300 units, all of it at
    # 1400. That paints far walls flat, so fade to black instead, never fully, and only for
    # the way indoors: from a window, what is outside is clear
    for a, b in (("c = x + (fogc - x) * f[:, None]", "c = x * ((1 - FADE * f) * torch.where(ti < t - 1, OUTSIDE, 1.0))[:, None]"),
                 ("f = (torch.log(1 + t / d0)", "ti = way[sel]\n    f = (torch.log(1 + ti / d0)"),
                 ("lf = ((t - l0)", "lf = ((ti - l0)"),
                 ("torch.where((t >= fmax)[:, None], fogc, c)", "c"),
                 ("tt[sel] = t\n", "tt[sel] = t\n        tt = torch.minimum(tt, way)\n"),
                 ("d, t_i = d[sel], trc[sel]\n", "way = None\n    d, t_i = d[sel], trc[sel]\n"),
                 ("w0 = 1 - u - v\n", "way = torch.full((len(out),), 1e9, device=self.dev)\n    way[sel] = t\n    way = _indoors(self, o, dall, way)\n    w0 = 1 - u - v\n")):
        assert s.count(a) == 1, a
        s = s.replace(a, b)
    env = dict(vars(torch_trace), _lit=lit, _indoors=indoors, FADE=FADE, OUTSIDE=OUTSIDE)
    exec(s.replace(old, "L = _lit(self, t_i, u, v, face, m, px)"), env)
    T.o["tone"] = [0.0, T.o["tone"][1]]         # no lifting of the dark either
    T._shade = types.MethodType(env["_shade"], T)
