#!/usr/bin/env python3
"""360-degree video -> Game Gear look-around cart (time x yaw x pitch).

A 360 video (equirectangular) is the "level": every baked frame of it is a
spot on rails, and at each spot the camera can look round (64 yaw headings,
NP pitch levels, 90 degrees across at 160 x 144, true perspective). The
views go through the same fixed-tile-set, A/B dither pipeline as the mesh
bake (tools/meshbake/meshbake.py: palette, train, PairSnap) and the same
pack (tools/freeroam/pack_persp.py); src/main_fr_video_gg.c plays time on
rails while the d-pad looks round.

Lattice as the pack sees it: node = t * NP + p (t baked frame, p pitch
level, 0 = lowest), view = node * 64 + heading; grid NP wide, T tall.

  frames  VIDEO OUT --start S --end E --fps F   equirect frames -> OUT/frames.npy
  lattice OUT [--pitches 7]                     OUT/lattice.json + OUT/video.json
  sample  OUT [--frames 24]                     a spread of views -> sample.npy
  (meshbake.py palette OUT; meshbake.py train OUT)
  bake    OUT                                   every view -> layouts(_b).npy
  (meshbake.py preview OUT VIEW...)

Conventions: heading h looks 360*h/64 degrees right of the video's centre
(yaw grows to the right: the runtime's "content moves left as yaw grows");
pitch level p looks (p - (NP-1)/2) * step up, step = atan(16 / focal), so
one level is ~16 px at the centre of the view: the vertical scroll covers
+-8 px between levels as the horizontal scroll does between headings.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "meshbake"))
import meshbake as mb  # noqa: E402
from progress import step, report  # noqa: E402

W, H = 160, 144
EW, EH = 1280, 720          # equirect frames as stored (2x the view's angular resolution)
HEADINGS = 64
SS = 2                      # supersampling per axis


def frames(o):
    n = int(round((o.end - o.start) * o.fps))
    path = os.path.join(o.out, "frames.npy")
    os.makedirs(o.out, exist_ok=True)
    arr = np.lib.format.open_memmap(path, mode="w+", dtype=np.uint8, shape=(n, EH, EW, 3))
    cmd = ["ffmpeg", "-v", "error", "-ss", str(o.start), "-t", str(o.end - o.start), "-i", o.video,
           "-vf", "fps=%g,scale=%d:%d:flags=area" % (o.fps, EW, EH), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    step("decoding %d frames (%g fps, %g s to %g s)" % (n, o.fps, o.start, o.end))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=EW * EH * 3 * 4)
    fs = EW * EH * 3
    k = 0
    while k < n:
        b = p.stdout.read(fs)
        if len(b) < fs:
            break
        arr[k] = np.frombuffer(b, np.uint8).reshape(EH, EW, 3)
        k += 1
        report(k, n)
    p.stdout.close()
    p.wait()
    arr.flush()
    if k < n:                      # short read at the end: repeat the last frame
        for j in range(k, n):
            arr[j] = arr[k - 1]
    json.dump({"video": os.path.basename(o.video), "start": o.start, "end": o.end, "fps": o.fps,
               "frames": n, "decoded": k}, open(os.path.join(o.out, "frames.json"), "w"), indent=1)
    print(json.dumps({"frames": n, "decoded": k}))


def lattice(o):
    fj = json.load(open(os.path.join(o.out, "frames.json")))
    T, NP = fj["frames"], o.pitches
    vj = {"frames": T, "pitches": NP, "headings": HEADINGS, "focal": o.focal,
          "pitch_step_deg": math.degrees(math.atan(16.0 / o.focal)), "fps": fj["fps"]}
    json.dump(vj, open(os.path.join(o.out, "video.json"), "w"), indent=1)
    lat = {"headings": HEADINGS, "nodes": T * NP, "nx": NP, "ny": T, "origin": [0.0, 0.0], "spacing": 1.0,
           "grid": [[t * NP + p for p in range(NP)] for t in range(T)], "start_node": (NP // 2)}
    json.dump(lat, open(os.path.join(o.out, "lattice.json"), "w"))
    print(json.dumps(vj))


class Projector:
    """Equirect frame -> the NP * 64 perspective views of one spot (torch, GPU)."""

    def __init__(self, vj, device):
        import torch
        self.torch = torch
        self.dev = device
        NP, f = vj["pitches"], vj["focal"]
        st = math.radians(vj["pitch_step_deg"])
        self.pad = 4
        u = (torch.arange(W * SS, dtype=torch.float64) + 0.5) / SS - W / 2
        v = (torch.arange(H * SS, dtype=torch.float64) + 0.5) / SS - H / 2
        vv, uu = torch.meshgrid(v, u, indexing="ij")
        # camera rays (right, up, forward)
        rc = torch.stack([uu, -vv, torch.full_like(uu, float(f))], -1)
        rc = rc / rc.norm(dim=-1, keepdim=True)
        grids = []
        for p in range(NP):
            ph = (p - (NP - 1) / 2.0) * st
            cp, sp = math.cos(ph), math.sin(ph)
            # pitch about the right axis: up-positive
            x = rc[..., 0]
            y = rc[..., 1] * cp + rc[..., 2] * sp
            z = -rc[..., 1] * sp + rc[..., 2] * cp
            for h in range(HEADINGS):
                th = 2 * math.pi * h / HEADINGS
                ct, s_ = math.cos(th), math.sin(th)
                X = x * ct + z * s_
                Z = -x * s_ + z * ct
                lon = torch.atan2(X, Z)                  # right of centre = +
                lat = torch.asin(y.clamp(-1, 1))
                px = (lon / (2 * math.pi) + 0.5) * EW
                py = (0.5 - lat / math.pi) * EH
                gx = (px + self.pad) / (EW + 2 * self.pad) * 2 - 1
                gy = py / EH * 2 - 1
                grids.append(torch.stack([gx, gy], -1).float())
        self.grid = torch.stack(grids).to(device)        # (NP*64, H*SS, W*SS, 2)
        self.n = len(grids)

    def views(self, frame, chunk=64):
        """(EH, EW, 3) uint8 -> (NP*64, H, W, 3) uint8, view order p * 64 + h."""
        torch = self.torch
        F = torch.nn.functional
        x = torch.from_numpy(np.ascontiguousarray(frame)).to(self.dev).permute(2, 0, 1).float()[None]
        x = torch.cat([x[..., -self.pad:], x, x[..., :self.pad]], -1)     # wrap the seam
        out = torch.empty((self.n, H, W, 3), dtype=torch.uint8, device=self.dev)
        for a in range(0, self.n, chunk):
            g = self.grid[a:a + chunk]
            y = F.grid_sample(x.expand(len(g), -1, -1, -1), g, mode="bilinear",
                              padding_mode="border", align_corners=False)
            y = F.avg_pool2d(y, SS)
            out[a:a + chunk] = y.permute(0, 2, 3, 1).round().clamp(0, 255).to(torch.uint8)
        return out.cpu().numpy()


def load(o):
    vj = json.load(open(os.path.join(o.out, "video.json")))
    fr = np.load(os.path.join(o.out, "frames.npy"), mmap_mode="r")
    dev = mb.pick_device("cuda")
    return vj, fr, dev


def sample(o):
    vj, fr, dev = load(o)
    pj = Projector(vj, dev)
    T = len(fr)
    pick = np.unique(np.linspace(0, T - 1, min(o.frames, T)).round().astype(int))
    hsel = np.arange(0, pj.n, o.every)
    arr = np.zeros((len(pick) * len(hsel), H, W, 3), np.uint8)
    ids = np.zeros(len(arr), np.int64)
    step("rendering %d sample views (%d frames)" % (len(arr), len(pick)))
    for i, t in enumerate(pick):
        v = pj.views(fr[t])[hsel]
        arr[i * len(hsel):(i + 1) * len(hsel)] = v
        ids[i * len(hsel):(i + 1) * len(hsel)] = t * pj.n + hsel
        report(i + 1, len(pick))
    np.save(os.path.join(o.out, "sample.npy"), arr)
    np.save(os.path.join(o.out, "sample_ids.npy"), ids)
    print(json.dumps({"sample_frames": len(pick), "views": len(arr)}))


def bake(o):
    vj, fr, dev = load(o)
    pj = Projector(vj, dev)
    T = len(fr)
    nv = T * pj.n
    ps = mb.PairSnap(o.out, o.gain, o.max_b, dev)
    pa, pb = os.path.join(o.out, "layouts.npy"), os.path.join(o.out, "layouts_b.npy")
    LA = np.lib.format.open_memmap(pa, mode="w+", dtype=np.uint16, shape=(nv, 360))
    LB = np.lib.format.open_memmap(pb, mode="w+", dtype=np.uint16, shape=(nv, 360))
    ST = np.zeros((nv, 3), np.float32)
    keep = set(o.keep_truth or [])
    tdir = os.path.join(o.out, "truth")
    os.makedirs(tdir, exist_ok=True)
    step("projecting + tile-fitting %d views (%d frames x %d)" % (nv, T, pj.n))
    t0 = time.time()
    for t in range(T):
        imgs = pj.views(fr[t])
        base = t * pj.n
        for a in range(0, pj.n, o.batch):
            wa, wb, e1, ep, nb = ps.run(imgs[a:a + o.batch])
            LA[base + a:base + a + len(wa)] = wa
            LB[base + a:base + a + len(wa)] = wb
            ST[base + a:base + a + len(wa)] = np.stack([e1, ep, nb], 1)
        for v in keep:
            if base <= v < base + pj.n:
                Image.fromarray(imgs[v - base]).save(os.path.join(tdir, "view-%07d.png" % v))
        report(t + 1, T, "frame %d / %d  ·  %.0f views/s" % (t + 1, T, (t + 1) * pj.n / (time.time() - t0)))
    LA.flush()
    LB.flush()
    np.save(os.path.join(o.out, "bake_stats.npy"), ST)
    rep = {"views": nv, "k": ps.K, "gain": o.gain, "max_b": o.max_b,
           "single_err_per_px": float(ST[:, 0].mean()), "dither_err_per_px": float(ST[:, 1].mean()),
           "b_cells": {"mean": float(ST[:, 2].mean()), "p95": int(np.percentile(ST[:, 2], 95)),
                       "max": int(ST[:, 2].max())},
           "bake_seconds": round(time.time() - t0, 1)}
    json.dump(rep, open(os.path.join(o.out, "pairsnap.json"), "w"), indent=1)
    print(json.dumps(rep))


def pack(o):
    """pack_persp.py on the video lattice, then fr_video.h for the runtime."""
    vj = json.load(open(os.path.join(o.out, "video.json")))
    pdir = os.path.join(o.out, "pack")
    cmd = [sys.executable, "-u", os.path.join(HERE, "..", "freeroam", "pack_persp.py"), "-",
           os.path.join(o.out, "palettes.json"), o.out, o.out, pdir, "--cart-mib", str(o.cart_mib),
           "--start", str(vj["pitches"] // 2), "0", str(o.start_deg), "--turn", str(o.turn)]
    subprocess.check_call(cmd)
    tpf = 60.0 / vj["fps"]
    assert abs(tpf - round(tpf)) < 1e-6, "fps must divide 60"
    pitch = round(o.turn * 16)                      # 1/16 px a frame, as fast as the turn
    hdr = ["/* GENERATED by tools/videobake/videobake.py -- do not edit. */",
           "#ifndef FR_VIDEO_H", "#define FR_VIDEO_H",
           "/* %d baked frames (%g fps), %d pitch levels %.2f deg apart; node = t * FR_VP + level */"
           % (vj["frames"], vj["fps"], vj["pitches"], vj["pitch_step_deg"]),
           "#define FR_VT %du" % vj["frames"], "#define FR_VP %du" % vj["pitches"],
           "#define FR_TPF %du" % round(tpf), "#define FR_SEEK %du" % o.seek,
           "#define FR_PITCH %d" % pitch, "#define FR_PITCH_ACC %d" % max(1, round(pitch / 8)),
           "#endif", ""]
    open(os.path.join(pdir, "fr_video.h"), "w").write("\n".join(hdr))
    print("\n".join(hdr))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("frames"); s.add_argument("video"); s.add_argument("out")
    s.add_argument("--start", type=float, default=7.0); s.add_argument("--end", type=float, default=40.0)
    s.add_argument("--fps", type=float, default=15.0)
    s = sub.add_parser("lattice"); s.add_argument("out")
    s.add_argument("--pitches", type=int, default=7); s.add_argument("--focal", type=float, default=80.0)
    s = sub.add_parser("sample"); s.add_argument("out")
    s.add_argument("--frames", type=int, default=24); s.add_argument("--every", type=int, default=2)
    s = sub.add_parser("bake"); s.add_argument("out")
    s.add_argument("--gain", type=float, default=0.05)
    s.add_argument("--max-b", type=int, default=64)
    s.add_argument("--batch", type=int, default=224)
    s.add_argument("--keep-truth", type=int, nargs="*")
    s = sub.add_parser("pack"); s.add_argument("out")
    s.add_argument("--cart-mib", type=int, default=256)
    s.add_argument("--turn", type=float, default=2.6, help="1/512 turns a frame (~px a frame)")
    s.add_argument("--seek", type=int, default=4, help="fast forward / rewind speed")
    s.add_argument("--start-deg", type=float, default=0.0)
    o = ap.parse_args()
    {"frames": frames, "lattice": lattice, "sample": sample, "bake": bake, "pack": pack}[o.cmd](o)


if __name__ == "__main__":
    main()
