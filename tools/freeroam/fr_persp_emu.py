#!/usr/bin/env python3
"""Run the perspective free-roam ROM on the native MesenCE core (mapper 3 =
GG-X) and check every frame against the pack.

The ROM says in RAM which view it shows and with which scroll (g_fr_node,
g_fr_head, g_fr_scroll). This rebuilds that picture from the pack alone --
the view's op stream decoded as the ROM decodes it, the fixed tiles from the
tile bank, the CRAM, the repeated edge columns and the scroll -- and
compares it with the emulator's pixels.

Script lines: "FIRST LAST BUTTONS" (frames inclusive; Up 1, Down 2, Left 4,
Right 8, button 1 16, button 2 32, Start 64), ORed where they overlap.

With temporal dither (FR_DITHER) the ROM also says which name table is on
screen (g_fr_phase: 0 = A, 1 = B); B is A with the view's patch list.
--blend-video writes what the eye sees: each frame averaged with the last.

Usage: fr_persp_emu.py LIB ROM PACK_DIR FRAMES [--script F] [--png-dir D]
           [--every N] [--seed N] [--video OUT.mp4] [--blend-video OUT.mp4]
"""
import argparse
import ctypes
import os
import re
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pack_persp as pp  # noqa: E402

BANK = 16384


class Pack:
    def __init__(self, d):
        txt = open(os.path.join(d, "fr_data.h")).read()
        self.h = {k: int(v) for k, v in re.findall(r"#define (FR_\w+) (\d+)u?\b", txt)}
        self.data = open(os.path.join(d, "fr_data.bin"), "rb").read()
        cram = [int(w, 16) for w in re.search(r"FR_CRAM \{([^}]*)\}", txt).group(1).split(",")]
        self.rgb = np.array([[(w & 15) * 17, (w >> 4 & 15) * 17, (w >> 8 & 15) * 17]
                             for w in cram], np.uint8)
        self.short = [int(w, 16) for w in re.search(r"FR_SHORT \{([^}]*)\}", txt).group(1).split(",")]
        tb = self.bank(self.h["FR_TILE_BANK"])
        n = self.h["FR_TILES"]
        t = np.frombuffer(tb[:n * 32], np.uint8).reshape(n, 8, 4)          # tile row plane
        bits = np.unpackbits(t, axis=2, bitorder="big").reshape(n, 8, 4, 8)  # tile y plane x
        self.pix = (bits * (1 << np.arange(4))[None, None, :, None]).sum(2)  # tile y x
        self.cache = {}

    def bank(self, b):
        o = (b - self.h["FR_DATA_BANK"]) * BANK
        return self.data[o:o + BANK]

    def words(self, node, head, phase=0):
        v = node * self.h["FR_HEADINGS"] + head
        ib = self.bank(self.h["FR_INDEX_BANK"] + (v >> 12))
        e = ib[(v & 0xFFF) * 4:(v & 0xFFF) * 4 + 4]
        b, addr = e[0] | e[1] << 8, e[2] | e[3] << 8
        data = self.bank(b)[addr - 0x8000:]
        w, used = pp.decode(data, self.short)
        if phase:
            w, _ = pp.apply_patches(w, data[used:])
        return w

    def map_image(self, node, head, phase=0):
        """The 256-pixel-wide map rows the ROM writes: columns 5..26."""
        key = (node, head, phase)
        if key in self.cache:
            return self.cache[key]
        w = np.array(self.words(node, head, phase)).reshape(18, 20)
        w = np.concatenate([w[:, :1], w, w[:, -1:]], 1)                     # 18 x 22
        img = np.zeros((144, 256, 3), np.uint8)
        for r in range(18):
            for c in range(22):
                x = w[r, c]
                t = self.pix[x & 0x1FF]
                if x & 0x200:
                    t = t[:, ::-1]
                if x & 0x400:
                    t = t[::-1]
                img[r * 8:r * 8 + 8, (5 + c) * 8:(5 + c) * 8 + 8] = self.rgb[t + (16 if x & 0x800 else 0)]
        if len(self.cache) > 256:
            self.cache.clear()
        self.cache[key] = img
        return img

    def view(self, node, head, scroll, phase=0, vscroll=0):
        m = self.map_image(node, head, phase)
        out = m[:, [(48 + x - scroll) % 256 for x in range(160)]]
        v = vscroll - 224 if vscroll >= 112 else vscroll
        if v:   # FR_STEPS: lines from outside the window show name word 0
            t = self.rgb[self.pix[0]]
            fillrows = np.concatenate([np.tile(t[r % 8][None], (1, 20, 1)) for r in range(144)], 0)
            sh = np.empty_like(out)
            if v > 0:
                sh[:-v], sh[-v:] = out[v:], fillrows[:v]
            else:
                sh[-v:], sh[:-v] = out[:v], fillrows[:-v]
            out = sh
        return out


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
    ap.add_argument("--video")
    ap.add_argument("--blend-video")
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
    h = lib.gg_create_ex(rom, len(rom), 3, 0, a.seed, 0)
    if not h:
        raise SystemExit("core refused the ROM")
    sym = dict((k, int(v, 16)) for k, v in re.findall(
        r"DEF (\S+) 0x([0-9A-F]+)", open(a.rom[:-3] + ".noi").read()))
    pack = Pack(a.pack)

    def u8(n):
        return lib.gg_peek(h, sym[n])

    def u16(n):
        return u8(n) | lib.gg_peek(h, sym[n] + 1) << 8

    def s32(n):
        v = sum(lib.gg_peek(h, sym[n] + i) << (8 * i) for i in range(4))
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
    def encoder(path):
        return subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo",
                                 "-pix_fmt", "rgb24", "-s", "160x144", "-r", "60", "-i", "-",
                                 "-vf", "scale=640:576:flags=neighbor", "-pix_fmt", "yuv420p",
                                 "-crf", "16", path], stdin=subprocess.PIPE)
    enc = encoder(a.video) if a.video else None
    benc = encoder(a.blend_video) if a.blend_video else None
    dither = pack.h.get("FR_DITHER", 0) and "_g_fr_phase" in sym
    last = None
    bad, worst, checked, late0 = [], 0, 0, None
    views = set()
    for f in range(a.frames):
        btn = 0
        for f0, f1, b in script:
            if f0 <= f <= f1:
                btn |= b
        lib.gg_frame(h, btn)
        px = np.ctypeslib.as_array(lib.gg_pixels(h), (144 * 160 * 4,)).reshape(144, 160, 4)[..., :3].copy()
        if enc:
            enc.stdin.write(px.tobytes())
        if benc:
            mix = px if last is None else ((px.astype(np.uint16) + last) // 2).astype(np.uint8)
            benc.stdin.write(mix.tobytes())
            last = px
        if u16("_g_fr_frames") < 2:
            continue
        if late0 is None:
            late0 = u8("_g_fr_late")
        node, head, sc = u16("_g_fr_node"), u8("_g_fr_head"), u8("_g_fr_scroll")
        ph = u8("_g_fr_phase") if dither else 0
        st = u8("_g_fr_step") if "_g_fr_step" in sym else 0
        vs = u8("_g_fr_vscroll") if st else 0
        if st >= 2:          # mid-step the tables hold A layouts only
            ph = 0
        views.add((node, head))
        want = pack.view(node, head, sc, ph, vs)
        n = int((np.abs(want.astype(int) - px.astype(int)).max(2) > 24).sum())
        checked += 1
        if n:
            bad.append((f, n))
            worst = max(worst, n)
        if a.png_dir and f % a.every == 0:
            Image.fromarray(px).save(os.path.join(a.png_dir, "f%05d.png" % f))
    for e in (enc, benc):
        if e:
            e.stdin.close()
            e.wait()
    print("frames=%d checked=%d mismatched=%d worst_px=%d views_shown=%d swaps=%d late=%d"
          % (a.frames, checked, len(bad), worst, len(views), u16("_g_fr_swaps"),
             u8("_g_fr_late") - (late0 or 0)))
    print("end pos=(%.2f, %.2f) yaw=%.1f deg" % (s32("_g_fr_px") / 65536, s32("_g_fr_py") / 65536,
                                                 u16("_g_fr_yaw") / 128 / 512 * 360))
    if bad:
        print("first mismatches:", bad[:12])


if __name__ == "__main__":
    main()
