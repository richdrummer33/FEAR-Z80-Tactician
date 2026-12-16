"""GPU (PyTorch) version of pano_trace's planar views, for the mesh bake.

Same output as `pano_trace SOUP NODES - -planar F -headings N ...` up to
float rounding (a few texels on a mip or triangle edge, a level or two of
0..255; see compare() below). The C tracer still builds the per-triangle
light cache (-lcdump, a few seconds), because those are many short shadow
and AO rays; this module does the part that costs: one primary ray per
supersample for every heading of a node, and all the shading.

Visibility is found by rasterising rather than walking a BVH, which suits
torch: every triangle is clipped to the near plane and bounded in each of a
node's views; each (triangle, sample) pair in its bounds gets the exact
Moller-Trumbore ray test of pano_trace.c; the nearest hit per sample wins
through one scatter-min over (distance bits << 32 | triangle). Shading then
runs per sample: texture (nearest texel of the footprint's mip level), light
cache (bilinear), sky image with the sun disc and glow, log fog, linear haze,
camera-distance light, saturation, then the 2x2 average and the tone curve.

Options read from the trace args (the rest go to the C light cache build):
  -ss -sun -sunpow -suncol -ambcol -exposure -gamma -sat -matsun -matsat
  -skymat -sky -skyv -skyyaw -skyk -sunsize -fog -fogcol -fogsky -linfog
  -linfogcol -mip -camlight -tone -lcache (required)
GPU only (the C tracer ignores them):
  -suncore R,G,B       the sun disc's colour (default 1.6 grey)
  -bloom K,P,R,G,B     fake bloom: while the disc is in a view, every pixel of
                       it gains K (d.sun)^P of that colour, by how much of the
                       disc is seen (a wall in front of the sun dims it)
  -suntint K,P         the sky around the sun takes the bloom's colour:
                       times (1 - w) + w colour, w = K (d.sun)^P (else the
                       bright sky there is white and the sun reads white)
  -sunpath X0,X1,AZ1,NB  the sun turns as you go west (time passing): -sun's
                       azimuth for nodes east of x X0, AZ1 west of X1, NB
                       even steps between (each its own light cache and
                       shaft grid; a node takes the step nearest its x)
  -sunsoft DEG,N       (C tracer: the light cache's soft sun shadows)
  -shaftphase A,B,P    shafts' brightness by angle to the sun: A + B cos^P
                       (default 0.35,0.65,3: bright looking into the sun)
  -pshadow FILE,K,SOFT,STRIDE,EYE   the player's shadow: a Doom player sprite
                       (FILE from player_sprites.py) stands at the camera, feet
                       EYE below it, the head's upper middle at the eye, turned
                       to face the sun, and takes K of the sunlight where it
                       covers the sun. Its rotation is the player's heading
                       against the sun (Doom's 8 steps of 45 degrees), its walk
                       frame (A-D) steps every STRIDE/4 units along the heading,
                       (K over 1 takes the ambient light too: 2 is a black core;
                       the edge keeps the same soft blend)
                       so it walks as the camera moves and stands still when it
                       does not; SOFT degrees of sun disc soften the edge,
                       wider the further the shadow falls from the feet
  -shaft X0,Y0,X1,Y1,Z0,Z1,STEP,K[,BLUR]   light shafts: the C tracer marks the grid
                       points the sun reaches under a roof (-shaftdump); here
                       the grid is blurred (the penumbra) and each ray gathers
                       K per 1000 units through it, brighter toward the sun.
                       BLUR (default 1): box-3 blurs of the grid; 0 leaves
                       it sharp and marches finer (a harder edge)
  -fill AZ,EL,R,G,B    an extra light with no shadow (a cool sky fill, the
                       Asylum renderer's 2nd and 3rd lights); repeatable;
                       lights n.l on the triangle's face toward the eye
  -hfog Z0,Z1,K,R,G,B  height fog (the mist under the cliffs): 0 at world
                       height Z0, K at Z1 and below, toward R,G,B; rays that
                       miss and look down get it by how steeply they do
  -grade G,R,G,B,PIV,C the Asylum renderer's grade on lit surfaces (before
                       fog): times G, a tint R,G,B, contrast C about PIV
  -texk K              texture contrast: each texel K of the way from its
                       material's mean colour (K < 1 calms busy textures, so
                       the Game Gear's few tiles go on shapes and edges)
  -headlight K,R       a dim light at the eye, mostly where the sun is not
                       (form in shadow): K (n.v) R/(R+t), times (1 - sun)
  -edge K,REL,DEG      ink: a pixel nearer than a neighbour by REL of its
                       depth (an outline) darkens by K; a crease sharper
                       than DEG degrees between neighbours by K/2

Per-heading pitch: node(..., pitch=px) with px one value a heading (pixels,
+ looks up) shifts each view's horizon down by px rows: a y-shear (off-axis
lens), so the Game Gear can slide the same picture by hardware vertical
scroll to ease between pitches.
"""
import math
import os
import struct
import subprocess
import tempfile

import numpy as np
import torch

PI = math.pi


def parse_args(args):
    o = {"ss": 2, "sun": [-20.0, 24.0, 1.2], "sunpow": 1.0, "suncol": [1.0, 0.86, 0.66],
         "ambcol": [0.92, 0.95, 1.0], "fogcol": [0.07, 0.065, 0.06], "fog": [160.0, 1400.0],
         "exposure": 1.0, "gamma": 1.0, "sat": 1.0, "matsun": {}, "matsat": {}, "skymat": [],
         "sky": None, "skyv": [0.5, 180.0], "skyyaw": 0.0, "skyk": 1.0, "sunsize": [1.6, 0.6],
         "fogsky": 0, "linfog": [0.0, 0.0, 0.0], "linfogcol": [0.62, 0.50, 0.38], "mip": None,
         "camlight": [0.0, 1.0, 0], "tone": [0.0, 1.0], "lcache": 0.0,
         "suncore": None, "bloom": None, "shaft": None, "suntint": None, "sunpath": None,
         "shaftphase": [0.35, 0.65, 3.0], "pshadow": None, "poison": None, "lamp": None, "mirror": None,
         "fill": [], "hfog": None, "grade": None, "headlight": None, "edge": None, "texk": 1.0}
    fl = lambda v: [float(x) for x in v.split(",")]
    i = 0
    while i < len(args):
        k, v = args[i].lstrip("-"), args[i + 1]
        i += 2
        if k in ("sun",):
            s = fl(v); o["sun"] = s + o["sun"][len(s):]
        elif k in ("suncol", "ambcol", "fogcol", "linfogcol", "fog", "skyv", "sunsize", "linfog", "tone",
                   "suncore", "bloom", "shaft", "suntint", "sunpath", "shaftphase"):
            o[k] = fl(v)
        elif k == "camlight":
            a = v.split(","); o[k] = [float(a[0]), float(a[1]), int(a[2])]
        elif k in ("ss", "fogsky"):
            o[k] = int(v)
        elif k == "texk":
            o[k] = float(v)
        elif k in ("sunpow", "exposure", "gamma", "sat", "skyyaw", "skyk", "lcache"):
            o[k] = float(v)
        elif k == "mip":
            o[k] = float(v)
        elif k in ("matsun", "matsat"):
            o[k] = {int(a.split(":")[0]): float(a.split(":")[1]) for a in v.split(",")}
        elif k == "skymat":
            o[k] = [int(a) for a in v.split(",")]
        elif k == "sky":
            o[k] = v
        elif k == "pshadow":
            a = v.split(","); o[k] = [a[0]] + [float(x) for x in a[1:]]
        elif k == "fill":
            o[k] = o[k] + [fl(v)]
        elif k in ("hfog", "grade", "headlight", "edge"):
            o[k] = fl(v)
        elif k in ("poison", "lamp", "mirror"):
            a = v.split(","); o[k] = [[int(m) for m in a[0].split(":")]] + [float(x) for x in a[1:]]
        # -ao -sunrange -lcfocus -w -h -planar -headings: C side / fixed here
    return o


