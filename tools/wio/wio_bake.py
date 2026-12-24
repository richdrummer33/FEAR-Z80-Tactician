"""Bake 360-degree panoramas of one Doom room for the Wio Terminal player.

One cylindrical panorama per standing spot, 1024 columns (a full turn) by 240
rows, rendered with the RTX baker of another checkout (BAKER). Run it through
that checkout's rtx_env.bat, which sets up CUDA/MSVC and changes to its root:

    rtx_env.bat <this file> --out <abs dir> [--box X0,Y0,X1,Y1] [--spacing 6]

Writes OUT/pano.npy (N,240,1024,3 uint8), OUT/spots.json and OUT/surf.npz, the
surfaces every column crosses (see Pano.surfaces), for the depth warp.
    --level         the whole route instead of one room (about 15 minutes, 8.5 GB)
    --geometry      only surf.npz, for a room already baked
    --truth N       only OUT/truth.npz: N panoramas from random places between the
                    spots, what a perfect warp would show
    --bounce 4      light traced from sun, sky and lamps and passed on 4 times
                    (wio_light.py) in place of the flat fill light
    --draft         with it: a rough, quick light map, for a look before a long bake
All of it is derived from the Doom WAD: build output only, never committed.
"""
import argparse
import json
import os
import sys
import time

import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("--baker", default="G:/Git/FEAR-Z80-Tactician-npc")
ap.add_argument("--scene", default="tools/meshbake/scenes/e1m1_route12.json")
ap.add_argument("--lattice", default="build/meshbake/route12_rtx_shadow2")
ap.add_argument("--out", required=True)
ap.add_argument("--box", default="-1248,3408,-864,3660")
ap.add_argument("--spacing", type=float, default=6)
ap.add_argument("--ss", type=int, default=2)
ap.add_argument("--limit", type=int, default=0)
ap.add_argument("--level", action="store_true", help="the whole route: every spot of --lattice, 12 units apart")
ap.add_argument("--geometry", action="store_true")
ap.add_argument("--truth", type=int, default=0)
ap.add_argument("--bounce", type=int, default=0)
ap.add_argument("--draft", action="store_true")
ap.add_argument("--near", help="X,Y;X,Y...: only the spots nearest to these")
o = ap.parse_args()
here = os.path.dirname(os.path.abspath(__file__))
os.chdir(o.baker)
sys.path.insert(0, os.path.join(o.baker, "tools", "meshbake"))
import torch  # noqa: E402
import meshbake as mb  # noqa: E402
import rtx_bake  # noqa: E402
import rtx_trace  # noqa: E402

PW, PH = 1024, 240
R = PW / (2 * np.pi)            # cylinder radius in pixels: columns are square at eye level


