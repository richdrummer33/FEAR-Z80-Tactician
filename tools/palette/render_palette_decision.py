#!/usr/bin/env python3
"""Render where the per-cell palette decision lands on a real frame.

The histogram in the probe report says how often each requirement set occurs,
but not where on screen -- and "every cell fits a palette" is a claim about
geometry, so it is worth seeing resolved against the frame that produced it.
Each 8x8 cell is coloured by which palette can hold it: either, only palette 0,
only palette 1, or neither (which would need a substitution).

Reads the dump written by ROOM_BUNDLE_PALETTE_PROBE_DUMP: probe-frame.ppm,
probe-owner.ppm and probe-cell-masks.txt.

Usage: render_palette_decision.py PALETTE_JSON DUMP_DIR OUT_PNG
"""
import json
import os
import sys

from PIL import Image, ImageDraw, ImageFont

SEM = ["BLACK", "CEILING", "FLOOR", "FAR", "MID", "NEAR", "FAR_MID", "MID_NEAR"]
SCALE = 3
FONT_DIR = "/usr/share/fonts/truetype/dejavu"
KEY = {"both": (214, 214, 222), "p0": (70, 120, 210),
       "p1": (226, 142, 52), "nudge": (212, 52, 64), "empty": (246, 246, 248)}


def font(size, bold=False):
    path = os.path.join(FONT_DIR,
                        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def name(b):
    if b < 8:
        return "amb:" + SEM[b]
    if b < 16:
        return "lit:" + SEM[b - 8]
    k = b - 16
    fam_stop, lit = divmod(k, 2)
    fam, stop = divmod(fam_stop, 5)
    return "hero:f%ds%d" % (fam, stop) + ("/LIT" if lit else "")


IDX = {name(b): b for b in range(80)}


def main():
    cfg_path, dump, out = sys.argv[1], sys.argv[2], sys.argv[3]
    cfg = json.load(open(cfg_path))
    masks_of = lambda key: sum(1 << IDX[s] for s in cfg[key]["entries"])
    p0, p1 = masks_of("palette0"), masks_of("palette1")

    tok = open(os.path.join(dump, "probe-cell-masks.txt")).read().split()
    cols, rows = int(tok[0]), int(tok[1])
    masks = [int(x) for x in tok[2:2 + cols * rows]]
    frame = Image.open(os.path.join(dump, "probe-frame.ppm")).convert("RGB")
    owner = Image.open(os.path.join(dump, "probe-owner.ppm")).convert("RGB")
    w, h = frame.size

    count = dict.fromkeys(KEY, 0)
    decision = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(decision)
    for i, m in enumerate(masks):
        x, y = (i % cols) * 8, (i // cols) * 8
        if not m:
            kind = "empty"
        else:
            fits0, fits1 = (m & ~p0) == 0, (m & ~p1) == 0
            kind = ("both" if fits0 and fits1 else
                    "p0" if fits0 else "p1" if fits1 else "nudge")
        count[kind] += 1
        draw.rectangle([x, y, x + 7, y + 7], fill=KEY[kind])

    up = lambda im: im.resize((w * SCALE, h * SCALE), Image.NEAREST)
    panels = [
        ("The frame as baked",
         "%d materials, %d shade stops, statue unlit"
         % (cfg["config"]["families"], cfg["config"]["ramp_stops"]), up(frame)),
        ("Statue vs room", "which owner each pixel belongs to", up(owner)),
        ("Palette picked per 8x8 cell",
         "blue = only palette 0 fits, orange = only palette 1, grey = either",
         up(decision)),
    ]
    pw, ph = w * SCALE, h * SCALE
    im = Image.new("RGB", (24 + len(panels) * (pw + 16), 150 + ph + 96),
                   (255, 255, 255))
    d = ImageDraw.Draw(im)
    m = cfg["measured"]
    d.text((24, 20), "%d materials x %d shade stops"
           % (cfg["config"]["families"], cfg["config"]["ramp_stops"]),
           font=font(24, True), fill=(26, 26, 30))
    d.text((24, 54), "%d colours over two 16-entry palettes. Exact optimum: "
                     "with %d colours each palette drops exactly 3, so every "
                     "drop-pair was enumerated."
           % (m["colours"], m["colours"]), font=font(13), fill=(104, 104, 116))
    d.text((24, 74), "%s of %s cells fit a palette outright; %d take a "
                     "one-stop substitution; %d are left unsatisfiable."
           % (format(m["fit_directly"], ","), format(m["cells"], ","),
              m["fit_after_substitution"], m["unsatisfied"]),
           font=font(13), fill=(104, 104, 116))
    for i, (label, sub, img) in enumerate(panels):
        x, y = 24 + i * (pw + 16), 150
        d.text((x, y - 46), label, font=font(14, True), fill=(40, 40, 46))
        d.text((x, y - 26), sub, font=font(11), fill=(124, 124, 136))
        im.paste(img, (x, y))
        d.rectangle([x, y, x + pw - 1, y + ph - 1], outline=(200, 200, 210))
    y = 150 + ph + 22
    d.text((24, y), "cells on this frame:   either palette %d    palette 0 only "
                    "%d    palette 1 only %d    needs a nudge %d"
           % (count["both"], count["p0"], count["p1"], count["nudge"]),
           font=font(13), fill=(60, 60, 70))
    d.text((24, y + 24), "Palette 0 carries all material families and drops the "
                         "floor shades. Palette 1 carries the full room and "
                         "drops the last family.", font=font(12),
           fill=(104, 104, 116))
    im.save(out)
    print("DECISION_RENDER out=%s cells=%d both=%d p0=%d p1=%d nudge=%d"
          % (out, cols * rows, count["both"], count["p0"], count["p1"],
             count["nudge"]))


main()
