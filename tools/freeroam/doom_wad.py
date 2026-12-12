#!/usr/bin/env python3
"""Read what the enemy packer needs from Doom's own data: a map's THINGS,
LINEDEFS, SIDEDEFS, SECTORS and VERTEXES, and monster sprite frames with
their offsets.

The source is either an IWAD/PWAD file (doom.wad, doom1.wad: map lumps,
sprite lumps in Doom's patch format, PLAYPAL), or a folder of the WAD's
lumps already taken out (a "decompiled" folder: MAPS/E1M1.wad holding the
map's lumps, SPRITES/*.png with their offsets in a grAb chunk, playpal.lmp).
Nothing from the WAD is kept in the repository: the packer reads it at
build time from the path it is given.

    python3 doom_wad.py SOURCE E1M1 [--skill 3]   # lists the map's monsters
"""
import argparse
import glob
import os
import struct
import zlib

import numpy as np

# Doom thing types the packer knows: type -> (sprite prefix, name)
MONSTERS = {3004: ("POSS", "zombieman"), 9: ("SPOS", "shotgun sergeant"), 3001: ("TROO", "imp"),
            3002: ("SARG", "demon"), 58: ("SARG", "spectre"), 3006: ("SKUL", "lost soul"),
            3005: ("HEAD", "cacodemon"), 3003: ("BOSS", "baron of hell")}
SKILL_BIT = {1: 1, 2: 1, 3: 2, 4: 4, 5: 4}     # skill 1-2 easy bit, 3 medium, 4-5 hard


class Wad:
    def __init__(self, path):
        self.path = path
        self.dir = os.path.isdir(path)
        self.lumps = []
        if not self.dir:
            self._open(path)

    def _open(self, path):
        b = open(path, "rb").read()
        assert b[:4] in (b"IWAD", b"PWAD"), "%s: not a WAD" % path
        n, off = struct.unpack_from("<ii", b, 4)
        self.lumps = []
        for i in range(n):
            pos, size, name = struct.unpack_from("<ii8s", b, off + 16 * i)
            self.lumps.append((name.rstrip(b"\0").decode("ascii", "replace").upper(), b[pos:pos + size]))

    # ------------------------------------------------------------------ maps
    def map_lumps(self, mapname):
        lumps = self.lumps
        if self.dir:
            f = [p for p in glob.glob(os.path.join(self.path, "*", "*.wad")) + glob.glob(os.path.join(self.path, "*.wad"))
                 if os.path.splitext(os.path.basename(p))[0].upper() == mapname.upper()]
            assert f, "no %s.wad in %s" % (mapname, self.path)
            lumps = Wad(f[0]).lumps
        names = [n for n, _ in lumps]
        i = names.index(mapname.upper())
        out = {}
        for n, d in lumps[i + 1:i + 11]:
            if n in ("THINGS", "LINEDEFS", "SIDEDEFS", "VERTEXES", "SEGS", "SSECTORS", "NODES", "SECTORS",
                     "REJECT", "BLOCKMAP"):
                out[n] = d
        return out

    def map(self, mapname):
        L = self.map_lumps(mapname)
        th = np.frombuffer(L["THINGS"], np.dtype([("x", "<i2"), ("y", "<i2"), ("angle", "<i2"), ("type", "<i2"),
                                                  ("flags", "<i2")]))
        ld = np.frombuffer(L["LINEDEFS"], np.dtype([("v1", "<u2"), ("v2", "<u2"), ("flags", "<i2"),
                                                    ("special", "<i2"), ("tag", "<i2"), ("right", "<u2"),
                                                    ("left", "<u2")]))
        sd = np.frombuffer(L["SIDEDEFS"], np.dtype([("xo", "<i2"), ("yo", "<i2"), ("upper", "S8"), ("lower", "S8"),
                                                    ("mid", "S8"), ("sector", "<i2")]))
        vx = np.frombuffer(L["VERTEXES"], np.dtype([("x", "<i2"), ("y", "<i2")]))
        se = np.frombuffer(L["SECTORS"], np.dtype([("floor", "<i2"), ("ceil", "<i2"), ("ftex", "S8"), ("ctex", "S8"),
                                                   ("light", "<i2"), ("special", "<i2"), ("tag", "<i2")]))
        return {"things": th, "lines": ld, "sides": sd, "verts": vx, "sectors": se}

    # --------------------------------------------------------------- sprites
    def playpal(self):
        if self.dir:
            p = os.path.join(self.path, "playpal.lmp")
            return np.frombuffer(open(p, "rb").read()[:768], np.uint8).reshape(256, 3)
        return np.frombuffer(self.lump("PLAYPAL")[:768], np.uint8).reshape(256, 3)

    def lump(self, name):
        for n, d in self.lumps:
            if n == name:
                return d
        raise KeyError(name)

    def sprite_lumps(self, prefix):
        """-> {lump name (upper): loader}, the lumps of one sprite prefix."""
        prefix = prefix.upper()
        if self.dir:
            out = {}
            for p in glob.glob(os.path.join(self.path, "SPRITES", "*.png")) + glob.glob(os.path.join(self.path, "sprites", "*.png")):
                n = os.path.splitext(os.path.basename(p))[0].upper()
                if n.startswith(prefix) and os.path.getsize(p) > 8:
                    out[n] = (lambda p=p: read_png_sprite(p))
            return out
        out = {}
        inside = False
        pal = None
        for n, d in self.lumps:
            if n in ("S_START", "SS_START"):
                inside = True
            elif n in ("S_END", "SS_END"):
                inside = False
            elif inside and n.startswith(prefix):
                if pal is None:
                    pal = self.playpal()
                out[n] = (lambda d=d, pal=pal: read_patch(d, pal))
        return out

    def frames(self, prefix, letters):
        """Doom's rotations: -> {(frame letter, rotation 1..8): (rgb HxWx3, mask HxW, left, top)}
        with left, top Doom's offsets (the anchor is left px from the image's
        left, top px above its bottom row... see doc of read_*). A lump NAME
        Fr names rotation r of frame F; NAME F1G2 ... a second pair is the
        first mirrored; rotation 0 is all eight."""
        lumps = self.sprite_lumps(prefix)
        out = {}
        for name, load in sorted(lumps.items()):
            body = name[len(prefix):]
            pairs = [(body[0], int(body[1]), False)]
            if len(body) >= 4:
                pairs.append((body[2], int(body[3]), True))
            for fr, rot, flip in pairs:
                if fr not in letters:
                    continue
                rgb, mk, left, top = load()
                if flip:
                    rgb, mk, left = rgb[:, ::-1], mk[:, ::-1], mk.shape[1] - left
                for r in (range(1, 9) if rot == 0 else [rot]):
                    out[(fr, r)] = (rgb, mk, left, top)
        return out


