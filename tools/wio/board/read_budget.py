"""Does data arrive in time, by the datasheets' worst cases? python read_budget.py DIR, after ibis.py's inputs are there.

SAMD51 as SPI host at 3.3 V (table 54-56): wants data in 18 ns before the edge that samples it and 0 after; its own
data out settles up to 9 ns after the falling clock. A card's data out settles 0 to 14 ns after the falling clock.
"""
import sys

import numpy as np

import ibis

d = sys.argv[1]
P = ibis.pins(d)
per = lambda mm: (.108 * mm, .54 * mm, .011 * mm)       # the display clock's, per mm


def falls(pin, *line, **kw):
    """ns from the pin starting to fall to 30% at the far end."""
    v, dt = ibis.drive(pin, 2.5, *line, cycles=1, **kw)
    h = len(v) // 2
    return np.argmax(v[h:] < .3) * dt


for k in ("strong, typical curves", "strong, datasheet limit"):
    there = falls(P[k], *per(28), series=33, far=11.5)
    back = .69 * 33e-3 * (.108 * 27 + 1.44 + .2) + 36 * 6e-3        # 33 ohm into the trace and our pin; flight at 6 ps/mm
    print("%s: clock reaches the card in %.1f ns, data comes back in %.1f" % (k, there, back))
    need = there + 14 + back + 18
    for f in (12.5, 25):
        half = 500 / f
        print("  %.1f MHz: needs %.0f ns; sampled half a clock later has %.0f, a whole clock later %.0f" % (f, need, half, 2 * half))
    print("  fastest on paper: %.1f MHz sampled at half a clock, %.1f at a whole one" % (500 / need, 1000 / need))
for f in (25, 50):
    print("display at %d MHz: data out is settled %.0f ns before the clock edge that reads it; its datasheet wants 30" % (f, 500 / f - 9))
