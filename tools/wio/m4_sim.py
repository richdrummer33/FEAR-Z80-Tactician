"""Run the player's real ARM code on an emulated Cortex-M4 and count its cycles.

    python m4_sim.py ROOM            check the pictures, count, compare with the PC simulation
    python m4_sim.py ROOM --quick    only the expected case

Needs WSL with qemu/setup.sh done once. The CPU is counted instruction by
instruction from ARM's tables; the LCD wire and the card are the same pretend
ones as in wio_sim.py. Not a Wio: see README.md.
"""
import json
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import wio_sim as sim

HERE = os.path.dirname(os.path.abspath(__file__))
MHZ = 120
# name: flash cost of a cache miss in cycles, LCD Hz, card bytes/s, card jump us, walking speed
CASES = {
    "expected": (10, 50e6, 2e6, 1000, 120),
    "instant flash, as cyclebench-m4 counts": (0, 50e6, 2e6, 1000, 120),
    "LCD 60 MHz": (10, 60e6, 2e6, 1000, 120),
    "slow card: 1 MB/s, 2 ms a jump": (10, 50e6, 1e6, 2000, 120),
    "Doom's walking speed (291 units/s)": (10, 50e6, 2e6, 1000, 291),
}


def wsl(p):
    p = os.path.abspath(p).replace("\\", "/")
    return "/mnt/" + p[0].lower() + p[2:]


