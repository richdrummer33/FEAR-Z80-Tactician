#!/usr/bin/env python3
"""Look around a meshbake scene in a web browser, rendered by the bake's own
GPU tracer (torch_trace.py), with knobs for the lighting.

    python3 tools/meshbake/viewer.py [--scene tools/meshbake/scenes/e1m1_route12.json]
        [--bake build/meshbake/route12b] [--port 8765] [--scale 1]

then open http://localhost:8765 (from Windows too: WSL forwards localhost).

The bake dir gives the walkable spots (nodes.txt: where the eye can be, and
its height) and the top-down map (map.png). W/S walk, A/D strafe, arrows
turn, click the map to go there. The knobs:
  sun azimuth / elevation / intensity   -sun AZ,EL,K
  surface penumbra                      -sunsoft DEG,24: soft edges on sunlit patches
  light shaft strength, edge hardness   -shaft ...,STEP,K,BLUR (hardness 1 = 4-unit
                                        grid unblurred ... 4 = 16-unit grid blurred)
  bloom, exposure, ambient              -bloom K,.., -exposure, -ambcol
A sun or penumbra change re-runs the light cache on the CPU (a few seconds;
"fast relight" keeps full detail only near you); the rest is immediate.
"""
import argparse
import io
import json
import math
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import meshbake as mb  # noqa: E402
import torch_trace as tt  # noqa: E402

HARD = {1: (4, 0), 2: (8, 0), 3: (16, 0), 4: (16, 1)}      # shaft edge hardness -> grid step, blurs


def strip(args, *flags):
    a = list(args)
    for f in flags:
        while f in a:
            k = a.index(f)
            del a[k:k + 2]
    return a


