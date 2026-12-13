#!/usr/bin/env python3
"""E1M1 bakes (the pool room, or the main route) with a live terminal view of
every stage.

    python3 tools/meshbake/bake_ui.py [--scene pool|route] [options]   (from the repo root)

--scene route bakes the whole main route, start room to exit room: the
three main doors opened (level_edit.py, from the scene's "soup_edit"),
nukage not walkable, secrets left shut. About 6,100 spots / 389,000 views;
it needs a 256 MiB cart (--cart-mib), which the emulator must accept.

--scene route12 is the same route on a 12-unit grid (about 11,000 spots /
702,000 views, a 512 MiB cart) with the Doom-style motion (--motion doom):
momentum in world space with friction, and a view bob. --motion doom on the
16-unit route gets the same motion with no new bake (pack and ROM only).

Runs the whole chain: environment check, tracer build, sample, palettes,
tile set, bake, previews, pack, ROM (and an optional copy to Windows). The
screen always lists every stage with its state, the running stage's sub-step
and progress bar, and the total progress with time left. Everything the tools
print goes to a log file. Windows users: run bake.bat / bake.ps1, which call
this inside WSL.

Stages report progress through tools/meshbake/progress.py (@S / @P lines).
"""
import argparse
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
BASE_SOUP = "build/meshbake/e1m1.soup"     # the level as converted (ships in the kit)
SCENES = {
    "pool": {"soup": BASE_SOUP, "cfg": "tools/meshbake/scenes/e1m1_poolroom.json",
             "rom": "build/meshbake/e1m1_pool_persp.gg", "out": "build/meshbake/pool4", "cart": 64, "spots": 48},
    "route": {"soup": "build/meshbake/e1m1_route.soup", "cfg": "tools/meshbake/scenes/e1m1_route.json",
              "rom": "build/meshbake/e1m1_route_persp.gg", "out": "build/meshbake/route16", "cart": 256, "spots": 96},
    "route12": {"soup": "build/meshbake/e1m1_route.soup", "cfg": "tools/meshbake/scenes/e1m1_route12.json",
                "rom": "build/meshbake/e1m1_route12_persp.gg", "out": "build/meshbake/route12", "cart": 512,
                "spots": 96, "motion": "doom"},
}
MOTION = {   # pack_persp.py motion options
    "classic": [],
    # thrust builds over 9 frames (a tap nudges a few cm), steps take 2 frames a sub-height
    "doom": ["--momentum", "--bob", "2", "--thrust-ramp", "9", "--step-subf", "2"],
    # Blend shows two spots on alternate frames. On a sharp 60 Hz screen
    # (emulators, phones) the eye sees edges jumping left/right, not a
    # half-way picture; kept for trying on a real Game Gear's slow LCD.
    "doom-blend": ["--blend", "--momentum", "--bob", "2", "--thrust-ramp", "9", "--step-subf", "2"],
}
SOUP = CFG = ROM = None                     # set from --scene in main()
MB = [sys.executable, "-u", "tools/meshbake/meshbake.py"]


# ----------------------------------------------------------------------------
# look

class Style:
    def __init__(self, color, ascii_only):
        c = (lambda code: "\x1b[%sm" % code) if color else (lambda code: "")
        self.reset, self.bold, self.dim = c("0"), c("1"), c("2")
        self.green, self.cyan, self.yellow, self.red = c("32"), c("36"), c("33"), c("31")
        if ascii_only:
            self.icons = {"done": "[x]", "run": "[>]", "wait": "[ ]", "skip": "[-]", "fail": "[!]", "stop": "[!]"}
            self.full, self.empty, self.spin, self.sub, self.dot, self.rule = "#", ".", "|/-\\", "`-", "-", "-"
        else:
            self.icons = {"done": "✔", "run": "▶", "wait": "·", "skip": "↷", "fail": "✖", "stop": "■"}
            self.full, self.empty, self.spin, self.sub, self.dot, self.rule = "█", "░", "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "└", "·", "─"

    def bar(self, frac, width):
        n = int(round(max(0.0, min(1.0, frac)) * width))
        return self.full * n + self.empty * (width - n)


