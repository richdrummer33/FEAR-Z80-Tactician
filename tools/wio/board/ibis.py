"""Drive the display's clock line, and the board's other fast lines, with IBIS pin curves.

    python ibis.py DIR      after display_lines.py. DIR/ibis has the makers' files (their licences forbid passing
                            them on, so fetch them): SAMx7x_ufbga144.ibs (SAM E70, Microchip),
                            ecc608xmahda3p3v.ibs (ATECC608, Microchip), sn74lvc1g125.ibs (TI)

Microchip publishes no IBIS for the ATSAMD51. Its pins here have the curve shape, die capacitance and package of
an ordinary pin on the SAM E70, a sister chip, with the current scaled to the SAMD51 datasheet (table 54-12 and
54-13): 8 mA strong or 2 mA weak, at 0.33 V lost typically and 0.66 V at most.
"""
import json
import os
import re
import sys

import numpy as np

# name, mm of trace before the resistor, ohm, pF past it, MHz. Lengths and resistors from Seeed's board file.
# The pF are the usual limits for such parts, 10 for a card and 6 for a flash chip, plus the ESD part and last 9 mm.
LINES = [("microSD clock", 28, 33, 11.5, 25), ("microSD data to card", 22, 33, 11.5, 25), ("flash clock", 15, 0, 6, 50),
         ("flash clock", 15, 0, 6, 100)]

UNIT = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6}


def num(s):
    m = re.match(r"([-+]?[\d.]+(?:[eE][-+]?\d+)?)([fpnumkM]?)", s)
    return float(m[1]) * UNIT.get(m[2], 1) if m else float("nan")


def read(path, model):
    """typ, min, max of C_comp, the ramp time, and the four current tables of one model."""
    on, table, out = False, None, dict(C=None, ramp=None, vcc=None)
    for l in open(path, encoding="latin1"):
        l = l.split("|")[0].rstrip()
        if l.lower().startswith("[model]"):
            on = l.split()[1] == model
        if not on or not l.strip():
            continue
        if l.startswith("["):
            k = l[1:l.index("]")].lower()
            table = k if k in ("pulldown", "pullup", "gnd clamp", "power clamp") else None
            if table:
                out[table] = []
            if k == "voltage range":
                out["vcc"] = [num(x) for x in l[l.index("]") + 1:].split()[:3]]
        elif l.startswith("C_comp"):
            out["C"] = [num(x) for x in l.split()[1:4]]
        elif l.startswith("dV/dt_r"):
            out["ramp"] = [num(x.split("/")[1]) / .6 for x in l.split()[1:4]]       # 20 to 80%, so whole swing
        elif table:
            out[table].append([num(x) for x in l.split()[:4]])
    assert out["C"], (path, model)
    return {k: np.array(v) if isinstance(v, list) else v for k, v in out.items()}


class Pin:
    """An output: current into the line at any voltage, while switching linearly from one side to the other."""

    def __init__(self, m, amps=None, lost=None, vcc=3.3, L=.9, Cball=.2):
        self.vcc, self.C, self.L, self.Cball = vcc, m["C"][0] * 1e12, L, Cball
        self.ramp = m["ramp"][0] * 1e9
        self.v = np.linspace(-vcc, 2 * vcc, 2000)
        t = lambda k, v: np.interp(v, m[k][:, 0], m[k][:, 1]) if k in m else 0 * v
        self.down, self.up = -t("pulldown", self.v), -t("pullup", vcc - self.v)
        self.clamp = -t("gnd clamp", self.v) - t("power clamp", vcc - self.v)
        self.scale = 1, 1
        if amps:
            self.scale = amps / -np.interp(lost, self.v, self.down), amps / np.interp(vcc - lost, self.v, self.up)
            self.down, self.up = self.down * self.scale[0], self.up * self.scale[1]

    def table(self, high):
        return self.up * high + self.down * (1 - high) + self.clamp


class Ohms:
    """A plain resistor with an instant switch, to check against clock_edge.run."""

    def __init__(self, r, vcc=3.3):
        self.vcc, self.C, self.L, self.Cball, self.ramp, self.r = vcc, 1e-3, 1e-3, 0, 1e-6, r
        self.v = np.linspace(-vcc, 2 * vcc, 2000)

    def table(self, high):
        return (self.vcc * high - self.v) / self.r


