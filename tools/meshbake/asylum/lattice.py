#!/usr/bin/env python3
"""Lattice for a big sloped mesh (the Asylum: 532k triangles, too many for
rtx_meshbake.py's numpy ray-cast lattice), with a pitch for every node.

Writes what `rtx_meshbake.py lattice` writes (lattice.json, nodes.txt,
map.png, same grid and frame conventions) plus, in lattice.json,
"node_pitch" (each node's four cardinal pitch steps, for headings 0, H/4,
H/2, 3H/4) and "pitch_px" (px a step). The bake tilts every view by its
heading's step (rtx_meshbake.heading_pitch_px); the Game Gear eases the
camera between them with the vertical scroll.

How: every triangle is sampled as points into CELL-unit cells; a cell's
flat layers (|n.z| >= flat) are floors if nothing is within the headroom
above, and no obstacle within R cells sticks up more than step + slope *
distance below eye height. A flood from the start over floors with steps
<= step gives the walkable area; lattice nodes are the grid points on it,
kept if the fine area joins them to their neighbours.

Pitch: the walkable floor heights, smoothed over smooth units; for each
node and cardinal the slope over +-look units along it; pitch angle = gain
x atan(slope), in steps of pitch_px px at the config's focal length,
clamped to +-max_steps.

Config keys (the scene JSON; meshbake keys as usual): region, spacing, eye,
start, headings, focal, and "asylum_lattice": {cell, flat, step, slope_k,
r_cells, headroom, smooth, look, gain, pitch_px, max_steps}.

Usage: lattice.py SOUP CFG OUT
"""
import json
import math
import os
import sys

import numba
import numpy as np
from PIL import Image

DEF = {"cell": 6.4, "flat": 0.64, "step": 16.0, "slope_k": 1.25, "r_cells": 1, "headroom": 49.0,
       "smooth": 26.0, "look": 19.0, "gain": 0.6, "pitch_px": 4, "max_steps": 6}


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


@numba.njit(cache=True)
def sample_points(P, x0, y0, cell, nx, ny, step):
    out = []
    for k in range(len(P)):
        a = P[k, 0]; e1 = P[k, 1] - a; e2 = P[k, 2] - a
        n = np.cross(e1, e2); ln = np.sqrt((n * n).sum())
        if ln < 1e-9:
            continue
        nz = abs(n[2]) / ln
        s1 = int(np.sqrt((e1 * e1).sum()) / step) + 1
        s2 = int(np.sqrt((e2 * e2).sum()) / step) + 1
        for p in range(s1 + 1):
            for q in range(s2 + 1):
                u = p / s1; v = q / s2
                if u + v > 1:
                    continue
                x = a[0] + u * e1[0] + v * e2[0]; y = a[1] + u * e1[1] + v * e2[1]; z = a[2] + u * e1[2] + v * e2[2]
                i = int((x - x0) / cell); j = int((y - y0) / cell)
                if i < 0 or j < 0 or i >= nx or j >= ny:
                    continue
                out.append((float(j * nx + i), z, nz))
    return out


@numba.njit(cache=True)
def layers(Z, NZ, starts, ncell, flat):
    L = np.full((ncell, 4), np.nan)
    for c in range(ncell):
        k = 0; last = -1e9
        for q in range(starts[c], starts[c + 1]):
            if NZ[q] < flat:
                continue
            z = Z[q]
            if z - last > 8 and last > -1e8:
                if k < 4:
                    L[c, k] = last; k += 1
            last = z
        if last > -1e8 and k < 4:
            L[c, k] = last
    return L


@numba.njit(cache=True)
def check(L, Z, starts, nx, ny, R, cell, step, slope_k, eye, head):
    ok = np.zeros(L.shape, np.bool_)
    for j in range(ny):
        for i in range(nx):
            c = j * nx + i
            for k in range(4):
                fz = L[c, k]
                if np.isnan(fz):
                    continue
                good = True
                for q in range(starts[c], starts[c + 1]):
                    if Z[q] > fz + 2 and Z[q] < fz + head:
                        good = False; break
                for dj in range(-R, R + 1):
                    for di in range(-R, R + 1):
                        if not good:
                            break
                        jj = j + dj; ii = i + di
                        if jj < 0 or ii < 0 or jj >= ny or ii >= nx or di * di + dj * dj > R * R + 1:
                            continue
                        cc = jj * nx + ii
                        lim = fz + step + np.sqrt(di * di + dj * dj) * cell * slope_k
                        for q in range(starts[cc], starts[cc + 1]):
                            if Z[q] > lim and Z[q] < fz + eye:
                                good = False; break
                ok[c, k] = good
    return ok