class Scene:
    def __init__(self, o):
        self.cfg = cfg = mb.load_cfg(o.scene)
        self.soup = o.soup
        self.base = list(cfg["trace"]) + mb.sky_args(cfg, o.soup)
        to = tt.parse_args(self.base)
        sh = to["shaft"] or [-3808, 2048, 768, 4864, -24, 264, 4, 6.4, 0]
        self.box = sh[:6]
        bl = to["bloom"] or [0.0, 16, 1.0, 0.7, 0.2]
        self.bloom_rest = bl[1:]
        st = int(sh[6]); blur = int(sh[8]) if len(sh) > 8 else 1
        hard = min(HARD, key=lambda h: (HARD[h][0] - st) ** 2 + (HARD[h][1] - blur) ** 2)
        soft = 0.0
        if "-sunsoft" in self.base:
            soft = float(self.base[self.base.index("-sunsoft") + 1].split(",")[0])
        amb = to["ambcol"]
        self.params = {"sun_az": to["sun"][0], "sun_el": to["sun"][1], "sun_k": to["sun"][2],
                       "soft": soft, "shaft_k": sh[7] if to["shaft"] else 0.0, "shaft_hard": hard,
                       "bloom": bl[0], "exposure": to["exposure"], "ambient": 1.0,
                       "fast": True, "gg": False, "anim": True}
        self.ps = to["pshadow"]
        if self.ps:
            self.params.update({"pshadow": True, "pshadow_soft": self.ps[2] if len(self.ps) > 2 else 1.0,
                                "pshadow_k": self.ps[1] if len(self.ps) > 1 else 1.0})
        self.amb0 = amb
        self.rest = strip(self.base, "-sun", "-sunsoft", "-shaft", "-sunpath", "-bloom", "-exposure",
                          "-ambcol", "-lcfocus", "-pshadow")
        self.lcfocus = self.base[self.base.index("-lcfocus") + 1] if "-lcfocus" in self.base else None
        self.nodes = np.array(mb.load_nodes(o.bake))           # id x y z(eye)
        self.lat = json.load(open(os.path.join(o.bake, "lattice.json")))
        self.map_png = open(os.path.join(o.bake, "map.png"), "rb").read()
        sx, sy, syaw = cfg["start"]
        self.start = [float(sx), float(sy), float(syaw)]
        W, H, F = 160 * o.scale, 144 * o.scale, cfg["focal"] * o.scale
        self.lock = threading.Lock()
        t = time.time()
        self.T = tt.TorchTracer(o.soup, self.args(self.params, self.start), F, W, H, cfg["headings"],
                                o.device, c_tracer=mb.tracer_bin())
        self.T.sunsteps = None
        self.applied = dict(self.params)
        self.focus_at = self.start[:2]
        print("scene ready in %.1fs" % (time.time() - t), flush=True)

    def args(self, p, at):
        a = list(self.rest)
        a += ["-sun", "%g,%g,%g" % (p["sun_az"], p["sun_el"], p["sun_k"])]
        if p["soft"] > 0:
            a += ["-sunsoft", "%g,24" % p["soft"]]
        if p["shaft_k"] > 0:
            st, bl = HARD[int(p["shaft_hard"])]
            a += ["-shaft", ",".join("%g" % v for v in self.box) + ",%d,%g,%d" % (st, p["shaft_k"], bl)]
        a += ["-bloom", ",".join("%g" % v for v in [p["bloom"]] + list(self.bloom_rest))]
        a += ["-exposure", "%g" % p["exposure"]]
        a += ["-ambcol", ",".join("%g" % (v * p["ambient"]) for v in self.amb0)]
        if self.ps and p.get("pshadow"):
            v = list(self.ps) + [1.0, 1.0, 48.0, 41.0][len(self.ps) - 1:]
            v[1], v[2] = p["pshadow_k"], p["pshadow_soft"]
            a += ["-pshadow", ",".join([v[0]] + ["%g" % x for x in v[1:5]])]
        if p["fast"]:
            a += ["-lcfocus", "%g,%g,700" % (at[0], at[1])]
        elif self.lcfocus:
            a += ["-lcfocus", self.lcfocus]
        return a

    def floor_eye(self, x, y):
        d = (self.nodes[:, 1] - x) ** 2 + (self.nodes[:, 2] - y) ** 2
        i = int(np.argmin(d))
        return float(self.nodes[i, 3]), float(math.sqrt(d[i]))

    def render(self, x, y, yaw, p):
        with self.lock:
            p = {**self.applied, **p}
            a = self.applied
            sun = any(p[k] != a[k] for k in ("sun_az", "sun_el", "sun_k", "soft", "fast"))
            far = p["fast"] and math.hypot(x - self.focus_at[0], y - self.focus_at[1]) > 400
            light = sun or far
            shaft = (p["shaft_k"] > 0 and (a["shaft_k"] <= 0 or p["shaft_hard"] != a["shaft_hard"]
                                           or p["sun_az"] != a["sun_az"] or p["sun_el"] != a["sun_el"]))
            relit = None
            if light or shaft or p != a:
                t = time.time()
                self.T.relight(self.args(p, [x, y]), light=light, shaft=shaft)
                relit = time.time() - t
                self.applied = p
                if light:
                    self.focus_at = [x, y]
            z, off = self.floor_eye(x, y)
            # the poison's ripples and the lamps' breathing (-poison, -lamp) as the game plays them
            self.T.anim_t = time.time() % 3600 if p.get("anim") else None
            t = time.time()
            img = self.T.view(x, y, z, yaw).cpu().numpy()
            dt = time.time() - t
        if p.get("gg"):
            img = (img // 17) * 17                            # the Game Gear's 4 bits a channel
        b = io.BytesIO()
        Image.fromarray(img).save(b, "PNG")
        return b.getvalue(), {"render_s": round(dt, 3), "relight_s": round(relit, 2) if relit else 0,
                              "z": z, "off_grid": round(off, 1)}


PAGE = open(os.path.join(HERE, "viewer.html"), "rb").read


def handler(scene):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self.send(200, PAGE(), "text/html; charset=utf-8")
            elif self.path == "/map.png":
                self.send(200, scene.map_png, "image/png")
            elif self.path == "/info":
                L = scene.lat
                info = {"start": scene.start, "params": scene.applied, "hard": list(HARD),
                        "map": {"x0": L["origin"][0], "y0": -L["origin"][1], "sp": L["spacing"],
                                "nx": L["nx"], "ny": L["ny"], "px": 6},
                        "size": [scene.T.W, scene.T.H]}
                self.send(200, json.dumps(info).encode(), "application/json")
            else:
                self.send(404, b"not found", "text/plain")

        def do_POST(self):
            if self.path != "/render":
                return self.send(404, b"not found", "text/plain")
            q = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            try:
                png, meta = scene.render(float(q["x"]), float(q["y"]), float(q["yaw"]), q.get("params", {}))
            except Exception as e:                            # show it in the page, keep serving
                return self.send(500, str(e).encode(), "text/plain")
            self.send(200, png, "image/png", {"X-Meta": json.dumps(meta)})
    return H


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", default=os.path.join(HERE, "scenes", "e1m1_route12.json"))
    ap.add_argument("--soup", default="build/meshbake/e1m1_route.soup")
    ap.add_argument("--bake", default="build/meshbake/route12b", help="a bake dir: nodes.txt, lattice.json, map.png")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--scale", type=int, default=1, help="1 = the Game Gear's 160x144; 2, 3: sharper")
    ap.add_argument("--device", default="cuda")
    o = ap.parse_args()
    scene = Scene(o)
    srv = ThreadingHTTPServer(("0.0.0.0", o.port), handler(scene))
    print("viewer on http://localhost:%d" % o.port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
