#!/usr/bin/env python3
"""Flatten a folder of OBJ + MTL + texture files (the Asylum map, as the
Asylum renderer reads it) into the triangle soup the tracers read
(format: tools/panobake/gltf_to_soup.py).

Follows the Asylum renderer's own choices (render.py): skips the m9000,
m9100, m5201 and m9999 parts and the sky / water / light-shaft / AO-overlay
materials. Alpha-cutout materials (grass tufts, chains, decals, handrails;
the renderer alpha-tests them) are dropped by default, since the soup has no
alpha; --keep-cutout keeps them as solid quads.

Y-up OBJ -> the tracers' Z-up world: (x, y, z) -> (x, -z, y) * scale, the
same turn gltf_to_soup.py makes. Default scale 25.6: 1 m = 25.6 units, so a
41-unit eye is 1.6 m, as in the Doom bakes.

Textures are box-filtered down to --max-tex on the longer side.

Usage: obj_to_soup.py OBJ_DIR OUT.soup [--scale S] [--ambient A] [--max-tex N]
"""
import argparse
import glob
import os
import struct

import numpy as np
from PIL import Image

SKIP_OBJ = ("m9000", "m9100", "m5201", "m9999")
SKIP_TEX = ("light_shaft", "bg_shaft", "m18_ao", "lit_black", "water", "bg_cloud", "m19_sky")
CUTOUT = ("grass", "decal", "chain", "frower", "insect", "bone", "handrail")


def read_mtl(path):
    mats, name = {}, None
    if not os.path.exists(path):
        return mats
    for line in open(path, errors="replace"):
        p = line.split()
        if not p:
            continue
        if p[0] == "newmtl":
            name = p[1]
            mats[name] = {}
        elif name is not None and p[0].startswith("map_"):
            mats[name][p[0]] = p[-1]
    return mats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--scale", type=float, default=25.6)
    ap.add_argument("--ambient", type=float, default=0.42)
    ap.add_argument("--max-tex", type=int, default=512)
    ap.add_argument("--keep-cutout", action="store_true")
    a = ap.parse_args()
    texid, mats_out = {}, []

    def material(tex):
        if tex not in texid:
            path = os.path.join(a.src, tex) if tex else ""
            if tex and os.path.exists(path):
                im = Image.open(path).convert("RGB")
                s = a.max_tex / max(im.size)
                if s < 1:
                    im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.BOX)
                rgb = np.array(im)
            else:
                rgb = np.full((1, 1, 3), 102, np.uint8)
            texid[tex] = len(mats_out)
            mats_out.append(rgb)
        return texid[tex]

    P, U, M, names = [], [], [], {}
    dropped = {}
    for path in sorted(glob.glob(os.path.join(a.src, "*.obj"))):
        base = os.path.basename(path)
        if base.startswith(SKIP_OBJ):
            continue
        mtl = read_mtl(path[:-3] + "mtl")
        vs, uv = [], []
        faces = {}
        tex, cut = "", False
        for line in open(path, errors="replace"):
            p = line.split()
            if not p:
                continue
            if p[0] == "v":
                vs.append([float(x) for x in p[1:4]])
            elif p[0] == "vt":
                uv.append([float(x) for x in p[1:3]])
            elif p[0] == "usemtl":
                m = mtl.get(p[1], {})
                tex = m.get("map_Kd", "")
                cut = bool(m.get("map_d")) or any(k in tex.lower() for k in CUTOUT)
            elif p[0] == "f":
                tl = tex.lower()
                if any(s in tl for s in SKIP_TEX) or (cut and not a.keep_cutout):
                    dropped[tex] = dropped.get(tex, 0) + 1
                    continue
                q = [[int(x) if x else 0 for x in (t.split("/") + ["0"])[:2]] for t in p[1:]]
                f = faces.setdefault(tex, [])
                for j in range(1, len(q) - 1):
                    f.extend((q[0], q[j], q[j + 1]))
        v = np.array(vs, np.float64)
        t = np.array(uv, np.float64) if uv else np.zeros((1, 2))
        for tx, f in faces.items():
            f = np.array(f, np.int64)
            P.append(v[f[:, 0] - 1].reshape(-1, 3, 3))
            U.append(t[np.maximum(f[:, 1] - 1, 0)].reshape(-1, 3, 2))
            M.append(np.full(len(f) // 3, material(tx)))
            names[tx] = texid[tx]
    P, U, M = np.concatenate(P), np.concatenate(U), np.concatenate(M)
    P = np.stack([P[..., 0], -P[..., 2], P[..., 1]], -1) * a.scale
    U[..., 1] = 1.0 - U[..., 1]       # OBJ v runs up; the soup's image rows run down
    with open(a.out, "wb") as f:
        f.write(b"PSOUP1\0\0" + struct.pack("<II", len(mats_out), len(P)))
        for rgb in mats_out:
            h, w = rgb.shape[:2]
            f.write(struct.pack("<fIII", a.ambient, 0, w, h))
            f.write(np.ascontiguousarray(rgb).tobytes())
        rec = np.zeros(len(P), dtype=[("p", "<f4", 9), ("u", "<f4", 6), ("m", "<u4")])
        rec["p"] = P.reshape(-1, 9)
        rec["u"] = U.reshape(-1, 6)
        rec["m"] = M
        f.write(rec.tobytes())
    with open(os.path.splitext(a.out)[0] + ".materials.txt", "w") as f:
        for tx, i in sorted(names.items(), key=lambda kv: kv[1]):
            f.write("%d %s\n" % (i, tx or "(untextured)"))
    lo, hi = P.reshape(-1, 3).min(0), P.reshape(-1, 3).max(0)
    print("%s: %d triangles, %d materials, bounds %s .. %s; dropped %d faces (%d materials)" % (
        a.out, len(P), len(mats_out), np.round(lo, 1).tolist(), np.round(hi, 1).tolist(),
        sum(dropped.values()), len(dropped)))


if __name__ == "__main__":
    main()