class Pano(rtx_trace.TorchTracer):
    """The planar tracer with one 'heading' that is a whole turn."""

    def _dirs(self, h, iy, ix):
        th = (ix.float() + 0.5) * (2 * np.pi / (self.W * self.SS))
        up = self.gb[iy]
        il = 1.0 / torch.sqrt(1 + up * up)
        # turning right = growing column; column 0 looks along +x (yaw 0)
        return torch.stack([torch.cos(th) * il, torch.sin(th) * -il, up * il], 1)

    @torch.no_grad()
    def surfaces(self, x, y, z):
        """Runs of rows on one surface, column by column: their column, first row,
        kind (0 wall, 1 floor or ceiling, 2 sky) and its measure: a wall's level
        distance from the eye, a floor's height above it (below: negative)."""
        r = (torch.arange(PH, device=self.dev).float() + 0.5 - PH / 2) / R
        c = (torch.arange(PW, device=self.dev).float() + 0.5) * (2 * np.pi / PW)
        c, r = c.repeat_interleave(PH), r.repeat(PW)
        d = torch.stack([torch.cos(c), -torch.sin(c), -r], 1)       # level length 1: t is the level distance
        o = torch.tensor([x, y, z], dtype=torch.float32, device=self.dev)
        tri, tuv = self.optix_hits(o, d)
        n, t = self.N[tri.clamp_min(0)][:, 2].abs(), tuv[:, 0]
        kind = torch.where(n > 0.7, 1, 0)
        kind[(tri < 0) | self.msky[self.M[tri.clamp_min(0)]]] = 2
        odd = int(((n > 0.02) & (n < 0.98) & (kind < 2)).sum())
        val = torch.where(kind == 1, -r * t, torch.where(kind == 0, t, torch.zeros_like(t)))
        new = torch.ones_like(kind, dtype=torch.bool)
        tol = torch.where(kind[1:] == 0, 0.01 * val[1:], torch.full_like(val[1:], 0.5))
        new[1:] = (kind[1:] != kind[:-1]) | ((val[1:] - val[:-1]).abs() > tol)
        new[::PH] = True
        k = torch.nonzero(new).squeeze(1)
        return [a.cpu().numpy() for a in ((k // PH).to(torch.int16), (k % PH).to(torch.uint8), kind[k].to(torch.uint8), val[k])], odd


def strip(a, *flags):
    a = list(a)
    for f in flags:
        while f in a:
            k = a.index(f)
            del a[k:k + 2]
    return a


cfg = mb.load_cfg(o.scene)
soup = "build/meshbake/e1m1_route.soup"
# off: effects tied to one heading (the player's shadow and reflection) and the
# Game Gear's palette animation. One room also needs only one sun, not its walk west
args = strip(cfg["trace"], "-pshadow", "-mirror", "-poison", "-lamp", "-ss", "-camlight")
if not o.level:
    args = strip(args, "-sunpath", "-lcfocus") + ["-lcfocus", "-1056,3540,900"]
args += ["-ss", str(o.ss), "-camlight", "128,0.55,0"] + mb.sky_args(cfg, soup)

nodes = np.loadtxt(os.path.join(o.lattice, "nodes.txt"))
if o.level:
    o.spacing = 12
    o.box = "%g,%g,%g,%g" % (*nodes[:, 1:3].min(0), *nodes[:, 1:3].max(0))
x0, y0, x1, y1 = map(float, o.box.split(","))
near = nodes if o.level else nodes[(abs(nodes[:, 1] - (x0 + x1) / 2) < x1 - x0) & (abs(nodes[:, 2] - (y0 + y1) / 2) < y1 - y0)]
have = {(int(a), int(b)): z for _, a, b, z in near}
s = o.spacing
nx, ny = int((x1 - x0) / s) + 1, int((y1 - y0) / s) + 1
grid = np.full((ny, nx), -1, int)
spots = []
for j in range(ny):
    for i in range(nx):
        x, y = x0 + i * s, y0 + j * s
        # walkable when every 12-unit lattice corner around it is
        cx = {int(np.floor((x - x0) / 12) * 12 + x0), int(np.ceil((x - x0) / 12) * 12 + x0)}
        cy = {int(np.floor((y - y0) / 12) * 12 + y0), int(np.ceil((y - y0) / 12) * 12 + y0)}
        zs = [have.get((a, b)) for a in cx for b in cy]
        if None in zs:
            continue
        grid[j, i] = len(spots)
        spots.append((x, y, sum(zs) / len(zs)))
print("%d spots, %g units apart" % (len(spots), s), flush=True)


def tracer(a):
    return Pano(soup, a, R, PW, PH, 1, "cuda", c_tracer=str(rtx_bake.native_c_tracer()))


T = None if o.bounce else tracer(args)
if o.bounce:
    sys.path.insert(0, here)
    import rtx_origins
    import wio_light
    rtx_origins.patch(os.path.join(here, "..", "..", "build", "wio", "light"))


def suns():
    """The spots by where the sun stands for them (-sunpath, as torch_trace._sun_for),
    each with a tracer lit for it. One at a time: eight light maps do not fit the GPU."""
    global T
    path = [float(v) for v in args[args.index("-sunpath") + 1].split(",")] if "-sunpath" in args else [0, 1, 0, 0]
    sun = [float(v) for v in args[args.index("-sun") + 1].split(",")]
    x = np.array(spots)[list(pick), 0]
    step = np.round(np.clip((path[0] - x) / (path[0] - path[1]), 0, 1) * path[3]).astype(int)
    soft = float(args[args.index("-sunsoft") + 1].split(",")[0])
    for b in np.unique(step):
        az = sun[0] + (path[2] - sun[0]) * b / max(path[3], 1)
        a = strip(args, "-sunpath", "-sun", "-lcache") + ["-sun", ",".join("%g" % v for v in [az] + sun[1:]), "-lcache", "24"]
        T = None                        # its memory first
        torch.cuda.empty_cache()
        T = tracer(a)
        k = np.nonzero(step == b)[0]
        s_ = np.array(spots)[np.array(list(pick))[k]]
        print("sun %g degrees: %d spots" % (az, len(k)), flush=True)
        wio_light.light(T, (*s_[:, :2].min(0), *s_[:, :2].max(0)), soft, o.bounce,
                        **(dict(texel=12, rays=128) if o.draft else {}))
        yield k
n = min(o.limit or len(spots), len(spots))
pick = range(n) if not o.limit else [int(k) for k in np.linspace(0, len(spots) - 1, n)]
if o.near:
    pick = sorted({int(np.hypot(*(np.array(spots)[:, :2] - [float(v) for v in q.split(",")]).T).argmin()) for q in o.near.split(";")})
    n = len(pick)
os.makedirs(o.out, exist_ok=True)


def geometry():
    t, S, first, odd = time.time(), [], [0], 0
    for i in pick:
        a, k = T.surfaces(*spots[i])
        S.append(a)
        first.append(first[-1] + len(a[0]))
        odd += k
    np.savez(os.path.join(o.out, "surf.npz"), first=np.array(first), **{
        n: np.concatenate([a[j] for a in S]) for j, n in enumerate(("col", "row", "kind", "val"))})
    print("surfaces: %.2f runs a column, %d slanted samples, %.0f s" % (first[-1] / n / PW, odd, time.time() - t))


if o.truth:
    rng, at = np.random.default_rng(1), []
    while len(at) < o.truth:
        u, v = rng.uniform(0, nx - 1), rng.uniform(0, ny - 1)
        i, j = int(u), int(v)
        if (grid[j:j + 2, i:i + 2] >= 0).all():
            at.append((x0 + u * s, y0 + v * s, spots[grid[j, i]][2]))
    np.savez(os.path.join(o.out, "truth.npz"), at=np.array(at), pano=np.stack([T.node(*a)[0].cpu().numpy() for a in at]))
if o.truth or o.geometry:
    if o.geometry:
        geometry()
    sys.exit()
out = np.lib.format.open_memmap(os.path.join(o.out, "pano.npy"), "w+", np.uint8, (n, PH, PW, 3))
log = open(os.path.join(o.out, "bake.log"), "w")


def say(m):
    print(m, flush=True)
    print(m, file=log, flush=True)


t, done, pick = time.time(), 0, list(pick)
for part in suns() if o.bounce else [range(n)]:
    for k in part:
        out[k] = T.node(*spots[pick[k]])[0].cpu().numpy()
        done += 1
        if done % 50 == 0:
            v = done / (time.time() - t)
            say("%d/%d panoramas, %.1f a second, %.0f s left" % (done, n, v, (n - done) / v))
out.flush()
geometry()
json.dump({"spacing": s, "x0": x0, "y0": y0, "nx": nx, "ny": ny, "grid": grid.tolist(),
           "spots": spots, "picked": list(pick), "start": cfg["start"], "seconds": time.time() - t},
          open(os.path.join(o.out, "spots.json"), "w"))
say("done: %d panoramas in %.1fs" % (n, time.time() - t))
