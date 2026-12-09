#!/usr/bin/env python3
"""Edit a level soup (gltf_to_soup.py output) before baking: open doors.

    level_edit.py open-doors IN.soup OUT.soup --at X,Y [--at X,Y ...]
                  [--jamb MATERIAL_INDEX] [--lip 4]
    level_edit.py doors IN.soup          list every closed door sector

A closed Doom door exported to a mesh is a thin sector whose ceiling sits on
its floor: a downward-facing horizontal patch at floor height, with the door
texture on the vertical faces along its sides (upper textures from floor to
each neighbour's ceiling) and no jambs (they have zero height). Opening one
the way Doom does:

  * the sector ceiling rises to the lowest neighbouring ceiling - lip (4),
  * the door faces are cut to the part above that (the lintel Doom leaves),
  * the sector's other boundary edges get jamb walls, floor to new ceiling,
    in the jamb material (DOORTRAK), facing into the opening.

Only the doors named with --at (any point inside the door sector) open, so
secret doors stay shut and the lattice's walk from the start never enters
what is behind them.
"""
import argparse
import json
import struct
import sys

import numpy as np

REC = np.dtype([("p", "<f4", 9), ("uv", "<f4", 6), ("m", "<u4")])


def load(path):
    b = open(path, "rb").read()
    assert b[:6] == b"PSOUP1", "not a soup"
    nmat, ntri = struct.unpack_from("<II", b, 8)
    off, mats = 16, []
    for _ in range(nmat):
        amb, fb, w, h = struct.unpack_from("<fIII", b, off)
        mats.append({"raw": b[off:off + 16 + w * h * 3], "w": w, "h": h})
        off += 16 + w * h * 3
    return b[:8], mats, np.frombuffer(b, REC, ntri, off).copy()


def save(path, head, mats, t):
    with open(path, "wb") as f:
        f.write(head + struct.pack("<II", len(mats), len(t)))
        for m in mats:
            f.write(m["raw"])
        f.write(t.tobytes())


def normals(p):
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    return n / (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)


def door_sectors(t):
    """Closed door sectors: groups of down-facing horizontal triangles lying on
    an up-facing floor at the same height and footprint. -> list of
    {tris, z, boundary edges [(a, b)], bbox}."""
    p = t["p"].reshape(-1, 3, 3).astype(np.float64)
    n = normals(p)
    down = np.nonzero((n[:, 2] < -0.99) & (np.ptp(p[:, :, 2], 1) < 1e-3))[0]
    up = np.nonzero((n[:, 2] > 0.99) & (np.ptp(p[:, :, 2], 1) < 1e-3))[0]
    upkey = {}
    for i in up:
        upkey.setdefault(round(float(p[i, 0, 2]), 2), []).append(i)
    cand = []
    for i in down:
        z = round(float(p[i, 0, 2]), 2)
        c = p[i, :, :2].mean(0)
        for j in upkey.get(z, []):
            if inside(c, p[j, :, :2]):
                cand.append(i)
                break
    # group by shared vertices
    groups, seen = [], set()
    key = lambda v: (round(v[0], 2), round(v[1], 2))
    for i in cand:
        if i in seen:
            continue
        g, todo = [], [i]
        seen.add(i)
        while todo:
            k = todo.pop()
            g.append(k)
            vk = {key(v) for v in p[k]}
            for j in cand:
                if j not in seen and vk & {key(v) for v in p[j]} and abs(p[j, 0, 2] - p[k, 0, 2]) < 1e-3:
                    seen.add(j)
                    todo.append(j)
        edges = {}
        for k in g:
            for a in range(3):
                e = (key(p[k, a]), key(p[k, (a + 1) % 3]))
                edges[tuple(sorted(e))] = edges.get(tuple(sorted(e)), 0) + 1
        bnd = [e for e, c in edges.items() if c == 1]
        xy = p[g][:, :, :2].reshape(-1, 2)
        groups.append({"tris": g, "z": float(p[g[0], 0, 2]), "edges": bnd,
                       "bbox": [float(v) for v in (*xy.min(0), *xy.max(0))]})
    return groups


def inside(pt, tri):
    a, b, c = tri
    d = lambda p1, p2, p3: (p1[0] - p3[0]) * (p2[1] - p3[1]) - (p2[0] - p3[0]) * (p1[1] - p3[1])
    d1, d2, d3 = d(pt, a, b), d(pt, b, c), d(pt, c, a)
    return not ((d1 < -1e-6 or d2 < -1e-6 or d3 < -1e-6) and (d1 > 1e-6 or d2 > 1e-6 or d3 > 1e-6))


def on_edge(seg, q, tol=0.5):
    """Is the 2-D segment q (2 points) on the line segment seg?"""
    a, b = np.array(seg[0]), np.array(seg[1])
    ab = b - a
    L = np.linalg.norm(ab)
    if L < 1e-6:
        return False
    for v in q:
        w = np.array(v) - a
        if abs(ab[0] * w[1] - ab[1] * w[0]) / L > tol:
            return False
        s = (w @ ab) / L
        if s < -tol or s > L + tol:
            return False
    return True


