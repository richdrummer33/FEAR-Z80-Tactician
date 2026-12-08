#!/usr/bin/env python3
"""Write the original test scene for the panorama-lattice bake as glTF 2.0.

One room with a sunken inset (one 24-unit step down) along its window wall,
a window opening onto an open-sky courtyard, and a short hallway leaving the
opposite wall. Textures are generated here (64x64, nearest-sampled, one
texel per world unit). Everything is original; the bake pipeline takes any
textured glTF the same way (see README.md in this directory).

World units are Z-up while building; the file is written Y-up as glTF
expects, and tools/panobake/gltf_to_soup.py turns it back.

Usage: make_scene.py OUT_DIR
"""
import json
import os
import struct
import sys

import numpy as np
from PIL import Image

RNG = np.random.default_rng(7)

# ---------------------------------------------------------------- textures


def noise(h, w, scale, amp):
    small = RNG.random((max(1, h // scale), max(1, w // scale)))
    big = np.kron(small, np.ones((scale, scale)))[:h, :w]
    return (big - 0.5) * amp


def tex_panel():
    t = np.zeros((64, 64, 3))
    t[:] = (118, 104, 86)
    t += noise(64, 64, 4, 18)[..., None] + noise(64, 64, 1, 10)[..., None]
    for y in (0, 31, 32, 63):
        t[y, :] = (60, 52, 44)
    for x in (0, 63):
        t[:, x] = (60, 52, 44)
    t[14:18, :] = (88, 92, 98)                     # steel band
    t[15, :] = (140, 146, 150)
    for (y, x) in ((5, 5), (5, 58), (26, 5), (26, 58), (37, 5), (37, 58), (58, 5), (58, 58)):
        t[y - 1:y + 2, x - 1:x + 2] = (70, 64, 56)
        t[y - 1, x - 1] = (160, 150, 130)
    return t


def tex_floor():
    t = np.zeros((64, 64, 3))
    t[:] = (96, 96, 92)
    t += noise(64, 64, 2, 22)[..., None]
    t[(np.arange(64) % 32 == 0), :] = (52, 52, 50)
    t[:, (np.arange(64) % 32 == 0)] = (52, 52, 50)
    t[16:48, 16:48] += 8
    return t


def tex_plate():
    t = np.zeros((64, 64, 3))
    t[:] = (84, 90, 96)
    yy, xx = np.mgrid[0:64, 0:64]
    for k in range(2):
        d = ((xx + yy * (1 if k else -1)) % 16)
        t[(d < 3) & ((xx // 8 + yy // 8 + k) % 2 == 0)] += 34
    t += noise(64, 64, 1, 8)[..., None]
    return t


def tex_hazard():
    t = np.zeros((64, 64, 3))
    yy, xx = np.mgrid[0:64, 0:64]
    s = ((xx + yy) // 8) % 2 == 0
    t[s] = (196, 160, 32)
    t[~s] = (36, 32, 28)
    t += noise(64, 64, 1, 12)[..., None]
    return t


def tex_ceiling():
    t = np.zeros((64, 64, 3))
    t[:] = (72, 72, 78)
    t += noise(64, 64, 4, 10)[..., None]
    t[(np.arange(64) % 16 == 0), :] = (46, 46, 52)
    t[:, (np.arange(64) % 16 == 0)] = (46, 46, 52)
    return t


def tex_lamp():
    t = np.zeros((64, 64, 3))
    t[:] = (236, 236, 214)
    t[:, :4] = t[:, 60:] = (120, 120, 120)
    t[(np.arange(64) % 16 == 0), :] = (200, 200, 180)
    return t


def tex_grass():
    t = np.zeros((64, 64, 3))
    t[:] = (70, 104, 48)
    t += noise(64, 64, 8, 30)[..., None] * np.array([0.6, 1.0, 0.4])
    t += noise(64, 64, 1, 30)[..., None] * np.array([0.5, 1.0, 0.3])
    return t


def tex_brick():
    t = np.zeros((64, 64, 3))
    t[:] = (138, 128, 112)
    for row in range(8):
        y0 = row * 8
        t[y0, :] = (78, 72, 64)
        off = 8 if row % 2 else 0
        for x in range(off, 64 + off, 16):
            t[y0:y0 + 8, x % 64] = (78, 72, 64)
        t[y0 + 1:y0 + 8, :] += noise(7, 64, 16, 24)[..., None]
    t += noise(64, 64, 1, 10)[..., None]
    return t


def tex_trim():
    t = np.zeros((64, 64, 3))
    t[:] = (150, 150, 156)
    t[:, ::8] = (90, 90, 96)
    t += noise(64, 64, 1, 8)[..., None]
    return t


def tex_door():
    t = tex_trim() * 0.7
    t[:, 28:36] = (180, 40, 30)
    t[30:34, :] = (180, 40, 30)
    return t


TEXTURES = {
    "panel": tex_panel, "floor": tex_floor, "plate": tex_plate,
    "hazard": tex_hazard, "ceiling": tex_ceiling, "lamp": tex_lamp,
    "grass": tex_grass, "brick": tex_brick, "trim": tex_trim, "door": tex_door,
}
# Per-material light: ambient (sector light) and fullbright flag, read by the
# baker from the material's "extras".
LIGHT = {
    "panel": 0.62, "floor": 0.62, "plate": 0.62, "hazard": 0.62,
    "ceiling": 0.55, "lamp": 1.0, "grass": 0.75, "brick": 0.75,
    "trim": 0.68, "door": 0.55,
}

# ---------------------------------------------------------------- geometry

tris = {k: [] for k in TEXTURES}


def quad(mat, a, b, c, d, uv=None):
    """a,b,c,d counter-clockwise seen from the front. UVs default to planar
    world mapping on the quad's dominant plane (1 texel per unit)."""
    pts = [np.array(p, float) for p in (a, b, c, d)]
    n = np.cross(pts[1] - pts[0], pts[2] - pts[0])
    ax = int(np.argmax(np.abs(n)))
    if uv is None:
        uv = []
        for p in pts:
            if ax == 2:
                uv.append((p[0] / 64, -p[1] / 64))
            elif ax == 0:
                uv.append((p[1] / 64, -p[2] / 64))
            else:
                uv.append((p[0] / 64, -p[2] / 64))
    tris[mat].append((pts[0], pts[1], pts[2], uv[0], uv[1], uv[2]))
    tris[mat].append((pts[0], pts[2], pts[3], uv[0], uv[2], uv[3]))


def floor(mat, x0, y0, x1, y1, z):
    quad(mat, (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z))


def ceil(mat, x0, y0, x1, y1, z):
    quad(mat, (x0, y0, z), (x0, y1, z), (x1, y1, z), (x1, y0, z))


def wall_x(mat, x, y0, y1, z0, z1):
    """Wall in the plane x = const from y0 to y1."""
    quad(mat, (x, y0, z0), (x, y1, z0), (x, y1, z1), (x, y0, z1))


def wall_y(mat, y, x0, x1, z0, z1):
    quad(mat, (x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1))


def box(mat, x0, y0, x1, y1, z0, z1, top=None):
    wall_y(mat, y0, x0, x1, z0, z1)
    wall_y(mat, y1, x0, x1, z0, z1)
    wall_x(mat, x0, y0, y1, z0, z1)
    wall_x(mat, x1, y0, y1, z0, z1)
    floor(top or mat, x0, y0, x1, y1, z1)


# Room: x 0..512, y 0..384, floor 0, ceiling 128.
RX, RY, CZ = 512, 384, 128
# Inset along the window wall, one step (24) down.
IX0, IY0, IY1, IZ = 368, 80, 304, -24
# Window in the east wall, reveal depth 16.
WY0, WY1, WZ0, WZ1, WT = 128, 256, 40, 104, 16
# Hallway leaving the west wall.
HY0, HY1, HX0, HZ = 160, 224, -320, 96
# Courtyard beyond the window.
CX1, CY0, CY1, GZ = 960, -96, 480, -40

# room floor around the inset
floor("floor", 0, 0, RX, IY0, 0)
floor("floor", 0, IY1, RX, RY, 0)
floor("floor", 0, IY0, IX0, IY1, 0)
floor("plate", IX0, IY0, RX, IY1, IZ)
# step faces
wall_x("hazard", IX0, IY0, IY1, IZ, 0)
wall_y("hazard", IY0, IX0, RX, IZ, 0)
wall_y("hazard", IY1, IX0, RX, IZ, 0)
ceil("ceiling", 0, 0, RX, RY, CZ)
for (x0, y0, x1, y1) in ((96, 176, 288, 208), (352, 32, 384, 352)):
    ceil("lamp", x0, y0, x1, y1, CZ - 0.5)
# north / south walls
wall_y("panel", RY, RX, 0, 0, CZ)
wall_y("panel", 0, 0, RX, 0, CZ)
# west wall with the hallway opening
wall_x("panel", 0, HY0, 0, 0, CZ)
wall_x("panel", 0, RY, HY1, 0, CZ)
wall_x("panel", 0, HY1, HY0, HZ, CZ)
# east wall with the window, down to the inset floor
wall_x("panel", RX, 0, IY0, 0, CZ)
wall_x("panel", RX, IY1, RY, 0, CZ)
wall_x("panel", RX, IY0, IY1, IZ, 0)
wall_x("panel", RX, WY1, WY0, 0, WZ0)
wall_x("panel", RX, IY1, WY1, 0, CZ)
wall_x("panel", RX, WY0, IY0, 0, CZ)
wall_x("panel", RX, WY1, WY0, WZ1, CZ)
# window reveal
floor("trim", RX, WY0, RX + WT, WY1, WZ0)
ceil("trim", RX, WY0, RX + WT, WY1, WZ1)
wall_y("trim", WY0, RX, RX + WT, WZ0, WZ1)
wall_y("trim", WY1, RX + WT, RX, WZ0, WZ1)
# a pair of columns in the room
for (cx, cy) in ((192, 96), (192, 288)):
    box("trim", cx - 12, cy - 12, cx + 12, cy + 12, 0, CZ)
# hallway
floor("floor", HX0, HY0, 0, HY1, 0)
ceil("ceiling", HX0, HY0, 0, HY1, HZ)
ceil("lamp", -224, 184, -96, 200, HZ - 0.5)
wall_y("panel", HY0, HX0, 0, 0, HZ)
wall_y("panel", HY1, 0, HX0, 0, HZ)
wall_x("door", HX0, HY1, HY0, 0, HZ)
# courtyard: outer face of the east wall, ground, walls, a low parapet east
wall_x("brick", RX + WT, IY0 - 400, WY0, GZ, 200)
wall_x("brick", RX + WT, WY1, IY1 + 400, GZ, 200)
wall_x("brick", RX + WT, WY0, WY1, GZ, WZ0)
wall_x("brick", RX + WT, WY0, WY1, WZ1, 200)
floor("grass", RX + WT, CY0, CX1, CY1, GZ)
wall_y("brick", CY1, CX1, RX + WT, GZ, 160)
wall_y("brick", CY0, RX + WT, CX1, GZ, 160)
box("brick", CX1, CY0, CX1 + 16, CY1, GZ, GZ + 24, top="trim")
box("brick", 700, 80, 732, 112, GZ, 120, top="trim")
box("brick", 760, 300, 860, 340, GZ, GZ + 32, top="grass")

# ---------------------------------------------------------------- glTF


def write(out):
    os.makedirs(os.path.join(out, "textures"), exist_ok=True)
    blob = bytearray()
    gl = {"asset": {"version": "2.0", "generator": "panobake make_scene.py"},
          "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"children": [], "name": "root"}],
          "meshes": [], "materials": [], "textures": [], "images": [],
          "samplers": [{"magFilter": 9728, "minFilter": 9728, "wrapS": 10497, "wrapT": 10497}],
          "buffers": [], "bufferViews": [], "accessors": []}

    def add_view(data, target):
        while len(blob) % 4:
            blob.append(0)
        gl["bufferViews"].append({"buffer": 0, "byteOffset": len(blob),
                                  "byteLength": len(data), "target": target})
        blob.extend(data)
        return len(gl["bufferViews"]) - 1

    for mi, (name, fn) in enumerate(TEXTURES.items()):
        img = np.clip(fn(), 0, 255).astype(np.uint8)
        Image.fromarray(img).save(os.path.join(out, "textures", name + ".png"))
        gl["images"].append({"uri": "textures/%s.png" % name})
        gl["textures"].append({"sampler": 0, "source": mi})
        gl["materials"].append({"name": name, "doubleSided": True,
                                "pbrMetallicRoughness": {"baseColorTexture": {"index": mi},
                                                         "metallicFactor": 0.0},
                                "extras": {"ambient": LIGHT[name],
                                           "fullbright": name == "lamp"}})
        pos, uvs = [], []
        for (a, b, c, ua, ub, uc) in tris[name]:
            for p, u in ((a, ua), (b, ub), (c, uc)):
                pos.append((p[0], p[2], -p[1]))      # Z-up -> Y-up
                uvs.append(u)
        pos = np.array(pos, np.float32)
        uvs = np.array(uvs, np.float32)
        pv = add_view(pos.tobytes(), 34962)
        uv = add_view(uvs.tobytes(), 34962)
        gl["accessors"].append({"bufferView": pv, "componentType": 5126, "count": len(pos),
                                "type": "VEC3", "min": pos.min(0).tolist(),
                                "max": pos.max(0).tolist()})
        gl["accessors"].append({"bufferView": uv, "componentType": 5126, "count": len(uvs),
                                "type": "VEC2"})
        gl["meshes"].append({"name": name, "primitives": [{
            "attributes": {"POSITION": len(gl["accessors"]) - 2,
                           "TEXCOORD_0": len(gl["accessors"]) - 1},
            "material": mi, "mode": 4}]})
        gl["nodes"].append({"mesh": len(gl["meshes"]) - 1, "name": name})
        gl["nodes"][0]["children"].append(len(gl["nodes"]) - 1)
    gl["buffers"].append({"uri": "scene.bin", "byteLength": len(blob)})
    open(os.path.join(out, "scene.bin"), "wb").write(blob)
    json.dump(gl, open(os.path.join(out, "scene.gltf"), "w"), indent=1)
    n = sum(len(v) for v in tris.values())
    print("wrote %s: %d triangles, %d materials" % (out, n, len(TEXTURES)))


if __name__ == "__main__":
    write(sys.argv[1])