@numba.njit(cache=True)
def flood(L, ok, nx, ny, c0, k0, step):
    seen = np.zeros(L.shape, np.bool_)
    st = [(c0, k0)]; seen[c0, k0] = True
    while len(st):
        c, k = st.pop(); j = c // nx; i = c % nx; z = L[c, k]
        for dj, di in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            jj = j + dj; ii = i + di
            if jj < 0 or ii < 0 or jj >= ny or ii >= nx:
                continue
            cc = jj * nx + ii
            for kk in range(4):
                if ok[cc, kk] and not seen[cc, kk] and abs(L[cc, kk] - z) <= step:
                    seen[cc, kk] = True; st.append((cc, kk))
    return seen


def box(a, r):
    """Mean over a (2r+1)^2 box (edges clamp)."""
    p = np.pad(a, r, mode="edge")
    c = p.cumsum(0).cumsum(1)
    c = np.pad(c, ((1, 0), (1, 0)))
    n = 2 * r + 1
    return (c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]) / (n * n)


def main():
    soup, cfgp, out = sys.argv[1:4]
    cfg = json.load(open(cfgp))
    A = dict(DEF, **cfg.get("asylum_lattice", {}))
    cell = A["cell"]
    x0, y0, x1, y1 = cfg["region"]
    nxf, nyf = int(math.ceil((x1 - x0) / cell)), int(math.ceil((y1 - y0) / cell))
    P = read_soup(soup)
    lo, hi = P.min(1), P.max(1)
    keep = (hi[:, 0] > x0) & (lo[:, 0] < x1) & (hi[:, 1] > y0) & (lo[:, 1] < y1)
    P = np.ascontiguousarray(P[keep])
    print("triangles in the region:", len(P), flush=True)
    pts = np.array(sample_points(P, float(x0), float(y0), cell, nxf, nyf, cell * 0.5))
    o = np.lexsort((pts[:, 1], pts[:, 0])); pts = pts[o]
    cid = pts[:, 0].astype(np.int64); Z = np.ascontiguousarray(pts[:, 1]); NZ = np.ascontiguousarray(pts[:, 2])
    starts = np.searchsorted(cid, np.arange(nxf * nyf + 1))
    L = layers(Z, NZ, starts, nxf * nyf, A["flat"])
    ok = check(L, Z, starts, nxf, nyf, int(A["r_cells"]), cell, A["step"], A["slope_k"], float(cfg["eye"]),
               A["headroom"])
    sx, sy = cfg["start"][:2]
    fi, fj = int((sx - x0) / cell), int((sy - y0) / cell)
    c0 = fj * nxf + fi
    ks = [k for k in range(4) if ok[c0, k]]
    assert ks, "start is not walkable: %s" % L[c0]
    seen = flood(L, ok, nxf, nyf, c0, ks[-1], A["step"])
    fz = np.where(seen, L, -np.inf).max(1).reshape(nyf, nxf)    # fine walkable floor (highest reachable)
    reach = seen.any(1).reshape(nyf, nxf)
    print("walkable: %.0f m2 (at 25.6 units a metre)" % (reach.sum() * (cell / 25.6) ** 2), flush=True)

    # smoothed floor for the pitch
    r = max(1, int(round(A["smooth"] / cell)))
    w = box(reach.astype(float), r)
    zs = box(np.where(reach, fz, 0.0), r) / np.maximum(w, 1e-9)
    def fine(x, y):
        i, j = int((x - x0) / cell), int((y - y0) / cell)
        if 0 <= i < nxf and 0 <= j < nyf:
            return i, j
        return None

    # the lattice grid, as rtx_meshbake.lattice()
    sp = cfg["spacing"]
    xs = sx + sp * np.arange(math.ceil((x0 - sx) / sp), math.floor((x1 - sx) / sp) + 1)
    ys = sy + sp * np.arange(math.floor((y1 - sy) / sp), math.ceil((y0 - sy) / sp) - 1, -1)
    nx, ny = len(xs), len(ys)
    gz = np.full((ny, nx), np.nan)
    for j in range(ny):
        for i in range(nx):
            q = fine(xs[i], ys[j])
            if q and reach[q[1], q[0]]:
                gz[j, i] = fz[q[1], q[0]]
    ok2 = ~np.isnan(gz)

    def joined(j, i, jj, ii):
        """fine walkable cells all the way between two nodes, heights close"""
        n = int(math.ceil(sp / cell * 2))
        zprev = gz[j, i]
        for t in np.linspace(0, 1, n + 1)[1:]:
            q = fine(xs[i] + (xs[ii] - xs[i]) * t, ys[j] + (ys[jj] - ys[j]) * t)
            if not q or not reach[q[1], q[0]] or abs(fz[q[1], q[0]] - zprev) > A["step"]:
                return False
            zprev = fz[q[1], q[0]]
        return True

    gi, gj = int(round((sx - xs[0]) / sp)), int(round((ys[0] - sy) / sp))
    assert ok2[gj, gi], "start node not walkable"
    seen2 = np.zeros_like(ok2); seen2[gj, gi] = True
    stack = [(gj, gi)]
    while stack:
        j, i = stack.pop()
        for dj, di in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            jj, ii = j + dj, i + di
            if 0 <= jj < ny and 0 <= ii < nx and ok2[jj, ii] and not seen2[jj, ii] and joined(j, i, jj, ii):
                seen2[jj, ii] = True; stack.append((jj, ii))
    grid = np.full((ny, nx), -1, int)
    nodes, pitch = [], []
    F, PX, MX, look = float(cfg["focal"]), int(A["pitch_px"]), int(A["max_steps"]), A["look"]
    card = [(1.0, 0.0), (0.0, -1.0), (-1.0, 0.0), (0.0, 1.0)]   # headings 0, H/4, H/2, 3H/4 (clockwise from +X)

    def zsm(x, y):
        q = fine(x, y)
        if not q or w[q[1], q[0]] <= 0:
            return None
        return zs[q[1], q[0]]
    for j in range(ny):
        for i in range(nx):
            if not seen2[j, i]:
                continue
            grid[j, i] = len(nodes)
            x, y = float(xs[i]), float(ys[j])
            nodes.append((x, y, float(gz[j, i]) + cfg["eye"]))
            c = []
            for dx, dy in card:
                za, zb = zsm(x + dx * look, y + dy * look), zsm(x - dx * look, y - dy * look)
                z0 = zsm(x, y)
                if za is not None and zb is not None:
                    sl = (za - zb) / (2 * look)
                elif za is not None and z0 is not None:
                    sl = (za - z0) / look
                elif zb is not None and z0 is not None:
                    sl = (z0 - zb) / look
                else:
                    sl = 0.0
                ang = A["gain"] * math.atan(sl)
                c.append(int(max(-MX, min(MX, round(math.tan(ang) * F / PX)))))
            pitch.append(c)
    os.makedirs(out, exist_ok=True)
    lat = {"origin": [float(xs[0]), float(-ys[0])], "spacing": sp, "nx": nx, "ny": ny,
           "nodes": len(nodes), "grid": grid.tolist(), "headings": cfg["headings"],
           "frame": "lattice y = -world y", "start_node": int(grid[gj, gi]),
           "node_floor": [round(z - cfg["eye"], 2) for _, _, z in nodes],
           "node_pitch": pitch, "pitch_px": PX}
    json.dump(lat, open(os.path.join(out, "lattice.json"), "w"))
    with open(os.path.join(out, "nodes.txt"), "w") as f:
        for k, (x, y, z) in enumerate(nodes):
            f.write("%d %.3f %.3f %.3f\n" % (k, x, y, z))
    img = np.zeros((ny, nx, 3), np.uint8)
    zz = np.array([z for _, _, z in nodes])
    h = (zz - zz.min()) / max(1e-9, zz.max() - zz.min())
    for k, (jj, ii) in enumerate(zip(*np.nonzero(grid >= 0))):
        n = grid[jj, ii]
        img[jj, ii] = (int(60 + 195 * h[n]), int(200 - 100 * h[n]), int(255 - 200 * h[n]))
    img[gj, gi] = (255, 0, 0)
    Image.fromarray(img).resize((nx * 6, ny * 6), Image.NEAREST).save(os.path.join(out, "map.png"))
    pa = np.abs(np.array(pitch))
    print(json.dumps({"nodes": len(nodes), "grid": [nx, ny], "views": len(nodes) * cfg["headings"],
                      "start_node": lat["start_node"],
                      "pitch_steps_hist": np.bincount(pa.ravel(), minlength=MX + 1).tolist()}))


if __name__ == "__main__":
    main()
