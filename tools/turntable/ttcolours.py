"""Abstract colour ids (see tsp_host_composite_write_colour_ids) -> names and
Game Gear BGR444 colours, taken from the designed hardware palette
(tools/generated/hero_colour_palette.json, written by gg_palette_design.mjs).
"""
import json

SEM = ["BLACK", "CEILING", "FLOOR", "FAR", "MID", "NEAR", "FAR_MID", "MID_NEAR"]


def name(b):
    if b < 8:
        return "amb:" + SEM[b]
    if b < 16:
        return "lit:" + SEM[b - 8]
    fs, lit = divmod(b - 16, 2)
    f, s = divmod(fs, 5)
    return "hero:f%ds%d" % (f, s) + ("/LIT" if lit else "")


def gg_colours(design_path):
    """id -> (r,g,b) in 0..15 for every id the turntable can emit."""
    d = json.load(open(design_path))
    amb, lit = d["bg"]["static"]
    spr = d["sprite"]["static"]
    idx = d["spriteIndex"]
    out = {}
    for v in range(8):
        out[v] = tuple(amb[v])
        out[8 + v] = tuple(lit[v])
    for f in range(len(idx)):
        for s in range(5):
            c = tuple(spr[idx[f][s]])
            out[16 + (f * 5 + s) * 2] = c
            out[16 + (f * 5 + s) * 2 + 1] = c   # statue is baked unlit
    return out


def to8(c):
    return tuple(v * 17 for v in c)


def load_ids(path):
    data = open(path, "rb").read()
    assert len(data) == 160 * 144, (path, len(data))
    return data


def family(b):
    """Material family of a statue colour id, or -1 for a room colour."""
    return ((b - 16) // 2) // 5 if b >= 16 else -1


def swap_cost(rgb, v, k):
    """Cost of drawing colour v with colour k when a cell cannot have both
    v's palette and its other colours: squared 4-bit RGB distance, plus a
    large penalty for changing material (or statue <-> room), since a wrong
    hue on the silhouette reads far worse than a shade one stop off."""
    if v == k:
        return 0
    # Any change costs a flat 60 on top of its distance: one changed colour
    # breaks the shading at the cell's edge, which shows as an 8x8 block.
    d = 60 + sum((x - y) ** 2 for x, y in zip(rgb[v], rgb[k]))
    if family(v) != family(k):
        d += 300
    return d