def drive(pin, f, ctr, ltr, rtr, series=33., far=20., n=8, cycles=6, dt=.01):
    """pin - package - trace in n sections - series resistor - capacitance at the far end.
    pF, nH, ohm, ns, MHz. The last clock at the far end, as shares of Vcc."""
    # nodes: die, ball + trace start .. trace end, far; then the currents: package, trace
    C = np.r_[pin.C, np.full(n, ctr / n), far]
    C[1] += 1 + pin.Cball                       # via at the pin
    C[n] += .7                                  # pads at the resistor
    m, N, p = n + 2, 2 * n + 2, 1e-3
    A = np.zeros((N, N))
    for k, (a, b, l, r) in enumerate([(0, 1, pin.L, .06)] + [(i, i + 1, ltr / (n - 1), rtr / (n - 1)) for i in range(1, n)]):
        j = m + k
        A[a, j] -= 1 / (C[a] * p)
        A[b, j] += 1 / (C[b] * p)
        A[j, a] += 1 / l
        A[j, b] -= 1 / l
        A[j, j] -= r / l
    for a, b in ((n, n + 1), (n + 1, n)):
        A[a, a] -= 1 / (series * C[a] * p)
        A[a, b] += 1 / (series * C[a] * p)
    # implicit steps; the pin's current is the only curve, so each step is one equation in the die's voltage
    G = np.linalg.inv(np.eye(N) - dt * A)
    z = G[:, 0] * dt / (C[0] * p)
    per = int(round(1000 / f / dt))
    x, out = np.zeros(N), np.empty(per * cycles)
    v0, dv = pin.v[0], pin.v[1] - pin.v[0]
    lo, hi = pin.table(0), pin.table(1)
    s = 0.
    for k in range(per * cycles):
        want = (k % per) < per / 2
        s = min(1, s + dt / pin.ramp) if want else max(0, s - dt / pin.ramp)
        y = G @ x
        u = x[0]
        for _ in range(8):
            q = min(max((u - v0) / dv, 0), len(lo) - 2)
            i = int(q)
            w = q - i
            c0, c1 = lo[i] * (1 - s) + hi[i] * s, lo[i + 1] * (1 - s) + hi[i + 1] * s
            cur, g = c0 * (1 - w) + c1 * w, (c1 - c0) / dv
            d = (u - y[0] - z[0] * cur) / (1 - z[0] * g)
            u -= d
            if abs(d) < 1e-7:
                break
        x = y + z * cur
        out[k] = x[n + 1]
    return out[-per:] / pin.vcc, dt


def facts(v, dt):
    """Low and high in %, ns above 70% and below 30%."""
    return 100 * v.min(), 100 * v.max(), (v > .7).sum() * dt, (v < .3).sum() * dt


def rise(pin, *line, **kw):
    """10 to 90% from rest, ns."""
    v, dt = drive(pin, 2.5, *line, cycles=1, **kw)
    return (np.argmax(v > .9) - np.argmax(v > .1)) * dt


def pins(d):
    m = {k: read(d + "/ibis/SAMx7x_ufbga144.ibs", "hb4pbp2ru_%s_3v30" % k) for k in ("low", "high")}
    return {"strong, typical curves": Pin(m["high"], .008, .33), "strong, datasheet limit": Pin(m["high"], .008, .66),
            "weak, typical curves": Pin(m["low"], .002, .33), "weak, datasheet limit": Pin(m["low"], .002, .66)}


if __name__ == "__main__":
    d = sys.argv[1]
    r = json.load(open(d + "/rlc.json"))
    q = r["SCK middle"]
    t = q["C_pF"], q["L_nH"], q["R"]
    from clock_edge import run
    print("check, a plain resistor in both programs, 50 MHz:")
    for ohm in (40, 150):
        a, b = (rise(Ohms(ohm), *t), *facts(*drive(Ohms(ohm), 50, *t))), run(ohm, *t, 50, 10)
        print("  %3d ohm: rise %.2f and %.2f ns, %.0f to %.0f%% and %.0f to %.0f%%" % (ohm, a[0], b[0], a[1], a[2], 100 * b[2], 100 * b[1]))
    P = pins(d)
    raw = Pin(read(d + "/ibis/SAMx7x_ufbga144.ibs", "hb4pbp2ru_high_3v30"))
    print("SAM E70 pin as published: %.1f mA at 0.33 V lost low, %.1f high; die %.2f pF" % (
        -1e3 * np.interp(.33, raw.v, raw.down), 1e3 * np.interp(3.3 - .33, raw.v, raw.up), raw.C))
    print("display clock, middle stackup, 33 ohm, 10 pF and a display input of 10 pF (a guess)")
    for k, p in P.items():
        a = rise(p, .01, 1e-2, 1e-3, series=1e-2, far=30 - 1.7 - p.C - p.Cball)
        print("  %-24s current x%.2f low, x%.2f high; rise into 30 pF alone %.1f ns; most it can give %.0f mA" % (k, *p.scale, a, 1e3 * p.up.max()))
        for f in (25, 50):
            a = rise(p, *t), *facts(*drive(p, f, *t))
            print("    %d MHz: rise %.1f ns, %.0f to %.0f%%, valid %.1f high %.1f low of %.0f ns" % (f, *a, 500 / f))
    # the other fast lines: lengths from Seeed's board, copper per mm as on the display clock
    print("other fast lines the processor drives, strong pin, copper per mm as on the display clock")
    ln = 29.9
    per = lambda mm: (t[0] / ln * mm, t[1] / ln * mm, t[2] / ln * mm)
    for name, mm, ser, far, f in LINES:
        for k in ("strong, typical curves", "strong, datasheet limit"):
            kw = dict(series=max(ser, 1), far=far)
            a = rise(P[k], *per(mm), **kw), *facts(*drive(P[k], f, *per(mm), **kw))
            print("  %-26s %3.0f mm %2.0f ohm %4.1f pF, %d MHz, %-24s rise %.1f ns, %.0f to %.0f%%" % (name, mm, ser, far, f, k, *a[:3]))
    e = [read(d + "/ibis/ecc608xmahda3p3v.ibs", k)["C"][0] * 1e12 for k in ("MSCLIN1", "MSDAIO")]
    b = [read(d + "/ibis/sn74lvc1g125.ibs", "LVC1G125_%s_33" % k)["C"][0] * 1e12 for k in ("IN", "OUT")]
    print("die capacitance, pF: security chip clock %.0f, data %.0f; IR buffer in %.1f, out %.1f" % (*e, *b))
