"""The whole program on the pretend Wio, with its own processor time counted.

    python full_sim.py ROOM tour           the 10 s tour at both display clocks, pictures checked against the PC's
    python full_sim.py ROOM walk           the whole route in one go at both clocks, for lcd_look.py
    python full_sim.py ROOM route [25|50]  the whole route, in pieces side by side; leaves ROOM/full/

The real drivers, loader and player run against wio_model.c's screen and card, on
time counted by qemu/m4_cycles.c. ROOM needs device.py first. Not a Wio.
"""
import json
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import device  # noqa: E402
import m4_sim  # noqa: E402
import wio_sim as sim  # noqa: E402

PIECES, OVER = 20, 3                    # walks side by side; each runs on a little into the next


def run(room, jobs, limit=900):
    D, out = os.path.join(room, "device"), os.path.join(room, "full")
    size = os.path.getsize(os.path.join(room, "sd.bin"))
    said = device.bash("set -e; " + device.card_image(size, m4_sim.wsl(D)) + "\nLIMIT=%d bash '%s' '%s' '%s' 20 %s"
                       % (limit, m4_sim.wsl(os.path.join(HERE, "full.sh")), m4_sim.wsl(D), m4_sim.wsl(out), " ".join(jobs)))
    for j in jobs:
        assert "%s exit 0" % j.split(":")[0] in said, j


def folder(room, name, start, **files):
    d = os.path.join(room, "full", name)
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "start.bin"), "wb").write(struct.pack("<3f", *start))
    for k, v in files.items():
        open(os.path.join(d, k + ".bin"), "wb").write(v)


def load(room, name):
    d = os.path.join(room, "full", name)
    os.replace(os.path.join(d, "model.bin"), os.path.join(d, "m4.bin"))
    fr, e = m4_sim.read(d)
    h = open(os.path.join(d, "cost.txt")).readline().split()
    e["cycles"], e["undecoded"] = int(h[2]), int(h[6])
    return fr, e


def check(room, name, fr, e, every):
    w = sim.Wio(room)
    J, same = w.J, []
    for f in [f for f in fr if f["kept"]][::every]:
        w.look(J["x0"] + f["x"] / 65536, J["y0"] + f["y"] / 65536, f["shown_yaw"], f["spot"], f["z"] / 65536, f["expo"])
        same.append(np.mean(w.fb == f["screen"]))
    assert min(same) > 0.99 and fr[-1]["errors"] == 0 and e["undecoded"] == 0 and e["sd_us"] == 0, (name, min(same), fr[-1]["errors"], e)
    return same


def tour(room):
    J = json.load(open(os.path.join(room, "spots.json")))
    x, y, yaw = J["start"]
    legs = b"".join(struct.pack("<2I", round(s * 1000), b) for s, b in sim.TOUR)
    ms = round(sum(s for s, _ in sim.TOUR) * 1000)
    for n in ("tour25", "tour50"):
        folder(room, n, (x - J["x0"], y - J["y0"], int(yaw / 360 * 65536)), tour=bytes(12) + legs)
    run(room, ["tour25:player:%d:p" % ms, "tour50:fast:%d:p" % ms])
    for n in ("tour25", "tour50"):
        fr, e = load(room, n)
        same = check(room, n, fr, e, 1)
        t = np.array([f["us"] for f in fr]) / 1e6
        gap = np.diff(t)
        busy = gap[gap < 0.15]
        print("%s: %d pictures, %.1f a second while drawing, slowest %.0f ms; %d compared, %.4f%% equal in the worst; "
              "program busy or polling %.0f%%, interrupts %.1f%%, stack %d bytes"
              % (n, len(fr), 1 / busy.mean(), gap.max() * 1000, len(same), 100 * min(same), 100 * e["cycles"] / 120 / (e["us"] + e["init_us"]),
                 100 * e["driver_us"] / (e["us"] + e["init_us"]), e["stack"]))


def pieces(room):
    J = json.load(open(os.path.join(room, "spots.json")))
    c = np.array(J["spots"])[:, :2]
    P = sim.path(J, c[np.argmin(c[:, 0])])
    cut = np.linspace(0, len(P) - 1, PIECES + 1).astype(int)
    return J, P, cut


def route(room, mhz):
    J, P, cut = pieces(room)
    jobs = []
    for k in range(PIECES):
        a, b = cut[k], min(cut[k + 1] + OVER, len(P) - 1)
        t = P[min(a + 6, len(P) - 1)]
        yaw = np.arctan2(-(t[1] - P[a][1]), t[0] - P[a][0]) / (2 * np.pi) % 1 * 65536 if k else J["start"][2] / 360 * 65536
        folder(room, "r%d_%02d" % (mhz, k), (*P[a], int(yaw)), path=P[a:b + 1].astype("<f4").tobytes())
        jobs.append("r%d_%02d:%s:200000:pr" % (mhz, k, {25: "player", 50: "fast"}[mhz]))
    run(room, jobs)
    n, secs, gaps, same, tiles, reads = 0, 0, [], [], 0, 0
    for k in range(PIECES):
        fr, e = load(room, "r%d_%02d" % (mhz, k))
        same += check(room, k, fr, e, 15)
        gaps += list(np.diff([f["us"] for f in fr]) / 1000)
        n, secs, tiles, reads = n + len(fr), secs + e["us"] / 1e6, tiles + e["tiles"], reads + e["held_us"]
    g = np.array(gaps)
    print("whole route, display at %d MHz: %.0f s walked, %d pictures, %.1f a second, typical gap %.0f ms, slowest 1%% over %.0f, worst %.0f; "
          "%d tiles, %d card blocks; %d pictures compared with the PC's, %.4f%% equal in the worst"
          % (mhz, secs, n, 1000 / g.mean(), np.median(g), np.percentile(g, 99), g.max(), tiles, reads, len(same), 100 * min(same)))
    json.dump({"pictures": n, "seconds": secs, "fps": 1000 / g.mean(), "median_ms": np.median(g), "p99_ms": np.percentile(g, 99), "worst_ms": g.max(),
               "tiles": tiles, "blocks": reads, "worst_equal": min(same)}, open(os.path.join(room, "full", "route%d.json" % mhz), "w"), indent=1)


def walk(room):
    J, P, _ = pieces(room)
    for n in ("walk25", "walk50"):
        folder(room, n, (*P[0], int(J["start"][2] / 360 * 65536)), path=P.astype("<f4").tobytes())
    run(room, ["walk25:player:200000:pr", "walk50:fast:200000:pr"])
    for n in ("walk25", "walk50"):
        fr, e = load(room, n)
        g = np.diff([f["us"] for f in fr]) / 1000
        print("%s: %d pictures in %.1f s, %.1f a second, worst gap %.0f ms; first picture %.1f s after switching on; %.4f%% equal in the worst of %d"
              % (n, len(fr), e["us"] / 1e6, 1000 / g.mean(), g.max(), e["init_us"] / 1e6, 100 * min(check(room, n, fr, e, 40)), len(fr[::40])))


if __name__ == "__main__":
    if sys.argv[2] == "tour":
        tour(sys.argv[1])
    elif sys.argv[2] == "walk":
        walk(sys.argv[1])
    else:
        route(sys.argv[1], int(sys.argv[3]) if len(sys.argv) > 3 else 25)