def fmt_t(s):
    if s is None or s != s or s < 0:
        return "--:--"
    s = int(round(s))
    return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def vis_len(s):
    return len(ANSI.sub("", s))


def clip(s, width):
    """Cut s to width visible characters, keeping colour codes intact."""
    if vis_len(s) <= width:
        return s
    out, n, i = [], 0, 0
    while i < len(s) and n < width - 1:
        m = ANSI.match(s, i)
        if m:
            out.append(m.group()); i = m.end(); continue
        out.append(s[i]); n += 1; i += 1
    return "".join(out) + "…" + "\x1b[0m"


# ----------------------------------------------------------------------------
# stages

class Stage:
    def __init__(self, key, title, weight, plan=None):
        self.key, self.title, self.weight = key, title, weight
        self.plan = plan or []          # [(sub-step prefix, share of the stage)]
        self.state = "wait"             # wait run done skip fail stop
        self.note = ""                  # shown after the title (skip reason, result)
        self.sub, self.sub_i = "", 0
        self.p_done = self.p_total = 0
        self.p_text = ""
        self.t0 = self.t1 = None
        self.base = 0.0                 # finished sub-steps' share
        self.cur_share = 1.0
        self.last_line = ""
        self.rate0 = None               # (done, time) at the sub-step's first report

    def start_sub(self, text):
        if self.sub:
            self.base = min(1.0, self.base + self.cur_share)
        self.sub, self.sub_i = text, self.sub_i + 1
        self.p_done = self.p_total = 0
        self.p_text = ""
        self.rate0 = None
        self.cur_share = next((w for p, w in self.plan if text.startswith(p)), 0.0)

    def frac(self):
        if self.state in ("done",):
            return 1.0
        if self.state in ("wait", "skip"):
            return 0.0
        f = self.p_done / self.p_total if self.p_total else 0.0
        if not self.plan:
            return f
        return min(0.999, self.base + self.cur_share * f)

    def elapsed(self):
        if self.t0 is None:
            return 0.0
        return (self.t1 or time.time()) - self.t0

    def progress(self, done, total, text):
        if self.rate0 is None or done < self.rate0[0]:
            self.rate0 = (done, time.time())
        self.p_done, self.p_total, self.p_text = done, total, text

    def eta(self):
        """Time left in the stage: the current sub-step at its own measured
        rate (so a resumed bake doesn't count the part done before), the
        sub-steps still to come by their share of the time so far."""
        if self.state != "run":
            return None
        f = self.frac()
        if self.rate0 and self.p_total and self.p_done > self.rate0[0]:
            dt = time.time() - self.rate0[1]
            if dt > 2:
                left_sub = (self.p_total - self.p_done) * dt / (self.p_done - self.rate0[0])
                rest = max(0.0, 1 - self.base - self.cur_share) if self.plan else 0.0
                spent = self.elapsed()
                done_share = max(f, 0.02)
                return left_sub + spent * rest / done_share
        if f < 0.02:
            return None
        return self.elapsed() * (1 - f) / f


