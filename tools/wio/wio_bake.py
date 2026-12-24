"""Bake 360-degree panoramas of one Doom room for the Wio Terminal player.

One cylindrical panorama per standing spot, 1024 columns (a full turn) by 240
rows, rendered with the RTX baker of another checkout (BAKER). Run it through
that checkout's rtx_env.bat, which sets up CUDA/MSVC and changes to its root:

    rtx_env.bat <this file> --out <abs dir> [--box X0,Y0,X1,Y1] [--spacing 6]

Writes OUT/pano.npy (N,240,1024,3 uint8), OUT/spots.json. All of it is derived
from the Doom WAD: build output only, never committed.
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
o = ap.parse_args()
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


def strip(a, *flags):
    a = list(a)
    for f in flags:
        while f in a:
            k = a.index(f)
            del a[k:k + 2]
    return a


cfg = mb.load_cfg(o.scene)
soup = "build/meshbake/e1m1_route.soup"
# off: effects tied to one heading (the player's shadow and reflection), the Game
# Gear's palette animation, and the sun's walk west (one room needs one sun)
args = strip(cfg["trace"], "-pshadow", "-mirror", "-poison", "-lamp", "-sunpath", "-ss", "-camlight", "-lcfocus")
args += ["-ss", str(o.ss), "-camlight", "128,0.55,0", "-lcfocus", "-1056,3540,900"] + mb.sky_args(cfg, soup)

x0, y0, x1, y1 = map(float, o.box.split(","))
nodes = np.loadtxt(os.path.join(o.lattice, "nodes.txt"))
near = nodes[(abs(nodes[:, 1] - (x0 + x1) / 2) < x1 - x0) & (abs(nodes[:, 2] - (y0 + y1) / 2) < y1 - y0)]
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
T = Pano(soup, args, R, PW, PH, 1, "cuda", c_tracer=str(rtx_bake.native_c_tracer()))
n = min(o.limit or len(spots), len(spots))
pick = range(n) if not o.limit else [int(k) for k in np.linspace(0, len(spots) - 1, n)]
os.makedirs(o.out, exist_ok=True)
out = np.lib.format.open_memmap(os.path.join(o.out, "pano.npy"), "w+", np.uint8, (n, PH, PW, 3))
log = open(os.path.join(o.out, "bake.log"), "w")


def say(m):
    print(m, flush=True)
    print(m, file=log, flush=True)


t = time.time()
for k, i in enumerate(pick):
    out[k] = T.node(*spots[i])[0].cpu().numpy()
    if k % 50 == 49:
        v = (k + 1) / (time.time() - t)
        say("%d/%d panoramas, %.1f a second, %.0f s left" % (k + 1, n, v, (n - k - 1) / v))
out.flush()
json.dump({"spacing": s, "x0": x0, "y0": y0, "nx": nx, "ny": ny, "grid": grid.tolist(),
           "spots": spots, "picked": list(pick), "start": cfg["start"], "seconds": time.time() - t},
          open(os.path.join(o.out, "spots.json"), "w"))
say("done: %d panoramas in %.1fs" % (n, time.time() - t))
