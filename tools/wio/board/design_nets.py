"""Name the nets traced from the Gerbers after Seeed's own Eagle board, and check the two agree.

    python design_nets.py DIR       after gerber_nets.py; DIR also has wio.brd and wio.sch, from "Design Files
                                    in Wio Terminal Wiki/Wio-Terminal" in Seeed's OSHW-WioTerminal

Every via, straight trace and pad of the board file is looked up in the Gerber copper. Writes names.pkl:
traced net -> (name, [(part, pad, value)]).
"""
import collections
import math
import pickle
import sys
import xml.etree.ElementTree as ET

import numpy as np
import shapely
from shapely.strtree import STRtree

d = sys.argv[1]
b, sch = (ET.parse("%s/wio.%s" % (d, k)).getroot() for k in ("brd", "sch"))
L, net, drills = pickle.load(open(d + "/nets.pkl", "rb"))
LAYER = {"1": "GTL", "2": "GL2", "15": "GL3", "16": "GBL"}
num = lambda o, k: float(o.get(k, 0))

pts = collections.defaultdict(list)             # layer -> (x, y, net name, kind)
vias = [(num(v, "x"), num(v, "y"), s.get("name")) for s in b.iter("signal") for v in s.iter("via")]
for e in L:
    pts[e] += [v + ("via",) for v in vias]
for s in b.iter("signal"):
    for w in s.findall("wire"):
        if w.get("layer") in LAYER and not w.get("curve"):
            pts[LAYER[w.get("layer")]].append(((num(w, "x1") + num(w, "x2")) / 2, (num(w, "y1") + num(w, "y2")) / 2, s.get("name"), "trace"))
pack = {(p.get("name"), l.get("name")): p for l in b.iter("library") for p in l.iter("package")}
pins = {(c.get("element"), c.get("pad")): s.get("name") for s in b.iter("signal") for c in s.iter("contactref")}
value = {e.get("name"): e.get("value") for e in b.iter("element")}
for el in b.iter("element"):
    rot = el.get("rot") or "R0"
    back, a = "M" in rot, math.radians(float(rot.lstrip("SMR")))
    for q in pack[el.get("package"), el.get("library")]:
        n = pins.get((el.get("name"), q.get("name")))
        if q.tag not in ("smd", "pad") or not n:
            continue
        x, y = num(q, "x"), num(q, "y")
        x, y = x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)     # turned, then mirrored
        on = "GBL" if (q.get("layer", "1") == "16") != back else "GTL"
        pts[on].append((num(el, "x") + (-x if back else x), num(el, "y") + y, n, "pad"))

# the two files' origins differ: the shift most vias agree on
v, h = np.array([p[:2] for p in vias]), np.array([p[:2] for p in drills])
u, c = np.unique((h[None] - v[:, None]).reshape(-1, 2).round(2), axis=0, return_counts=True)
off = u[np.argmax(c)]
print("%d of %d vias have their drill, board shifted by %s mm" % (c.max(), len(v), off))

seen, hit, tot = collections.defaultdict(collections.Counter), collections.Counter(), collections.Counter()
for e, p in pts.items():
    i, j = STRtree(L[e][0]).query(shapely.points(np.array([q[:2] for q in p]) + off), predicate="intersects")
    ok = set(i)
    for k, q in enumerate(p):
        tot[q[3]] += 1
        hit[q[3]] += k in ok
    for k, q in zip(i, j):
        seen[net[e][q]][p[k][2]] += 1
print("on Gerber copper:", ", ".join("%d of %d %s points" % (hit[k], tot[k], k) for k in tot))
of = collections.defaultdict(list)
for (e, p), n in pins.items():
    of[n].append((e, p, value[e]))
names = {k: (c.most_common(1)[0][0], sorted(of[c.most_common(1)[0][0]])) for k, c in seen.items()}
print("%d named nets, found on %d traced ones" % (len({n for c in seen.values() for n in c}), len(seen)))
for k, c in seen.items():
    if len(c) > 1:
        print("  one piece of copper, several names:", dict(c))
for n in sorted({n for c in seen.values() for n in c}):
    k = [k for k, c in seen.items() if n in c]
    if len(k) > 1:
        print("  one name, several pieces of copper:", n, len(k))
A = {n.get("name"): {p.get("part") for p in n.iter("pinref")} for n in sch.iter("net")}
B = {n: {p[0] for p in v} for n, v in of.items()}
print("schematic nets %d, of which the board joins other parts: %s" % (len(A), [n for n in A if B.get(n, set()) - A[n]] or "none"))
pickle.dump(names, open(d + "/names.pkl", "wb"))