class UI:
    def __init__(self, stages, style, header, log_path, live):
        self.stages, self.s, self.header, self.log_path, self.live = stages, style, header, log_path, live
        self.lines_drawn = 0
        self.t0 = time.time()
        self.tick = 0
        self.lock = threading.Lock()

    # total progress: weights of the stages that run, scaled by how fast the
    # finished ones went against their estimates
    def total(self):
        act = [st for st in self.stages if st.state != "skip"]
        w = sum(st.weight for st in act) or 1
        f = sum(st.weight * st.frac() for st in act) / w
        done = [st for st in act if st.state == "done" and st.weight > 0]
        speed = 1.0
        est = sum(st.weight for st in done)
        if est > 0:
            speed = max(0.3, min(3.0, sum(st.elapsed() for st in done) / est))
        left = 0.0
        for st in act:
            if st.state == "wait":
                left += st.weight * speed
            elif st.state == "run":
                e = st.eta()
                left += e if e is not None else st.weight * speed * (1 - st.frac())
        return f, left

    def render(self):
        s = self.s
        cols = max(60, min(shutil.get_terminal_size((100, 30)).columns, 120))
        bw = max(10, min(30, cols - 70))
        out = [""]
        out.append("%s%s E1M1 pool room · bake%s" % (s.bold, s.cyan, s.reset))
        for h in self.header:
            out.append("  %s%s%s" % (s.dim, h, s.reset))
        out.append("  " + s.dim + s.rule * (cols - 4) + s.reset)
        n = len(self.stages)
        for i, st in enumerate(self.stages, 1):
            icon = s.icons[st.state]
            col = {"done": s.green, "run": s.cyan, "wait": s.dim, "skip": s.dim,
                   "fail": s.red, "stop": s.yellow}[st.state]
            if st.state == "run":
                icon = s.spin[self.tick % len(s.spin)]
            title = "%-34s" % st.title
            right = ""
            if st.state == "done":
                right = "%s%7s%s" % (s.dim, fmt_t(st.elapsed()), s.reset)
            elif st.state == "run":
                f = st.frac()
                eta = st.eta()
                right = "%s %3d%%  %s%s" % (s.bar(f, bw), int(f * 100), fmt_t(st.elapsed()),
                                             ("  ~%s left" % fmt_t(eta)) if eta is not None else "")
            note = ("  %s%s%s" % (s.dim, st.note, s.reset)) if st.note and st.state != "run" else ""
            out.append(clip("  %s%s%s %s%2d/%d%s  %s%s%s%s  %s" % (
                col, icon, s.reset, s.dim, i, n, s.reset,
                s.bold if st.state == "run" else (s.dim if st.state in ("wait", "skip") else ""),
                title, s.reset, note, right), cols))
            if st.state in ("run", "fail", "stop"):
                if st.sub:
                    k = len(st.plan) if st.plan else 0
                    step = ("step %d/%d · " % (st.sub_i, k)) if k and st.sub_i <= k else ""
                    prog = ""
                    if st.p_total:
                        prog = "  %s%d / %d%s" % (s.dim, st.p_done, st.p_total, s.reset)
                    txt = ("  %s%s" % (s.dot, st.p_text)) if st.p_text else ""
                    out.append(clip("        %s %s%s%s%s" % (s.sub, step, st.sub, prog, txt), cols))
                if st.last_line:
                    out.append(clip("          %s%s%s" % (s.dim, st.last_line, s.reset), cols))
        out.append("  " + s.dim + s.rule * (cols - 4) + s.reset)
        f, left = self.total()
        out.append(clip("  %sTotal%s  %s %3d%%   elapsed %s   %s" % (
            s.bold, s.reset, s.bar(f, bw + 10), int(f * 100), fmt_t(time.time() - self.t0),
            ("~%s left" % fmt_t(left)) if left > 0 else ""), cols))
        out.append("  %slog: %s   ·   Ctrl-C stops (the bake resumes where it left off)%s" % (
            s.dim, self.log_path, s.reset))
        return out

    def draw(self, final=False):
        if not self.live:
            return
        with self.lock:
            lines = self.render()
            buf = []
            if self.lines_drawn:
                buf.append("\x1b[%dF" % self.lines_drawn)       # up to our first line
            for ln in lines:
                buf.append("\x1b[2K" + ln + "\n")
            extra = self.lines_drawn - len(lines)
            for _ in range(max(0, extra)):
                buf.append("\x1b[2K\n")
            if extra > 0:
                buf.append("\x1b[%dF" % extra)
            sys.stdout.write("".join(buf))
            sys.stdout.flush()
            self.lines_drawn = len(lines)
            self.tick += 1

    def plain(self, text):
        """Non-live (piped) output: one line per event."""
        if not self.live:
            print("[%s] %s" % (fmt_t(time.time() - self.t0), text), flush=True)


