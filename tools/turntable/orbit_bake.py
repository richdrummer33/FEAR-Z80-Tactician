#!/usr/bin/env python3
"""Bake a ring of views of a camera orbiting the still statue.

The statue stays put and the camera circles it at radius R and eye height Z,
always facing it: N positions, view i at yaw step 256/N * i from the
turntable's camera (yaw 88). Each view is one ROOM_BUNDLE_TURNTABLE=1 bake
with ROOM_BUNDLE_TURNTABLE_CAM set, renamed tt-iii.*, so the ring goes
through tt_shade.py / tt_palettes.py / pack_turntable.py and the turntable
ROM unchanged (LEFT/RIGHT then orbit the camera). N must divide 256 for
the yaw to stay exact.

Usage: orbit_bake.py BAKER OUT_DIR N R Z [JOBS]
"""
import math
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

SX, SY, YAW0 = 78.0, 24.0, 88       # statue pivot; the turntable camera's yaw


def main():
    baker, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    n, r, z = int(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5])
    jobs = int(sys.argv[6]) if len(sys.argv) > 6 else os.cpu_count()
    if 256 % n:
        raise SystemExit("N must divide 256")
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    os.makedirs(out, exist_ok=True)

    def one(i):
        if os.path.exists("%s/tt-%03d.ids" % (out, i)):
            return
        yaw = (YAW0 + 256 * i // n) % 256
        th = yaw * 2 * math.pi / 256
        cx, cy = SX - r * math.cos(th), SY - r * math.sin(th)
        d = "%s/v%03d" % (out, i)
        os.makedirs(d, exist_ok=True)
        env = dict(os.environ, ROOM_BUNDLE_TURNTABLE="1",
                   ROOM_BUNDLE_TURNTABLE_CAM="%.3f,%.3f,%g,%d" % (cx, cy, z, yaw))
        log = subprocess.run([baker, d], env=env, capture_output=True, text=True,
                             cwd=root, check=True).stdout
        for e in ("cap", "fcov", "ids", "ppm"):
            os.replace("%s/tt-000.%s" % (d, e), "%s/tt-%03d.%s" % (out, i, e))
        with open("%s/view%03d.log" % (out, i), "w") as f:
            f.write("cam=%.3f,%.3f,%g,%d\n%s" % (cx, cy, z, yaw, log))
        shutil.rmtree(d)
    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(one, range(n)))


if __name__ == "__main__":
    main()
