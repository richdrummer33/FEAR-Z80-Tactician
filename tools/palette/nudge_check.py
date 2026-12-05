#!/usr/bin/env python3
"""Check a committed palette pair against the measured per-cell requirements.

The two palettes and the substitution table live in a JSON file rather than in
this script, so that the file the bake will read is the same one CI proves. The
exact solver (exact_bg_palettes.py) DERIVES a palette pair; this VERIFIES the
one that was committed, which is the direction that matters once the numbers
are quoted in docs.

A cell that fits neither palette outright is allowed one substitution per
missing colour: the colour is remapped along its own ramp, and only onto a
target already present in that same cell. That restriction is what keeps the
nudge safe -- the cell loses a shade boundary it was standing next to rather
than gaining a colour or shifting hue, and its colour count cannot grow.

Usage: nudge_check.py SETS_DIR FAMILIES [PALETTE_JSON]
Exits non-zero if any cell is left unsatisfiable.
"""
import json
import sys

SEM = ["BLACK", "CEILING", "FLOOR", "FAR", "MID", "NEAR", "FAR_MID", "MID_NEAR"]
DEFAULT_JSON = "assets/gg-hero/doomguy-bg-palettes.json"
CAP = 16


def bits(m):
    out = []
    i = 0
    while m:
        if m & 1:
            out.append(i)
        m >>= 1
        i += 1
    return out


def name(b):
    """Abstract colour id -> name. Ids are the probe's, not palette indices."""
    if b < 8:
        return "amb:" + SEM[b]
    if b < 16:
        return "lit:" + SEM[b - 8]
    k = b - 16
    fam_stop, lit = divmod(k, 2)
    fam, stop = divmod(fam_stop, 5)
    return "hero:f%ds%d" % (fam, stop) + ("/LIT" if lit else "")


IDX = {name(b): b for b in range(80)}


def mask_of(names):
    m = 0
    for s in names:
        if s not in IDX:
            sys.exit("unknown colour name %r" % s)
        m |= 1 << IDX[s]
    return m


def nudge(m, palette, sub):
    """Remap m's colours missing from `palette`, or return None if impossible."""
    out = m
    for b in bits(m & ~palette):
        t = sub.get(b)
        if t is None or not (m >> t) & 1:
            return None
        out = (out & ~(1 << b)) | (1 << t)
    return out if (out & ~palette) == 0 else None


def main():
    sets_dir = sys.argv[1]
    fam = int(sys.argv[2])
    cfg_path = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_JSON
    cfg = json.load(open(cfg_path))

    p0 = mask_of(cfg["palette0"]["entries"])
    p1 = mask_of(cfg["palette1"]["entries"])
    for label, p in (("palette0", p0), ("palette1", p1)):
        n = bin(p).count("1")
        if n > CAP:
            sys.exit("%s holds %d entries, hardware has %d" % (label, n, CAP))
    sub = {IDX[k]: IDX[v] for k, v in cfg["substitutions"].items()
           if not k.startswith("_")}

    rows = {}
    for line in open("%s/sets-%d.txt" % (sets_dir, fam)):
        a, b = line.split()
        rows[int(a)] = rows.get(int(a), 0) + int(b)
    total = sum(rows.values())
    universe = 0
    for m in rows:
        universe |= m

    print("%s: %d colours over %d sets, %d cells"
          % (cfg_path, len(bits(universe)), len(rows), total))
    hero_lit = [name(b) for b in bits(universe) if b >= 16 and (b - 16) % 2]
    if hero_lit:
        # The statue-unlit sweep runs last in export, after every lighting
        # pass. If it regresses, the lit variants reappear here and the colour
        # count jumps straight past what two palettes can hold -- so this is
        # worth failing on explicitly rather than letting it surface as a
        # mystery shortfall further down.
        sys.exit("statue is not unlit: hero lit variants present %s" % hero_lit)

    clean = nudged = fail = 0
    for m, c in sorted(rows.items(), key=lambda r: -r[1]):
        if (m & ~p0) == 0 or (m & ~p1) == 0:
            clean += c
        elif nudge(m, p0, sub) is not None or nudge(m, p1, sub) is not None:
            nudged += c
            print("  nudged x%d %s" % (c, sorted(name(b) for b in bits(m))))
        else:
            fail += c
            print("  FAIL   x%d %s" % (c, sorted(name(b) for b in bits(m))))
            print("         palette0 lacks %s  palette1 lacks %s"
                  % (sorted(name(b) for b in bits(m & ~p0)),
                     sorted(name(b) for b in bits(m & ~p1))))

    print("NUDGE_CHECK direct=%d nudged=%d unsatisfied=%d total=%d"
          % (clean, nudged, fail, total))
    m = cfg["measured"]
    if (clean, nudged, fail) != (m["fit_directly"], m["fit_after_substitution"],
                                 m["unsatisfied"]):
        sys.exit("measured block in %s is stale: file says %d/%d/%d"
                 % (cfg_path, m["fit_directly"], m["fit_after_substitution"],
                    m["unsatisfied"]))
    if fail:
        sys.exit("%d cells fit neither palette" % fail)
    print("NUDGE_CHECK_PASS")


main()
