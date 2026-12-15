#!/usr/bin/env python3
"""The meshbake viewer (viewer.py), live: it restarts itself when the scene or
the tracer code changes, and the open page reloads and keeps your camera. For
watching another worktree being edited, e.g. the scene and torch_trace.py.

    python3 tools/meshbake/live_viewer.py --src /mnt/g/Git/FEAR-Z80-Tactician-npc/tools/meshbake \
        [--bake build/meshbake/route12_rtx_shadow2] [--scene SRC/scenes/e1m1_route12.json] \
        [--port 8770] [--scale 2]

then open http://localhost:8770. --src is whose code renders (viewer.py,
torch_trace.py, meshbake.py and the scene all come from there); the paths in
the scene (soup, -pshadow ...) are read from that worktree's root.

Watched: SRC/*.py, SRC/viewer.html, SRC/scenes/*.json, the soup and its sky,
and the camera hook. A change that holds still for --settle seconds restarts
the server (a fresh process, so CUDA and the modules are clean). A scene that
fails to build shows its error in the page until the next change.

The camera hook, so whoever edits can point the view at their work:
    ROOT/build/meshbake/live_cam.json   {"x": -1056, "y": 3600, "yaw": 90, "note": "start door"}
x, y, yaw as in the scene's "start". Writing it moves the open page there.
"""
import argparse
import glob
import json
import os
import sys
import threading
import time
import traceback
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def opts():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=HERE, help="the tools/meshbake dir whose code and scenes to use")
    ap.add_argument("--scene", default=None, help="default SRC/scenes/e1m1_route12.json")
    ap.add_argument("--soup", default="build/meshbake/e1m1_route.soup")
    ap.add_argument("--bake", default="build/meshbake/route12_rtx_shadow2")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--scale", type=int, default=2)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--settle", type=float, default=1.5)
    o = ap.parse_args()
    o.src = os.path.abspath(o.src)
    o.root = os.path.dirname(os.path.dirname(o.src))
    o.scene = os.path.abspath(o.scene or os.path.join(o.src, "scenes", "e1m1_route12.json"))
    o.cam = os.path.join(o.root, "build", "meshbake", "live_cam.json")
    return o


def watched(o):
    s = os.path.splitext(os.path.join(o.root, o.soup))[0]
    pats = [os.path.join(o.src, "*.py"), os.path.join(o.src, "viewer.html"),
            os.path.join(o.src, "scenes", "*.json"), o.scene, s + ".soup", s + ".sky.ppm"]
    out = {}
    for p in pats:
        for f in glob.glob(p):
            try:
                out[f] = os.stat(f).st_mtime_ns
            except OSError:
                pass
    return out


def cam_read(path):
    try:
        c = json.load(open(path))
        return {"x": float(c["x"]), "y": float(c["y"]), "yaw": float(c.get("yaw", 0)), "note": str(c.get("note", ""))}
    except Exception:
        return None


class Live:
    def __init__(self, o):
        self.o = o
        self.gen = "%x" % int(time.time() * 1000)
        self.reason = os.environ.get("LIVE_REASON", "")
        self.err = None
        self.cam_m = None
        self.cam = None
        self.cam_gen = 0
        self.check_cam()

    def check_cam(self):
        try:
            m = os.stat(self.o.cam).st_mtime_ns
        except OSError:
            m = None
        if m != self.cam_m:
            self.cam_m = m
            c = cam_read(self.o.cam) if m else None
            if c != self.cam:
                self.cam = c
                self.cam_gen += 1

    def state(self):
        return {"gen": self.gen, "reason": self.reason, "err": self.err, "cam": self.cam,
                "cam_gen": self.cam_gen, "src": self.o.src, "scene": os.path.basename(self.o.scene)}

    def watch(self):
        base = watched(self.o)
        while True:
            time.sleep(0.5)
            self.check_cam()
            now = watched(self.o)
            if now == base:
                continue
            while True:                                        # wait for the edits to stop
                time.sleep(self.o.settle)
                again = watched(self.o)
                if again == now:
                    break
                now = again
            ch = sorted(os.path.relpath(f, self.o.root) for f in set(base) | set(now) if base.get(f) != now.get(f))
            print("changed: %s, restarting" % ", ".join(ch), flush=True)
            os.environ["LIVE_REASON"] = ", ".join(ch)
            sys.stdout.flush()
            os.execv(sys.executable, [sys.executable] + sys.argv)


def page(o):
    try:
        html = open(os.path.join(o.src, "viewer.html"), encoding="utf-8").read()
    except OSError:
        html = open(os.path.join(HERE, "viewer.html"), encoding="utf-8").read()
    add = open(os.path.join(HERE, "live_viewer.js"), encoding="utf-8").read()
    bar = ('<div id="livebar" style="position:sticky;top:0;z-index:9;padding:6px 16px;background:#2a2410;'
           'color:#f0b43c;font:13px system-ui;border-bottom:1px solid #4a3f1c">live: connecting…</div>')
    html = html.replace("<body>", "<body>\n" + bar, 1)
    html = html.replace("</body>", "<script>\n" + add + "\n</script>\n</body>", 1)
    return html.replace("<title>meshbake viewer</title>", "<title>live: meshbake viewer</title>").encode()


def main():
    o = opts()
    os.chdir(o.root)
    sys.path.insert(0, o.src)
    live = Live(o)
    threading.Thread(target=live.watch, daemon=True).start()
    if live.reason:
        print("reloaded after: " + live.reason, flush=True)
    print("rendering with %s, scene %s" % (o.src, o.scene), flush=True)
    scene, V = None, None
    try:
        import viewer as V
        vo = argparse.Namespace(scene=o.scene, soup=o.soup, bake=o.bake, scale=o.scale, device=o.device)
        scene = V.Scene(vo)
    except BaseException as e:                               # keep serving, show it, wait for a fix
        if isinstance(e, KeyboardInterrupt):
            raise
        live.err = "".join(traceback.format_exception(type(e), e, e.__traceback__))[-4000:]
        print(live.err, flush=True)

    from http.server import BaseHTTPRequestHandler
    Base = V.handler(scene) if scene is not None else BaseHTTPRequestHandler

    class H(Base):
        def log_message(self, *a):
            pass

        def out(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self.out(200, page(o), "text/html; charset=utf-8")
            if self.path == "/live":
                return self.out(200, json.dumps(live.state()).encode(), "application/json")
            if scene is None:
                return self.out(503, (live.err or "no scene").encode(), "text/plain")
            return Base.do_GET(self)

        def do_POST(self):
            if scene is None:
                return self.out(503, (live.err or "no scene").encode(), "text/plain")
            return Base.do_POST(self)

    ThreadingHTTPServer.allow_reuse_address = True
    srv = ThreadingHTTPServer(("0.0.0.0", o.port), H)
    print("live viewer on http://localhost:%d" % o.port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