def run(room, name, case):
    out = os.path.join(room, "m4", "".join(c if c.isalnum() else "_" for c in name)[:24])
    os.makedirs(out, exist_ok=True)
    J = json.load(open(os.path.join(room, "spots.json")))
    x, y, yaw = J["start"]
    with open(os.path.join(out, "tour.bin"), "wb") as f:
        f.write(np.array([x - J["x0"], y - J["y0"], int(yaw / 360 * 65536)], "<f4").tobytes())
        f.write(np.array([[round(s * 1000), b] for s, b in sim.TOUR], "<u4").tobytes())
    r = subprocess.run(["wsl.exe", "-e", "bash", wsl(os.path.join(HERE, "qemu", "run.sh")), wsl(room), wsl(out)]
                       + [str(int(v)) for v in case] + ["9"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("%s failed (%d)\n%s%s" % (name, r.returncode, r.stdout, r.stderr))
    return out, r.stdout + r.stderr


def compare(w, J, f):
    """Share of a chip picture's pixels that the PC draws alike. Turning, the panel slides a picture while it
    is being drawn, by even columns, so each column must match the PC's for one of the yaws on the way."""
    best = np.zeros(320)
    for k in sorted(range(-32, 33, 2), key=abs):         # columns slid since: 64 yaw units each
        w.look(J["x0"] + f["x"] / 65536, J["y0"] + f["y"] / 65536, (f["shown_yaw"] - 64 * k) & 65535, f["spot"], f["z"] / 65536, f["expo"])
        a, b = max(0, -k), min(320, 320 - k)
        best[a:b] = np.maximum(best[a:b], np.mean(w.fb[:, a + k:b + k] == f["screen"][:, a:b], 0))
        if k == 0:
            whole = best.mean()
        if best.min() == 1:
            break
    return best.mean(), whole


def read(out):
    b = np.fromfile(os.path.join(out, "m4.bin"), "<u4")
    frames, i = [], 0
    while b[i] != 0xFFFFFFFF:
        r = dict(zip("us took frame drew x y z yaw shown_yaw spot kept spots tiles errors buttons".split(), map(int, b[i:i + 15])))
        i += 15
        r["expo"], r["spot"] = r["spot"] >> 16, r["spot"] & 0xFFFF
        for k in "xy":                  # a little below 0 is on the grid too
            r[k] -= (r[k] >> 31) << 32
        if r["kept"]:
            r["screen"] = b[i:i + 38400].view("<u2").reshape(320, 240).T.byteswap()
            i += 38400
        frames.append(r)
    end = dict(zip("us held_us lcd_us sd_us bad passes sd_bytes stack ram init_us driver_us held tiles".split(), map(int, b[i + 1:i + 14])))
    return frames, end


def costs(out):
    """Cycles by function, inlined ones apart. Library code goes under its own name."""
    where, cur = {}, None
    L = open(os.path.join(out, "lines.txt")).read().split("\n")
    i = 0
    while i < len(L) and L[i]:
        if L[i].startswith("0x"):
            cur = int(L[i], 16)
            i += 1
            where.setdefault(cur, L[i] if "wio_player.c" in L[i + 1] else "library " + L[i])
        i += 2 if not L[i].startswith("0x") else 0
    c, runs, head = Counter(), Counter(), None
    for s in open(os.path.join(out, "cost.txt")):
        if s[0] == "#":
            head = dict(zip(s.split()[1::2], map(int, s.split()[2::2])))
            continue
        a, k, n = s.split()
        c[where.get(int(a, 16), "?")] += int(n)
        runs[where.get(int(a, 16), "?")] += int(k)
    assert abs(sum(c.values()) - head["cycles"]) <= 3, (sum(c.values()), head)
    return c, runs, head


def report(room, name, out, check):
    fr, e = read(out)
    c, runs, head = costs(out)
    assert e["bad"] == 0 and fr[-1]["errors"] == 0 and head["undecoded"] == 0, (e, head)
    ms = np.array([f["took"] for f in fr]) / 1000
    walking = sum(s for s, b in sim.TOUR if b & (sim.UP | sim.DOWN | sim.A | sim.B))
    J = json.load(open(os.path.join(room, "spots.json")))
    r = {"fps while drawing": 1000 / ms.mean(), "slowest frame ms": ms.max(), "new spots/s walking": fr[-1]["spots"] / walking,
         "turn waits ms in all": e["held_us"] / 1000, "card busy %": 100 * e["sd_us"] / e["us"], "LCD busy %": 100 * e["lcd_us"] / e["us"]}
    frames, tiles = fr[-1]["frame"], e["tiles"]
    pixels = c["draw_wall"] + c["draw_floor"]
    r["cycles/pixel"] = pixels / (frames * 76800)
    r["instructions/pixel"] = (runs["draw_wall"] + runs["draw_floor"]) / (frames * 76800)
    around = sum(c[k] for k in ("draw", "draw_column", "find_owners", "eye_shift", "runs_of", "nearness", "clampf"))
    r["pixel loops ms/frame"], r["warp set-up ms/frame"] = pixels / frames / MHZ / 1000, around / frames / MHZ / 1000
    lz = sum(v for k, v in c.items() if k in ("lz4_unpack", "library memcpy"))
    r["unpack ms/slice"] = lz / tiles / MHZ / 1000
    r["cache misses"] = head["misses"]
    r["end"] = [round(fr[-1][k] / 65536, 2) for k in "xy"] + [fr[-1]["yaw"]]
    if check:
        w = sim.Wio(room)               # the same C, built for this PC (and checked there against the bake)
        kept, same = [f for f in fr if f["kept"]], []
        for f in kept:
            w.look(J["x0"] + f["x"] / 65536, J["y0"] + f["y"] / 65536, f["shown_yaw"], f["spot"], f["z"] / 65536, f["expo"])
            same.append(np.mean(w.fb == f["screen"]))
        print("ARM pictures against the PC build's: %d checked, %.4f%% of pixels equal on average, %.4f%% in the worst"
              % (len(kept), 100 * np.mean(same), 100 * min(same)))
        assert min(same) > 0.99
        print("memory: player %d bytes, stack peak %d bytes (test frame included); passes %d; start-up %.0f ms"
              % (e["ram"], e["stack"], e["passes"], e["init_us"] / 1000))
        t = sum(c.values())
        print("cycles by function:", ", ".join("%s %.1f%%" % (k, 100 * v / t) for k, v in c.most_common(9)))
    print("\n" + name)
    print("   " + "  ".join("%s %s" % (k, v if isinstance(v, (list, int)) else "%.2f" % v) for k, v in r.items()))
    return r


def main():
    room = sys.argv[1]
    names = list(CASES)[:1] if "--quick" in sys.argv else list(CASES)
    with ThreadPoolExecutor(5) as ex:
        outs = list(ex.map(lambda n: run(room, n, CASES[n]), names))
    print(outs[0][1].strip())
    res = {n: report(room, n, o[0], n == names[0]) for n, o in zip(names, outs)}
    json.dump(res, open(os.path.join(room, "m4", "results.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