def read_patch(d, pal):
    """Doom patch -> rgb, mask, leftoffset, topoffset."""
    w, h, left, top = struct.unpack_from("<hhhh", d, 0)
    cols = struct.unpack_from("<%di" % w, d, 8)
    rgb = np.zeros((h, w, 3), np.uint8)
    mk = np.zeros((h, w), bool)
    for x, o in enumerate(cols):
        while d[o] != 0xFF:
            y0, n = d[o], d[o + 1]
            px = d[o + 3:o + 3 + n]
            for i, c in enumerate(px):
                if 0 <= y0 + i < h:
                    rgb[y0 + i, x] = pal[c]
                    mk[y0 + i, x] = True
            o += n + 4
    return rgb, mk, left, top


def read_png_sprite(path):
    """A sprite PNG with Doom's offsets in a grAb chunk -> rgb, mask, left, top."""
    from PIL import Image
    b = open(path, "rb").read()
    left = top = None
    i = 8
    while i < len(b):
        n = struct.unpack_from(">I", b, i)[0]
        t = b[i + 4:i + 8]
        if t == b"grAb":
            left, top = struct.unpack_from(">ii", b, i + 8)
        i += 12 + n
    im = Image.open(path).convert("RGBA")
    a = np.array(im)
    rgb, mk = a[..., :3].copy(), a[..., 3] > 127
    if left is None:                       # no offsets: centre, feet on the bottom row
        left, top = mk.shape[1] // 2, mk.shape[0]
    return rgb, mk, left, top


def monsters(m, skill=3, types=None):
    """-> list of dicts for the monsters on that skill (not multiplayer only)."""
    bit = SKILL_BIT[skill]
    out = []
    for i, t in enumerate(m["things"]):
        ty = int(t["type"])
        if ty not in MONSTERS or (types and ty not in types):
            continue
        fl = int(t["flags"])
        out.append({"index": i, "type": ty, "sprite": MONSTERS[ty][0], "name": MONSTERS[ty][1],
                    "x": int(t["x"]), "y": int(t["y"]), "angle": int(t["angle"]),
                    "ambush": bool(fl & 8), "flags": fl, "on_skill": bool(fl & bit) and not (fl & 16)})
    return out


def player_start(m):
    for t in m["things"]:
        if int(t["type"]) == 1:
            return int(t["x"]), int(t["y"]), int(t["angle"])
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source")
    ap.add_argument("map", nargs="?", default="E1M1")
    ap.add_argument("--skill", type=int, default=3)
    a = ap.parse_args()
    w = Wad(a.source)
    m = w.map(a.map)
    print("player 1 start", player_start(m))
    for d in monsters(m, a.skill):
        print("%s %-17s %5d %5d  angle %3d%s  flags %02x" % ("+" if d["on_skill"] else "-", d["name"], d["x"], d["y"],
                                                         d["angle"], "  ambush" if d["ambush"] else "", d["flags"]))


if __name__ == "__main__":
    main()