# ----------------------------------------------------------------------------
# running a stage's command with progress parsing

class Stopped(Exception):
    pass


class Runner:
    def __init__(self, ui, log):
        self.ui, self.log = ui, log
        self.proc = None
        self.stop = False

    def run(self, st, cmd, env_extra=None, ok_codes=(0,)):
        env = dict(os.environ, MESHBAKE_PROGRESS="1", PYTHONUNBUFFERED="1")
        env.update(env_extra or {})
        self.log.write("\n$ %s\n" % " ".join(cmd))
        self.log.flush()
        self.proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1,
                                     start_new_session=True)
        q = queue.Queue()

        def pump():
            for line in self.proc.stdout:
                q.put(line.rstrip("\n"))
            q.put(None)
        threading.Thread(target=pump, daemon=True).start()
        tail = []
        while True:
            try:
                line = q.get(timeout=0.125)
            except queue.Empty:
                self.ui.draw()
                if self.stop:
                    self.kill()
                    raise Stopped()
                continue
            if line is None:
                break
            if line.startswith("@S "):
                st.start_sub(line[3:])
                self.ui.plain("%s: %s" % (st.title, st.sub))
            elif line.startswith("@P "):
                parts = line[3:].split(" ", 2)
                st.progress(int(parts[0]), int(parts[1]), parts[2] if len(parts) > 2 else "")
            else:
                self.log.write(line + "\n")
                if line.strip() and not line.startswith("light cache:"):
                    st.last_line = line.strip()
                tail = (tail + [line])[-25:]
        self.log.flush()
        code = self.proc.wait()
        self.proc = None
        if self.stop:
            raise Stopped()
        if code not in ok_codes:
            raise RuntimeError("\n".join(tail) or "exit code %d" % code)
        return code

    def kill(self):
        p = self.proc
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGINT)
                p.wait(5)
            except Exception:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:
                    pass


# ----------------------------------------------------------------------------
# environment check (in-process)

def check_env(st, o, ui):
    info = {}
    st.start_sub("Python packages"); ui.draw()
    missing = []
    for mod in ("numpy", "PIL"):
        try:
            __import__(mod)
        except ImportError:
            missing.append({"PIL": "pillow"}.get(mod, mod))
    if missing:
        raise RuntimeError("missing Python packages: %s  (pip install %s)" % (" ".join(missing), " ".join(missing)))
    st.start_sub("GPU (PyTorch + CUDA)"); ui.draw()
    gpu = None
    try:
        import torch
        if torch.cuda.is_available():
            gpu = torch.cuda.get_device_name(0)
            free, tot = torch.cuda.mem_get_info()
            info["gpu"] = "%s (%.1f GB free)" % (gpu, free / 2 ** 30)
        else:
            info["gpu"] = "torch %s, no CUDA GPU" % torch.__version__
    except ImportError:
        info["gpu"] = "PyTorch not installed"
    want_gpu = [o.tracer == "gpu", o.tilefit == "gpu"]
    if any(want_gpu) and gpu is None:
        raise RuntimeError("GPU requested but %s. Use --tracer cpu / --tilefit cpu, or see LOCAL_GPU.md" % info["gpu"])
    info["tracer"] = "GPU" if (o.tracer == "gpu" or (o.tracer == "auto" and gpu)) else "CPU (C, %d threads)" % os.cpu_count()
    info["tilefit"] = "GPU" if (o.tilefit == "gpu" or (o.tilefit == "auto" and gpu)) else "CPU (numpy)"
    st.start_sub("C compiler and GBDK"); ui.draw()
    if not shutil.which("gcc"):
        raise RuntimeError("gcc not found  (sudo apt install build-essential)")
    lcc = os.path.join(os.environ.get("GBDK", os.path.join(ROOT, ".toolchain", "gbdk")), "bin", "lcc")
    if not os.path.exists(lcc):
        raise RuntimeError("GBDK not found at %s (it ships in the kit's .toolchain/)" % lcc)
    if not os.path.exists(os.path.join(ROOT, BASE_SOUP)):
        raise RuntimeError("missing %s (the level mesh; it ships in the kit)" % BASE_SOUP)
    return info