def read_soup(path):
    b = open(path, "rb").read()
    assert b[:6] == b"PSOUP1"
    nmat, ntri = struct.unpack_from("<II", b, 8)
    off, mats = 16, []
    for _ in range(nmat):
        amb, fb, w, h = struct.unpack_from("<fIII", b, off)
        rgb = np.frombuffer(b, np.uint8, w * h * 3, off + 16).reshape(h, w, 3)
        mats.append((amb, fb, w, h, rgb))
        off += 16 + w * h * 3
    t = np.frombuffer(b, np.dtype([("p", "<f4", 9), ("uv", "<f4", 6), ("m", "<u4")]), ntri, off)
    m = np.minimum(t["m"].astype(np.int64), nmat - 1)
    return mats, t["p"].reshape(-1, 3, 3).copy(), t["uv"].reshape(-1, 6).copy(), m


def read_shaft(path, device, blur=1):
    """-shaftdump's grid, blurred (box 3, `blur` times: a soft edge of about
    a step each side, the penumbra), as a (1,1,nz,ny,nx) tensor for grid_sample,
    and the world box it spans."""
    b = open(path, "rb").read()
    assert b[:8] == b"SHAFT1\0\0"
    x0, y0, z0, st = struct.unpack_from("<4f", b, 8)
    nx, ny, nz = struct.unpack_from("<3i", b, 24)
    g = np.frombuffer(b, np.uint8, nx * ny * nz, 36).reshape(nz, ny, nx).astype(np.float32)
    t = torch.as_tensor(g, device=device)[None, None]
    for _ in range(blur):
        t = torch.nn.functional.avg_pool3d(t, 3, 1, 1, count_include_pad=False)
    return t, (x0, y0, z0), (x0 + (nx - 1) * st, y0 + (ny - 1) * st, z0 + (nz - 1) * st)


def read_lcache(path, ntri):
    b = open(path, "rb").read()
    assert b[:8] == b"LCACHE1\0"
    assert struct.unpack_from("<I", b, 8)[0] == ntri
    n = np.frombuffer(b, np.int32, ntri, 12).astype(np.int64)
    data = np.frombuffer(b, np.float32, offset=12 + 4 * ntri)
    size = np.where(n > 0, 2 * (n + 1) ** 2 * 2, 0)
    off = np.concatenate([[0], np.cumsum(size)[:-1]])
    assert size.sum() == len(data)
    return n, off, data


