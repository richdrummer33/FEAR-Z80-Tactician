#!/usr/bin/env python3
"""Flatten a textured glTF 2.0 (.gltf + .bin + images, or .glb) into the
triangle soup the panorama tracer reads.

Applies every node's transform (matrix or TRS) down the scene graph, keeps
TEXCOORD_0 and each material's base-colour texture (times its factor), and
turns Y-up glTF into the tracer's Z-up world, scaled by --scale.

Per-material light comes from the material's "extras" if present
({"ambient": 0..1, "fullbright": bool}), else --ambient. --fullbright NAME
marks more materials as unshaded (light fixtures, sky boxes).

Output (little endian):
  "PSOUP1\\0\\0" u32 nmat u32 ntri
  nmat x { f32 ambient, u32 fullbright, u32 w, u32 h, w*h*3 bytes RGB }
  ntri x { 9 f32 positions, 6 f32 uvs, u32 material }

Usage: gltf_to_soup.py IN.gltf|IN.glb OUT.soup [--scale S] [--ambient A]
                       [--fullbright NAME ...] [--bounds x0,y0,z0,x1,y1,z1]
"""
import argparse
import base64
import io
import json
import math
import os
import struct

import numpy as np
from PIL import Image

CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16,
      5125: np.uint32, 5126: np.float32}
NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def load(path):
    raw = open(path, "rb").read()
    base = os.path.dirname(os.path.abspath(path))
    bins = []
    if raw[:4] == b"glTF":
        off = 12
        gl, chunk_bin = None, None
        while off < len(raw):
            ln, typ = struct.unpack_from("<II", raw, off)
            data = raw[off + 8:off + 8 + ln]
            if typ == 0x4E4F534A:
                gl = json.loads(data)
            elif typ == 0x004E4942:
                chunk_bin = data
            off += 8 + ln
    else:
        gl, chunk_bin = json.loads(raw), None
    for b in gl.get("buffers", []):
        uri = b.get("uri")
        if uri is None:
            bins.append(chunk_bin)
        elif uri.startswith("data:"):
            bins.append(base64.b64decode(uri.split(",", 1)[1]))
        else:
            bins.append(open(os.path.join(base, uri), "rb").read())
    return gl, bins, base


def accessor(gl, bins, i):
    a = gl["accessors"][i]
    v = gl["bufferViews"][a["bufferView"]]
    dt = np.dtype(CT[a["componentType"]])
    n = NC[a["type"]]
    off = v.get("byteOffset", 0) + a.get("byteOffset", 0)
    stride = v.get("byteStride", 0) or dt.itemsize * n
    buf = bins[v["buffer"]]
    out = np.empty((a["count"], n), dt)
    if stride == dt.itemsize * n:
        out[:] = np.frombuffer(buf, dt, a["count"] * n, off).reshape(-1, n)
    else:
        for k in range(a["count"]):
            out[k] = np.frombuffer(buf, dt, n, off + k * stride)
    if a.get("normalized") and dt.kind in "iu":
        out = out.astype(np.float32) / np.iinfo(dt).max
    return out


def node_matrix(nd):
    if "matrix" in nd:
        return np.array(nd["matrix"], float).reshape(4, 4).T
    t = np.array(nd.get("translation", [0, 0, 0]), float)
    x, y, z, w = nd.get("rotation", [0, 0, 0, 1])
    s = np.array(nd.get("scale", [1, 1, 1]), float)
    r = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r * s
    m[:3, 3] = t
    return m


