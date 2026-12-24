"""Run the Wio Terminal player on this PC, against a pretend Wio.

    python wio_sim.py test   ROOM   check the picture, then walk under several hardware guesses
    python wio_sim.py record ROOM   the walk as an mp4, beside the Game Gear bake
    python wio_sim.py compare ROOM BEFORE   the walk with the depth warp, beside BEFORE without it
    python wio_sim.py route  ROOM [SPEED]   walk the whole route, as an mp4
    python wio_sim.py play   ROOM   a window you can walk in (arrows, A/D strafe)

ROOM is a folder with sd.bin and flash.bin (wio_bake.py, then wio_pack.py).
Speeds come from bus rates and estimated CPU cycles. Nothing here was timed on
a real Wio.
"""
import ctypes as C
import json
import os
import subprocess
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
UP, DOWN, LEFT, RIGHT, A, B = 1, 2, 4, 8, 16, 32
RAM = 192 * 1024


class Stats(C.Structure):
    _fields_ = [(n, C.c_uint32) for n in ("frames", "new_spots", "held", "tiles", "sd_bytes", "errors",
                                          "cyc_draw", "cyc_unpack")] + \
               [("x", C.c_int32), ("y", C.c_int32), ("z", C.c_int32), ("expo", C.c_uint32), ("yaw", C.c_uint16), ("shown_yaw", C.c_uint16),
                ("want_spot", C.c_int32), ("shown_spot", C.c_int32), ("slides", C.c_uint32), ("mixed", C.c_uint32)]


def build():
    out = os.path.join(tempfile.mkdtemp(prefix="wio_"), "wio.dll")
    subprocess.check_call(["gcc", "-shared", "-O2", "-std=c99", "-Wall", "-Wextra", "-DWIO_HOST", "-static-libgcc",
                           "-o", out, os.path.join(HERE, "wio_player.c"), os.path.join(HERE, "host_hal.c"), "-lm"])
    return out


DLL = None


