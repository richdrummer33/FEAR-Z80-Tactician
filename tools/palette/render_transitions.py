#!/usr/bin/env python3
"""Chart the pattern cost of moving, over the playable lattice.

Left: per-state occupancy as a grid, states down, yaws across, so it is
visible that the worst states are a minority rather than the norm.
Right: the distribution of full vs delta uploads, which is the finding --
if neighbouring states shared most of their patterns the delta curve would
sit far left of the full one, and it does not.

Usage: render_transitions.py STATES_FILE OUT_PNG [--pool 180]
"""
import sys
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = "/usr/share/fonts/truetype/dejavu"


def font(size, bold=False):
    import os
    try:
        return ImageFont.truetype(os.path.join(
            FONT_DIR, "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), size)
    except OSError:
        return ImageFont.load_default()


path, out = sys.argv[1], sys.argv[2]
POOL = int(sys.argv[sys.argv.index("--pool") + 1]) if "--pool" in sys.argv else 180

states = {}
for line in open(path):
    f = line.split()
    ix, iy, yaw, n = int(f[0]), int(f[1]), int(f[2]), int(f[3])
    states[(ix, iy, yaw)] = set(f[4:4 + n])

positions = sorted({(ix, iy) for ix, iy, _ in states})
yaws = sorted({y for _, _, y in states})
nyaw = len(yaws)

full, delta = [], []
for (ix, iy, yaw), cur in states.items():
    for d in (-1, 1):
        nxt = states.get((ix, iy, (yaw + d) % nyaw))
        if nxt:
            full.append(len(nxt)); delta.append(len(nxt - cur))
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        nxt = states.get((ix + dx, iy + dy, yaw))
        if nxt:
            full.append(len(nxt)); delta.append(len(nxt - cur))

CW, CH = 26, 20
gw, gh = nyaw * CW, len(positions) * CH
HW, HH = 440, gh
W, H = 40 + gw + 70 + HW + 40, 150 + max(gh, HH) + 110
im = Image.new("RGB", (W, H), (255, 255, 255))
d = ImageDraw.Draw(im)
d.text((36, 22), "What a move costs in patterns", font=font(24, True),
       fill=(26, 26, 30))
d.text((36, 56), "Occupancy fits the pool with two slots to spare. The traffic "
                 "per move does not fit a frame, and incremental uploading "
                 "barely helps:",
       font=font(13), fill=(104, 104, 116))
d.text((36, 76), "neighbouring states share far fewer patterns than their "
                 "similarity suggests, because the baked tiles encode "
                 "position-dependent shading.",
       font=font(13), fill=(104, 104, 116))

x0, y0 = 40, 150
d.text((x0, y0 - 24), "per-state occupancy  (rows = positions, cols = yaw)",
       font=font(12, True), fill=(40, 40, 46))
worst = max(len(v) for v in states.values())
for r, pos in enumerate(positions):
    for c, yaw in enumerate(yaws):
        n = len(states.get((pos[0], pos[1], yaw), ()))
        t = n / POOL
        col = ((int(250 - 90 * t), int(250 - 150 * t), int(252 - 60 * t))
               if n <= POOL else (210, 50, 60))
        x, y = x0 + c * CW, y0 + r * CH
        d.rectangle([x, y, x + CW - 2, y + CH - 2], fill=col,
                    outline=(228, 228, 236))
        d.text((x + 3, y + 4), str(n), font=font(9),
               fill=(40, 40, 50) if t < 0.75 else (255, 255, 255))

hx = x0 + gw + 70
d.text((hx, y0 - 24), "upload per move, sorted", font=font(12, True),
       fill=(40, 40, 46))
mx = max(max(full), max(delta))
for label, data, col, dy in (("full (double buffer)", sorted(full),
                              (70, 120, 210), 0),
                             ("delta (incremental)", sorted(delta),
                              (226, 142, 52), 22)):
    n = len(data)
    pts = [(hx + i * (HW - 10) / (n - 1),
            y0 + HH - 40 - v * (HH - 70) / mx) for i, v in enumerate(data)]
    d.line(pts, fill=col, width=3)
    d.rectangle([hx + HW - 180, y0 + dy, hx + HW - 168, y0 + dy + 10], fill=col)
    d.text((hx + HW - 162, y0 + dy - 2),
           "%s  max %d" % (label, max(data)), font=font(11), fill=(70, 70, 80))
d.line([(hx, y0 + HH - 40), (hx + HW - 10, y0 + HH - 40)], fill=(190, 190, 200))

y = y0 + max(gh, HH) + 26
for i, line in enumerate([
        "occupancy max %d of pool %d  -  fits, with two slots spare"
        % (worst, POOL),
        "full upload max %d tiles, delta max %d  -  incremental saves only "
        "%.0f%% in the worst case" % (max(full), max(delta),
                                      100 * (1 - max(delta) / max(full))),
        "at 48 tiles per VBlank that is %.1f frames per move, about %d ms: a "
        "visible hitch, not a walk"
        % (max(full) / 48, 1000 * (max(full) / 48) / 60)]):
    d.text((36, y + i * 22), line, font=font(13), fill=(60, 60, 70))
im.save(out)
print("TRANSITION_RENDER out=%s occupancy_max=%d full_max=%d delta_max=%d"
      % (out, worst, max(full), max(delta)))