def image_rgb(gl, bins, base, tex_index, factor):
    if tex_index is None:
        c = np.clip(np.array(factor[:3]) * 255, 0, 255).astype(np.uint8)
        return np.tile(c, (1, 1, 1))
    img = gl["images"][gl["textures"][tex_index]["source"]]
    if "uri" in img and not img["uri"].startswith("data:"):
        im = Image.open(os.path.join(base, img["uri"]))
    elif "uri" in img:
        im = Image.open(io.BytesIO(base64.b64decode(img["uri"].split(",", 1)[1])))
    else:
        v = gl["bufferViews"][img["bufferView"]]
        o = v.get("byteOffset", 0)
        im = Image.open(io.BytesIO(bins[v["buffer"]][o:o + v["byteLength"]]))
    a = np.asarray(im.convert("RGB"), np.float32) * np.array(factor[:3])
    return np.clip(a, 0, 255).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--ambient", type=float, default=0.5)
    ap.add_argument("--fullbright", nargs="*", default=[])
    ap.add_argument("--bounds", help="keep triangles touching this box "
                    "(after scaling, Z-up): x0,y0,z0,x1,y1,z1")
    a = ap.parse_args()
    gl, bins, base = load(a.src)
    mats = []
    for m in gl.get("materials", []):
        pbr = m.get("pbrMetallicRoughness", {})
        t = pbr.get("baseColorTexture", {}).get("index")
        f = pbr.get("baseColorFactor", [1, 1, 1, 1])
        ex = m.get("extras", {})
        mats.append(dict(rgb=image_rgb(gl, bins, base, t, f),
                         ambient=float(ex.get("ambient", a.ambient)),
                         fullbright=bool(ex.get("fullbright")) or m.get("name") in a.fullbright))
    mats.append(dict(rgb=np.full((1, 1, 3), 200, np.uint8), ambient=a.ambient, fullbright=False))
    default_mat = len(mats) - 1
    yup_to_zup = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], float)
    root = yup_to_zup @ np.diag([a.scale, a.scale, a.scale, 1.0])
    P, U, M = [], [], []

    def walk(ni, parent):
        nd = gl["nodes"][ni]
        m = parent @ node_matrix(nd)
        if "mesh" in nd:
            for pr in gl["meshes"][nd["mesh"]]["primitives"]:
                if pr.get("mode", 4) != 4:
                    continue
                pos = accessor(gl, bins, pr["attributes"]["POSITION"]).astype(float)
                pos = (m @ np.c_[pos, np.ones(len(pos))].T).T[:, :3]
                uv = (accessor(gl, bins, pr["attributes"]["TEXCOORD_0"]).astype(float)
                      if "TEXCOORD_0" in pr["attributes"] else np.zeros((len(pos), 2)))
                idx = (accessor(gl, bins, pr["indices"]).ravel().astype(np.int64)
                       if "indices" in pr else np.arange(len(pos)))
                P.append(pos[idx].reshape(-1, 3, 3))
                U.append(uv[idx].reshape(-1, 3, 2))
                M.append(np.full(len(idx) // 3, pr.get("material", default_mat)))
        for c in nd.get("children", []):
            walk(c, m)

    for ni in gl["scenes"][gl.get("scene", 0)]["nodes"]:
        walk(ni, root)
    P, U, M = np.concatenate(P), np.concatenate(U), np.concatenate(M)
    if a.bounds:
        b = [float(v) for v in a.bounds.split(",")]
        lo, hi = P.min(1), P.max(1)
        keep = np.all((hi >= b[:3]) & (lo <= b[3:]), axis=1)
        P, U, M = P[keep], U[keep], M[keep]
    with open(a.out, "wb") as f:
        f.write(b"PSOUP1\0\0" + struct.pack("<II", len(mats), len(P)))
        for m in mats:
            h, w = m["rgb"].shape[:2]
            f.write(struct.pack("<fIII", m["ambient"], int(m["fullbright"]), w, h))
            f.write(np.ascontiguousarray(m["rgb"]).tobytes())
        rec = np.zeros(len(P), dtype=[("p", "<f4", 9), ("u", "<f4", 6), ("m", "<u4")])
        rec["p"] = P.reshape(-1, 9)
        rec["u"] = U.reshape(-1, 6)
        rec["m"] = M
        f.write(rec.tobytes())
    lo, hi = P.reshape(-1, 3).min(0), P.reshape(-1, 3).max(0)
    print("%s: %d triangles, %d materials, bounds %s .. %s" % (
        a.out, len(P), len(mats), np.round(lo, 1).tolist(), np.round(hi, 1).tolist()))


if __name__ == "__main__":
    main()
