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

How VRAM is used (448 pattern slots below the name table at 0x3800):

  one shared pool. A tile the next angle still needs keeps its slot; the
  next angle's NEW tiles are written into slots the angle on screen does not
  use, so the picture is never disturbed while they stream in. Then only the
  name-table cells that change are rewritten, in a single VBlank, so a
  half-drawn angle is never visible. This needs any two consecutive angles to
  fit 448 tiles between them, which at 1.4 degree steps they do with room to
  spare -- far less than two full per-angle buffers would need.

  Slot assignment is deterministic (survivors stay put, new tiles take the
  lowest free slots), and the whole revolution is iterated to a fixed point,
  so the state after angle N-1 -> 0 is exactly the state the ROM boots with
  and the loop has no seam.

Usage:
  pack_turntable.py DESIGN_JSON LOCK_JSON FRAME_DIR OUT_DIR [--step N]
                    [--min-frames N] [--first-cap N] [--upload-cap N]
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
    ap.add_argument("--min-frames", type=int, default=1,
                    help="frames each angle is held at least; sets the turn "
                         "speed (60 / frames angle steps per second)")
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


def ordered_tiles(fr):
    seen, out = set(), []
    for _, t in fr:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def transition(state, tiles):
    """state: tile -> slot for the angle on screen. Returns the next angle's
    state and its uploads [(slot, tile)], sorted by slot."""
    used = set(state.values())
    nxt, ups = {}, []
    for t in tiles:
        if t in state:
            nxt[t] = state[t]
    free = (s for s in range(SLOTS) if s not in used)
    for t in tiles:
        if t not in nxt:
            slot = next(free, None)
            if slot is None:
                raise SystemExit("two consecutive angles exceed %d slots" % SLOTS)
            nxt[t] = slot
            ups.append((slot, t))
    ups.sort()
    return nxt, ups


def runs_of(ups):
    """[(slot, tile)] sorted -> [(first_slot, [tiles])] of consecutive slots."""
    out = []
    for slot, t in ups:
        if out and out[-1][0] + len(out[-1][1]) == slot and len(out[-1][1]) < 255:
            out[-1][1].append(t)
        else:
            out.append((slot, [t]))
    return out


def word(p, slot):
    return slot | (0x0800 if p else 0)


