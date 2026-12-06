#!/usr/bin/env python3
"""Pack a fixed-camera turntable bake into Game Gear tiles, palettes and a
per-angle upload stream, and emit it as GBDK C sources.

Input is the directory written by ROOM_BUNDLE_TURNTABLE=<n> (tt-NNN.ids), the
designed hardware palette, and the locked two-palette assignment
(assets/gg-hero/doomguy-bg-palettes.json).

How the screen is split:

  static cells    show the same tile under the same palette at every angle.
                  Written once at boot and never touched again.
  dynamic cells   everything else: the statue and the floor its shadow
                  sweeps. Rewritten every angle, row span by row span.

How VRAM is split (448 pattern slots below the name table at 0x3800):

  resident        static tiles, plus any dynamic-cell tile used by enough
                  angles that keeping it costs less than streaming it.
  buffer A / B    two equal halves for the streamed tiles. Angle i always
                  uploads into buffer (i & 1) while angle i-1, which lives in
                  the other buffer, stays on screen untouched. The name-table
                  spans are then rewritten in a single VBlank, so a half-drawn
                  angle is never visible.

Usage:
  pack_turntable.py DESIGN_JSON LOCK_JSON FRAME_DIR OUT_DIR [--step N]
                    [--upload-cap N]
"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ttcolours import gg_colours, load_ids, name  # noqa: E402

COLS, ROWS = 20, 18
SLOTS = 448                 # 0x3800 / 32: pattern RAM below the name table
NT_COL0, NT_ROW0 = 6, 3     # where the GG's 160x144 window sits in the 32x28 map


def parse():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("lock")
    ap.add_argument("frames")
    ap.add_argument("out")
    ap.add_argument("--step", type=int, default=1,
                    help="use every Nth baked angle")
    ap.add_argument("--first-cap", type=int, default=44,
                    help="tiles streamed in an angle's first frame, which "
                         "also carries the name-table swap")
    ap.add_argument("--upload-cap", type=int, default=56,
                    help="tiles streamed in each later frame")
    return ap.parse_args()


def rgb_dist(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b))


class Palettes:
    def __init__(self, design, lock):
        self.rgb = gg_colours(design)
        cfg = json.load(open(lock))
        by_name = {}
        for i in sorted(self.rgb):
            by_name.setdefault(name(i).replace("/LIT", ""), i)
        self.by_name = by_name
        self.lists = []
        for key in ("palette0", "palette1"):
            ids = [by_name[n] for n in cfg[key]["entries"]]
            assert len(ids) == 16, (key, len(ids))
            self.lists.append(ids)
        self.sub = {by_name[a]: by_name[b]
                    for a, b in cfg["substitutions"].items() if a in by_name}
        # id -> canonical id: hero LIT variants never occur (statue unlit),
        # but fold them anyway so a stray one cannot become a new colour.
        self.canon = {i: by_name[name(i).replace("/LIT", "")] for i in self.rgb}
        self.stats = dict(direct=0, substituted=0, nearest=0, nearest_px=0)

    def index_cell(self, px):
        """px: 64 canonical ids. Returns (palette, 64 entry indices)."""
        s = set(px)
        fits = [s <= set(l) for l in self.lists]
        if fits[0] or fits[1]:
            hero = any(v >= 16 for v in s)
            # Prefer the room palette for room-only cells and the material
            # palette for statue cells, so a cell's choice is stable across
            # angles and its tile dedupes.
            p = (0 if fits[0] else 1) if hero else (1 if fits[1] else 0)
            self.stats["direct"] += 1
            return p, [self.lists[p].index(v) for v in px]
        # The lock's one-stop substitution, only onto a colour already present.
        sub = [self.sub[v] if v in self.sub and self.sub[v] in s else v for v in px]
        s2 = set(sub)
        for p in (0, 1):
            if s2 <= set(self.lists[p]):
                self.stats["substituted"] += 1
                return p, [self.lists[p].index(v) for v in sub]
        # Last resort: nearest colour in whichever palette loses least.
        best = None
        for p in (0, 1):
            err, out, moved = 0, [], 0
            for v in px:
                if v in self.lists[p]:
                    out.append(self.lists[p].index(v))
                    continue
                k = min(range(16), key=lambda k: rgb_dist(
                    self.rgb[self.lists[p][k]], self.rgb[v]))
                err += rgb_dist(self.rgb[self.lists[p][k]], self.rgb[v])
                moved += 1
                out.append(k)
            if best is None or err < best[0]:
                best = (err, p, out, moved)
        self.stats["nearest"] += 1
        self.stats["nearest_px"] += best[3]
        return best[1], best[2]

    def cram(self):
        """32 GG CRAM words, 0x0BGR."""
        words = []
        for l in self.lists:
            for i in l:
                r, g, b = self.rgb[i]
                words.append((b << 8) | (g << 4) | r)
        return words


def encode_tile(idx):
    """64 palette indices -> 32 bytes of GG planar 4bpp."""
    out = bytearray()
    for y in range(8):
        row = idx[y * 8:(y + 1) * 8]
        for plane in range(4):
            b = 0
            for x in range(8):
                if row[x] >> plane & 1:
                    b |= 0x80 >> x
            out.append(b)
    return bytes(out)


def cells_of(ids, pal):
    out = []
    for cy in range(ROWS):
        for cx in range(COLS):
            px = [pal.canon[ids[(cy * 8 + y) * 160 + cx * 8 + x]]
                  for y in range(8) for x in range(8)]
            p, idx = pal.index_cell(px)
            out.append((p, encode_tile(idx)))
    return out


def main():
    a = parse()
    pal = Palettes(a.design, a.lock)
    files = sorted(glob.glob(os.path.join(a.frames, "tt-*.ids")))[::a.step]
    if len(files) % 2:
        raise SystemExit("need an even number of angles for A/B buffering")
    frames = [cells_of(load_ids(f), pal) for f in files]
    n = len(frames)

    static = [all(fr[c] == frames[0][c] for fr in frames) for c in range(COLS * ROWS)]
    # One span per row covering that row's dynamic cells.
    spans = []
    for cy in range(ROWS):
        xs = [cx for cx in range(COLS) if not static[cy * COLS + cx]]
        if xs:
            spans.append((cy, min(xs), max(xs) - min(xs) + 1))
    span_cells = [cy * COLS + cx for cy, x0, w in spans for cx in range(x0, x0 + w)]

    static_tiles = sorted({frames[0][c][1] for c in range(COLS * ROWS) if static[c]})
    # Tile -> how many angles use it in their span cells.
    freq = {}
    per_frame = []
    for fr in frames:
        u = {fr[c][1] for c in span_cells}
        per_frame.append(u)
        for t in u:
            freq[t] = freq.get(t, 0) + 1

    # Choose the resident set: static tiles first, then dynamic tiles in order
    # of use, keeping whichever prefix minimises the worst upload while
    # resident + 2 * worst still fits in pattern RAM.
    cand = sorted((t for t in freq if t not in set(static_tiles)),
                  key=lambda t: -freq[t])
    best = None
    resident = list(static_tiles)
    rset = set(resident)
    for k in range(len(cand) + 1):
        if k:
            resident.append(cand[k - 1])
            rset.add(cand[k - 1])
        worst = max(len(u - rset) for u in per_frame)
        if len(resident) + 2 * worst <= SLOTS:
            if best is None or worst < best[0] or (worst == best[0] and k < best[1]):
                best = (worst, k)
        if len(resident) > SLOTS:
            break
    if best is None:
        raise SystemExit("no resident split fits %d pattern slots" % SLOTS)
    if len(static_tiles) + best[1] > 255 or best[0] > 255:
        raise SystemExit("resident or per-angle tile count exceeds the ROM's 8-bit counters")
    worst, k = best
    resident = list(static_tiles) + cand[:k]
    rslot = {t: i for i, t in enumerate(resident)}
    buf_base = [len(resident), len(resident) + worst]

    def word(p, slot):
        return slot | (0x0800 if p else 0)

    stream = []
    for i, fr in enumerate(frames):
        upl, local = [], {}
        for c in span_cells:
            t = fr[c][1]
            if t not in rslot and t not in local:
                local[t] = buf_base[i & 1] + len(upl)
                upl.append(t)
        names = [word(fr[c][0], rslot[fr[c][1]] if fr[c][1] in rslot
                      else local[fr[c][1]]) for c in span_cells]
        stream.append((upl, names))

    # Boot name table: the 20x18 window, angle 0's words for span cells,
    # static words elsewhere.
    boot = []
    for c in range(COLS * ROWS):
        p, t = frames[0][c]
        boot.append(word(p, rslot[t] if t in rslot else None) if t in rslot else None)
    span_index = {c: j for j, c in enumerate(span_cells)}
    boot = [stream[0][1][span_index[c]] if c in span_index else boot[c]
            for c in range(COLS * ROWS)]
    assert all(w is not None for w in boot)

    uploads = [len(u) for u, _ in stream]
    vblanks = [1 if u <= a.first_cap else
               1 + -(-(u - a.first_cap) // a.upload_cap) for u in uploads]
    rom_stream = sum(len(u) * 32 + len(nm) * 2 for u, nm in stream)
    report = {
        "angles": n,
        "static_cells": sum(static),
        "span_cells": len(span_cells),
        "spans": len(spans),
        "static_tiles": len(static_tiles),
        "resident_tiles": len(resident),
        "buffer_tiles": worst,
        "pattern_slots_used": len(resident) + 2 * worst,
        "upload_per_angle": {"max": max(uploads), "min": min(uploads),
                             "mean": round(sum(uploads) / n, 1)},
        "frames_per_angle": max(vblanks),
        "first_cap": a.first_cap,
        "upload_cap": a.upload_cap,
        "stream_bytes": rom_stream,
        "palette_cells": pal.stats,
    }
    report["replay_mismatched_cells"] = replay(frames, resident, spans, span_cells,
                                               boot, stream, buf_base)
    os.makedirs(a.out, exist_ok=True)
    json.dump(report, open(os.path.join(a.out, "turntable_pack.json"), "w"), indent=2)
    print(json.dumps(report, indent=2))
    emit(a.out, pal.cram(), resident, spans, boot, stream, max(vblanks),
         a.first_cap, a.upload_cap)


def replay(frames, resident, spans, span_cells, boot, stream, buf_base):
    """Run the ROM's VRAM sequence on the host and compare every shown angle
    with the cells the bake asked for: resident tiles once, angle 0 into
    buffer A, boot name table, then for each angle upload into its own buffer
    and rewrite the spans. Returns the number of wrong cells over the loop."""
    vram = [None] * SLOTS
    for i, t in enumerate(resident):
        vram[i] = t
    nt = list(boot)

    def upload(i):
        u = stream[i][0]
        for k, t in enumerate(u):
            slot = buf_base[i & 1] + k
            assert slot < SLOTS, slot
            vram[slot] = t

    def check(i):
        bad = 0
        for c in range(COLS * ROWS):
            w = nt[c]
            want = frames[i][c]
            if (1 if w & 0x0800 else 0, vram[w & 0x1FF]) != want:
                bad += 1
        return bad

    upload(0)
    bad = check(0)
    n = len(stream)
    for step in range(1, n + 1):
        i = step % n
        upload(i)                       # into the buffer NOT on screen
        for j, c in enumerate(span_cells):
            nt[c] = stream[i][1][j]
        bad += check(i)
    return bad


def span_stream(spans, words):
    out, k = bytearray(), 0
    for row, x0, w in spans:
        addr = 0x3800 + ((NT_ROW0 + row) * 32 + NT_COL0 + x0) * 2
        out += bytes([addr & 0xFF, (addr >> 8) | 0x40, w * 2])
        for wd in words[k:k + w]:
            out += bytes([wd & 0xFF, wd >> 8])
        k += w
    assert k == len(words)
    return bytes(out)


def carray(data, per=16):
    data = list(data)
    return ",\n".join("    " + ",".join("0x%02X" % b for b in data[i:i + per])
                      for i in range(0, len(data), per))


def warray(data, per=12):
    data = list(data)
    return ",\n".join("    " + ",".join("0x%04X" % w for w in data[i:i + per])
                      for i in range(0, len(data), per))


def emit(out, cram, resident, spans, boot, stream, vblanks, first_cap, cap):
    n = len(stream)
    hdr = ["/* GENERATED by tools/turntable/pack_turntable.py -- do not edit. */",
           "#ifndef TURNTABLE_DATA_H", "#define TURNTABLE_DATA_H",
           "#include <stdint.h>", "#include <gbdk/platform.h>",
           "#define TT_ANGLES %du" % n,
           "#define TT_RESIDENT_TILES %du" % len(resident),
           "#define TT_SPANS %du" % len(spans),
           "#define TT_SPAN_CELLS %du" % sum(w for _, _, w in spans),
           "#define TT_VBLANKS_PER_ANGLE %du" % vblanks,
           "#define TT_FIRST_CAP %du" % first_cap,
           "#define TT_UPLOAD_CAP %du" % cap,
           "#define TT_NT_COL0 %du" % NT_COL0,
           "#define TT_NT_ROW0 %du" % NT_ROW0,
           "extern const uint16_t tt_cram[32];",
           "extern const uint8_t tt_resident[];",
           "extern const uint8_t tt_span_row[TT_SPANS];",
           "extern const uint8_t tt_span_x0[TT_SPANS];",
           "extern const uint8_t tt_span_w[TT_SPANS];",
           "extern const uint16_t tt_boot_names[%du];" % (COLS * ROWS),
           "/* Per angle: ROM bank, pointer to the uploaded tiles (32 bytes each),",
           " * their count, their first slot, and the span name words. */",
           "extern const void * const tt_bank_ref[TT_ANGLES];",
           "#define TT_BANK(i) ((uint8_t)(uint16_t)tt_bank_ref[i])",
           "extern const uint8_t * const tt_tiles[TT_ANGLES];",
           "/* Span stream: per span VRAM lo, hi|0x40, byte count, then the words. */",
           "extern const uint8_t * const tt_names[TT_ANGLES];",
           "extern const uint8_t tt_ntiles[TT_ANGLES];",
           "extern const uint16_t tt_first_slot[TT_ANGLES];",
           "#endif", ""]
    open(os.path.join(out, "turntable_data.h"), "w").write("\n".join(hdr))

    fixed = ["/* GENERATED by tools/turntable/pack_turntable.py -- do not edit. */",
             '#include "turntable_data.h"',
             "const uint16_t tt_cram[32] = {\n%s\n};" % warray(cram),
             "const uint8_t tt_resident[] = {\n%s\n};" % carray(b"".join(resident)),
             "const uint8_t tt_span_row[TT_SPANS] = {%s};" % ",".join(str(r) for r, _, _ in spans),
             "const uint8_t tt_span_x0[TT_SPANS] = {%s};" % ",".join(str(x) for _, x, _ in spans),
             "const uint8_t tt_span_w[TT_SPANS] = {%s};" % ",".join(str(w) for _, _, w in spans),
             "const uint16_t tt_boot_names[%d] = {\n%s\n};" % (COLS * ROWS, warray(boot))]
    for i in range(n):
        fixed.append("BANKREF_EXTERN(tt_angle_%03d)" % i)
        fixed.append("extern const uint8_t tt_tiles_%03d[];" % i)
        fixed.append("extern const uint8_t tt_names_%03d[];" % i)
    # BANK() is not a constant expression, but the address of the bank symbol
    # is; its low byte is the bank number.
    fixed.append("const void * const tt_bank_ref[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    &__bank_tt_angle_%03d" % i for i in range(n)))
    fixed.append("const uint8_t * const tt_tiles[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    tt_tiles_%03d" % i for i in range(n)))
    fixed.append("const uint8_t * const tt_names[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    tt_names_%03d" % i for i in range(n)))
    fixed.append("const uint8_t tt_ntiles[TT_ANGLES] = {%s};" % ",".join(
        str(len(u)) for u, _ in stream))
    first = []
    for i, (u, nm) in enumerate(stream):
        first.append(len(resident) + (i & 1) * max(len(x) for x, _ in stream))
    fixed.append("const uint16_t tt_first_slot[TT_ANGLES] = {%s};" % ",".join(
        str(f) for f in first))
    open(os.path.join(out, "turntable_fixed.c"), "w").write("\n".join(fixed) + "\n")

    for i, (u, nm) in enumerate(stream):
        s = ["/* GENERATED turntable angle %d of %d. */" % (i, n),
             "#pragma bank 255",
             '#include "turntable_data.h"',
             "BANKREF(tt_angle_%03d)" % i,
             "const uint8_t tt_tiles_%03d[] = {\n%s\n};" % (
                 i, carray(b"".join(u)) if u else "    0"),
             "const uint8_t tt_names_%03d[] = {\n%s\n};" % (i, carray(span_stream(spans, nm)))]
        open(os.path.join(out, "tt_angle_%03d.c" % i), "w").write("\n".join(s) + "\n")


if __name__ == "__main__":
    main()
