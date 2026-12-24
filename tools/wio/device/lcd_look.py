"""What the Wio's screen would look like beside a normal monitor.

    python lcd_look.py ROOM [25|50]     after full_sim.py ROOM walk; leaves ROOM/full/look*.mp4 and look*.png

Seeed's own panel (LCM-RY24009A0-00 on the schematic) has no public datasheet. The
numbers are the Displaytech DT024CTFT's: also 2.4 inch, ILI9341, 0.153 mm pixels, TN.
From the simulation: when each strip reached the display's memory. From our own
ILI9341 settings: 100 Hz refresh (B1 = 00 13), scanned against the way we draw.

Guesses: gamma 2.2; the 20 ms response split 7 to darken, 13 to brighten, and the same
for part steps. Left out: viewing angle, uneven backlight, reflections. The viewing
monitor is taken to be sRGB and as bright as the panel. The backlight is a steady
pin, so it does not flicker.
"""
import json
import os
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import m4_sim  # noqa: E402

RED, GREEN, BLUE, WHITE = (.581, .320), (.344, .581), (.147, .095), (.278, .279)
CONTRAST, DARKEN_MS, BRIGHTEN_MS = 350, 7, 13      # 10 to 90%
REFRESH, STEP, FPS = 100, 480, 60                   # panel Hz, sums a second, video
SRGB = (.64, .33), (.30, .60), (.15, .06), (.3127, .3290)


def matrix(r, g, b, w):
    """Linear light of the three colours to XYZ, white at Y = 1."""
    xyz = lambda c: np.array([c[0] / c[1], 1, (1 - c[0] - c[1]) / c[1]])
    m = np.stack([xyz(r), xyz(g), xyz(b)], 1)
    return m * np.linalg.solve(m, xyz(w))


M = np.linalg.solve(matrix(*SRGB), matrix(RED, GREEN, BLUE, WHITE))
WHITE_ON_MONITOR = M.sum(1)
BESIDE = (M / WHITE_ON_MONITOR.max()).astype(np.float32)           # bluish white, as next to a monitor
ALONE = (M / WHITE_ON_MONITOR[:, None]).astype(np.float32)         # eyes used to its white


def encode(v):
    v = np.clip(v, 0, 1)
    return (np.where(v < .0031308, 12.92 * v, 1.055 * v ** (1 / 2.4) - .055) * 255 + .5).astype(np.uint8)


TABLE = encode(np.linspace(0, 1, 4096))


def shown(light, m=BESIDE):
    """The panel's three transmissions, 0 to 1, as monitor pixels."""
    leak = 1 / CONTRAST
    return TABLE[(np.clip((leak + (1 - leak) * light) @ m.T, 0, 1) * 4095 + .5).astype(np.int32)]


def rgb(v):
    return np.stack([(v >> 11) / 31, (v >> 5 & 63) / 63, (v & 31) / 31], -1).astype(np.float32)


def load(room, mhz):
    d = os.path.join(room, "full", "walk%d" % mhz)
    fr, e = m4_sim.read(d)
    s = np.fromfile(os.path.join(d, "strips.bin"), "<u4").reshape(-1, 2).astype(int)
    pics = [f["screen"] for f in fr]
    n = min(len(pics), len(s) // 40)
    s = s[:n * 40]
    assert (s[:, 1].reshape(n, 40) == np.arange(40) * 8).all()
    return pics[:n], (s[:, 0].reshape(n, 40) - s[0, 0]) / 1e6      # when each strip was in the display's memory


def panel(pics, when, t0, t1):
    """The screen's light every 1/STEP s, and the picture last finished then."""
    k = int(np.searchsorted(when[:, -1], t0 - .3))
    levels = lambda i: rgb(pics[i]) ** 2.2
    k = max(k, 1)
    ram, new = levels(k - 1).copy(), levels(k)
    goal = ram.copy()
    light = ram.copy()
    strip = 0
    done = k - 1
    down, up = (1 - np.exp(-2.197 / (STEP * ms / 1000)) for ms in (DARKEN_MS, BRIGHTEN_MS))
    n0 = int(when[k - 1, -1] * STEP)
    line = 0.0
    for n in range(n0, int(t1 * STEP)):
        t = n / STEP
        while k < len(pics) and when[k, strip] <= t:
            ram[:, strip * 8:strip * 8 + 8] = new[:, strip * 8:strip * 8 + 8]
            strip += 1
            if strip == 40:
                strip, done, k = 0, k, k + 1
                if k < len(pics):
                    new = levels(k)
        # the panel takes over the lines it scans in this step, right to left
        a, line = line, line + 320 * REFRESH / STEP
        for lo, hi in ((a, min(line, 320)), (0, line - 320)):
            if hi > lo:
                goal[:, 320 - int(np.ceil(hi)):320 - int(lo)] = ram[:, 320 - int(np.ceil(hi)):320 - int(lo)]
        line %= 320
        gap = goal - light
        light += gap * np.where(gap < 0, np.float32(down), np.float32(up))
        if t >= t0:
            yield t, light, done


def font(size):
    try:
        return ImageFont.truetype("arial.ttf", size)
    except OSError:
        return ImageFont.load_default()


def label(size, items, at=20):
    im = Image.new("RGB", size, (24, 24, 24))
    d = ImageDraw.Draw(im)
    for x, y, s in items:
        d.text((x, y), s, (235, 235, 235), font(at))
    return np.array(im)


def video(name, W, H, fps):
    return subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (W, H), "-r", str(fps),
                             "-i", "-", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", name],
                            stdin=subprocess.PIPE)