def main():
    a = parse()
    pal = Palettes(a.design, a.lock)
    files = sorted(glob.glob(os.path.join(a.frames, "tt-*.ids")))[::a.step]
    frames = [cells_of(load_ids(f), pal) for f in files]
    n = len(frames)
    tiles = [ordered_tiles(fr) for fr in frames]

    # Fixed point over the revolution: boot state == state after the wrap.
    boot = {t: i for i, t in enumerate(tiles[0])}
    for it in range(64):
        s = boot
        for i in list(range(1, n)) + [0]:
            s, _ = transition(s, tiles[i])
        if s == boot:
            break
        boot = s
    else:
        raise SystemExit("slot assignment did not settle to a periodic loop")
    iterations = it + 1

    states, uploads, prev = [None] * n, [None] * n, boot
    states[0] = boot
    for i in list(range(1, n)) + [0]:
        st, ups = transition(prev, tiles[i])
        if i == 0:
            assert st == boot
        states[i], uploads[i] = st, ups
        prev = st

    words = [[word(p, states[i][t]) for p, t in frames[i]] for i in range(n)]
    spans = []
    for i in range(n):
        prev_w = words[i - 1]
        sp = []
        for cy in range(ROWS):
            xs = [cx for cx in range(COLS)
                  if words[i][cy * COLS + cx] != prev_w[cy * COLS + cx]]
            for cx in xs:
                # Merge across gaps of up to 2 unchanged cells: rewriting a
                # word with its own value is cheaper than a new span header.
                if sp and sp[-1][0] == cy and cx - (sp[-1][1] + sp[-1][2]) <= 2:
                    sp[-1][2] = cx - sp[-1][1] + 1
                else:
                    sp.append([cy, cx, 1])
        spans.append(sp)

    up_n = [len(u) for u in uploads]
    need = [1 if u <= a.first_cap else
            1 + -(-(u - a.first_cap) // a.upload_cap) for u in up_n]
    fpa = max(max(need), a.min_frames)
    span_words = [sum(w for _, _, w in sp) for sp in spans]
    report = {
        "angles": n,
        "pool_slots_max": max(len(states[i - 1]) + len(uploads[i]) for i in range(n)),
        "tiles_per_angle_max": max(len(t) for t in tiles),
        "upload_per_angle": {"max": max(up_n), "min": min(up_n),
                             "mean": round(sum(up_n) / n, 1)},
        "upload_runs_max": max(len(runs_of(u)) for u in uploads),
        "name_words_per_angle": {"max": max(span_words),
                                 "mean": round(sum(span_words) / n, 1)},
        "name_spans_max": max(len(sp) for sp in spans),
        "frames_needed_per_angle": max(need),
        "frames_per_angle": fpa,
        "first_cap": a.first_cap,
        "upload_cap": a.upload_cap,
        "fixed_point_iterations": iterations,
        "palette_cells": pal.stats,
    }
    if report["name_spans_max"] > 255 or max(len(runs_of(u)) for u in uploads) > 255:
        raise SystemExit("span or run count exceeds the ROM's 8-bit counters")
    report["replay_mismatched_cells"] = replay(frames, boot, words, spans, uploads)
    os.makedirs(a.out, exist_ok=True)
    emit(a.out, pal.cram(), boot, words[0], spans, words, uploads, fpa,
         a.first_cap, a.upload_cap, report)
    json.dump(report, open(os.path.join(a.out, "turntable_pack.json"), "w"), indent=2)
    print(json.dumps(report, indent=2))


def replay(frames, boot, words, spans, uploads):
    """Run the ROM's VRAM sequence on the host -- boot image, then for every
    angle its uploads followed by its changed spans -- around the loop twice,
    and count cells whose (palette, tile) differs from the bake. Also checks
    that no upload ever lands on a slot the angle on screen is using."""
    vram = [None] * SLOTS
    for t, s in boot.items():
        vram[s] = t
    nt = list(words[0])
    n = len(frames)
    bad = 0

    def check(i):
        return sum(1 for c in range(COLS * ROWS)
                   if (1 if nt[c] & 0x0800 else 0, vram[nt[c] & 0x1FF]) != frames[i][c])

    bad += check(0)
    for step in range(1, 2 * n + 1):
        i = step % n
        on_screen = {w & 0x1FF for w in nt}
        for slot, t in uploads[i]:
            if slot in on_screen:
                bad += 1000000      # would corrupt the visible picture
            vram[slot] = t
        for cy, x0, w in spans[i]:
            for cx in range(x0, x0 + w):
                nt[cy * COLS + cx] = words[i][cy * COLS + cx]
        bad += check(i)
    return bad


def carray(data, per=16):
    data = list(data)
    return ",\n".join("    " + ",".join("0x%02X" % b for b in data[i:i + per])
                      for i in range(0, len(data), per))


def warray(data, per=12):
    data = list(data)
    return ",\n".join("    " + ",".join("0x%04X" % w for w in data[i:i + per])
                      for i in range(0, len(data), per))


def name_stream(spans, words):
    out = bytearray([len(spans)])
    for row, x0, w in spans:
        addr = 0x3800 + ((NT_ROW0 + row) * 32 + NT_COL0 + x0) * 2
        out += bytes([addr & 0xFF, (addr >> 8) | 0x40, w * 2])
        for cx in range(x0, x0 + w):
            wd = words[row * COLS + cx]
            out += bytes([wd & 0xFF, wd >> 8])
    return bytes(out)


def upload_stream(ups):
    out = bytearray()
    for slot, ts in runs_of(ups):
        addr = slot * 32
        out += bytes([addr & 0xFF, (addr >> 8) | 0x40, len(ts)])
        out += b"".join(ts)
    return bytes(out)


def emit(out, cram, boot, boot_words, spans, words, uploads, fpa, first_cap,
         cap, report):
    n = len(words)
    boot_ups = sorted((s, t) for t, s in boot.items())
    hdr = ["/* GENERATED by tools/turntable/pack_turntable.py -- do not edit. */",
           "#ifndef TURNTABLE_DATA_H", "#define TURNTABLE_DATA_H",
           "#include <stdint.h>", "#include <gbdk/platform.h>",
           "#define TT_ANGLES %du" % n,
           "#define TT_FRAMES_PER_ANGLE %du" % fpa,
           "#define TT_FIRST_CAP %du" % first_cap,
           "#define TT_UPLOAD_CAP %du" % cap,
           "#define TT_NT_COL0 %du" % NT_COL0,
           "#define TT_NT_ROW0 %du" % NT_ROW0,
           "extern const uint16_t tt_cram[32];",
           "/* Boot: upload runs (VRAM lo, hi|0x40, tile count, tiles) for",
           " * angle 0's whole pool, and its full 20x18 name table. */",
           "#define TT_BOOT_RUNS %du" % len(runs_of(boot_ups)),
           "extern const uint8_t tt_boot_tiles[];",
           "extern const uint16_t tt_boot_names[%du];" % (COLS * ROWS),
           "/* Per angle: ROM bank; upload runs as above and their count; the",
           " * changed name-table spans (span count, then per span VRAM lo,",
           " * hi|0x40, byte count, words). */",
           "extern const void * const tt_bank_ref[TT_ANGLES];",
           "#define TT_BANK(i) ((uint8_t)(uint16_t)tt_bank_ref[i])",
           "extern const uint8_t * const tt_up[TT_ANGLES];",
           "extern const uint8_t tt_up_runs[TT_ANGLES];",
           "extern const uint8_t * const tt_names[TT_ANGLES];",
           "#endif", ""]
    open(os.path.join(out, "turntable_data.h"), "w").write("\n".join(hdr))

    fixed = ["/* GENERATED by tools/turntable/pack_turntable.py -- do not edit. */",
             '#include "turntable_data.h"',
             "const uint16_t tt_cram[32] = {\n%s\n};" % warray(cram)]
    for i in range(n):
        fixed.append("BANKREF_EXTERN(tt_angle_%03d)" % i)
        fixed.append("extern const uint8_t tt_up_%03d[];" % i)
        fixed.append("extern const uint8_t tt_names_%03d[];" % i)
    # BANK() is not a constant expression, but the address of the bank symbol
    # is; its low byte is the bank number.
    fixed.append("const void * const tt_bank_ref[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    &__bank_tt_angle_%03d" % i for i in range(n)))
    fixed.append("const uint8_t * const tt_up[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    tt_up_%03d" % i for i in range(n)))
    fixed.append("const uint8_t tt_up_runs[TT_ANGLES] = {%s};" % ",".join(
        str(len(runs_of(u))) for u in uploads))
    fixed.append("const uint8_t * const tt_names[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    tt_names_%03d" % i for i in range(n)))
    open(os.path.join(out, "turntable_fixed.c"), "w").write("\n".join(fixed) + "\n")

    boot_src = ["/* GENERATED turntable boot image. */",
                "#pragma bank 255",
                '#include "turntable_data.h"',
                "BANKREF(tt_boot)",
                "const uint8_t tt_boot_tiles[] = {\n%s\n};" % carray(upload_stream(boot_ups)),
                "const uint16_t tt_boot_names[%d] = {\n%s\n};" % (COLS * ROWS, warray(boot_words))]
    open(os.path.join(out, "tt_boot.c"), "w").write("\n".join(boot_src) + "\n")
    hdr2 = open(os.path.join(out, "turntable_data.h")).read().replace(
        "#endif\n", "BANKREF_EXTERN(tt_boot)\n#endif\n")
    open(os.path.join(out, "turntable_data.h"), "w").write(hdr2)

    for i in range(n):
        s = ["/* GENERATED turntable angle %d of %d. */" % (i, n),
             "#pragma bank 255",
             '#include "turntable_data.h"',
             "BANKREF(tt_angle_%03d)" % i,
             "const uint8_t tt_up_%03d[] = {\n%s\n};" % (
                 i, carray(upload_stream(uploads[i])) or "    0"),
             "const uint8_t tt_names_%03d[] = {\n%s\n};" % (
                 i, carray(name_stream(spans[i], words[i])))]
        open(os.path.join(out, "tt_angle_%03d.c" % i), "w").write("\n".join(s) + "\n")
    report["rom_stream_bytes"] = sum(len(upload_stream(u)) + len(name_stream(sp, w))
                                     for u, sp, w in zip(uploads, spans, words))


if __name__ == "__main__":
    main()