def clip_above(p, uv, zc):
    """Part of triangle (p 3x3, uv 3x2) with z >= zc, as 0-2 triangles."""
    pts = []
    for k in range(3):
        a, b = k, (k + 1) % 3
        ina, inb = p[a, 2] >= zc - 1e-6, p[b, 2] >= zc - 1e-6
        if ina:
            pts.append((p[a], uv[a]))
        if ina != inb:
            s = (zc - p[a, 2]) / (p[b, 2] - p[a, 2])
            pts.append((p[a] + s * (p[b] - p[a]), uv[a] + s * (uv[b] - uv[a])))
    return [(np.array([pts[0][0], pts[i][0], pts[i + 1][0]]), np.array([pts[0][1], pts[i][1], pts[i + 1][1]]))
            for i in range(1, len(pts) - 1)]


def open_doors(t, mats, points, jamb, lip):
    p = t["p"].reshape(-1, 3, 3).astype(np.float64)
    n = normals(p)
    secs = door_sectors(t)
    keep = np.ones(len(t), bool)
    add = []
    report = []
    for (x, y) in points:
        sec = next((s for s in secs if s["bbox"][0] - 1 <= x <= s["bbox"][2] + 1
                    and s["bbox"][1] - 1 <= y <= s["bbox"][3] + 1), None)
        if sec is None:
            sys.exit("no closed door sector at %g,%g (see: level_edit.py doors)" % (x, y))
        z0 = sec["z"]
        # door faces: vertical, bottom on the sector floor, along a boundary edge
        faces, used = [], set()
        vert = np.nonzero(np.abs(n[:, 2]) < 0.01)[0]
        for i in vert:
            if abs(p[i, :, 2].min() - z0) > 1e-3:
                continue
            q = [tuple(v[:2]) for v in p[i] if abs(v[2] - z0) < 1e-3]
            if len(q) < 1:
                continue
            for e in sec["edges"]:
                if on_edge(e, [tuple(v[:2]) for v in p[i]]):
                    faces.append(i)
                    used.add(e)
                    break
        if not faces:
            sys.exit("door at %g,%g: no door faces found" % (x, y))
        zc = min(p[i, :, 2].max() for i in faces) - lip
        # faces -> their lintel
        for i in faces:
            keep[i] = False
            for q, quv in clip_above(p[i], t["uv"][i].reshape(3, 2).astype(np.float64), zc):
                add.append((q, quv, t["m"][i]))
        # ceiling up
        for i in sec["tris"]:
            keep[i] = False
            q = p[i].copy()
            q[:, 2] = zc
            add.append((q, t["uv"][i].reshape(3, 2).astype(np.float64), t["m"][i]))
        # jambs on the other boundary edges, facing into the sector
        cx, cy = (sec["bbox"][0] + sec["bbox"][2]) / 2, (sec["bbox"][1] + sec["bbox"][3]) / 2
        jw, jh = mats[jamb]["w"], mats[jamb]["h"]
        nj = 0
        for e in sec["edges"]:
            if e in used:
                continue
            (ax, ay), (bx, by) = e
            mx, my = (ax + bx) / 2, (ay + by) / 2
            # winding so the normal points toward the sector centre
            nxy = np.array([by - ay, -(bx - ax)])
            if nxy @ np.array([cx - mx, cy - my]) < 0:
                (ax, ay), (bx, by) = (bx, by), (ax, ay)
            L = float(np.hypot(bx - ax, by - ay))
            A, B = np.array([ax, ay, z0]), np.array([bx, by, z0])
            C, D = np.array([bx, by, zc]), np.array([ax, ay, zc])
            u1, v1 = L / jw, (zc - z0) / jh
            for tri, tuv in (((A, C, B), ((0, v1), (u1, 0), (u1, v1))), ((A, D, C), ((0, v1), (0, 0), (u1, 0)))):
                q = np.array(tri)
                add.append((q, np.array(tuv, np.float64), jamb))
            nj += 1
        report.append({"at": [x, y], "floor": z0, "opens_to": zc, "door_faces": len(faces), "jambs": nj})
    out = t[keep]
    extra = np.zeros(len(add), REC)
    for k, (q, quv, m) in enumerate(add):
        extra[k]["p"] = q.reshape(9)
        extra[k]["uv"] = quv.reshape(6)
        extra[k]["m"] = m
    # every new triangle's normal: make it match the winding the tracer uses
    return np.concatenate([out, extra]), report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("doors"); s.add_argument("soup")
    s = sub.add_parser("open-doors"); s.add_argument("soup"); s.add_argument("out")
    s.add_argument("--at", action="append", required=True, help="X,Y inside a door sector")
    s.add_argument("--jamb", type=int, default=19, help="jamb material index (19 = DOORTRAK in E1M1)")
    s.add_argument("--lip", type=float, default=4.0, help="door stops this far below the lowest neighbour ceiling")
    o = ap.parse_args()
    head, mats, t = load(o.soup)
    if o.cmd == "doors":
        for s_ in door_sectors(t):
            print(json.dumps({"bbox": s_["bbox"], "floor": s_["z"], "edges": len(s_["edges"])}))
        return
    pts = [tuple(float(v) for v in a.split(",")) for a in o.at]
    t2, rep = open_doors(t, mats, pts, o.jamb, o.lip)
    save(o.out, head, mats, t2)
    print(json.dumps({"triangles": [len(t), len(t2)], "doors": rep}, indent=1))


if __name__ == "__main__":
    main()