def film(room, mhz, t0, t1, name, every, head):
    pics, when = load(room, mhz)
    t1 = min(t1, when[-1, -1])
    page = label((1296, 528), [(8, 10, head[0]), (656, 10, head[1])])
    ff = video(os.path.join(room, "full", name), 1296, 528, FPS)
    total, count = 0, 0
    big = lambda a: a.repeat(2, 0).repeat(2, 1)
    last, left = -1, None
    for _, light, done in panel(pics, when, t0, t1):
        total, count = total + light, count + 1
        if count == every:
            if done != last:
                last, left = done, big((rgb(pics[done]) * 255 + .5).astype(np.uint8))
            page[44:524, 4:644], page[44:524, 652:1292] = left, big(shown(total / every))
            ff.stdin.write(page.tobytes())
            total, count = 0, 0
    ff.stdin.close()
    assert ff.wait() == 0


def stills(room, mhz, t):
    pics, when = load(room, mhz)
    k = int(np.searchsorted(when[:, -1], t))
    still = rgb(pics[k])
    light = still ** 2.2
    a = (still * 255 + .5).astype(np.uint8)
    for _, moving, done in panel(pics, when, t, t + .0021):
        pass
    big = lambda v, n: v.repeat(n, 0).repeat(n, 1)
    page = label((1296, 1052), [(8, 10, "Your monitor"), (656, 10, "Wio's screen beside your monitor"),
                                (8, 534, "Wio's screen once your eyes adjust"), (656, 534, "Wio's screen caught mid-walk")])
    for (y, x), v in (((44, 4), a), ((44, 652), shown(light)), ((568, 4), shown(light, ALONE)), ((568, 652), shown(moving))):
        page[y:y + 480, x:x + 640] = big(v, 2)
    Image.fromarray(page).save(os.path.join(room, "full", "look.png"))
    # close up: a pixel's three colours are stacked in our landscape view, its lines run along the short side
    n, w, h = 20, 32, 24
    y0, x0 = 78, 82
    part = light[y0:y0 + h, x0:x0 + w]
    fine = np.zeros((h * n, w * n, 3), np.float32)
    leak = 1 / CONTRAST
    for c in range(3):
        cell = np.zeros((n, n), np.float32)
        cell[1 + c * 6 + c // 2:6 + c * 6 + c // 2, 1:n - 1] = 1
        fine += np.kron(leak + (1 - leak) * part[:, :, c], cell)[:, :, None] * BESIDE[:, c]
    page = label((1296, 528), [(8, 10, "32 x 24 pixels on your monitor"), (656, 10, "The same on the Wio's screen, through a loupe")])
    page[44:524, 4:644] = big(a[y0:y0 + h, x0:x0 + w], n)
    page[44:524, 652:1292] = encode(fine * 2.5)
    Image.fromarray(page).save(os.path.join(room, "full", "look_close.png"))


def main():
    room, mhz = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 25
    part = sys.argv[3] if len(sys.argv) > 3 else "all"
    # known answers: white, black and the response time
    assert np.allclose(BESIDE.sum(1).max(), 1) and np.allclose(ALONE.sum(1), 1)
    print("the panel's white on an sRGB monitor:", encode(BESIDE.sum(1)), " its red, green, blue:", *(encode(BESIDE[:, c]) for c in range(3)),
          " black:", shown(np.zeros((1, 3)))[0])
    if part in ("all", "film"):
        film(room, mhz, 0, 1e9, "look%d.mp4" % mhz, STEP // FPS, ("Your monitor", "Wio's screen, simulated, display clock %d MHz" % mhz))
    if part in ("all", "slow"):
        t = float(sys.argv[4]) if len(sys.argv) > 4 else 6
        film(room, mhz, t, t + 1.5, "look%d_slow.mp4" % mhz, 1, ("Your monitor, 8x slower", "Wio's screen, simulated, 8x slower, %d MHz" % mhz))
    if part in ("all", "still"):
        stills(room, mhz, float(sys.argv[4]) if len(sys.argv) > 4 else 6)


if __name__ == "__main__":
    main()
