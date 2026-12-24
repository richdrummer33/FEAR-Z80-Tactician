"""A window on the extraction: the board, the slice being solved, its field, where the return
current goes, the parts on the line and the edge at the display.

    python window.py DIR            DIR as gerber_nets.py leaves it
    python window.py DIR --shot P   run to the end without a window, save pictures P*.png

Every number shown is solved while you watch, slice by slice; nothing is read from a file but the copper.
"""
import math
import os
import sys
import time

if "--shot" in sys.argv:
    os.environ["SDL_VIDEODRIVER"] = "dummy"
import cv2
import numpy as np
import pygame as pg
from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

import display_lines as dl
from clock_edge import run
from section import E0
import ibis

W, H = 1600, 900
BG, PANEL, INK, DIM, RULE = (18, 19, 22), (27, 29, 33), (232, 232, 228), (150, 152, 156), (62, 65, 71)
NET = {388: (255, 214, 60), 411: (255, 214, 60), 384: (70, 170, 255), 408: (70, 170, 255), 386: (214, 124, 208),
       385: (124, 220, 124), 383: (255, 130, 130)}
NAME = {"SCK": "clock", "MOSI": "data", "DC": "data/command", "CS": "select", "MISO": "data back"}
LAYER = [("GTL", (120, 62, 56), "1 top"), ("GL2", (58, 84, 62), "2 ground"), ("GL3", (92, 96, 112), "3 the lines"), ("GBL", (54, 74, 116), "4 bottom")]
STACK = {"low C": "thick", "middle": "middle", "high C": "thin"}
SHADE = {"low C": (110, 200, 190), "middle": (240, 240, 235), "high C": (240, 150, 90)}
PARTS = {"SCK": (388, 411), "MOSI": (384, 408)}          # traced nets: processor to resistor, resistor to display
# pin models by IBIS curve (ibis.py), if DIR/ibis has the files; else, and last, plain resistors from the rise times
DRIVE = [("strong, 10 ns limit", 150), ("weak, 40 ns limit", 600)]
BOARD, CUT, ALONG, EDGE, LIST = pg.Rect(12, 44, 730, 560), pg.Rect(754, 44, 834, 372), pg.Rect(754, 426, 410, 234), \
    pg.Rect(1174, 426, 414, 234), pg.Rect(12, 614, 730, 274)
TABLE = pg.Rect(754, 670, 834, 218)


