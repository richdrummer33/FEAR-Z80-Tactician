#!/usr/bin/env python3
"""Run the free-roam GG-X ROM on the native MesenCE core (libmesengg.so,
mapper 3 = GG-X) and check every frame against the packed data.

The ROM says, in RAM, which node and which panorama column range it shows
(g_fr_node, g_fr_left). This rebuilds that picture from the pack itself --
the node's record, its tile refs decoded from the store, the CRAM -- and
compares it with the emulator's pixels. The pack is checked against the
bake by pack_freeroam.py, so together they check ROM against bake.

Input script: lines "FIRST LAST BUTTONS" (frames, inclusive; buttons as
the core's mask: Up 1, Down 2, Left 4, Right 8, 1 = 16, 2 = 32, Start 64),
ORed where they overlap.

Usage: fr_emu.py LIB ROM PACK_DIR FRAMES [--script F] [--png-dir D]
                 [--seed N] [--every N]
Prints a summary; with --png-dir, writes every Nth frame as PNG.
"""
import argparse
import ctypes
import os
import re
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "turntable"))
import pack_turntable as pt  # noqa: E402

BANK = 16384


def header(path):
    return {k: int(v) for k, v in re.findall(r"#define (FR_\w+) (\d+)u?\b", open(path).read())}


class Pack:
    def __init__(self, d):
        self.h = header(os.path.join(d, "fr_data.h"))
        self.data = open(os.path.join(d, "fr_data.bin"), "rb").read()
        cram = re.search(r"FR_CRAM \{([^}]*)\}", open(os.path.join(d, "fr_data.h")).read()).group(1)
        words = [int(w, 16) for w in cram.split(",")]
        self.rgb = np.array([[(w & 15) * 17, (w >> 4 & 15) * 17, (w >> 8 & 15) * 17]
                             for w in words], np.uint8)
        self.cache = {}

    def bank(self, b):
        o = (b - self.h["FR_DATA_BANK"]) * BANK
        return self.data[o:o + BANK]

    def pano(self, node):
        if node in self.cache:
            return self.cache[node]
        h = self.h
        rec = self.bank(h["FR_REC_BANK"] + node // h["FR_REC_PER_BANK"])
        o = node % h["FR_REC_PER_BANK"] * h["FR_REC_BYTES"]
        img = np.zeros((144, 512, 3), np.uint8)
        for c in range(64):
            col = rec[o + c * h["FR_COL_BYTES"]: o + (c + 1) * h["FR_COL_BYTES"]]
            bits = int.from_bytes(col[:3], "little")
            for r in range(18):
                ref = int.from_bytes(col[3 + 3 * r: 6 + 3 * r], "little")
                t = pt.decode_tile(self.bank(h["FR_STORE_BANK"] + (ref >> 13)),
                                   0x8000 + ((ref & 0x1FFF) << 1))
                pal = 16 if bits >> r & 1 else 0
                for y in range(8):
                    for x in range(8):
                        v = sum(((t[y * 4 + p] >> (7 - x)) & 1) << p for p in range(4))
                        img[r * 8 + y, c * 8 + x] = self.rgb[pal + v]
        if len(self.cache) > 64:
            self.cache.clear()
        self.cache[node] = img
        return img

    def view(self, node, left):
        p = self.pano(node)
        return np.take(p, [(left + x) % 512 for x in range(160)], axis=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lib")
    ap.add_argument("rom")
    ap.add_argument("pack")
    ap.add_argument("frames", type=int)
    ap.add_argument("--script")
    ap.add_argument("--png-dir")
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--lag", type=int, default=0,
                    help="frames between the ROM's state and the picture it names")
    ap.add_argument("--mapper", type=int, default=3)
    a = ap.parse_args()
    lib = ctypes.CDLL(a.lib)
    lib.gg_create_ex.restype = ctypes.c_void_p
    lib.gg_create_ex.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_uint32, ctypes.c_int]
    lib.gg_frame.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.gg_pixels.restype = ctypes.POINTER(ctypes.c_uint8)
    lib.gg_pixels.argtypes = [ctypes.c_void_p]
    lib.gg_peek.argtypes = [ctypes.c_void_p, ctypes.c_int]
    rom = open(a.rom, "rb").read()
    h = lib.gg_create_ex(rom, len(rom), a.mapper, 0, a.seed, 0)
    if not h:
        raise SystemExit("core refused the ROM (mapper %d)" % a.mapper)
    sym = dict((k, int(v, 16)) for k, v in re.findall(
        r"DEF (\S+) 0x([0-9A-F]+)", open(a.rom[:-3] + ".noi").read()))
    pack = Pack(a.pack)

    def u16(name):
        p = sym[name]
        return lib.gg_peek(h, p) | lib.gg_peek(h, p + 1) << 8

    def s32(name):
        p = sym[name]
        v = sum(lib.gg_peek(h, p + i) << (8 * i) for i in range(4))
        return v - (1 << 32) if v & 0x80000000 else v
    script = []
    if a.script:
        for line in open(a.script):
            f = line.split("#")[0].split()
            if len(f) == 3:
                script.append((int(f[0]), int(f[1]), int(f[2])))
    if a.png_dir:
        os.makedirs(a.png_dir, exist_ok=True)
        from PIL import Image
    states = []
    bad, bad_frames, checked = 0, [], 0
    last = None
    for f in range(a.frames):
        btn = 0
        for f0, f1, b in script:
            if f0 <= f <= f1:
                btn |= b
        lib.gg_frame(h, btn)
        px = np.ctypeslib.as_array(lib.gg_pixels(h), (144 * 160 * 4,)).reshape(144, 160, 4)[..., :3].copy()
        st = (u16("_g_fr_node"), u16("_g_fr_left"), u16("_g_fr_frames"), u16("_g_fr_swaps"),
              u16("_g_fr_uploads"), lib.gg_peek(h, sym["_g_fr_oos"]),
              s32("_g_fr_px") / 65536, s32("_g_fr_py") / 65536, u16("_g_fr_yaw") / 128,
              lib.gg_peek(h, sym["_g_fr_vline"]),
              [lib.gg_peek(h, sym["_g_fr_dbg"] + i) for i in range(6)], u16("_g_fr_cells"))
        states.append(st)
        if f >= a.lag + 2 and states[f - a.lag][2] > 0:
            node, left = states[f - a.lag][:2]
            want = pack.view(node, left)
            n = int((np.abs(want.astype(int) - px.astype(int)).max(2) > 24).sum())
            checked += 1
            if n:
                bad += 1
                bad_frames.append((f, n))
        if a.png_dir and f % a.every == 0:
            Image.fromarray(px).save(os.path.join(a.png_dir, "f%05d.png" % f))
        last = st
    print("frames %d checked %d mismatched %d" % (a.frames, checked, bad))
    if bad_frames:
        print("first mismatches:", bad_frames[:20])
    print("last state: node %d left %d frames %d swaps %d uploads %d oos %d pos (%.3f, %.3f)"
          " yaw %.1f vline 0x%02X dbg %s cells %d" % last)
    nodes = [s[0] for s in states]
    print("distinct nodes shown:", len(set(nodes)))
    vl = [s[9] for s in states[5:]]
    print("vline after slow work: min 0x%02X max 0x%02X" % (min(vl), max(vl)))
    if os.environ.get("FR_TRACE"):
        for i, s in enumerate(states):
            print(i, s)


if __name__ == "__main__":
    main()