# ----------------------------------------------------------------------------
# fitting the cart: the most dither patches a view that still fit the cart

def fit_cap(out, margin_banks=2):
    """After pack_persp overflowed (it leaves pack/fit.json and each view's A
    stream size), find the largest per-view B patch cap whose views still fit
    the banks left, by laying the banks out as pack_persp does (each view is
    A + 1 count byte + 3 bytes a patch, views never split across banks)."""
    import numpy as np
    info = json.load(open(os.path.join(out, "pack", "fit.json")))
    a = np.load(os.path.join(out, "pack", "fit_a_lens.npy")).astype(np.int64)
    LA = np.load(os.path.join(out, "layouts.npy"), mmap_mode="r")
    fb = os.path.join(out, "layouts_b_full.npy")
    LB = np.load(fb if os.path.exists(fb) else os.path.join(out, "layouts_b.npy"), mmap_mode="r")
    n = np.concatenate([(np.asarray(LA[i:i + 8192]) != np.asarray(LB[i:i + 8192])).sum(1)
                        for i in range(0, len(LA), 8192)]).astype(np.int64)
    room = info["last_bank"] - info["view_bank"] - margin_banks
    bank = info["bank"]

    def banks(cap):
        sizes = (a + 1 + 3 * np.minimum(n, cap)).tolist()
        nb, cur = 0, 0
        for z in sizes:
            if cur + z > bank:
                nb += 1
                cur = 0
            cur += z
        return nb + (1 if cur else 0)
    if banks(0) > room:
        raise RuntimeError("even with no dither the views need %d banks of %d: the A frames alone are "
                           "too big for %d MiB (try a bigger --cart-mib)" % (banks(0), room, info.get("cart_mib", 64)))
    lo, hi = 0, int(n.max())
    while lo < hi:                       # largest cap that fits
        mid = (lo + hi + 1) // 2
        if banks(mid) <= room:
            lo = mid
        else:
            hi = mid - 1
    return lo, float(np.minimum(n, lo).mean()), float(n.mean())


# ----------------------------------------------------------------------------