def build_mips(rgb):
    """pano_trace.c build_mips: 2x2 box chain, odd edges dropped."""
    lv = [rgb.astype(np.float32) / 255.0]
    while (lv[-1].shape[0] > 1 or lv[-1].shape[1] > 1) and len(lv) < 16:
        s = lv[-1]
        h, w = s.shape[:2]
        nh, nw = max(h // 2, 1), max(w // 2, 1)
        acc = np.zeros((nh, nw, 3), np.float32)
        cnt = np.zeros((nh, nw, 1), np.float32)
        for dy in range(2):
            for dx in range(2):
                ys, xs = np.arange(nh) * 2 + dy, np.arange(nw) * 2 + dx
                my, mx = ys < h, xs < w
                part = np.zeros((nh, nw, 3), np.float32)
                part[np.ix_(my, mx)] = s[np.ix_(ys[my], xs[mx])]
                acc += part
                cnt += (my[:, None] & mx[None, :])[..., None]
        lv.append(acc / cnt)
    return lv


class TorchTracer:
    c_stderr = subprocess.DEVNULL       # the C tracer's messages (rtx_trace shows them)
    def __init__(self, soup, trace_args, focal, W=160, H=144, headings=64, device="cuda",
                 c_tracer=None, frag_chunk=8_000_000):
        self.o = o = parse_args(trace_args)
        assert o["lcache"] > 0, "the GPU tracer needs -lcache in the trace args"
        self.dev = dev = torch.device(device)
        self.W, self.H, self.F, self.NH, self.SS = W, H, float(focal), headings, o["ss"]
        self.frag_chunk = frag_chunk
        mats, P, UV, M = read_soup(soup)
        nmat, ntri = len(mats), len(P)
        # light cache (and shaft grid) from the C tracer, one per sun step
        self.soup, self.c_tracer, self.ntri = soup, c_tracer, ntri
        sunpart = self._sunpart
        lcn, lco, lcd, self.shaft = sunpart(trace_args)
        self.sunsteps = None
        if o["sunpath"]:
            x0, x1, az1, nb = o["sunpath"]; nb = int(nb)
            a = list(trace_args); si = a.index("-sun")
            steps = []
            for b in range(nb + 1):
                az = o["sun"][0] + (az1 - o["sun"][0]) * b / nb
                if b == 0:
                    part = (lcd, self.shaft)
                else:
                    a[si + 1] = ",".join("%g" % v for v in [az] + o["sun"][1:])
                    part = sunpart(a)[2:]
                steps.append((az, torch.as_tensor(part[0], dtype=torch.float32, device=dev), part[1]))
            self.sunsteps = (x0, x1, steps)
        f32 = lambda a: torch.as_tensor(np.array(a), dtype=torch.float32, device=dev)
        i64 = lambda a: torch.as_tensor(np.array(a), dtype=torch.int64, device=dev)
        self.ntri = ntri
        self.P = f32(P)                                   # T 3 3
        self.E1, self.E2 = self.P[:, 1] - self.P[:, 0], self.P[:, 2] - self.P[:, 0]
        n = torch.cross(self.E1, self.E2, dim=1)
        self.N = n / n.norm(dim=1, keepdim=True).clamp_min(1e-30)
        self.UV = f32(UV)
        self.M = i64(M)
        self.lcn, self.lco = i64(lcn), i64(lco)
        self.lcd = self.sunsteps[2][0][1] if self.sunsteps else f32(lcd)
        # materials: flags and a texel atlas of every mip level
        sky = np.zeros(nmat, bool); sky[[k for k in o["skymat"] if 0 <= k < nmat]] = True
        self.msky = torch.as_tensor(sky, device=dev)
        self.mfb = torch.as_tensor(np.array([m[1] != 0 for m in mats]), device=dev)
        self.msun = f32([o["matsun"].get(i, 1.0) for i in range(nmat)])
        self.msat = f32([o["matsat"].get(i, o["sat"]) for i in range(nmat)])
        self.nmat = nmat
        self._anim_load()
        self.mw0 = f32([m[2] for m in mats]); self.mh0 = f32([m[3] for m in mats])
        levels = [build_mips(m[4]) if o["mip"] is not None else [m[4].astype(np.float32) / 255.0]
                  for m in mats]
        nl = max(len(l) for l in levels)
        loff = np.zeros((nmat, nl), np.int64); lw = np.ones((nmat, nl), np.int64)
        lh = np.ones((nmat, nl), np.int64); parts, pos = [], 0
        for i, l in enumerate(levels):
            for j in range(nl):
                img = l[min(j, len(l) - 1)]
                loff[i, j], lh[i, j], lw[i, j] = pos, img.shape[0], img.shape[1]
                parts.append(img.reshape(-1, 3)); pos += img.shape[0] * img.shape[1]
        self.atlas = f32(np.concatenate(parts))
        self.mmean = f32([m[4].reshape(-1, 3).mean(0) / 255.0 for m in mats])
        self.loff, self.lw, self.lh = i64(loff), i64(lw), i64(lh)
        self.mnl = i64([len(l) for l in levels])
        # texel density (texels per world unit), as pano_trace.c
        wa = n.norm(dim=1)
        du1 = (self.UV[:, 2] - self.UV[:, 0]) * self.mw0[self.M]
        dv1 = (self.UV[:, 3] - self.UV[:, 1]) * self.mh0[self.M]
        du2 = (self.UV[:, 4] - self.UV[:, 0]) * self.mw0[self.M]
        dv2 = (self.UV[:, 5] - self.UV[:, 1]) * self.mh0[self.M]
        ta = (du1 * dv2 - du2 * dv1).abs()
        self.dens = torch.where(wa > 1e-9, (ta / wa.clamp_min(1e-30)).sqrt(), torch.ones_like(wa))
        # sun and sky
        self._set_sun(o["sun"][0])
        self.suncol, self.ambcol = f32(o["suncol"]), f32(o["ambcol"])
        self._set_fills()
        if o["suncore"]:
            self.suncore = f32(o["suncore"])
        self.fogcol, self.lfcol = f32(o["fogcol"]), f32(o["linfogcol"])
        self.ps = None
        if o["pshadow"]:
            self._ps_load(o["pshadow"])
        self.pitch = torch.zeros(headings, device=dev)          # per heading, px (+ up)
        self.skyimg = None
        if o["sky"]:
            from PIL import Image
            self.skyimg = f32(np.asarray(Image.open(o["sky"]).convert("RGB"), np.float32) / 255.0)
        # sample grid of one view (rays per heading are this, rotated)
        S = self.SS
        X = torch.arange(W * S, device=dev, dtype=torch.float32)
        Y = torch.arange(H * S, device=dev, dtype=torch.float32)
        self.ga = ((X + 0.5) / S - W * 0.5) / self.F            # right offset per column
        self.gb = (H * 0.5 - (Y + 0.5) / S) / self.F            # up offset per row
        th = 2 * PI * torch.arange(headings, device=dev, dtype=torch.float32) / headings
        self.fw = torch.stack([torch.cos(th), -torch.sin(th), torch.zeros_like(th)], 1)
        self.rt = torch.stack([-torch.sin(th), -torch.cos(th), torch.zeros_like(th)], 1)

    def _sunpart(self, args, light=True, shaft=True):
        """The C tracer's light cache and shaft grid for these trace args."""
        o = parse_args(args)
        lcn = lco = lcd = sh = None
        with tempfile.TemporaryDirectory() as td:
            nodes = os.path.join(td, "n.txt")
            open(nodes, "w").close()
            if light:
                lc = os.path.join(td, "lc.bin")
                subprocess.check_call([self.c_tracer, self.soup, nodes, td] + list(args) + ["-lcdump", lc],
                                      stderr=self.c_stderr)
                lcn, lco, lcd = read_lcache(lc, self.ntri)
            if shaft and o["shaft"]:
                sf = os.path.join(td, "shaft.bin")
                subprocess.check_call([self.c_tracer, self.soup, nodes, td] + list(args) + ["-shaftdump", sf],
                                      stderr=self.c_stderr)
                s = o["shaft"]
                sh = read_shaft(sf, self.dev, int(s[8]) if len(s) > 8 else 1)
        return lcn, lco, lcd, sh

    def relight(self, trace_args, light=True, shaft=True):
        """New lighting on the same scene (the viewer's knobs): the options
        from trace_args; the light cache again if `light`, the shaft grid
        again if `shaft` (else the old ones stay). No -sunpath here."""
        f32 = lambda a: torch.as_tensor(np.array(a), dtype=torch.float32, device=self.dev)
        self.o = o = parse_args(trace_args)
        _, _, lcd, sh = self._sunpart(trace_args, light, shaft and bool(o["shaft"]))
        if lcd is not None:
            self.lcd = f32(lcd)
        if not o["shaft"]:
            self.shaft = None
        elif sh is not None:
            self.shaft = sh
        self.sunsteps = None
        self._set_sun(o["sun"][0])
        self.suncol, self.ambcol = f32(o["suncol"]), f32(o["ambcol"])
        self._set_fills()
        if o["suncore"]:
            self.suncore = f32(o["suncore"])
        self.fogcol, self.lfcol = f32(o["fogcol"]), f32(o["linfogcol"])
        self.ps = None
        if o["pshadow"]:
            self._ps_load(o["pshadow"])
        self._anim_load()

    # ------------------------------------------------- palette animation
    # -poison MATS,WAVE,ANGLE,R,G,B x4 (GG levels 0-15): the poison's pixels
    # show one of 4 exact colours by a ripple's phase over the floor
    # (WAVE world units a ripple, running at ANGLE degrees); the Game Gear
    # then turns its palette entries round, so the ripples flow.
    # -lamp MATS,THRESH,R,G,B x2: a lamp texel lighter than THRESH shows the
    # core colour, one lighter than THRESH * 0.6 the glow colour; the game
    # pulses those two entries. MATS: material numbers joined by ":".
    # anim_t: None for a bake (the exact colours, phase 0); a time in seconds
    # for the viewer, which shows the animation as the game will.
    anim_t = None

    def _anim_load(self):
        o = self.o
        self.mpoison = torch.zeros(self.nmat, dtype=torch.bool, device=self.dev)
        self.mlamp = torch.zeros(self.nmat, dtype=torch.bool, device=self.dev)
        self.anim_cols = None
        cols = [[0, 0, 0]] * 7
        if o["poison"]:
            for m in o["poison"][0]:
                self.mpoison[m] = True
            v = o["poison"][3:]
            for k in range(4):
                cols[1 + k] = v[3 * k:3 * k + 3]
        if o["lamp"]:
            for m in o["lamp"][0]:
                self.mlamp[m] = True
            v = o["lamp"][2:]
            cols[5], cols[6] = v[0:3], v[3:6]
        if o["poison"] or o["lamp"]:
            self.anim_cols = torch.tensor(cols, dtype=torch.float32, device=self.dev)
        self._mks = None
        # -mirror MATS,K,R,G,B: surfaces that reflect (K of their colour is the
        # reflection, tinted R,G,B: a metal's sheen), the player's sprite
        # (the -pshadow sprites' colours) standing in the reflection
        self.mmirror = torch.zeros(self.nmat, dtype=torch.bool, device=self.dev)
        if o["mirror"]:
            for m in o["mirror"][0]:
                self.mmirror[m] = True
        self._in_mirror = False
        self._play = None

    def _trace(self, O, D, tmin=0.5):
        """Nearest hit of rays from their own origins (brute force over every
        triangle, for the few reflected rays): tri (-1 none), t, u, v."""
        if len(O) > 16384:                                   # bounded memory
            parts = [self._trace(O[a:a + 16384], D[a:a + 16384], tmin) for a in range(0, len(O), 16384)]
            return tuple(torch.cat([p[k] for p in parts]) for k in range(4))
        n = len(O)
        bt = torch.full((n,), float("inf"), device=self.dev)
        bi = torch.full((n,), -1, dtype=torch.long, device=self.dev)
        bu = torch.zeros(n, device=self.dev); bv = torch.zeros(n, device=self.dev)
        T = len(self.P)
        for a in range(0, T, 32):
            e1, e2, p0 = self.E1[a:a + 32], self.E2[a:a + 32], self.P[a:a + 32, 0]
            pv = torch.cross(D[:, None, :].expand(-1, len(e1), -1), e2[None].expand(n, -1, -1), dim=2)
            det = (e1[None] * pv).sum(2)
            ok = det.abs() >= 1e-9
            idt = 1.0 / torch.where(ok, det, torch.ones_like(det))
            tv = O[:, None, :] - p0[None]
            u = (tv * pv).sum(2) * idt
            qv = torch.cross(tv, e1[None].expand(n, -1, -1), dim=2)
            v = (D[:, None, :] * qv).sum(2) * idt
            t = (e2[None] * qv).sum(2) * idt
            ok &= (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (t > tmin)
            t = torch.where(ok, t, torch.full_like(t, float("inf")))
            tm, k = t.min(1)
            better = tm < bt
            bt = torch.where(better, tm, bt); bi = torch.where(better, k + a, bi)
            bu = torch.where(better, u.gather(1, k[:, None])[:, 0], bu)
            bv = torch.where(better, v.gather(1, k[:, None])[:, 0], bv)
        return bi, bt, bu, bv

    def _mirror_hits(self, o2, r, P, t, n, P0):
        """What reflected rays (from the mirror points P, along r) hit: tri,
        distance from the mirrored eye o2 (t to the mirror + beyond), u, v."""
        tri, t2, u, v = self._trace(P, r)
        return tri, t + t2, u, v

    def _player(self):
        if self._play is None:
            f = self.o["pshadow"][0] if self.o["pshadow"] else "build/meshbake/play_shadow.npz"
            if not os.path.isabs(f) and not os.path.exists(f):
                f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", f)
            z = np.load(f)
            assert "C" in z, "%s has no colours: make it again with tools/meshbake/player_sprites.py" % f
            L, T = (float(v) for v in z["anchor"])
            eye = self.o["pshadow"][4] if self.o["pshadow"] and len(self.o["pshadow"]) > 4 else 41.0
            self._play = {"A": torch.tensor(z["A"], device=self.dev),
                          "C": torch.tensor(z["C"], device=self.dev).float() / 255.0,
                          "L": L, "T": T, "eye": eye, "scale": eye / (T - float(z["headrow"]))}
        return self._play

    def _mirror(self, o, d, t, t_i, hh):
        """Colour seen in the mirror for primary samples d hitting mirror
        triangles t_i at distance t: (n, 3)."""
        K = self.o["mirror"]
        n = self.N[t_i]
        n = torch.where(((n * d).sum(1) > 0)[:, None], -n, n)          # facing the eye
        P = o + d * t[:, None]
        r = d - 2 * (d * n).sum(1)[:, None] * n
        col = torch.zeros_like(d)
        # one mirrored eye per plane (a door: one or two)
        off = (P * n).sum(1)
        key = torch.round(n * 64).long() * 100000 + torch.round(off).long()[:, None]
        _, grp = torch.unique(key, dim=0, return_inverse=True)
        pl = self._player()
        keep = (self._mks, self.shaft, self.ps)
        self._mks, self.shaft = None, None
        self._in_mirror = True
        try:
            for g in range(int(grp.max()) + 1):
                s = (grp == g).nonzero()[:, 0]
                ng, Pg = n[s[0]], P[s[0]]
                o2 = o - 2 * ((o - Pg) * ng).sum() * ng                 # the eye behind the mirror
                hit, tt, u2, v2 = self._mirror_hits(o2, r[s], P[s], t[s], ng, Pg)
                c = self._shade(o2, r[s], hit, None if hh is None else hh[s],
                                tuv=torch.stack([torch.where(hit >= 0, tt, torch.full_like(tt, 1e9)), u2, v2], 1))
                # the player, a sprite standing at the real eye, facing the mirror's eye
                nb = torch.stack([o2[0] - o[0], o2[1] - o[1], torch.zeros_like(o[0])])
                nn = float(nb.norm())
                if nn > 1e-3:
                    nb = nb / nn
                    rt = torch.stack([-nb[1], nb[0], torch.zeros_like(nb[0])])
                    Pb = torch.stack([o[0], o[1], o[2] - pl["eye"]])
                    rs = r[s]
                    den = (rs * nb).sum(1)
                    sb = ((Pb - o2) * nb).sum() / torch.where(den.abs() > 1e-6, den, torch.ones_like(den))
                    q = o2 + rs * sb[:, None]
                    u = -((q - Pb) * rt).sum(1) / pl["scale"] + pl["L"]         # a mirror shows him flipped
                    v = pl["T"] - (q[:, 2] - Pb[2]) / pl["scale"]
                    A, C = pl["A"], pl["C"]
                    _, Hs, Ws = A.shape
                    ok = (den.abs() > 1e-6) & (sb > 0) & (sb < tt) & (u >= 0) & (u < Ws) & (v >= 0) & (v < Hs)
                    if ok.any():
                        if hh is not None:
                            fw = self.fw[hh[s]]
                        else:
                            fw = self.fw[:1].expand(len(s), -1)
                        a_view = math.atan2(-float(nb[1]), -float(nb[0]))
                        a_face = torch.atan2(fw[:, 1], fw[:, 0])
                        rot = torch.floor(((a_view - a_face) * (180 / math.pi) + 202.5) % 360 / 45).long() % 8
                        sid = rot                                          # standing: frame A
                        ui, vi = u.long().clamp(0, Ws - 1), v.long().clamp(0, Hs - 1)
                        al = A[sid, vi, ui] * ok
                        lit = 1.1 * self.ambcol.mean()        # a touch bright: he must read on the Game Gear
                        c = c * (1 - al[:, None]) + C[sid, vi, ui] * lit * al[:, None]
                col[s] = c
        finally:
            self._mks, self.shaft, self.ps = keep
            self._in_mirror = False
        return col * torch.tensor(K[2:5], device=self.dev)

    def anim_colours(self, t=None):
        """(7, 3) GG levels of marks 0..6 at time t (None: phase 0)."""
        c = self.anim_cols.clone()
        if t is None:
            return c
        ph = int(t * 1.875) % 4                # the game: a step every 32 frames, at 60 Hz 1.875 a second
        c[1:5] = self.anim_cols[1 + (torch.arange(4, device=self.dev) + ph) % 4]
        pulse = 0.72 + 0.28 * math.cos(2 * math.pi * t / 2.0)      # a 2 s breath
        c[5:7] = (self.anim_cols[5:7] * pulse).round()
        return c

    def _anim_marks(self, o, d, t, m, px):
        """Mark codes of shaded samples: 1..4 poison phase, 5 lamp core, 6 lamp glow."""
        mk = torch.zeros(len(d), dtype=torch.uint8, device=self.dev)
        if self.o["poison"]:
            pz = self.mpoison[m]
            if pz.any():
                wave, ang = self.o["poison"][1], math.radians(self.o["poison"][2])
                p = o + d[pz] * t[pz, None]
                u = (p[:, 0] * math.cos(ang) + p[:, 1] * math.sin(ang)) / wave
                u = u + 0.18 * torch.sin(p[:, 0] * (2.3 / wave) - p[:, 1] * (1.7 / wave))
                y = px[pz] @ torch.tensor([0.299, 0.587, 0.114], device=self.dev)
                u = u + 0.6 * y                    # the texture's own blotches ride on the ripple
                mk[pz] = (1 + ((u - u.floor()) * 4).floor().clamp(0, 3)).to(torch.uint8)
        if self.o["lamp"]:
            lm = self.mlamp[m]
            if lm.any():
                y = px[lm] @ torch.tensor([0.299, 0.587, 0.114], device=self.dev)
                th = self.o["lamp"][1]
                v = torch.where(y > th, 5, torch.where(y > th * 0.6, 6, 0)).to(torch.uint8)
                mk[lm] = v
        return mk

    def _finish(self, c, d, tri):
        """Bloom, the samples to pixels, tone; then pixels most of whose
        samples carry an animation mark take its exact colour."""
        if self.o["bloom"]:
            c = self._bloom(c, d, tri)
        S = self.SS
        c = c.reshape(self.NH, self.H, S, self.W, S, 3).mean((2, 4))
        if self.o["edge"] and getattr(self, "_geo", None):
            c = self._ink(c)
        self._geo = [] if self.o["edge"] else None
        img = (self._tone(c) * 255 + 0.5).floor().to(torch.uint8)
        if self._mks is not None:
            mk = torch.cat(self._mks).reshape(self.NH, self.H, S, self.W, S).permute(0, 1, 3, 2, 4) \
                .reshape(self.NH, self.H, self.W, S * S).long()
            self._mks = None
            cnt = torch.nn.functional.one_hot(mk, 7)[..., 1:].sum(3)          # NH H W 6
            best, which = cnt.max(3)
            on = best * 2 >= S * S
            if on.any():
                col = (self.anim_colours(self.anim_t) * 17).to(torch.uint8)
                img[on] = col[1 + which[on]]
        return img

    def _ps_load(self, a):
        f = a[0]
        if not os.path.isabs(f) and not os.path.exists(f):   # relative to the repo
            f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", f)
        if not os.path.exists(f):
            raise FileNotFoundError("-pshadow: %s is missing; make it from your WAD with "
                                    "tools/meshbake/player_sprites.py WAD --out %s" % (f, f))
        z = np.load(f)
        K, soft, stride, eye = (a[1:] + [1.0, 2.0, 48.0, 41.0][len(a) - 1:])[:4]
        A = torch.tensor(z["A"], device=self.dev)
        L, T = (float(v) for v in z["anchor"])
        head = float(z["headrow"])
        self.ps = {"A": A, "L": L, "T": T, "scale": eye / (T - head), "K": K,
                   "soft": math.tan(math.radians(soft)), "stride": stride, "eye": eye}

    def _ps_node(self, o):
        """Per node: the sprite plane (through the feet, facing the sun) and
        each heading's sprite (walk frame * 8 + rotation)."""
        p = self.ps
        sd = self.sund
        nh = torch.stack([sd[0], sd[1], torch.zeros_like(sd[0])])
        nn = float(nh.norm())
        if nn < 1e-4 or float(sd[2]) <= 0:
            p["on"] = False
            return
        p["on"] = True
        nh = nh / nn
        p["n"], p["rt"] = nh, torch.stack([-nh[1], nh[0], torch.zeros_like(nh[0])])
        p["P0"] = torch.stack([o[0], o[1], o[2] - p["eye"]])
        fw = self.fw
        # Doom: rot = (angle from the viewer (the sun) to the thing - facing + 202.5) / 45
        a_view = math.atan2(-float(nh[1]), -float(nh[0]))
        a_face = torch.atan2(fw[:, 1], fw[:, 0])
        rot = torch.floor(((a_view - a_face) * (180 / math.pi) + 202.5) % 360 / 45).long() % 8
        walk = (o[0] * fw[:, 0] + o[1] * fw[:, 1]) / (p["stride"] / 4)
        frame = torch.floor(walk).long() % 4
        p["sid"] = frame * 8 + rot

    def _ps_occ(self, pts, hh):
        """How much of the sun the player's sprite hides at points pts (n,3)
        seen from headings hh (n,): 0..1."""
        p = self.ps
        sd = self.sund
        den = float((sd * p["n"]).sum())
        s = ((p["P0"] - pts) * p["n"]).sum(1) / den          # along the sun ray to the plane
        q = pts + s[:, None] * sd
        u = ((q - p["P0"]) * p["rt"]).sum(1) / p["scale"] + p["L"]
        v = p["T"] - (q[:, 2] - p["P0"][2]) / p["scale"]
        A = p["A"]
        _, Hs, Ws = A.shape
        rr = s.clamp_min(0) * p["soft"] / p["scale"] + 0.5      # penumbra radius, px
        ok = (s > 0) & (u > -rr - 1) & (u < Ws + rr + 1) & (v > -rr - 1) & (v < Hs + rr + 1)
        occ = torch.zeros_like(s)
        if not ok.any():
            return occ
        sel = ok.nonzero()[:, 0]
        u, v, rr, sid = u[sel], v[sel], rr[sel], p["sid"][hh[sel]]
        acc = torch.zeros_like(u)
        taps = [(0.0, 0.0)] + [(math.cos(k * 2.399963) * math.sqrt((k + 0.5) / 12),
                                math.sin(k * 2.399963) * math.sqrt((k + 0.5) / 12)) for k in range(12)]
        for dx, dy in taps:
            x = u + dx * rr - 0.5; y = v + dy * rr - 0.5
            x0, y0 = x.floor(), y.floor()
            fx, fy = x - x0, y - y0
            x0, y0 = x0.long(), y0.long()
            def at(yy, xx):
                inb = (xx >= 0) & (xx < Ws) & (yy >= 0) & (yy < Hs)
                return torch.where(inb, A[sid, yy.clamp(0, Hs - 1), xx.clamp(0, Ws - 1)], torch.zeros_like(fx))
            acc += ((at(y0, x0) * (1 - fx) + at(y0, x0 + 1) * fx) * (1 - fy)
                    + (at(y0 + 1, x0) * (1 - fx) + at(y0 + 1, x0 + 1) * fx) * fy)
        occ[sel] = acc / len(taps)
        return occ

    @torch.no_grad()
    def pshadow_reach(self, xyz):
        """Which spots (xyz: (N,3) eye positions) can see the player's shadow
        at all: those with a sunlit light-cache point (any sun step's, the
        one the spot takes) inside the volume the sprite's shadow can cover,
        with the penumbra and a light-cache cell of margin. The rest render
        exactly as without -pshadow."""
        p = self.ps
        assert p is not None, "pshadow_reach needs -pshadow"
        n = self.lcn
        has = (n > 0) & ~self.mfb[self.M] & (self.msun[self.M] > 0)
        ti = has.nonzero()[:, 0]
        cnt = (n[ti] + 1) ** 2
        t_rep = torch.repeat_interleave(ti, cnt)
        start = torch.cumsum(cnt, 0) - cnt
        j = torch.arange(int(cnt.sum()), device=self.dev) - torch.repeat_interleave(start, cnt)
        nn = n[t_rep]
        a, b = j % (nn + 1), j // (nn + 1)
        inside = a + b <= nn + 1
        t_rep, j, a, b, nn = t_rep[inside], j[inside], a[inside], b[inside], nn[inside]
        u, v = a.float() / nn, b.float() / nn
        Q = self.P[t_rep, 0] + u[:, None] * self.E1[t_rep] + v[:, None] * self.E2[t_rep]
        E3 = self.P[ti, 2] - self.P[ti, 1]
        cell = float(torch.stack([self.E1[ti].norm(dim=1), self.E2[ti].norm(dim=1), E3.norm(dim=1)], 1)
                     .max(1).values.div(n[ti].float()).max())
        g0 = self.lco[t_rep] + j * 2 + 1                       # face 0's sun; face 1 is (n+1)^2*2 on
        g1 = g0 + (nn + 1) ** 2 * 2
        _, Hs, Ws = p["A"].shape
        half = max(p["L"], Ws - p["L"]) * p["scale"]
        top = p["T"] * p["scale"]
        xyz = torch.as_tensor(np.asarray(xyz, np.float32), device=self.dev)
        steps = self.sunsteps[2] if self.sunsteps else [(self.o["sun"][0], self.lcd, self.shaft)]
        if self.sunsteps:
            x0, x1, _ = self.sunsteps
            f = ((x0 - xyz[:, 0]) / (x0 - x1)).clamp(0, 1)
            which = torch.round(f * (len(steps) - 1)).long()
        else:
            which = torch.zeros(len(xyz), dtype=torch.long, device=self.dev)
        keep = (self.sund.clone(), self.sunk)
        out = torch.zeros(len(xyz), dtype=torch.bool, device=self.dev)
        try:
            for k, (az, lcd, _) in enumerate(steps):
                sel = (which == k).nonzero()[:, 0]
                if not len(sel):
                    continue
                self._set_sun(az)
                L = self.sund
                lit = (lcd[g0] > 0) | (lcd[g1] > 0)
                Ql = Q[lit]
                nh = torch.stack([L[0], L[1], torch.zeros_like(L[0])]); nh = nh / nh.norm()
                rt = torch.stack([-nh[1], nh[0], torch.zeros_like(nh[0])])
                den = float((L * nh).sum())
                chunk = max(1, int(2e7 // max(len(Ql), 1)))
                for c0 in range(0, len(sel), chunk):
                    ids = sel[c0:c0 + chunk]
                    P0 = xyz[ids].clone(); P0[:, 2] -= p["eye"]
                    rel = Ql[None] - P0[:, None]                     # C K 3
                    s = -(rel * nh).sum(2) / den
                    q = rel + s[..., None] * L
                    m = s.clamp_min(0) * p["soft"] + cell + 2 * p["scale"]
                    ok = (s > -cell) & ((q * rt).sum(2).abs() <= half + m) & (q[..., 2] >= -m) & (q[..., 2] <= top + m)
                    out[ids] = ok.any(1)
        finally:
            self.sund, self.sunk = keep
        return out.cpu().numpy()

    @torch.no_grad()
    def view(self, x, y, z, yaw, pitch=0.0):
        """One view at any yaw (degrees, the headings' sense) and pitch (px,
        + up): (H, W, 3) uint8."""
        keep = self.fw, self.rt, self.NH
        th = torch.tensor([math.radians(yaw)], device=self.dev)
        self.fw = torch.stack([torch.cos(th), -torch.sin(th), torch.zeros_like(th)], 1)
        self.rt = torch.stack([-torch.sin(th), -torch.cos(th), torch.zeros_like(th)], 1)
        self.NH = 1
        try:
            return self.node(x, y, z, [pitch])[0]
        finally:
            self.fw, self.rt, self.NH = keep

    def _set_fills(self):
        self.fills = []
        for fa in self.o["fill"]:
            az, el = math.radians(fa[0]), math.radians(fa[1])
            v = [math.cos(el) * math.cos(az), -math.cos(el) * math.sin(az), math.sin(el)]
            self.fills.append((torch.tensor(v, dtype=torch.float32, device=self.dev),
                               torch.tensor(fa[2:5], dtype=torch.float32, device=self.dev)))

    def _set_sun(self, azd):
        az, el, self.sunk = (math.radians(azd), math.radians(self.o["sun"][1]), self.o["sun"][2])
        self.sund = torch.tensor([math.cos(el) * math.cos(az), -math.cos(el) * math.sin(az), math.sin(el)],
                                 dtype=torch.float32, device=self.dev)

    def _sun_for(self, x):
        """-sunpath: this node's sun step (azimuth, light cache, shafts)."""
        x0, x1, steps = self.sunsteps
        f = min(max((x0 - x) / (x0 - x1), 0.0), 1.0)
        az, self.lcd, self.shaft = steps[int(round(f * (len(steps) - 1)))]
        self._set_sun(az)

    # ---------------------------------------------------------------- rays
    def _dirs(self, h, iy, ix):
        a, b = self.ga[ix], self.gb[iy] + self.pitch[h] / self.F
        fw, rt = self.fw[h], self.rt[h]
        # pano_trace.c's order: norm(fw + (rt*a + up*b)), norm = mul(1/sqrt(dot))
        dx = fw[:, 0] + rt[:, 0] * a
        dy = fw[:, 1] + rt[:, 1] * a
        dz = fw[:, 2] + (rt[:, 2] * a + b)
        il = 1.0 / torch.sqrt(dx * dx + dy * dy + dz * dz)
        return torch.stack([dx * il, dy * il, dz * il], 1)

    def _isect(self, o, d, tri):
        """Moller-Trumbore as pano_trace.c trace(): -> t (inf on miss), u, v."""
        e1, e2 = self.E1[tri], self.E2[tri]
        pv = torch.cross(d, e2, dim=1)
        det = (e1 * pv).sum(1)
        ok = det.abs() >= 1e-9
        idt = 1.0 / torch.where(ok, det, torch.ones_like(det))
        tv = o[None] - self.P[tri, 0]
        u = (tv * pv).sum(1) * idt
        qv = torch.cross(tv, e1, dim=1)
        v = (d * qv).sum(1) * idt
        t = (e2 * qv).sum(1) * idt
        ok &= (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (t > 1e-3)
        return torch.where(ok, t, torch.full_like(t, float("inf"))), u, v

    def _visible(self, o):
        """Nearest triangle per sample of every heading: (NH*SH*SW,) int64, -1 = none."""
        dev, NH, S = self.dev, self.NH, self.SS
        SW, SH = self.W * S, self.H * S
        rel = self.P - o                                        # T 3 3
        z = torch.einsum("tkc,hc->htk", rel, self.fw)           # NH T 3 depth
        x = torch.einsum("tkc,hc->htk", rel, self.rt)
        y = rel[None, :, :, 2].expand(NH, -1, -1)
        eps = 1e-3
        front = z > eps
        # near-plane clip: vertices in front, plus edge crossings
        px, py, pm = [x], [y], [front]
        zz = z
        for i, j in ((0, 1), (1, 2), (2, 0)):
            zi, zj = zz[..., i], zz[..., j]
            cr = (zi > eps) != (zj > eps)
            s = (eps - zi) / torch.where(cr, zj - zi, torch.ones_like(zi))
            px.append((x[..., i] + s * (x[..., j] - x[..., i]))[..., None])
            py.append((y[..., i] + s * (y[..., j] - y[..., i]))[..., None])
            pm.append(cr[..., None])
        X3, Y3, M3 = torch.cat(px, -1), torch.cat(py, -1), torch.cat(pm, -1)
        Z3 = torch.cat([z, torch.full_like(X3[..., 3:], eps)], -1)
        Zs = torch.where(M3, Z3.clamp_min(eps), torch.ones_like(Z3))
        sx = (X3 / Zs * self.F + self.W * 0.5) * S - 0.5        # sample-index coordinates
        sy = (self.H * 0.5 + self.pitch[:NH, None, None] - Y3 / Zs * self.F) * S - 0.5
        big = 1e9
        x0 = torch.where(M3, sx, torch.full_like(sx, big)).amin(-1)
        x1 = torch.where(M3, sx, torch.full_like(sx, -big)).amax(-1)
        y0 = torch.where(M3, sy, torch.full_like(sy, big)).amin(-1)
        y1 = torch.where(M3, sy, torch.full_like(sy, -big)).amax(-1)
        ix0 = (x0 - 1).ceil().clamp(0, SW).long(); ix1 = (x1 + 1).floor().clamp(-1, SW - 1).long()
        iy0 = (y0 - 1).ceil().clamp(0, SH).long(); iy1 = (y1 + 1).floor().clamp(-1, SH - 1).long()
        w = (ix1 - ix0 + 1).clamp_min(0); h = (iy1 - iy0 + 1).clamp_min(0)
        cnt = (w * h).reshape(-1)                                # (NH*T)
        nz = torch.nonzero(cnt).squeeze(1)
        cnt, ix0, iy0, w = cnt[nz], ix0.reshape(-1)[nz], iy0.reshape(-1)[nz], w.reshape(-1)[nz]
        hv, tv = nz // self.ntri, nz % self.ntri
        best = torch.full((NH * SH * SW,), torch.iinfo(torch.int64).max, dtype=torch.int64, device=dev)
        # chunks of (view, triangle) pairs, about frag_chunk fragments each
        cs = torch.cumsum(cnt, 0)
        starts = [0]
        total = int(cs[-1]) if len(cs) else 0
        lim = self.frag_chunk
        while starts[-1] < len(cnt):
            base = int(cs[starts[-1] - 1]) if starts[-1] else 0
            e = int(torch.searchsorted(cs, torch.tensor(base + lim, device=dev), right=True))
            starts.append(max(e, starts[-1] + 1))
        for a, b in zip(starts[:-1], starts[1:]):
            c = cnt[a:b]
            pair = torch.repeat_interleave(torch.arange(a, b, device=dev), c)
            first = torch.cumsum(c, 0) - c
            k = torch.arange(len(pair), device=dev) - torch.repeat_interleave(first, c)
            ww = w[pair]
            fx, fy = ix0[pair] + k % ww, iy0[pair] + k // ww
            hh, tt = hv[pair], tv[pair]
            d = self._dirs(hh, fy, fx)
            t, _, _ = self._isect(o, d, tt)
            hit = torch.isfinite(t)
            key = (t[hit].view(torch.int32).long() << 32) | tt[hit]
            pix = (hh[hit] * SH + fy[hit]) * SW + fx[hit]
            best.scatter_reduce_(0, pix, key, "amin")
        self.last_frags = total
        tri = best & 0xFFFFFFFF
        return torch.where(best == torch.iinfo(torch.int64).max, torch.full_like(tri, -1), tri)

    # ------------------------------------------------------------- shading
    def _sky_img(self, d):
        o = self.o
        az = torch.atan2(-d[:, 1], d[:, 0])
        az = torch.where(az < 0, az + 2 * PI, az)
        el = torch.asin(d[:, 2].clamp(-1, 1)) * 180 / PI
        u = az / (2 * PI) + o["skyyaw"] / 360
        v = o["skyv"][0] - el / o["skyv"][1]
        u = u - u.floor()
        sh, sw = self.skyimg.shape[:2]
        x = (u * sw).long() % sw
        y = (v * sh).long().clamp(0, sh - 1)    # C casts toward zero, then clamps
        y = torch.where(v * sh < 0, torch.zeros_like(y), y)
        return self.skyimg[y, x] * o["skyk"]

    def _sky(self, d):
        o = self.o
        if self.skyimg is None:
            e = d[:, 2].clamp_min(0)
            hz = torch.tensor([0.80, 0.84, 0.90], device=self.dev)
            zn = torch.tensor([0.36, 0.52, 0.82], device=self.dev)
            g = (d @ self.sund).clamp_min(0) ** 64
            return hz + (zn - hz) * e.sqrt()[:, None] + g[:, None] * 0.5
        c = self._sky_img(d)
        g = d @ self.sund
        cs = math.cos(math.radians(o["sunsize"][0]))
        gp = g.clamp_min(0)
        glow = torch.where(g > 0, o["sunsize"][1] * (gp ** 600 + 0.35 * gp ** 40), torch.zeros_like(g))
        gcol = self.suncol if o["bloom"] is None else torch.tensor(o["bloom"][2:5], device=self.dev)
        if o["suntint"] and o["bloom"]:
            w = (o["suntint"][0] * gp ** o["suntint"][1]).clamp_max(1)[:, None]
            c = c * (1 - w + w * gcol)
        c = c + glow[:, None] * gcol           # the halo in the bloom's colour, when there is one
        core = torch.full_like(c, 1.6) if o["suncore"] is None else self.suncore.expand_as(c)
        return torch.where((g >= cs)[:, None], core, c)

    def _bloom(self, c, d, tri):
        """Fake bloom: a soft glow of the sun's colour over every pixel of a
        heading whose view holds the sun disc, scaled by how much of the disc
        shows (so a wall or window frame in front dims it)."""
        k, pw = self.o["bloom"][:2]
        col = torch.tensor(self.o["bloom"][2:5], device=self.dev)
        NH, n = self.NH, len(c) // self.NH
        g = d @ self.sund
        sky = (tri < 0) | self.msky[self.M[tri.clamp_min(0)]]
        disc = sky & (g >= math.cos(math.radians(self.o["sunsize"][0])))
        r = math.radians(self.o["sunsize"][0]) * self.F * self.SS      # disc radius in samples
        full = max(1.0, PI * r * r)
        frac = (disc.view(NH, n).sum(1).float() / full).clamp_max(1)
        if not bool((frac > 0).any()):
            return c
        w = frac[:, None].expand(NH, n).reshape(-1) * k * g.clamp_min(0) ** pw
        return c + w[:, None] * col

    def _ink(self, c):
        """-edge: outlines where depth jumps, lighter lines on creases."""
        K, rel, deg = self.o["edge"][:3]
        S = self.SS
        t = torch.cat([g[0] for g in self._geo]).reshape(self.NH, self.H, S, self.W, S).amin((2, 4))
        n = torch.cat([g[1] for g in self._geo]).reshape(self.NH, self.H, S, self.W, S, 3).mean((2, 4))
        n = n / n.norm(dim=-1, keepdim=True).clamp_min(1e-6)
        dark = torch.zeros_like(t)
        cs = math.cos(math.radians(deg))
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            tn = torch.roll(t, (dy, dx), (1, 2))
            nn = torch.roll(n, (dy, dx), (1, 2))
            near = (tn - t) > rel * t                     # this pixel is in front of its neighbour
            crease = ((n * nn).sum(-1) < cs) & (t < 1e8) & (tn < 1e8)
            dark = torch.maximum(dark, near.float() * K)
            dark = torch.maximum(dark, crease.float() * K * 0.5)
        dark[:, 0] = 0; dark[:, -1] = 0; dark[:, :, 0] = 0; dark[:, :, -1] = 0
        return c * (1 - dark)[..., None]

    def _grade(self, x):
        g, r, gg, b, piv, con = self.o["grade"]
        x = x * g * torch.tensor([r, gg, b], device=self.dev)
        return ((x - piv) * con + piv).clamp_min(0)

    def _camlight(self, t):
        near, lo, bands = self.o["camlight"]
        if near <= 0:
            return torch.ones_like(t)
        g = (near / t).clamp_min(lo)
        if bands > 0 and lo < 1:
            x = (g - lo) / (1 - lo)
            x = torch.ceil(x * bands - 1e-4) / bands
            g = lo + (1 - lo) * x
        return torch.where(t <= near, torch.ones_like(t), g)

    def _tone(self, s):
        lift, sh = self.o["tone"]
        s = s.clamp_min(0)
        if sh < 1:
            r = 1 - sh
            s = torch.where(s > sh, sh + r * (1 - torch.exp(-(s - sh) / r)), s)
        s = s.clamp_max(1) ** self.o["gamma"]
        if lift > 0:
            s = s + lift * s * (1 - s) * (1 - s) * 4
        return s.clamp_max(1)

    def _shade(self, o, d, tri, hh=None, tuv=None):
        """Linear colour per sample (n,3), as pano_trace.c shade()."""
        out = torch.empty((len(d), 3), device=self.dev)
        dall = d
        geo = None
        if self.o["edge"] and getattr(self, "_geo", None) is not None and not getattr(self, "_in_mirror", False):
            geo = (torch.full((len(d),), 1e9, device=self.dev), torch.zeros((len(d), 3), device=self.dev))
            self._geo.append(geo)
        miss = tri < 0
        trc = tri.clamp_min(0)
        m = self.M[trc]
        skyish = miss | self.msky[m]
        if skyish.any():
            out[skyish] = self._sky(d[skyish])
            if self.o["hfog"]:
                ds = d[skyish]
                hf = (-ds[:, 2] * 3).clamp(0, 1) * self.o["hfog"][2]
                fc = torch.tensor(self.o["hfog"][3:6], device=self.dev)
                out[skyish] = out[skyish] + (fc - out[skyish]) * hf[:, None]
        sel = torch.nonzero(~skyish).squeeze(1)
        if len(sel) == 0:
            if self.anim_cols is not None and self._mks is not None:
                self._mks.append(torch.zeros(len(out), dtype=torch.uint8, device=self.dev))
            return out
        d, t_i = d[sel], trc[sel]
        m = self.M[t_i]
        if tuv is None:
            t, u, v = self._isect(o, d, t_i)
        else:                                   # hits from elsewhere (rtx_trace's OptiX)
            t, u, v = tuv[sel].unbind(1)
        t = torch.where(torch.isfinite(t), t, torch.full_like(t, 1e9))  # rounding guard
        w0 = 1 - u - v
        UV = self.UV[t_i]
        tu = w0 * UV[:, 0] + u * UV[:, 2] + v * UV[:, 4]
        tvv = w0 * UV[:, 1] + u * UV[:, 3] + v * UV[:, 5]
        if self.o["mip"] is not None:
            cosv = (self.N[t_i] * d).sum(1).abs().clamp_min(0.3)
            fp = t * (1.0 / self.F) * self.dens[t_i] / cosv / self.SS
            lv = torch.where(fp > 1, torch.floor(torch.log2(fp.clamp_min(1e-30)) + self.o["mip"] + 0.5),
                             torch.zeros_like(fp)).long()
            lv = torch.minimum(lv.clamp_min(0), self.mnl[m] - 1)
        else:
            lv = torch.zeros_like(m)
        mw, mh = self.lw[m, lv], self.lh[m, lv]
        x2 = torch.floor(tu * mw).long() % mw     # torch % is floor-mod: matches the C fix-up
        y2 = torch.floor(tvv * mh).long() % mh
        px = self.atlas[self.loff[m, lv] + y2 * mw + x2]
        if self.o["texk"] != 1.0:
            mm = self.mmean[m]
            px = mm + (px - mm) * self.o["texk"]
        # light: fullbright 1, else cache (bilinear on the facing side)
        n = self.N[t_i]
        face = ((n * d).sum(1) > 0).long()
        ln = self.lcn[t_i]
        has = (ln > 0) & ~self.mfb[m]
        lnc = ln.clamp_min(1)
        fu, fv = u * lnc, v * lnc
        a = torch.minimum(fu.floor().long().clamp_min(0), lnc - 1)
        b = torch.minimum(fv.floor().long().clamp_min(0), lnc - 1)
        wu = (fu - a).clamp(0, 1); wv = (fv - b).clamp(0, 1)
        g0 = self.lco[t_i] + face * (lnc + 1) ** 2 * 2
        def at(bb, aa):
            i = g0 + (bb * (lnc + 1) + aa) * 2
            i = torch.where(has, i, torch.zeros_like(i))
            return self.lcd[i], self.lcd[i + 1]
        p00, p10, p01, p11 = at(b, a), at(b, a + 1), at(b + 1, a), at(b + 1, a + 1)
        A = (p00[0] * (1 - wu) + p10[0] * wu) * (1 - wv) + (p01[0] * (1 - wu) + p11[0] * wu) * wv
        Sn = (p00[1] * (1 - wu) + p10[1] * wu) * (1 - wv) + (p01[1] * (1 - wu) + p11[1] * wu) * wv
        A = A * self._camlight(t)
        if self.ps is not None and self.ps.get("on") and hh is not None:
            lit = (Sn > 0).nonzero()[:, 0]
            if len(lit):
                occ = self._ps_occ(o + d[lit] * t[lit, None], hh[sel][lit])
                K = self.ps["K"]
                Sn = Sn.clone()
                Sn[lit] = Sn[lit] * (1 - min(K, 1.0) * occ).clamp_min(0)
                if K > 1:                         # darker than shade: the ambient goes too
                    A = A.clone()
                    A[lit] = A[lit] * (1 - (K - 1) * occ).clamp_min(0)
        if geo is not None:
            geo[0][sel] = t
            geo[1][sel] = n
        L = A[:, None] * self.ambcol + (Sn * self.msun[m])[:, None] * self.suncol
        if self.o["headlight"]:
            hk, hr = self.o["headlight"][:2]
            nv = (n * d).sum(1).abs()
            sunf = (Sn / max(float(self.o["sun"][2]), 1e-6)).clamp(0, 1)
            L = L + (hk * nv * hr / (hr + t) * (1 - sunf))[:, None] * self.ambcol
        if self.fills:
            nf = torch.where(((n * d).sum(1) > 0)[:, None], -n, n)       # the face toward the eye
            for fd, fc in self.fills:
                L = L + (nf @ fd).clamp_min(0)[:, None] * fc
        L = torch.where(has[:, None], L, torch.ones_like(L))
        oo = self.o
        fogc = self._sky_img(d) if (oo["fogsky"] and self.skyimg is not None) else self.fogcol.expand(len(d), 3)
        d0, fmax = oo["fog"]
        f = (torch.log(1 + t / d0) / math.log(1 + fmax / d0)).clamp_max(1)
        x = px * L * oo["exposure"]
        if oo["grade"]:
            x = self._grade(x)
        if oo["tone"][1] >= 1:
            x = x.clamp_max(1)
        c = x + (fogc - x) * f[:, None]
        if oo["linfog"][2] > 0:
            l0, l1, lm = oo["linfog"]
            lf = ((t - l0) / (l1 - l0)).clamp(0, 1) * lm
            c = c + (self.lfcol - c) * lf[:, None]
        if oo["hfog"]:
            z0, z1, hk = oo["hfog"][:3]
            hz = o[2] + d[:, 2] * t
            hf = ((z0 - hz) / (z0 - z1)).clamp(0, 1) * hk
            c = c + (torch.tensor(oo["hfog"][3:6], device=self.dev) - c) * hf[:, None]
        sat = self.msat[m]
        y = 0.299 * c[:, 0] + 0.587 * c[:, 1] + 0.114 * c[:, 2]
        c = y[:, None] + (c - y[:, None]) * sat[:, None]
        out[sel] = torch.where((t >= fmax)[:, None], fogc, c)   # past the fog: fog only
        if self.o["mirror"] and not self._in_mirror:
            mm = self.mmirror[m]
            if mm.any():
                k = self.o["mirror"][1]
                ms = sel[mm]
                refl = self._mirror(o, d[mm], t[mm], t_i[mm], None if hh is None else hh[sel][mm])
                out[ms] = out[ms] * (1 - k) + refl * k
        if self.shaft is not None:
            tt = torch.full((len(out),), 1e9, device=self.dev)
            tt[sel] = t
            out += self._shafts(o, dall, tt)
        if self.anim_cols is not None and self._mks is not None:
            mk = torch.zeros(len(out), dtype=torch.uint8, device=self.dev)
            mk[sel] = self._anim_marks(o, d, t, m, px)
            self._mks.append(mk)
        return out

    def _shafts(self, o, d, t, steps=24, reach=1400.0):
        """Sunlight scattered toward the eye along each ray (to its hit or
        `reach`) where the shaft grid says the sun gets in."""
        g, lo, hi = self.shaft
        k = self.o["shaft"][7] if len(self.o["shaft"]) > 7 else 0.3
        if len(self.o["shaft"]) > 8 and self.o["shaft"][8] < 1:   # unblurred: march finer than the grid
            steps = max(steps, int(reach / (1.5 * self.o["shaft"][6])))
        te = t.clamp_max(reach)
        lo_t = torch.tensor(lo, device=self.dev); span = torch.tensor(hi, device=self.dev) - lo_t
        # samples at the same spacing on every ray (reach / steps): a ray that
        # ends at a near wall takes few (most do, indoors), a long one all
        n = (te * (steps / reach)).ceil().clamp(1, steps)
        acc = torch.zeros_like(te)
        for i in range(int(n.max().item())):
            m = (n > i).nonzero()[:, 0]
            tc = te[m] * ((i + 0.5) / n[m])
            q = (o + d[m] * tc[:, None] - lo_t) / span * 2 - 1      # grid_sample's -1..1, (x, y, z)
            acc[m] += torch.nn.functional.grid_sample(g, q[None, None, None], align_corners=True,
                                                      padding_mode="zeros")[0, 0, 0, 0]
        acc = acc / n * steps                                        # the mean, as `steps` samples give
        cosg = (d @ self.sund).clamp_min(0)
        a, b, pw = self.o["shaftphase"]
        phase = a + b * cosg ** pw                              # brighter looking toward the sun
        return (acc / steps * te / 1000.0 * k * phase)[:, None] * self.suncol

    def set_pitch(self, pitch):
        """Per-heading pitch in px (+ looks up), or None for level."""
        if pitch is None:
            self.pitch.zero_()
        else:
            p = torch.as_tensor(np.asarray(pitch, np.float32), device=self.dev).reshape(-1)
            self.pitch[:len(p)] = p

    @torch.no_grad()
    def node(self, x, y, z, pitch=None):
        """All headings of one node: (NH, H, W, 3) uint8 tensor on the device."""
        self.set_pitch(pitch)
        if self.sunsteps:
            self._sun_for(float(x))
        o = torch.tensor([x, y, z], dtype=torch.float32, device=self.dev)
        S, NH = self.SS, self.NH
        SW, SH = self.W * S, self.H * S
        tri = self._visible(o)
        if self.ps is not None:
            self._ps_node(o)
        idx = torch.arange(NH * SH * SW, device=self.dev)
        hh, rem = idx // (SH * SW), idx % (SH * SW)
        d = self._dirs(hh, rem // SW, rem % SW)
        c = torch.empty((len(idx), 3), device=self.dev)
        step = 1 << 21
        self._mks = [] if self.anim_cols is not None else None
        self._geo = [] if self.o["edge"] else None
        for a in range(0, len(idx), step):
            c[a:a + step] = self._shade(o, d[a:a + step], tri[a:a + step], hh[a:a + step])
        return self._finish(c, d, tri)


def stream_views(tracer, nodes):
    """Like meshbake.stream_views: yields (node id, heading, (H,W,3) uint8)."""
    for nd in nodes:
        k, x, y, z = nd[:4]
        imgs = tracer.node(x, y, z, nd[4] if len(nd) > 4 else None).cpu().numpy()
        for h in range(tracer.NH):
            yield k, h, imgs[h]
