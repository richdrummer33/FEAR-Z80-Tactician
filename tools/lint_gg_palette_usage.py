#!/usr/bin/env python3
"""Catch the two VDP palette mistakes that a build cannot catch.

Every ROM in this repository is compiled and then analysed statically. None is
ever executed, so a ROM that assembles perfectly and displays an empty,
wrongly-coloured room passes CI green. Both failures below did exactly that.

1. Sprites set up but never enabled.
   HIDE_SPRITES is `_sprites_OFF = 1`, and the ISR then writes the 0xD0 SAT
   terminator every frame. DISPLAY_ON only touches VDP R1 and does not clear
   it. A ROM that hides sprites during setup, writes sprite attributes, and
   never calls SHOW_SPRITES draws no sprites at all -- an empty room.

2. The background's second palette overwritten by the sprite palette.
   In GBDK 4.5.0 for SMS/GG:
       #define set_sprite_palette(first,nb,data) set_palette(1,1,data)
   It ignores both arguments and always writes palette 1. So
       set_bkg_palette(0, 2, bg);      // fills palette 0 AND palette 1
       set_sprite_palette(0, 1, spr);  // overwrites palette 1
   leaves every background tile that selects palette 1 -- which is every tile
   containing a lit pixel -- drawn in the sprite's colours.

The second is not really a coding slip. Background tiles may select either
palette; sprite patterns can only use the second one. So lit background tiles
and sprites both need palette 1 and cannot both have it. The lint reports it
as a conflict to resolve rather than a typo to correct, because resolving it
is a design decision: give the background both palettes and draw the hero in
it, or leave palette 1 to sprites and bake the background unlit.

Usage: lint_gg_palette_usage.py FILE...   (default: every src/*.c)
"""
import glob
import re
import sys

# A ROM main does not necessarily call set_sprite_tile itself: in the sprite
# LOD ROMs those calls live in the GENERATED pack (hero_sprite_lod_pack.c,
# emitted by build_hierarchical_sprite_lod_pack.py), and the main only drives
# it. So intent is read from the sprite setup the main DOES contain -- sprite
# size, a sprite palette load, or a call into a sprite pack -- rather than
# from the attribute writes, which may live in another translation unit.
SPRITE_WRITE = re.compile(r"\b(set_sprite_tile|set_sprite_prop|move_sprite|"
                          r"set_sprite_data|hide_sprite|SPRITES_8x8|"
                          r"SPRITES_8x16|set_sprite_palette|"
                          r"hero_lod_apply_view)\s*[\(;]")
BKG_PAL = re.compile(r"\bset_bkg_palette\s*\(\s*([^,]+),\s*([^,]+),")
SPR_PAL = re.compile(r"\bset_sprite_palette\s*\(")


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def check(path):
    raw = open(path, encoding="utf-8", errors="replace").read()
    src = strip_comments(raw)
    problems = []

    writes_sprites = bool(SPRITE_WRITE.search(src))
    hides = "HIDE_SPRITES" in src
    shows = "SHOW_SPRITES" in src
    if writes_sprites and hides and not shows:
        problems.append(
            "writes sprite attributes and calls HIDE_SPRITES, but never "
            "SHOW_SPRITES: _sprites_OFF stays set and the ISR terminates the "
            "sprite table every frame, so no sprite is drawn")

    # Only a background load that covers palette 1 can be clobbered: that is
    # first_palette 0 with nb_palettes 2, or first_palette 1 with any count.
    covers_pal1 = False
    for first, nb in BKG_PAL.findall(src):
        first, nb = first.strip().rstrip("uU"), nb.strip().rstrip("uU")
        if (first == "0" and nb not in ("0", "1")) or first == "1":
            covers_pal1 = True
    if covers_pal1 and SPR_PAL.search(src):
        problems.append(
            "loads palette 1 with set_bkg_palette and then calls "
            "set_sprite_palette, which expands to set_palette(1,1,...) and "
            "overwrites it: background tiles selecting palette 1 are drawn in "
            "the sprite's colours. Background tiles can use either palette but "
            "sprites can only use palette 1, so this is a conflict to resolve, "
            "not a call to reorder")
    return problems


WAIVERS = "tools/gg_palette_lint_waivers.json"


def main():
    import json
    import os
    paths = [a for a in sys.argv[1:] if not a.startswith("-")]
    paths = paths or sorted(glob.glob("src/*.c"))
    waived = {}
    if os.path.exists(WAIVERS):
        waived = json.load(open(WAIVERS)).get("palette1_conflict", {})
    bad = open_waived = 0
    for p in paths:
        for msg in check(p):
            # A waiver covers only the palette-1 conflict, which is a design
            # decision someone has to make. The sprite-enable failure is never
            # waivable: it has no upside and no trade-off.
            if "overwrites it" in msg and p in waived:
                print("%s: KNOWN %s" % (p, waived[p]))
                open_waived += 1
                continue
            print("%s: %s" % (p, msg))
            bad += 1
    print("GG_PALETTE_LINT files=%d problems=%d waived=%d"
          % (len(paths), bad, open_waived))
    return 1 if bad else 0


sys.exit(main())