def main():
    global SOUP, CFG, ROM
    ap = argparse.ArgumentParser(description="E1M1 bake with live progress.",
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("--scene", choices=sorted(SCENES), default="pool",
                    help="pool: the start room; route: start room to exit, main doors open; "
                         "route12: the route on a 12-unit grid with Doom-style motion")
    ap.add_argument("--motion", choices=["auto", "classic", "doom", "doom-blend"], default="auto",
                    help="doom: momentum and view bob; classic: eased speeds; doom-blend: doom plus two spots "
                         "on alternate frames between spots (jitters on sharp screens); auto: the scene's "
                         "(route12 doom, else classic)")
    ap.add_argument("--out", default="", help="bake folder, resumes if a bake is there (default: per scene)")
    ap.add_argument("--cart-mib", type=int, default=0, choices=[0, 64, 128, 256, 512, 1024],
                    help="cart size; 0 = the scene's (pool 64, route 256). Over 64 needs an emulator that takes it")
    ap.add_argument("--fresh", action="store_true", help="redo sample views, palettes and tile set too")
    ap.add_argument("--restart-bake", action="store_true", help="throw away a part-done bake and start it over")
    ap.add_argument("--tracer", choices=["auto", "gpu", "cpu"], default="auto", help="who renders the views")
    ap.add_argument("--tilefit", choices=["auto", "gpu", "cpu"], default="auto", help="who fits tiles (pair-snap)")
    ap.add_argument("--max-b", type=int, default=64, help="dither patches a view (fewer = smaller cart)")
    ap.add_argument("--sample-spots", type=int, default=0,
                    help="spots rendered for palettes/tiles (first run or --fresh); 0 = the scene's (pool 48, route 96)")
    ap.add_argument("--tiles", type=int, default=384, help="tile-set size (<= 384 with dither)")
    ap.add_argument("--copy-to", default="", help="also copy the ROM and previews here (e.g. /mnt/c/...)")
    ap.add_argument("--log", default="", help="log file (default OUT/bake_ui.log)")
    ap.add_argument("--ascii", action="store_true", help="plain ASCII symbols")
    ap.add_argument("--no-color", action="store_true", help="no colours")
    o = ap.parse_args()
    os.chdir(ROOT)
    sc = SCENES[o.scene]
    SOUP, CFG, ROM = sc["soup"], sc["cfg"], sc["rom"]
    cart = o.cart_mib or sc["cart"]
    o.sample_spots = o.sample_spots or sc["spots"]
    motion = sc.get("motion", "classic") if o.motion == "auto" else o.motion
    cfg = json.load(open(CFG))
    out = o.out or sc["out"]
    os.makedirs(out, exist_ok=True)
    log_path = o.log or os.path.join(out, "bake_ui.log")
    log = open(log_path, "a")
    log.write("\n===== %s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(sys.argv[1:])))
    live = sys.stdout.isatty()
    style = Style(live and not o.no_color and not os.environ.get("NO_COLOR"), o.ascii)
    tr = {"auto": "auto", "gpu": "torch", "cpu": "c"}[o.tracer]
    dv = {"auto": "auto", "gpu": "cuda", "cpu": "cpu"}[o.tilefit]

    stages = [
        Stage("env", "Check environment", 2, [("Python", .2), ("GPU", .6), ("C compiler", .2)]),
        Stage("build", "Build C tracer" + (" + open the doors" if cfg.get("soup_edit") else ""), 5),
        Stage("sample", "Render sample views", 25, [("light cache", .4), ("rendering", .6)]),
        Stage("palette", "Fit two 16-colour palettes", 60,
              [("reading", .05), ("32-colour", .35), ("splitting", .4), ("refitting", .15), ("neutral", .05)]),
        Stage("train", "Train %d-tile set" % o.tiles, 90,
              [("A/B", .25), ("counting", .1), ("seeding", .15), ("k-means", .45), ("picking", .05)]),
        Stage("bake", "Bake: trace + tile-fit all views", 200, [("light cache", .04), ("tracing", .96)]),
        Stage("preview", "Draw previews", 5),
        Stage("pack", "Pack cartridge data", 90,
              [("parsing", .3), ("short", .25), ("dither", .25), ("decode", .05), ("laying", .15)]),
        Stage("rom", "Build %d MiB GG-X ROM" % cart, 20 * max(1, cart // 64)),
    ]
    if o.copy_to:
        stages.append(Stage("copy", "Copy ROM + previews out", 2))
    S = {st.key: st for st in stages}
    header = ["scene %s  ·  out %s  ·  cart %d MiB  ·  motion %s  ·  tracer %s  ·  tile-fit %s  ·  dither %d/view%s" % (
        o.scene, out, cart, motion, o.tracer, o.tilefit, o.max_b, "  ·  fresh" if o.fresh else "")]
    ui = UI(stages, style, header, log_path, live)
    run = Runner(ui, log)

    def on_sigint(sig, frm):
        run.stop = True
    signal.signal(signal.SIGINT, on_sigint)
    if live:
        sys.stdout.write("\x1b[?25l")        # hide the cursor while drawing

    cur = None
    try:
        # 1 environment
        cur = S["env"]; cur.state, cur.t0 = "run", time.time(); ui.draw()
        info = check_env(cur, o, ui)
        cur.state, cur.t1 = "done", time.time()
        ui.header.append("GPU %s  ·  views by %s  ·  tiles fitted by %s" % (info["gpu"], info["tracer"], info["tilefit"]))
        ui.plain(ui.header[-1])

        def go(key, cmd, skip=None, env=None, after=None):
            nonlocal cur
            st = S[key]
            cur = st
            if skip:
                st.state, st.note = "skip", skip
                ui.plain("%s: skipped (%s)" % (st.title, skip)); ui.draw()
                return
            st.state, st.t0 = "run", time.time()
            ui.plain("%s ..." % st.title); ui.draw()
            if callable(cmd):
                cmd(st)
            else:
                run.run(st, cmd, env_extra=env)
            if after:
                after(st)
            st.state, st.t1 = "done", time.time()
            st.last_line = ""
            ui.plain("%s: done in %s %s" % (st.title, fmt_t(st.elapsed()), st.note)); ui.draw()

        lat = os.path.join(out, "lattice.json")
        if not os.path.exists(lat):     # a new OUT folder: the walkable grid first (part of sample)
            S["sample"].plan = [("walkable", .2), ("light cache", .3), ("rendering", .5)]

        def do_build(st):
            run.run(st, [sys.executable, "-c", "import sys; sys.path.insert(0,'tools/meshbake'); "
                         "import meshbake as m; print(m.tracer_bin())"])
            if cfg.get("soup_edit") and not os.path.exists(SOUP):
                # the scene's level edit (doors opened), from the converted level
                st.start_sub("opening the doors (level_edit.py)")
                ed = cfg["soup_edit"]
                run.run(st, [sys.executable, "-u", "tools/meshbake/level_edit.py", ed[0], BASE_SOUP, SOUP] + ed[1:])
        go("build", do_build)
        fresh_needed = o.fresh or not os.path.exists(os.path.join(out, "palettes.json"))

        def do_sample(st):
            if not os.path.exists(lat):
                st.start_sub("walkable grid (lattice)")
                run.run(st, MB + ["lattice", SOUP, CFG, out])
            run.run(st, MB + ["sample", SOUP, CFG, out, "--nodes", str(o.sample_spots), "--tracer", tr])
        go("sample", do_sample, skip=None if fresh_needed else "cached")
        psun = ["--sun", ",".join(str(v) for v in cfg["palette_sun"])] if cfg.get("palette_sun") else []
        go("palette", MB + ["palette", out] + psun, skip=None if fresh_needed else "cached")
        tiles_needed = fresh_needed or not os.path.exists(os.path.join(out, "vocab.npy"))
        go("train", MB + ["train", out, "--k", str(o.tiles)], skip=None if tiles_needed else "cached")

        if o.restart_bake or fresh_needed or tiles_needed:
            for f in ("bake_progress.json", "layouts.npy", "layouts_b.npy", "layouts_b_full.npy", "bake_stats.npy"):
                p = os.path.join(out, f)
                if os.path.exists(p):
                    os.remove(p)
        L = json.load(open(lat))
        # grids over 65535 cells use the runtime's 32-bit cell index (FR_CELLS32, set by the pack)
        if L["nx"] * L["ny"] >= 1 << 24 or L["nx"] >= 32768 or L["ny"] >= 32768:
            raise RuntimeError("walkable grid %d x %d is over the runtime's cell index" % (L["nx"], L["ny"]))
        nnodes = L.get("nodes") or sum(v >= 0 for row in L["grid"] for v in row)
        start = L["start_node"] * 64
        S["bake"].title = "Bake: trace + tile-fit %s views" % format(nnodes * 64, ",")

        def bake_done(st):
            p = os.path.join(out, "pairsnap.json")
            if os.path.exists(p):
                r = json.load(open(p))
                st.note = "dither error %.3f/px" % r["dither_err_per_px"]
        prog = os.path.join(out, "bake_progress.json")
        if os.path.exists(prog) and json.load(open(prog))["nodes_done"] >= nnodes:
            go("bake", None, skip="already complete")
        else:
            go("bake", MB + ["bake", SOUP, CFG, out, "--tracer", tr, "--device", dv, "--max-b", str(o.max_b),
                             "--batch", "256", "--keep-truth"] + [str(v) for v in range(start, start + 64)],
               after=bake_done)
        go("preview", MB + ["preview", out] + [str(v) for v in range(start, start + 64, 8)])

        def do_pack(st):
            cmd = [sys.executable, "-u", "tools/freeroam/pack_persp.py", "-", os.path.join(out, "palettes.json"),
                   out, out, os.path.join(out, "pack"), "--cart-mib", str(cart),
                   "--start", str(cfg["start"][0]), str(-cfg["start"][1]), str(cfg["start"][2]),
                   "--walk", "128", "--strafe", "96", "--turn", "2.6", "--sprint", "2"] + MOTION[motion]
            margin = 2
            for attempt in range(4):
                try:
                    run.run(st, cmd)
                    break
                except RuntimeError as e:
                    if "data exceeds" not in str(e) or attempt == 3:
                        raise
                st.start_sub("over %d MiB: working out how much dither fits" % cart)
                cap, mean_after, mean_before = fit_cap(out, margin)
                st.start_sub("trimming dither to %d patches a view (%.0f -> %.0f on average)" % (
                    cap, mean_before, mean_after))
                run.run(st, MB + ["trim-b", out, "--max-b", str(cap)])
                st.note = "dither cut to %d/view to fit" % cap
                st.base, st.sub = 0.0, ""          # the pack's own steps run again
                margin += 4                        # if it still misses, leave more slack
            sz = os.path.getsize(os.path.join(out, "pack", "fr_data.bin"))
            st.note = ("%.1f MiB  " % (sz / 2 ** 20)) + st.note
        go("pack", do_pack)

        def do_rom(st):
            st.start_sub("compiling the runtime (GBDK) and laying out banks")
            run.run(st, ["bash", "tools/freeroam/build_freeroam_rom.sh", os.path.join(out, "pack"), ROM, str(cart)],
                    env_extra={"FR_MAIN": "main_fr_persp_gg.c"})
            st.note = ROM
        go("rom", do_rom)

        if o.copy_to:
            def do_copy(st):
                os.makedirs(o.copy_to, exist_ok=True)
                shutil.copy2(ROM, o.copy_to)
                pv = os.path.join(out, "preview")
                if os.path.isdir(pv):
                    shutil.copytree(pv, os.path.join(o.copy_to, "preview"), dirs_exist_ok=True)
                st.note = o.copy_to
            go("copy", do_copy)
        ui.draw()
        if live:
            sys.stdout.write("\x1b[?25h")
        s = style
        print("\n  %s%s Done%s in %s.  ROM: %s%s" % (s.green, s.icons["done"], s.reset,
                                                   fmt_t(time.time() - ui.t0), ROM,
                                                   ("  (copied to %s)" % o.copy_to) if o.copy_to else ""))
        print("  Previews: %s/preview   Log: %s\n" % (out, log_path))
        return 0
    except Stopped:
        if cur:
            cur.state = "stop"; cur.note = "stopped"
        ui.draw()
        if live:
            sys.stdout.write("\x1b[?25h")
        print("\n  %sStopped.%s Run again to carry on: the bake resumes from its last checkpoint.\n" % (
            style.yellow, style.reset))
        return 130
    except Exception as e:
        if cur:
            cur.state = "fail"; cur.t1 = time.time()
        ui.draw()
        if live:
            sys.stdout.write("\x1b[?25h")
        print("\n  %s%s %s failed.%s Last output:\n" % (style.red, style.icons["fail"], cur.title if cur else "", style.reset))
        for ln in str(e).splitlines()[-15:]:
            print("    " + ln)
        print("\n  Full log: %s\n" % log_path)
        return 1
    finally:
        if live:
            sys.stdout.write("\x1b[?25h")
            sys.stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
