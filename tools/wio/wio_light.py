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
import textwrap
import time
import types

import torch
import torch_trace

GAMMA = 2.2
SUN = 1.5                       # linear light of the baker's sun, for each unit of its
SKY = (1.10, 1.25, 1.50)        # linear light of an open sky
LEAST = 0.012                   # light everywhere, so nothing is quite black
BOOST = 2.2                     # surfaces reflect this much more than their texture says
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


def sun_at(T, tri, u, v, face):
    """The baker's sun light on a surface (its cache's nearest point)."""
    n = T.lcn[tri]
    has = n > 0
    n = n.clamp_min(1)
    a, b = (u * n).round().long(), (v * n).round().long()
    i = T.lco[tri] + (face * (n + 1) ** 2 + b * (n + 1) + a) * 2 + 1
    return torch.where(has, T.lcd[torch.where(has, i, torch.zeros_like(i))], torch.zeros_like(u)) * T.msun[T.M[tri]]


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


def gather(T, to, frm, rays, batch=1 << 22):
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
        E = frm.at(tri, u, v, face) + sun_at(T, tri, u, v, face)[:, None] * T.suncol * SUN
        f = T.focus[m]
        beam = (T.N[tri] * d).sum(1).abs().clamp_min(1e-4) ** f * (f + 2) / 2       # as much light in all
        c = T.albedo[m] * E + T.glow[m] * beam[:, None]
        c = torch.where((hit & ~T.msky[m])[:, None], c, sky * ((d[:, 2:] > 0) | hit[:, None]))
        out[a:b] = c.reshape(b - a, rays, 3).mean(1) + LEAST
    to.L = out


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
        T.albedo[i] = (lin.mean(0) * BOOST).clamp_max(0.85)
        if i in LAMPS:
            T.lampk[i] = 1
            T.focus[i] = FOCUS.get(i, 0)
            T.glow[i] = torch.tensor(LAMPS[i], device=dev)
    coarse = Grid(T, 24.0)
    for k in range(bounces):
        gather(T, coarse, coarse, 256)
        print("bounce %d: %d points, mean light %.4f, %.1f s" % (k + 1, coarse.count, coarse.L.mean(), time.time() - t0), flush=True)
    x0, y0, x1, y1 = box
    T.lmap = Grid(T, texel, (x0 - margin, y0 - margin, x1 + margin, y1 + margin))
    gather(T, T.lmap, coarse, rays)
    sunlight(T, T.lmap)
    far = Grid(T, 24.0)                 # beyond the fine grid: the coarse one
    far.L = coarse.L
    T.lfar = far
    print("fine: %d points, %.1f s, %.0f million rays" % (T.lmap.count, time.time() - t0,
          (coarse.count * 256 * bounces + T.lmap.count * rays) / 1e6), flush=True)
    T.lexp = exposure
    use(T)


def lit(T, tri, u, v, face, sun, m, px):
    """What multiplies the texture: light on the surface, back in display values."""
    near = T.lmap.n[tri] > 0
    E = torch.where(near[:, None], T.lmap.at(tri, u, v, face), T.lfar.at(tri, u, v, face))
    sun = torch.where(near, T.lmap.at(tri, u, v, face, T.lmap.sun)[:, 0] * T.msun[m], sun)
    L = ((E + sun[:, None] * T.suncol * SUN) * T.lexp).clamp_min(0) ** (1 / GAMMA)
    lamp = (T.lampk[m] > 0) & (px.amax(1) > LIT)
    return torch.where(lamp[:, None], L.clamp_min(1.3), L)


def use(T):
    """The baker's _shade() with that light in place of its own."""
    s = textwrap.dedent(inspect.getsource(torch_trace.TorchTracer._shade))
    old = "L = A[:, None] * self.ambcol + (Sn * self.msun[m])[:, None] * self.suncol"
    assert s.count(old) == 1
    env = dict(vars(torch_trace), _lit=lit)
    exec(s.replace(old, "L = _lit(self, t_i, u, v, face, Sn * self.msun[m], m, px)"), env)
    T._shade = types.MethodType(env["_shade"], T)
