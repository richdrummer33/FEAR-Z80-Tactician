#!/usr/bin/env python3
"""Contact sheet of turntable frames, rendered from their colour ids.

Usage: contact_sheet.py DESIGN_JSON FRAME_DIR OUT_PNG [COLS] [SCALE]
"""
import glob
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ttcolours import gg_colours, load_ids, to8  # noqa: E402


def frame_image(ids, pal):
    im = Image.new("RGB", (160, 144))
    im.putdata([to8(pal[v]) for v in ids])
    return im


def main():
    design, d, out = sys.argv[1:4]
    cols = int(sys.argv[4]) if len(sys.argv) > 4 else 4
    scale = int(sys.argv[5]) if len(sys.argv) > 5 else 2
    pal = gg_colours(design)
    files = sorted(glob.glob(os.path.join(d, "tt-*.ids")))
    rows = (len(files) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (160 * scale + 4), rows * (144 * scale + 4)),
                      (255, 255, 255))
    for i, f in enumerate(files):
        im = frame_image(load_ids(f), pal).resize((160 * scale, 144 * scale),
                                                  Image.NEAREST)
        sheet.paste(im, ((i % cols) * (160 * scale + 4), (i // cols) * (144 * scale + 4)))
    sheet.save(out)
    print("CONTACT_SHEET", out, len(files))


if __name__ == "__main__":
    main()