class Wio:
    def __init__(self, room, lcd=50e6, sd=2e6, lat=1e-3, cpu=120e6, walk=120, turn=180, stall=(0, 0), sdimg=None):
        global DLL
        DLL = DLL or build()
        self.d = d = C.CDLL(DLL)
        self.J = J = json.load(open(os.path.join(room, "spots.json")))
        self.flash = np.fromfile(os.path.join(room, "flash.bin"), np.uint8)
        self.sd = np.memmap(os.path.join(room, "sd.bin"), np.uint8, "r") if sdimg is None else sdimg
        d.host_config.argtypes = [C.c_void_p, C.c_uint32] + [C.c_double] * 4 + [C.c_uint32, C.c_double]
        d.wio_init.argtypes = [C.c_void_p, C.c_float, C.c_float, C.c_uint16, C.c_float, C.c_float]
        for f in ("host_time", "host_lcd_busy", "host_sd_busy"):
            getattr(d, f).restype = C.c_double
        d.wio_expose.argtypes = [C.c_uint32]
        d.wio_tune.argtypes = [C.c_int, C.c_float, C.c_int]
        d.wio_look.argtypes = [C.c_int] + [C.c_float] * 3 + [C.c_uint16]
        d.wio_stats.restype = C.POINTER(Stats)
        d.host_fb.restype = C.POINTER(C.c_uint16)
        d.host_config(self.sd.ctypes.data, len(self.sd) // 512, cpu, lcd, sd, lat, stall[0], stall[1])
        x, y, yaw = J["start"]
        self.rc = d.wio_init(self.flash.ctypes.data, x - J["x0"], y - J["y0"], int(yaw / 360 * 65536), walk, turn)
        self.st = d.wio_stats().contents
        d.wio_slide.argtypes = [C.c_int]
        d.wio_ease.argtypes = [C.c_float] * 4
        if os.environ.get("WIO_SLIDE"):
            d.wio_slide(int(os.environ["WIO_SLIDE"]))
        self.t0 = d.host_time()

    @property
    def fb(self):
        """What the panel shows now, slid as it is."""
        return np.ctypeslib.as_array(self.d.host_fb(), (240, 320))

    def every_scan(self, f):
        """Call f at each of the panel's scans, 100 a second, also halfway through a picture."""
        self.eye = C.CFUNCTYPE(None)(f)         # kept, or it is freed
        self.d.host_eye(self.eye)

    @property
    def t(self):
        return self.d.host_time() - self.t0

    def look(self, x, y, yaw, spot=None, z=None, expo=256):
        """The picture from world place x, y. spot: which panorama; default the nearest.
        z: eye height; default that spot's. expo: how bright, 256 = as baked."""
        self.d.wio_expose(int(expo))
        J = self.J
        x, y = x - J["x0"], y - J["y0"]
        if spot is None:
            n = int(np.frombuffer(self.flash, "<u2", 1, 8)[0])
            g = np.frombuffer(self.flash, "<u2", J["nx"] * J["ny"], 1040 + n * 26).reshape(J["ny"], J["nx"])
            spot = int(g[int(y / J["spacing"] + 0.5), int(x / J["spacing"] + 0.5)])
        assert self.d.wio_look(spot, x, y, J["spots"][spot][2] if z is None else z, int(yaw)) == 0 and self.d.host_bad() == 0
        return self.rgb()

    def frame(self, buttons):
        self.d.host_buttons(buttons)
        self.d.wio_frame()

    def rgb(self):
        v = self.fb
        return np.stack([(v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31], -1).astype(np.uint8)


# a little tour: seconds, buttons
TOUR = [(0.5, 0), (1.0, UP), (0.6, LEFT), (0.8, UP), (1.2, RIGHT), (0.7, UP), (1.2, UP | LEFT),
        (0.8, B), (1.2, RIGHT), (0.8, DOWN), (0.8, UP | RIGHT), (0.6, 0)]


def tour(w, each=None, plan=TOUR):
    end = 0
    for dt, b in plan:
        end += dt
        while w.t < end:
            w.frame(b)
            if each:
                each(w, b)


def expected(w, P):
    """The view worked out separately in numpy from the baked panorama, unpalettised."""
    R = 1024 / (2 * np.pi)
    a = np.arctan((np.arange(320) + 0.5 - 160) / R)
    c = ((w.st.shown_yaw + np.floor(a * 65536 / (2 * np.pi) + 0.5)).astype(int) % 65536) // 64
    r = np.clip(120 + (np.arange(240)[:, None] + 0.5 - 120) * np.cos(a), 0, 239.99).astype(int)
    return P[r, c[None]]


def psnr(a, b):
    return 10 * np.log10(255 ** 2 / np.mean((a.astype(float) - b) ** 2))


def pictures(room):
    """On a spot: the picture against its panorama. Between spots: against a
    panorama baked at that very place (truth.npz), with and without the warp."""
    w = Wio(room)
    J, src = w.J, w.J.get("room", room)
    P, full = np.load(os.path.join(src, "pano.npy"), mmap_mode="r"), json.load(open(os.path.join(src, "spots.json")))["spots"]
    where = {tuple(s): k for k, s in enumerate(full)}
    rng = np.random.default_rng(0)
    on = []
    for k in rng.integers(0, len(J["spots"]), 40):
        s = J["spots"][k]
        on.append(psnr(w.look(s[0], s[1], rng.integers(65536), int(k)), expected(w, P[where[tuple(s)]])))
    print("on a spot: 40 pictures, %.1f dB mean, %.1f worst" % (np.mean(on), min(on)))
    assert min(on) > 34
    T = np.load(os.path.join(src, "truth.npz"))
    at, pano, r = T["at"], T["pano"], []
    for k in range(len(at)):
        for yaw in rng.integers(0, 65536, 3):
            row = []
            for warp in (0, 1):
                w.d.wio_warp(warp)
                got = w.look(at[k][0], at[k][1], yaw, z=at[k][2])
                row.append(psnr(got, expected(w, pano[k])))
            r.append(row)
    r = np.array(r)
    print("between spots: %d pictures against the true view: %.1f dB unwarped, %.1f warped; worst twentieth %.1f and %.1f"
          % (len(r), *r.mean(0), *np.percentile(r, 5, axis=0)))
    assert r[:, 1].mean() > r[:, 0].mean() + 3
    # steps: a spot's own panorama is the true view for its neighbour one step up or down
    if len(J["spots"]) != len(full):
        return
    g, z = np.array(J["grid"]), np.array(J["spots"])[:, 2]
    a = np.concatenate([np.stack([g[:, :-1], g[:, 1:]], -1).reshape(-1, 2), np.stack([g[:-1], g[1:]], -1).reshape(-1, 2)])
    a = a[(a >= 0).all(1)]
    a = a[z[a[:, 0]] != z[a[:, 1]]]
    if not len(a):
        return
    r = []
    for k in rng.integers(0, len(a), 150):
        i, j = a[k] if k % 2 else a[k][::-1]
        x, y, h = J["spots"][j]
        yaw, row = rng.integers(65536), []
        for warp, eye in ((0, h), (1, z[i]), (1, h)):
            w.d.wio_warp(warp)
            row.append(psnr(w.look(x, y, yaw, int(i), eye), expected(w, P[j])))
        r.append(row)
    r = np.array(r).mean(0)
    print("one step up or down, 12 units on, %d pictures: %.1f dB unwarped, %.1f warped but for height, %.1f warped" % (150, *r))
    assert r[2] > r[1] + 1


CASES = {
    "expected: LCD 50 MHz (the chip's rated limit), card 2 MB/s": {},
    "LCD 60 MHz, as LovyanGFX runs it": dict(lcd=60e6),
    "LCD 24 MHz, as Zephyr runs it": dict(lcd=24e6),
    "LCD 10 MHz, the panel's own datasheet": dict(lcd=10e6),
    "slow card: 1 MB/s, 2 ms a jump": dict(sd=1e6, lat=2e-3),
    "card hiccups: 1 read in 100 takes +60 ms": dict(stall=(100, 0.06)),
    "Doom's own walking speed (291 units/s)": dict(walk=291),
    "everything slow at once": dict(lcd=24e6, sd=1e6, lat=2e-3, walk=291),
}


def measure(room, kw):
    w = Wio(room, **kw)
    assert w.rc == 0, w.rc
    ticks, moving, held, last = [], [0.0], [0.0], [w.t, w.st.frames, 0]
    off = []

    def each(w, b):
        if w.st.frames != last[1]:
            ticks.append(w.t - last[0])
        if b & (UP | DOWN | A | B):
            moving[0] += w.t - last[0]
        if w.st.held != last[2]:
            held[0] += w.t - last[0]
        sx, sy, _ = w.J["spots"][w.st.shown_spot]     # how far you are from where the picture was baked
        off.append((np.hypot(w.J["x0"] + w.st.x / 65536 - sx, w.J["y0"] + w.st.y / 65536 - sy), w.t - last[0]))
        last[:] = [w.t, w.st.frames, w.st.held]
    tour(w, each)
    s, t = w.st, w.t
    assert w.d.host_bad() == 0 and s.errors == 0
    ms = np.array(ticks) * 1000
    # frames are only drawn when something changed, so rate = 1 / frame time
    return {"fps while drawing": 1000 / ms.mean(), "slowest frame ms": ms.max(),
            "new spots/s walking": s.new_spots / moving[0], "turn waits ms in all": 1000 * held[0],
            "spot to player, units": float(np.average([u for u, _ in off], weights=[t for _, t in off])), "worst": max(off)[0], "card KB/s": s.sd_bytes / t / 1000,
            "card busy %": 100 * w.d.host_sd_busy() / w.d.host_time(),
            "LCD busy %": 100 * w.d.host_lcd_busy() / w.d.host_time(),
            "CPU est. %": 100 * (s.cyc_draw + s.cyc_unpack) / 120e6 / t}


def test(room):
    w = Wio(room)
    n = w.d.wio_ram_bytes()
    print("RAM: player %.1f KiB of 192, %.1f KiB left for stack, sound, monsters" % (n / 1024, (RAM - n) / 1024))
    assert n < RAM - 12 * 1024
    pictures(room)
    # a rotten card: garbage must be counted, not crash or overrun
    rot = np.array(w.sd)
    rng = np.random.default_rng(0)
    rot[rng.integers(0, len(rot), len(rot) // 400)] ^= 0xFF
    w = Wio(room, sdimg=rot)
    print("corrupted card: init returned %d, %d bad tiles caught, no crash" % (w.rc, w.st.errors))
    if w.rc == 0:
        tour(w)
    rows = {k: measure(room, kw) for k, kw in CASES.items()}
    for k, r in rows.items():
        print("\n" + k)
        print("   " + "  ".join("%s %.*f" % (a, 0 if float(b).is_integer() else 1, b) for a, b in r.items()))
    json.dump(rows, open(os.path.join(room, "results.json"), "w"), indent=1)


class GameGear:
    """The existing Game Gear bake's picture for the same place (its tiles, not its timing)."""

    def __init__(self, bake="G:/Git/FEAR-Z80-Tactician-npc/build/meshbake/route12_rtx_shadow2"):
        j = lambda f: os.path.join(bake, f)
        self.nodes = np.loadtxt(j("nodes.txt"))[:, 1:3]
        self.pal = np.array(json.load(open(j("palettes.json")))["rgb15"], np.uint8)
        self.vocab = np.load(j("vocab.npy"))
        self.L = np.load(j("layouts.npy"), mmap_mode="r"), np.load(j("layouts_b.npy"), mmap_mode="r")

    def view(self, x, y, yaw, phase):
        n = int(np.argmin(((self.nodes - [x, y]) ** 2).sum(1)))
        h = int(round(yaw / 65536 * 64)) % 64
        ws = self.L[phase][n * 64 + h].astype(int)
        t = self.pal[(ws >> 11 & 1)[:, None], self.vocab[ws & 511][:, 1:]].reshape(360, 8, 8, 3)
        fx, fy = ws >> 9 & 1 == 1, ws >> 10 & 1 == 1
        t[fx] = t[fx][:, :, ::-1]
        t[fy] = t[fy][:, ::-1]
        return (t.reshape(18, 20, 8, 8, 3).transpose(0, 2, 1, 3, 4).reshape(144, 160, 3) * 17).astype(np.uint8)


def record(room, fps=60):
    from PIL import Image, ImageDraw, ImageFont
    w, gg = Wio(room), GameGear()
    font = ImageFont.truetype("arial.ttf", 26)
    out = os.path.join(room, "wio_vs_gamegear.mp4")
    W, H = 1760, 776
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                           "%dx%d" % (W, H), "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "17",
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart", out], stdin=subprocess.PIPE)
    base = Image.new("RGB", (W, H), (18, 18, 20))
    d = ImageDraw.Draw(base)
    d.text((12, 12), "Game Gear bake: 160 x 144, 8 x 8 tiles (its pictures, not its speed)", font=font, fill="white")
    d.text((812, 12), "Simulated Wio Terminal: 320 x 240, speed estimated from the wires", font=font, fill="white")
    base = np.array(base)
    k = [0]
    stills = {}

    def each(w, b):
        if w.t * fps < k[0]:
            return
        J = w.J
        at = J["x0"] + w.st.x / 65536, J["y0"] + w.st.y / 65536, w.st.yaw
        # the Game Gear flickers between two pictures; the eye sees about their average
        g = ((gg.view(*at, 0).astype(np.uint16) + gg.view(*at, 1)) // 2).astype(np.uint8)
        im = base.copy()
        im[56:776, 0:800] = g.repeat(5, 0).repeat(5, 1)
        im[56:776, 800:1760] = w.rgb().repeat(3, 0).repeat(3, 1)
        while k[0] <= w.t * fps:
            ff.stdin.write(im.tobytes())
            if k[0] in (30, 250, 420, 560):
                stills[k[0]] = im
            k[0] += 1
    tour(w, each)
    ff.stdin.close()
    assert ff.wait() == 0
    for n, im in stills.items():
        Image.fromarray(im).save(os.path.join(room, "still_%03d.png" % n))
    print(out, "%d video frames, %d pictures drawn" % (k[0], w.st.frames))


def compare(room, before, fps=60):
    """The walk as an mp4: right, ROOM with the depth warp. Left, the same places
    and moments from BEFORE without it, jumping from spot to spot."""
    from PIL import Image, ImageDraw, ImageFont
    w, poses, pics = Wio(room), [], []

    def each(w, b):
        while len(poses) <= w.t * fps:
            poses.append((w.J["x0"] + w.st.x / 65536, w.J["y0"] + w.st.y / 65536, w.st.shown_yaw, w.st.z / 65536))
            pics.append(w.rgb())
    tour(w, each)
    old = Wio(before)
    old.d.wio_warp(0)
    font = ImageFont.truetype("arial.ttf", 26)
    W, H = 1928, 776
    base = Image.new("RGB", (W, H), (18, 18, 20))
    d = ImageDraw.Draw(base)
    for x, r, t in ((12, old, "Before: a picture every %g units, no warp"), (980, w, "Now: a picture every %g units, warped by depth")):
        c = np.array(r.J["spots"])[:, 0]
        d.text((x, 12), t % np.diff(np.unique(c)).min(), font=font, fill="white")
    base = np.array(base)
    out = os.path.join(room, "depth_warp.mp4")
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                           "%dx%d" % (W, H), "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "18",
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart", out], stdin=subprocess.PIPE)
    for k, ((x, y, yaw, z), im) in enumerate(zip(poses, pics)):
        f = base.copy()
        f[56:776, 0:960] = old.look(x, y, yaw).repeat(3, 0).repeat(3, 1)
        f[56:776, 968:1928] = im.repeat(3, 0).repeat(3, 1)
        ff.stdin.write(f.tobytes())
        if k in (100, 330, 500):
            Image.fromarray(f).save(os.path.join(room, "warp_%03d.png" % k))
    ff.stdin.close()
    assert ff.wait() == 0
    print(out, len(poses), "video frames")


def path(J, goal):
    """The shortest walk over the grid from the start to world place goal, keeping off walls."""
    import heapq
    from scipy.ndimage import distance_transform_edt
    g = np.array(J["grid"]) >= 0
    clear = distance_transform_edt(np.pad(g, 1))[1:-1, 1:-1]
    cell = lambda x, y: (int((y - J["y0"]) / J["spacing"] + 0.5), int((x - J["x0"]) / J["spacing"] + 0.5))
    a, b = cell(*J["start"][:2]), cell(*goal)
    cost, back, q = {a: 0}, {}, [(0, a)]
    while q:
        c, n = heapq.heappop(q)
        if n == b:
            break
        if c > cost[n]:
            continue
        for dj, di in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            m = n[0] + dj, n[1] + di
            if not (0 <= m[0] < g.shape[0] and 0 <= m[1] < g.shape[1] and g[m] and g[n[0], m[1]] and g[m[0], n[1]]):
                continue
            k = c + np.hypot(dj, di) * (1 + 3 / clear[m] ** 2)
            if k < cost.get(m, 1e9):
                cost[m], back[m] = k, n
                heapq.heappush(q, (k, m))
    out = [b]
    while out[-1] != a:
        out.append(back[out[-1]])
    return np.array(out[::-1])[:, ::-1] * J["spacing"]


def route(room, walk=200, fps=60):
    """Walk the whole route by pressing buttons, as an mp4."""
    from PIL import Image
    w = Wio(room, walk=float(walk))
    J = w.J
    c = np.array(J["spots"])[:, :2]
    P = path(J, c[np.argmin(c[:, 0])])          # the far end: the route runs west
    out = os.path.join(room, "route.mp4")
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "320x240",
                           "-r", str(fps), "-i", "-", "-vf", "scale=1280:960:flags=neighbor", "-c:v", "libx264", "-crf", "19",
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart", out], stdin=subprocess.PIPE)
    at, n, held, last, shots, zs = 0, 0, 0.0, (0.0, 0), [], []
    while at < len(P) - 2:
        x, y = w.st.x / 65536, w.st.y / 65536
        d = np.hypot(*(P[at:at + 30] - [x, y]).T)
        at += int(np.argmin(d))
        t = P[min(at + 6, len(P) - 1)]
        turn = (np.degrees(np.arctan2(-(t[1] - y), t[0] - x)) - w.st.yaw / 65536 * 360 + 180) % 360 - 180
        w.frame((UP if abs(turn) < 40 else 0) | (RIGHT if turn > 5 else LEFT if turn < -5 else 0))
        if w.st.held != last[1]:
            held += w.t - last[0]
        last = w.t, w.st.held
        zs.append(w.st.z / 65536)
        while n <= w.t * fps:
            im = w.rgb()
            ff.stdin.write(im.tobytes())
            if n % 100 == 99:
                shots.append(im)
            n += 1
        assert w.t < 200, "stuck at %g %g" % (x + J["x0"], y + J["y0"])
    ff.stdin.close()
    assert ff.wait() == 0 and w.st.errors == 0 and w.d.host_bad() == 0
    shots = shots[:len(shots) // 4 * 4]
    Image.fromarray(np.vstack([np.hstack(shots[i:i + 4]) for i in range(0, len(shots), 4)])).save(os.path.join(room, "route.png"))
    print("%s: %.0f s, %.0f units, eye height %.0f to %.0f, %.1f fps, %d spots, %.0f ms waiting in turns"
          % (out, w.t, np.hypot(*np.diff(P, axis=0).T).sum(), min(zs), max(zs), w.st.frames / w.t, w.st.new_spots, held * 1000))


def play(room):
    import pygame as pg
    pg.init()
    scr = pg.display.set_mode((960, 760))
    pg.display.set_caption("Pretend Wio Terminal: arrows walk and turn, A/D strafe, Shift sprints, Caps Lock slow walk, Esc quits.  Light: [ ] darks, - = brightness, E eyes, R reset.  H scroll, T turning")
    font = pg.font.SysFont("arial", 17)
    w, t0 = Wio(room, lcd=25e6, sd=2.1e6, lat=0.8e-3, walk=200), time.perf_counter()
    keys = {pg.K_UP: UP, pg.K_w: UP, pg.K_DOWN: DOWN, pg.K_s: DOWN, pg.K_LEFT: LEFT, pg.K_RIGHT: RIGHT,
            pg.K_a: A, pg.K_d: B, pg.K_LSHIFT: 64, pg.K_RSHIFT: 64}
    limit = float(os.environ.get("WIO_PLAY_SECONDS", 0))
    fps, mark, n0, shown, over = 0, 0, 0, 0, False
    dark, bright, eyes, slide, soft = 0, 1.0, 1, 1, 0

    def look():
        """At every scan of the panel, 100 a second, also halfway through a picture as on the real panel: keys in, screen out."""
        nonlocal t0, fps, mark, n0, shown, over, dark, bright, eyes, slide, soft
        if w.t - shown < 0.0095:
            return
        for e in pg.event.get():
            if e.type == pg.QUIT or e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE:
                over = True
            if e.type == pg.KEYDOWN:
                was = dark, bright, eyes
                dark += {pg.K_LEFTBRACKET: 2, pg.K_RIGHTBRACKET: -2}.get(e.key, 0)
                bright *= {pg.K_EQUALS: 1.1, pg.K_MINUS: 1 / 1.1}.get(e.key, 1)
                eyes ^= e.key == pg.K_e
                if e.key == pg.K_t:
                    soft = (soft + 1) % 4
                    slide = int(soft == 0)
                    calls.append((w.d.wio_slide, slide))
                    w.d.wio_ease(*((180, 0, 0, 0), (150, 0, 35, 0), (180, 0, 0, 0.12), (180, 0, 0, 0))[soft])
                if e.key == pg.K_h:
                    slide ^= 1
                    calls.append((w.d.wio_slide, slide))
                if e.key == pg.K_r:
                    dark, bright, eyes = 0, 1.0, 1
                dark, bright = min(max(dark, -64), 64), min(max(bright, 0.25), 4)
                if was != (dark, bright, eyes):
                    calls.append((w.d.wio_tune, dark, bright, eyes))
        p = pg.key.get_pressed()
        slow = int(bool(pg.key.get_mods() & pg.KMOD_CAPS))
        w.d.wio_slow(slow)
        w.d.host_buttons(sum({v for q, v in keys.items() if p[q]}))
        if w.t - mark > 0.5:
            fps, mark, n0 = (w.st.frames - n0) / (w.t - mark), w.t, w.st.frames
        scr.blit(pg.transform.scale(pg.surfarray.make_surface(w.rgb().swapaxes(0, 1)), (960, 720)), (0, 0))
        scr.fill((18, 18, 20), (0, 720, 960, 40))
        scr.blit(font.render("%2.0f pictures/s   Caps slow walk %s   H scroll %s   T turn: %s   [ ] darks %+d   - = brightness %.2f   E eyes %s   R reset"
                             % (fps, "on" if slow else "off", "on" if slide else "off", ("smooth scroll", "light glide", "tap + snap", "snap")[soft], -dark, bright, "x%.1f" % (w.st.expo / 256) if eyes else "off"), True, (230, 230, 230)), (12, 728))
        shown = w.t
        ahead = w.t - (time.perf_counter() - t0)
        if ahead > 0:
            time.sleep(ahead)
        elif ahead < -0.25:                      # the window was dragged: don't race to catch up
            t0 -= ahead
        pg.display.flip()

    calls = []                                   # not halfway through a picture
    w.every_scan(look)
    while not over and not (limit and w.t > limit):
        w.d.wio_frame()
        look()
        while calls:
            f, *a = calls.pop(0)
            f(*a)


if __name__ == "__main__":
    {"test": test, "record": record, "compare": compare, "route": route, "play": play}[sys.argv[1]](*sys.argv[2:])