class App:
    def __init__(self, d):
        dl.init(d)
        if os.path.exists(d + "/ibis"):
            DRIVE[:0] = list(ibis.pins(d).items())
        self.tree = {e: STRtree(dl.L[e][0]) for e in dl.L}
        pg.init()
        self.scr = pg.display.set_mode((W, H), pg.RESIZABLE | pg.SCALED)
        pg.display.set_caption("Wio Terminal display lines: static extraction")
        self.f = {k: pg.font.SysFont("arial", k, bold=b) for k, b in ((13, 0), (15, 0), (17, 1), (20, 1))}
        self.net, self.stack, self.drive, self.mhz = "SCK", "middle", 0, 50
        self.on = {"GTL": False, "GL2": False, "GL3": True, "GBL": True}
        self.scale, self.mid = 21.0, (45.2, 29.6)
        self.pic = None
        self.res = {}
        self.at = None                  # slice on show: (key, k)
        self.auto, self.last, self.drag = True, 0, None
        self.waves = {}
        self.queue = [(n, s, k) for n in dl.PATH for s in STACK for k in range(self.count(n))]
        self.show(*self.queue[0])

    def count(self, n):
        return int(LineString(dl.PATH[n][1]).length / .5)

    def where(self, n, k):
        l = LineString(dl.PATH[n][1])
        return (k + .5) * l.length / self.count(n)

    def show(self, n, s, k):
        """Solve one slice and keep its numbers."""
        t = time.perf_counter()
        self.net, self.stack, self.k = n, s, k
        self.pose, (xs, ys, cond, (q, V, _), (a, _, qa)) = dl.job((n, self.where(n, k), s), True)
        self.sol = xs, ys, cond, V, qa
        back = {i: -v / a[1] for i, v in a.items() if i != 1}
        c = {i: -v * E0 for i, v in q.items() if 10 <= i < 20}
        self.res.setdefault((n, s), {})[k] = (q[1] * E0, 8.854e-12 * 4e-7 * math.pi / (a[1] * E0), back, c)
        self.waves.clear()
        self.ms = (time.perf_counter() - t) * 1000
        self.cutpic = None

    def wave(self, pin, line):
        if not isinstance(pin, ibis.Pin):
            return run(pin, *line, self.mhz, 10, wave=True)
        return *ibis.drive(pin, self.mhz, *line), ibis.rise(pin, *line)

    def total(self, n, s):
        """pF, nH, ohm of the whole line, once every slice is in."""
        r = self.res.get((n, s), {})
        if len(r) < self.count(n):
            return None
        ln = LineString(dl.PATH[n][1]).length * 1e-3
        _, _, t, _, etch = dl.STACK[s]
        v = list(r.values())
        return np.mean([x[0] for x in v]) * ln * 1e12, np.mean([x[1] for x in v]) * ln * 1e9, \
            1.72e-8 * ln / ((.089 + etch) * 1e-3 * t * 1e-3)

    # -------------------------------------------------------------- drawing

    def text(self, s, x, y, c=INK, size=15, right=False):
        i = self.f[size].render(s, True, c)
        self.scr.blit(i, (x - i.get_width() if right else x, y))
        return i.get_width()

    def panel(self, r, title, note=""):
        pg.draw.rect(self.scr, PANEL, r, border_radius=6)
        w = self.text(title, r.x + 10, r.y + 7, INK, 17)
        self.text(note, r.x + 20 + w, r.y + 9, DIM, 13)

    def px(self, x, y):
        return BOARD.centerx + (x - self.mid[0]) * self.scale, BOARD.centery + 12 - (y - self.mid[1]) * self.scale

    def board(self):
        self.panel(BOARD, "Board", "Seeed's own Gerbers. Wheel zooms, drag moves, point at copper to name it, click to slice")
        r = pg.Rect(BOARD.x + 2, BOARD.y + 32, BOARD.w - 4, BOARD.h - 60)
        if self.pic is None:
            im = np.full((r.h, r.w, 3), BG, np.uint8)
            x0, y0 = self.px(0, 0)
            for e, col, _ in LAYER:
                if not self.on[e]:
                    continue
                m, mine = np.zeros(im.shape[:2], np.uint8), []
                for p, n in zip(dl.L[e][0], dl.net[e]):
                    a, b, c, d = p.bounds
                    if x0 + c * self.scale < r.x or x0 + a * self.scale > r.right or y0 - b * self.scale < r.y or y0 - d * self.scale > r.bottom:
                        continue
                    cs = [((np.array(q.coords) * [self.scale, -self.scale] + [x0 - r.x, y0 - r.y]) * 16).round().astype(np.int32)
                          for q in (p.exterior, *p.interiors)]
                    if n in NET:
                        mine.append((cs, NET[n]))
                    else:
                        cv2.fillPoly(m, cs, 150 if e != "GL3" else 210, cv2.LINE_AA, 4)
                a = m[..., None] / 255
                im = np.ascontiguousarray((im * (1 - a) + np.array(col) * a).astype(np.uint8))
                for cs, c in mine:
                    cv2.fillPoly(im, cs, c, cv2.LINE_AA, 4)
            self.pic = pg.surfarray.make_surface(im.swapaxes(0, 1))
        self.scr.blit(self.pic, r)
        self.scr.set_clip(r)
        self.hover(r)
        # solved slices, coloured by impedance
        l = LineString(dl.PATH[self.net][1])
        for k, v in self.res.get((self.net, self.stack), {}).items():
            z = math.sqrt(v[1] / v[0])
            p = l.interpolate(self.where(self.net, k))
            u = min(1, max(0, (z - 40) / 70))
            pg.draw.circle(self.scr, (int(60 + 195 * u), int(220 - 130 * u), 90), self.px(p.x, p.y), 4)
        x, y, nx, ny = self.pose
        a, b = self.px(x - 3 * nx, y - 3 * ny), self.px(x + 3 * nx, y + 3 * ny)
        pg.draw.line(self.scr, (255, 255, 255), a, b, 2)
        self.text("left", a[0] + 5, a[1] - 7, INK, 13)
        for t, (x, y), dx in (("processor ball", (38.53, 20.29), -96), ("display connector", (51.0, 38.1), 40)):
            p = self.px(x, y)
            self.text(t, p[0] + dx, p[1] + (8 if dx < 0 else -8), INK, 13)
        self.scr.set_clip(None)
        x = BOARD.x + 10
        self.keys = []
        for i, (e, col, t) in enumerate(LAYER):
            b = pg.Rect(x, BOARD.bottom - 24, 14, 14)
            pg.draw.rect(self.scr, tuple(min(255, int(c * 1.5)) for c in col), b, 0 if self.on[e] else 1)
            w = self.text(t, x + 20, BOARD.bottom - 25, INK if self.on[e] else DIM, 13)
            self.keys.append((pg.Rect(x, BOARD.bottom - 28, w + 24, 22), e))
            x += w + 38
        self.text("dots: 40 ohm green to 110 orange", BOARD.right - 10, BOARD.bottom - 25, DIM, 13, True)

    def hover(self, r, at=None):
        """Name the net under the pointer, on the topmost layer shown, and what it joins."""
        at = at or pg.mouse.get_pos()
        if not r.collidepoint(at):
            return
        p = Point(self.mid[0] + (at[0] - BOARD.centerx) / self.scale, self.mid[1] - (at[1] - BOARD.centery - 12) / self.scale)
        for e in ("GTL", "GL3", "GBL", "GL2"):
            i = self.tree[e].query(p, predicate="intersects") if self.on[e] else ()
            if len(i):
                n, q = dl.NAMES.get(dl.net[e][i[0]], ("copper with no part on it", []))
                s = n + ("" if not q else ": " + ", ".join("%s.%s" % t[:2] for t in q[:7]) + (" and %d more" % (len(q) - 7) if len(q) > 7 else ""))
                b = pg.Rect(r.x + 6, r.y + 6, self.f[15].size(s)[0] + 16, 24)
                pg.draw.rect(self.scr, BG, b, border_radius=4)
                self.text(s, b.x + 8, b.y + 3)
                return

    def slice(self):
        h34, h23, t, er, _ = dl.STACK[self.stack]
        s = self.where(self.net, self.k)
        self.panel(CUT, "Slice", "%s, %.1f mm along, %s stackup. Colour: potential with this line at 1 V. Solved in %.0f ms"
                   % (NAME[self.net], s, STACK[self.stack], self.ms))
        xs, ys, cond, V, qa = self.sol
        half, lo, hi = 1.6, -.25, ys[-1] + .06
        r = pg.Rect(CUT.x + 10, CUT.y + 32, CUT.w - 20, 270)
        px = lambda x: r.x + (x + half) / (2 * half) * r.w
        k = r.h / (hi - lo)
        py = lambda y: r.bottom - (y - lo) * k
        if self.cutpic is None:
            X, Y = (np.arange(r.w) + .5) / r.w * 2 * half - half, hi - (np.arange(r.h) + .5) / k
            i, j = np.clip(np.searchsorted(xs, X) - 1, 0, len(xs) - 2), np.clip(np.searchsorted(ys, Y) - 1, 0, len(ys) - 2)
            u, v = (X - xs[i]) / (xs[i + 1] - xs[i]), np.clip((Y - ys[j]) / (ys[j + 1] - ys[j]), 0, 1)[:, None]
            f = (V[j][:, i] * (1 - u) + V[j][:, i + 1] * u) * (1 - v) + (V[j + 1][:, i] * (1 - u) + V[j + 1][:, i + 1] * u) * v
            f = np.clip(f, 0, 1)
            g = np.sqrt(f)[..., None]
            im = np.array([24, 26, 34]) * (1 - g) + np.array([255, 120, 40]) * g
            im[Y < 0] = im[Y < 0] * .75
            band = np.abs((np.sqrt(f) * 12) % 1 - .5) > .46     # contour lines
            im[band & (f > .004)] = im[band & (f > .004)] * .6
            self.cutpic = pg.surfarray.make_surface(im.astype(np.uint8).swapaxes(0, 1))
        self.scr.blit(self.cutpic, r)
        self.scr.set_clip(r)
        back = self.res[self.net, self.stack][self.k][2]
        ink = {i: (150, 140, 120) for i in np.unique(cond) if i >= 20}
        ink |= {0: LAYER[1][1], 1: NET[dl.PATH[self.net][0]], 2: BG, 3: LAYER[3][1], 4: LAYER[2][1]}
        sig = list(dl.SIG)
        for n, i in enumerate(sig):
            ink[10 + n] = NET[i]
        y3, y0 = .035 + h34, 0
        rows = ((np.argmin(abs(ys - y3)), y3, y3 + t), (0, 0, .035))
        for q, (_, a, b) in enumerate(rows):
            line = cond[np.argmin(abs(ys - (a + b) / 2))]
            i = 0
            while i < len(xs):
                j = i
                while j + 1 < len(xs) and line[j + 1] == line[i]:
                    j += 1
                if line[i] >= 0 and j > i:
                    c = pg.Rect(px(xs[i]), py(b), max(2, px(xs[j]) - px(xs[i])), max(3, py(a) - py(b)))
                    pg.draw.rect(self.scr, tuple(min(255, int(v * 1.25)) for v in ink[line[i]]), c)
                i = j + 1
        pg.draw.rect(self.scr, tuple(int(v * 1.3) for v in LAYER[1][1]), (r.x, py(ys[-1]) - 6, r.w, 7))
        # where the return current sits on the plane above and on what lies below
        for row, a in ((len(ys) - 1, ys[-1]), (None, 0)):
            d = qa[row] if row is not None else np.where(cond == 3, qa, 0).sum(0)
            w = np.gradient(xs)
            d = np.abs(d) / w
            m = d > 0
            top = max(1e-9, np.abs(qa[-1] / w).max(), (np.abs(np.where(cond == 3, qa, 0).sum(0)) / w).max())
            y = py(a) + 2
            for i in range(len(xs) - 1):
                if m[i] and m[i + 1]:
                    pg.draw.polygon(self.scr, (225, 214, 140), [(px(xs[i]), y), (px(xs[i + 1]), y),
                                    (px(xs[i + 1]), y + 46 * d[i + 1] / top), (px(xs[i]), y + 46 * d[i] / top)])
        self.scr.set_clip(None)
        self.text("layer 2: ground", r.x + 6, py(ys[-1]) + 4, INK, 13)
        self.text("core %.2f mm" % h23, r.right - 6, py(y3 + t + h23 / 2) - 8, INK, 13, True)
        self.text("layer 3", r.x + 6, py(y3 + t) - 17, INK, 13)
        self.text("%.2f mm, dielectric %.1f" % (h34, er), r.right - 6, py(y3 + t) - 17, INK, 13, True)
        self.text("layer 4, air below", r.x + 6, py(0) + 14, INK, 13)
        x, y = CUT.x + 10, CUT.bottom - 60
        x += self.text("Return current here:", x, y, INK, 15) + 10
        for lab, v in (("ground plane", back.get(0, 0)), ("bottom copper", back.get(3, 0)), ("poured copper beside it", back.get(4, 0)),
                       ("far away", back.get(2, 0))):
            x += self.text("%s %.0f%%" % (lab, 100 * v), x, y, (255, 245, 170), 15) + 16
        self.text("Pale areas show it. Other signal lines load this one but carry no return: their far ends are nearly open. "
                  "Detours round gaps not modelled.", CUT.x + 10, CUT.bottom - 34, DIM, 13)

    def axes(self, r, x1, y0, y1, step, xl, yl):
        a = pg.Rect(r.x + 42, r.y + 52, r.w - 56, r.h - 88)
        X, Y = (lambda x: a.x + x / x1 * a.w), (lambda y: a.bottom - (y - y0) / (y1 - y0) * a.h)
        v = y0
        while v <= y1 + 1e-9:
            pg.draw.line(self.scr, RULE, (a.x, Y(v)), (a.right, Y(v)))
            self.text("%g" % round(v, 3), a.x - 6, Y(v) - 8, DIM, 13, True)
            v += step
        self.text(xl, a.right, a.bottom + 14, DIM, 13, True)
        self.text(yl, r.x + 10, r.y + 30, DIM, 13)
        for i in range(0, 5):
            self.text("%g" % round(x1 * i / 4, 1), X(x1 * i / 4) - 6, a.bottom + 2, DIM, 13)
        return X, Y

    def along(self):
        self.panel(ALONG, "Along the line", "")
        l = LineString(dl.PATH[self.net][1]).length
        X, Y = self.axes(ALONG, l, 20, 120, 20, "mm from the processor's via", "impedance, ohm")
        x = ALONG.right - 12
        for s in reversed(STACK):
            i = self.f[13].size(STACK[s])[0]
            x -= i
            self.text(STACK[s], x, ALONG.y + 30, SHADE[s], 13)
            x -= 12
            v = self.res.get((self.net, s), {})
            p = [(X(self.where(self.net, k)), Y(math.sqrt(v[k][1] / v[k][0]))) for k in sorted(v)]
            if len(p) > 1:
                pg.draw.aalines(self.scr, SHADE[s], False, p)
        q = X(self.where(self.net, self.k))
        pg.draw.line(self.scr, DIM, (q, Y(120)), (q, Y(20)))

    def edge(self):
        lab, rd = DRIVE[self.drive]
        self.panel(EDGE, "At the display", "%d MHz, pin %s" % (self.mhz, lab + ("" if isinstance(rd, ibis.Pin) else ", %d ohm" % rd)))
        T = 1000 / self.mhz
        X, Y = self.axes(EDGE, T, 0, 1, .2, "ns, one clock", "share of 3.3 V")
        for v, c in ((.7, (120, 200, 120)), (.3, (120, 200, 120))):
            pg.draw.line(self.scr, c, (X(0), Y(v)), (X(T), Y(v)))
        self.text("must pass these", EDGE.right - 14, EDGE.y + 30, (120, 200, 120), 13, True)
        any_ = False
        for s in STACK:
            t = self.total(self.net, s)
            if not t:
                continue
            any_ = True
            key = (self.net, s, self.drive, self.mhz)
            if key not in self.waves:
                self.waves[key] = self.wave(rd, t)
            v, dt, _ = self.waves[key]
            n = max(1, len(v) // 300)
            pg.draw.aalines(self.scr, SHADE[s], False, [(X(i * dt), Y(v[i])) for i in range(0, len(v), n)])
        if not any_:
            self.text("comes once a stackup is solved end to end", X(0) + 14, Y(.52), DIM, 13)

    def parts(self):
        self.panel(LIST, "What is in the circuit", "parts and net names from Seeed's own board file")
        # parts and pads as Seeed's board file joins them
        (near, a), (far, z) = (dl.NAMES[k] for k in PARTS[self.net])
        get = lambda v, c: next(q for q in v if q[0].startswith(c) and q[0] != "U4")
        val = lambda q: "%s %s" % (q[0], q[2].replace("33R", "33 ohm").replace("10pF", "10 pF"))
        pin, res, cap = "ball " + get(a, "U")[1], val(get(a, "R")), val(get(z, "C"))
        conn = "U4 pin " + next(q[1] for q in z if q[0] == "U4")
        self.text(near, LIST.x + 154, LIST.y + 38, NET[dl.PATH[self.net][0]], 13)
        self.text(far, LIST.x + 548, LIST.y + 38, NET[dl.PATH[self.net][0]], 13)
        y, c = LIST.y + 92, NET[dl.PATH[self.net][0]]
        t = self.total(self.net, self.stack)
        x0 = LIST.x + 14
        box = [(x0, 118, "Processor pin", pin, "IBIS curves" if isinstance(DRIVE[self.drive][1], ibis.Pin) else "%d ohm" % DRIVE[self.drive][1]), (x0 + 152, 176, "Trace, 8 sections",
               "%.1f mm" % LineString(dl.PATH[self.net][1]).length, "%.1f pF  %.1f nH  %.2f ohm" % t if t else "solving"),
               (x0 + 362, 104, "Resistor", res, ""), (x0 + 580, 118, "Display", conn, "10 pF, a guess")]
        pg.draw.line(self.scr, c, (x0 + 50, y), (x0 + 640, y), 3)
        for x, w, a, b, d in box:
            q = pg.Rect(x, y - 34, w, 68)
            pg.draw.rect(self.scr, BG, q, border_radius=5)
            pg.draw.rect(self.scr, c, q, 1, border_radius=5)
            for i, (s, k) in enumerate(((a, INK), (b, DIM), (d, DIM))):
                self.text(s, x + 8, y - 30 + 20 * i, k, 13)
        g = y + 74
        pg.draw.line(self.scr, (124, 170, 130), (x0, g), (x0 + 698, g), 3)
        self.text("ground: ideal. The return path's inductance is counted in the trace's nH", x0, g + 6, DIM, 13)
        x = x0 + 520
        pg.draw.line(self.scr, c, (x, y), (x, y + 28), 2)
        pg.draw.line(self.scr, c, (x - 12, y + 28), (x + 12, y + 28), 3)
        pg.draw.line(self.scr, c, (x - 12, y + 34), (x + 12, y + 34), 3)
        pg.draw.line(self.scr, c, (x, y + 34), (x, g), 2)
        self.text(cap, x - 32, y - 24, INK, 13)
        self.text("Vias and pads: 1.7 pF in all, a guess. Not in it: supply decoupling, the ribbon cable, noise from other lines.",
                  x0, g + 26, DIM, 13)
        self.text("Ground and supply copper both count as ground, which takes the supply decoupling for perfect.", x0, g + 44, DIM, 13)
        self.text("IBIS: Microchip has none for this chip, so a SAM E70 pin's curves, scaled to this chip's datasheet current.", x0, g + 62, DIM, 13)

    def table(self):
        self.panel(TABLE, "Totals", "whole line")
        cols = (130, 210, 300, 400, 520, 640, 820)
        y = TABLE.y + 34
        for x, s in zip(cols, ("pF", "nH", "ohm", "of the pF, to", "rise, ns", "low to high", "")):
            self.text("neighbours, pF" if s.startswith("of") else s, TABLE.x + x + 20, y, DIM, 13, True) if s else None
        for n in dl.PATH:
            for s in STACK:
                y += 19
                on = (n, s) == (self.net, self.stack)
                c = INK if on else DIM
                self.text("%s, %s" % (NAME[n], STACK[s]), TABLE.x + 10, y, c, 13)
                t = self.total(n, s)
                if not t:
                    r = self.res.get((n, s), {})
                    self.text("%d of %d slices" % (len(r), self.count(n)) if r else "waiting", TABLE.x + 120, y, c, 13)
                    continue
                key = (n, s, self.drive, self.mhz)
                if key not in self.waves:
                    self.waves[key] = self.wave(DRIVE[self.drive][1], t)
                v, _, rise = self.waves[key]
                near = np.mean([sum(q[3].values()) for q in self.res[n, s].values()]) * LineString(dl.PATH[n][1]).length * 1e9
                for x, q in zip(cols, ("%.2f" % t[0], "%.1f" % t[1], "%.2f" % t[2], "%.2f" % near, "%.1f" % rise,
                                       "%.0f to %.0f%%" % (abs(100 * v.min()), 100 * v.max()))):
                    self.text(q, TABLE.x + x + 20, y, c, 13, True)
        self.text("Space run or pause    Left, Right step    N line    S stackup    F 25 or 50 MHz    D pin drive    1 to 4 layers    R start over",
                  TABLE.x + 10, TABLE.bottom - 24, INK, 13)

    def draw(self):
        self.scr.fill(BG)
        self.text("Wio Terminal display lines", 14, 10, INK, 20)
        done = sum(len(v) for v in self.res.values())
        self.text("%d of %d slices solved" % (done, 3 * sum(self.count(n) for n in dl.PATH))
                  + ("" if self.auto and self.queue else ", paused" if self.queue else ", all done"), W - 14, 14, DIM, 15, True)
        self.board(), self.slice(), self.along(), self.edge(), self.parts(), self.table()
        pg.display.flip()

    # -------------------------------------------------------------- running

    def step(self):
        while self.queue:
            n, s, k = self.queue.pop(0)
            if k not in self.res.get((n, s), {}):
                self.show(n, s, k)
                return

    def go(self, k):
        self.auto = False
        self.show(self.net, self.stack, k % self.count(self.net))

    def event(self, e):
        if e.type == pg.QUIT or e.type == pg.KEYDOWN and e.key == pg.K_ESCAPE:
            return False
        if e.type == pg.KEYDOWN:
            nxt = lambda v, a: list(v)[(list(v).index(a) + 1) % len(v)]
            if e.key == pg.K_SPACE:
                self.auto = not self.auto
            elif e.key in (pg.K_LEFT, pg.K_RIGHT):
                self.go(self.k + (1 if e.key == pg.K_RIGHT else -1))
            elif e.key == pg.K_n:
                self.net = nxt(dl.PATH, self.net)
                self.go(min(self.k, self.count(self.net) - 1))
            elif e.key == pg.K_s:
                self.stack = nxt(STACK, self.stack)
                self.go(self.k)
            elif e.key == pg.K_f:
                self.mhz = 75 - self.mhz
            elif e.key == pg.K_d:
                self.drive = (self.drive + 1) % len(DRIVE)
            elif e.key == pg.K_r:
                self.res.clear()
                self.waves.clear()
                self.queue, self.auto = [(n, s, k) for n in dl.PATH for s in STACK for k in range(self.count(n))], True
                self.step()
            elif pg.K_1 <= e.key <= pg.K_4:
                self.on[LAYER[e.key - pg.K_1][0]] ^= True
                self.pic = None
        elif e.type == pg.MOUSEWHEEL and BOARD.collidepoint(pg.mouse.get_pos()):
            self.scale = min(200, max(9, self.scale * 1.2 ** e.y))
            self.pic = None
        elif e.type == pg.MOUSEBUTTONDOWN and e.button == 1:
            for r, l in self.keys:
                if r.collidepoint(e.pos):
                    self.on[l] ^= True
                    self.pic = None
                    return True
            if BOARD.collidepoint(e.pos):
                self.drag = e.pos, self.mid
        elif e.type == pg.MOUSEMOTION and self.drag:
            (x, y), m = self.drag
            if math.hypot(e.pos[0] - x, e.pos[1] - y) > 4:
                self.mid = m[0] - (e.pos[0] - x) / self.scale, m[1] + (e.pos[1] - y) / self.scale
                self.pic = None
        elif e.type == pg.MOUSEBUTTONUP and e.button == 1 and self.drag:
            (x, y), m = self.drag
            self.drag = None
            if math.hypot(e.pos[0] - x, e.pos[1] - y) <= 4:
                p = Point(self.mid[0] + (x - BOARD.centerx) / self.scale, self.mid[1] - (y - BOARD.centery - 12) / self.scale)
                n = min(dl.PATH, key=lambda n: LineString(dl.PATH[n][1]).distance(p))
                l = LineString(dl.PATH[n][1])
                if l.distance(p) < 12 / self.scale + .1:
                    self.net = n
                    self.go(min(self.count(n) - 1, int(l.project(p) / l.length * self.count(n))))
        return True

    def loop(self):
        while all([self.event(e) for e in pg.event.get()]):
            if self.auto and time.perf_counter() - self.last > .12:        # slow enough to follow
                self.last = time.perf_counter()
                self.step()
            self.draw()
            pg.time.wait(10)


if __name__ == "__main__":
    a = App(sys.argv[1])
    if "--shot" not in sys.argv:
        a.loop()
        sys.exit()
    out = sys.argv[sys.argv.index("--shot") + 1]
    for i in range(34):
        a.step()
    a.draw()
    pg.image.save(a.scr, out + "1.png")
    while a.queue:
        a.step()
    for n in dl.PATH:
        for s in STACK:
            print(n, STACK[s], ["%.2f" % v for v in a.total(n, s)])
    a.net, a.stack = "SCK", "middle"
    a.go(20)
    for k in (pg.K_1, pg.K_2, pg.K_4, pg.K_f, pg.K_d, pg.K_LEFT, pg.K_n, pg.K_s, pg.K_n, pg.K_s, pg.K_s):
        a.event(pg.event.Event(pg.KEYDOWN, key=k))
        a.draw()
    a.event(pg.event.Event(pg.MOUSEBUTTONDOWN, button=1, pos=a.px(50.24, 32)))
    a.event(pg.event.Event(pg.MOUSEBUTTONUP, button=1, pos=a.px(50.24, 32)))
    a.draw()
    r = pg.Rect(BOARD.x + 2, BOARD.y + 32, BOARD.w - 4, BOARD.h - 60)
    a.hover(r, a.px(50.24, 32))
    pg.image.save(a.scr, out + "2.png")
