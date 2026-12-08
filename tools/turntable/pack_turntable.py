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

How VRAM is used (475 tile slots: the 448 below the name table at 0x3800,
plus the name-table rows and sprite-table bytes the Game Gear never reads):

  one shared pool. A tile the next angle still needs keeps its slot; the
  next angle's NEW tiles are written into slots the angle on screen does not
  use, so the picture is never disturbed while they stream in. Then only the
  name-table cells that change are rewritten, in a single VBlank, so a
  half-drawn angle is never visible. This needs any two consecutive angles to
  fit the pool between them.

  Slots are assigned per arc -- a stretch of consecutive angles a tile is on
  screen, from the frame it is uploaded to its last angle -- by colouring
  those arcs around the revolution (assign_slots). That is periodic by
  construction, so the loop has no seam and the boot image is simply angle
  0's slots.

Two temporal phases (tools/turntable/tt_shade.py): when tt-NNN.a.ids and
tt-NNN.b.ids exist, every angle is two pictures shown on alternate frames.
Both phases' tiles count as the angle's set, so the next angle's uploads stay
clear of either, and per angle there are two more span streams that flip the
cells that differ between the phases. The swap always goes from phase B of
one angle to phase A of the next, so frames per angle is even.

Usage:
  pack_turntable.py DESIGN_JSON LOCK_JSON FRAME_DIR OUT_DIR [--step N]
                    [--min-frames N] [--hold N] [--first-cap N] [--upload-cap N]

LOCK_JSON is the palette pair: the free-walk lock, or one solved for this
bake by tools/turntable/tt_palettes.py.
"""
import argparse
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ttcolours import gg_colours, load_ids, name, swap_cost  # noqa: E402

COLS, ROWS = 20, 18
SLOTS = 512                 # tile indices a name word can address
# Pattern RAM below the name table (0x3800 / 32 = 448 slots), plus the parts
# of the name table the Game Gear never shows: its 160x144 window is rows
# 3-20 of the map, so rows 0-2 (0x3800-0x38BF) and rows 21-27 (0x3D40-0x3EFF)
# can hold tiles. 0x3F00 is the sprite table, but no sprite is used: only its
# first byte (the 0xD0 terminator) is ever read, so slot 504 stays clear and
# 505-511 (0x3F20-0x3FFF) are free too.
FREE_SLOTS = (list(range(448)) + list(range(448, 454)) + list(range(490, 504))
              + list(range(505, 512)))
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
    ap.add_argument("--hold", type=int, default=0,
                    help="force frames per angle, overriding the estimate "
                         "from the caps (check g_tt_late in the emulator)")
    ap.add_argument("--upload-cap", type=int, default=56,
                    help="tiles streamed in each later frame")
    ap.add_argument("--entries", type=int, default=0,
                    help="also emit an entry point every N angles: all of the "
                         "angle's tiles and its full name table, for jumping "
                         "to it from elsewhere (another ring of views)")
    ap.add_argument("--prefix", default="tt",
                    help="symbol prefix, so several packs can link into one "
                         "ROM (tt keeps turntable_data.h; others write "
                         "<prefix>_data.h)")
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
                k = min(range(16), key=lambda k: swap_cost(
                    self.rgb, v, self.lists[p][k]))
                err += swap_cost(self.rgb, v, self.lists[p][k])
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


def cells_of(ids, pal, shown=None):
    """ids -> [(palette, tile)] per cell. If shown is a list, it receives the
    160x144 colour ids as they will actually appear (after any substitution
    or nearest-colour fallback), for the emulator check."""
    out = []
    eff = [0] * (160 * 144)
    for cy in range(ROWS):
        for cx in range(COLS):
            px = [pal.canon[ids[(cy * 8 + y) * 160 + cx * 8 + x]]
                  for y in range(8) for x in range(8)]
            p, idx = pal.index_cell(px)
            out.append((p, encode_tile(idx)))
            for k in range(64):
                eff[(cy * 8 + k // 8) * 160 + cx * 8 + k % 8] = pal.lists[p][idx[k]]
    if shown is not None:
        shown[:] = eff
    return out


def ordered_tiles(fr):
    seen, out = set(), []
    for _, t in fr:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


class SlotsExhausted(Exception):
    pass


def fit_phases(framesA, framesB, limit):
    """Make every pair of consecutive angles fit `limit` tiles (both phases)
    by reverting phase-B cells to their phase-A tile. Returns the reverted
    (angle, cell) pairs."""
    n = len(framesA)

    def tileset(i):
        return {t for _, t in framesA[i]} | {t for _, t in framesB[i]}
    sets = [tileset(i) for i in range(n)]
    done = []
    changed = True
    while changed:
        changed = False
        for i in range(n):
            while len(sets[i] | sets[i - 1]) > limit:
                # Revert in whichever of the two has more phase-B-only cells.
                cand = []
                for j in (i, (i - 1) % n):
                    onlyb = [c for c in range(len(framesB[j]))
                             if framesB[j][c] != framesA[j][c]]
                    cand.append((len(onlyb), j, onlyb))
                cnt, j, onlyb = max(cand)
                if not cnt:
                    raise SlotsExhausted()
                c = onlyb[-1]
                framesB[j][c] = framesA[j][c]
                sets[j] = tileset(j)
                done.append((j, c))
                changed = True
    return done


def assign_slots(tiles):
    """Give every tile a VRAM slot for each stretch of angles it is on screen.

    A tile's presence over the revolution splits into arcs of consecutive
    angles (circularly). An arc starting at angle s is uploaded while angle
    s-1 is shown and stays until its last angle e has been shown, so it holds
    its slot over display times s-1..e. Two arcs that overlap in that time
    need different slots; that is colouring a circular-arc graph, done here
    greedily: whole-revolution tiles first, then arcs that run across the
    seam (all of which are live at angle 0, so they are the boot image), then
    the rest by start time, each into the first slot free for its whole span.
    Because slots are assigned per arc rather than by replaying the loop, the
    result is periodic by construction: there is no seam to settle.

    Returns per-angle state (tile -> slot), per-angle uploads [(slot, tile)]
    sorted, and the arc count."""
    n = len(tiles)
    present = {}
    for i, ts in enumerate(tiles):
        for t in ts:
            present.setdefault(t, set()).add(i)
    # Cut the circle where the fewest arcs are live, so as few arcs as
    # possible run across the cut (each of those needs a slot of its own).
    occ = [0] * n
    arcs = []
    for t, S in present.items():
        if len(S) == n:
            continue
        for s0 in sorted(S):
            if (s0 - 1) % n in S:
                continue
            e = s0
            while (e + 1) % n in S:
                e = (e + 1) % n
            o = (s0 - 1) % n
            ln = min((e - s0) % n + 2, n)
            arcs.append((o, ln, s0, e, t))
            for k2 in range(ln):
                occ[(o + k2) % n] += 1
    cut = min(range(n), key=lambda k2: occ[k2])
    full, wrap, lin = [], [], []
    for t, S in present.items():
        if len(S) == n:
            full.append(t)
    for o, ln, s0, e, t in arcs:
        o = (o - cut) % n                      # display time, from the cut
        arc = (o, ln, s0, e, t)
        if ln >= n:
            full.append(arc)
        elif o + ln - 1 >= n:
            wrap.append(arc)
        else:
            lin.append(arc)
    free = list(FREE_SLOTS)
    k = len(free)
    lo_end = [-1] * k            # wrap arc's part [0, lo_end]
    hi_start = [n] * k           # wrap arc's part [hi_start, n-1]
    busy_end = [-1] * k
    used = [False] * k
    slot_of = []                 # (s0, e, t, slot) with s0 None for full
    ci = 0
    for item in full:
        if ci >= k:
            raise SlotsExhausted()
        used[ci] = True
        if isinstance(item, tuple):
            _, _, s0, e, t = item
            slot_of.append((s0, e, t, free[ci]))
        else:
            slot_of.append((None, None, item, free[ci]))
        ci += 1
    for o, ln, s0, e, t in sorted(wrap):
        if ci >= k:
            raise SlotsExhausted()
        lo_end[ci], hi_start[ci] = o + ln - 1 - n, o
        slot_of.append((s0, e, t, free[ci]))
        ci += 1
    # Best fit: of the slots free for the arc's whole span, take the one whose
    # free window it fills most tightly (the earliest next wrap-arc start, then
    # the latest previous end), so long windows are kept for long arcs.
    import numpy as np
    lo = np.array(lo_end)
    hi = np.array(hi_start)
    busy = np.array(busy_end)
    avail = ~np.array(used)
    for o, ln, s0, e, t in sorted(lin):
        end = o + ln - 1
        ok = avail & (busy < o) & (lo < o) & (hi > end)
        if not ok.any():
            raise SlotsExhausted()
        cand = np.nonzero(ok)[0]
        key = (hi[cand] - end) * (4 * n) + (o - np.maximum(busy[cand], lo[cand]))
        c = int(cand[np.argmin(key)])
        busy[c] = end
        slot_of.append((s0, e, t, free[c]))
    states = [dict() for _ in range(n)]
    uploads = [[] for _ in range(n)]
    back = [[] for _ in range(n)]
    for s0, e, t, slot in slot_of:
        if s0 is None:
            for i in range(n):
                states[i][t] = slot
            continue
        i = s0
        while True:
            states[i][t] = slot
            if i == e:
                break
            i = (i + 1) % n
        if (e - s0) % n + 1 < n:
            uploads[s0].append((slot, t))
            # Turning backwards, the arc is needed again when the turn comes
            # back to its last angle e from e+1. Its slot is free while e+1 is
            # shown: everything on screen at e+1 was also live at e, so it
            # overlapped this arc and got another slot.
            back[e].append((slot, t))
    for u in uploads + back:
        u.sort()
    return states, uploads, back, len(slot_of)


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
    nums = sorted({int(m.group(1)) for m in (
        re.search(r"tt-(\d{3})(\.a)?\.ids$", f)
        for f in glob.glob(os.path.join(a.frames, "tt-*.ids"))) if m})
    files = [os.path.join(a.frames, "tt-%03d.ids" % k) for k in nums][::a.step]
    framesA, framesB, shownA, shownB = [], [], [], []
    for k, f in enumerate(files):
        fa, fb = f[:-4] + ".a.ids", f[:-4] + ".b.ids"
        if not os.path.exists(fa):
            fa = fb = f
        for path, dst, sh in ((fa, framesA, shownA), (fb, framesB, shownB)):
            shown = []
            dst.append(cells_of(load_ids(path), pal, shown))
            sh.append(shown)
    n = len(framesA)
    # Phase B is an option, not a requirement: where two consecutive angles'
    # tiles (both phases) would not fit the pool, cells of phase B fall back
    # to their phase A tile, one at a time, until they do. Then the slots are
    # assigned; if the greedy colouring still runs out, tighten and retry.
    limit = len(FREE_SLOTS)
    reverted = []
    while True:
        reverted += fit_phases(framesA, framesB, limit)
        tiles = [ordered_tiles(fa + fb) for fa, fb in zip(framesA, framesB)]
        try:
            states, uploads, back, n_arcs = assign_slots(tiles)
            break
        except SlotsExhausted:
            limit -= 2
            if limit < len(FREE_SLOTS) - 40:
                raise SystemExit("slots exhausted even without phase B tiles")
    boot = states[0]
    for j, c in reverted:
        cy, cx = divmod(c, COLS)
        for y in range(8):
            o = (cy * 8 + y) * 160 + cx * 8
            shownB[j][o:o + 8] = shownA[j][o:o + 8]
    shown_dir = os.path.join(a.out, "shown")
    os.makedirs(shown_dir, exist_ok=True)
    for k in range(n):
        for ph, sh in (("a", shownA), ("b", shownB)):
            open(os.path.join(shown_dir, "tt-%03d.%s.ids" % (k, ph)), "wb").write(bytes(sh[k]))
        open(os.path.join(shown_dir, "tt-%03d.ids" % k), "wb").write(bytes(shownA[k]))

    wordsA = [[word(p, states[i][t]) for p, t in framesA[i]] for i in range(n)]
    wordsB = [[word(p, states[i][t]) for p, t in framesB[i]] for i in range(n)]

    def diff_spans(old, new):
        sp = []
        for cy in range(ROWS):
            xs = [cx for cx in range(COLS)
                  if new[cy * COLS + cx] != old[cy * COLS + cx]]
            for cx in xs:
                # Merge across gaps of up to 2 unchanged cells: rewriting a
                # word with its own value is cheaper than a new span header.
                if sp and sp[-1][0] == cy and cx - (sp[-1][1] + sp[-1][2]) <= 2:
                    sp[-1][2] = cx - sp[-1][1] + 1
                else:
                    sp.append([cy, cx, 1])
        return sp
    # The swap leaves the previous angle's phase B for this angle's phase A;
    # the flips toggle this angle between its two phases.
    spans = [diff_spans(wordsB[i - 1], wordsA[i]) for i in range(n)]
    flips = [diff_spans(wordsA[i], wordsB[i]) for i in range(n)]
    # Turning backwards: from angle i+1's phase B to angle i's phase A.
    bspans = [diff_spans(wordsB[(i + 1) % n], wordsA[i]) for i in range(n)]

    up_n = [len(u) for u in uploads]
    need = [1 if u <= a.first_cap else
            1 + -(-(u - a.first_cap) // a.upload_cap) for u in up_n]
    fpa = a.hold or max(max(need), a.min_frames)
    fpa += fpa & 1
    span_words = [sum(w for _, _, w in sp) for sp in spans]
    flip_words = [sum(w for _, _, w in sp) for sp in flips]
    report = {
        "angles": n,
        "pool_slots_max": max(len(states[i - 1]) + len(uploads[i]) for i in range(n)),
        "tiles_per_angle_max": max(len(t) for t in tiles),
        "upload_per_angle": {"max": max(up_n), "min": min(up_n),
                             "mean": round(sum(up_n) / n, 1)},
        "upload_runs_max": max(len(runs_of(u)) for u in uploads),
        "back_upload_per_angle": {"max": max(len(u) for u in back),
                                  "mean": round(sum(len(u) for u in back) / n, 1)},
        "back_upload_runs_max": max(len(runs_of(u)) for u in back),
        "back_name_words_max": max(sum(w for _, _, w in sp) for sp in bspans),
        "name_words_per_angle": {"max": max(span_words),
                                 "mean": round(sum(span_words) / n, 1)},
        "name_spans_max": max(len(sp) for sp in spans),
        "flip_words_per_angle": {"max": max(flip_words),
                                 "mean": round(sum(flip_words) / n, 1)},
        "flip_spans_max": max(len(sp) for sp in flips),
        "frames_needed_per_angle": max(need),
        "frames_per_angle": fpa,
        "first_cap": a.first_cap,
        "upload_cap": a.upload_cap,
        "slot_arcs": n_arcs,
        "slots_available": len(FREE_SLOTS),
        "pair_limit_used": limit,
        "phase_b_cells_reverted": len(reverted),
        "slot_max_used": max(max(st.values()) for st in states),
        "palette_cells": pal.stats,
    }
    if (report["name_spans_max"] > 255 or report["flip_spans_max"] > 255
            or max(len(runs_of(u)) for u in uploads + back) > 255
            or max(len(sp) for sp in bspans) > 255):
        raise SystemExit("span or run count exceeds the ROM's 8-bit counters")
    report["replay_mismatched_cells"] = replay(
        framesA, framesB, boot, wordsA, wordsB, spans, flips, uploads)
    report["walk_mismatched_cells"] = walk(
        framesA, framesB, boot, wordsA, wordsB, spans, bspans, flips, uploads, back)
    os.makedirs(a.out, exist_ok=True)
    emit(a.out, pal.cram(), boot, wordsA[0], spans, flips, wordsA, wordsB,
         uploads, fpa, a.first_cap, a.upload_cap, report, back, bspans, states,
         a.entries, a.prefix)
    json.dump(report, open(os.path.join(a.out, "turntable_pack.json"), "w"), indent=2)
    print(json.dumps(report, indent=2))


def replay(framesA, framesB, boot, wordsA, wordsB, spans, flips, uploads):
    """Run the ROM's VRAM sequence on the host -- boot image in phase A, then
    for every angle: a flip to B, its uploads, the swap to the next angle's
    phase A, a flip to B and back -- around the loop twice, and count cells
    whose (palette, tile) differs from the bake. Also checks that no upload
    ever lands on a slot either phase on screen is using."""
    vram = [None] * SLOTS
    for t, s in boot.items():
        vram[s] = t
    nt = list(wordsA[0])
    n = len(framesA)
    bad = 0

    def check(fr):
        return sum(1 for c in range(COLS * ROWS)
                   if (1 if nt[c] & 0x0800 else 0, vram[nt[c] & 0x1FF]) != fr[c])

    def play(sp, words):
        for cy, x0, w in sp:
            for cx in range(x0, x0 + w):
                nt[cy * COLS + cx] = words[cy * COLS + cx]

    bad += check(framesA[0])
    cur = 0
    for step in range(1, 2 * n + 1):
        i = step % n
        play(flips[cur], wordsB[cur])
        bad += check(framesB[cur])
        on_screen = {w & 0x1FF for w in wordsA[cur] + wordsB[cur]}
        for slot, t in uploads[i]:
            if slot in on_screen:
                bad += 1000000      # would corrupt the visible picture
            vram[slot] = t
        play(spans[i], wordsA[i])
        bad += check(framesA[i])
        play(flips[i], wordsB[i])
        bad += check(framesB[i])
        play(flips[i], wordsA[i])
        bad += check(framesA[i])
        cur = i
    return bad


def walk(framesA, framesB, boot, wordsA, wordsB, spans, bspans, flips,
         uploads, back, steps=3000, seed=7):
    """Run the ROM's sequence for a player turning both ways: a seeded
    random walk with direction changes, in which the preload for one
    direction is often abandoned part way (a random prefix of its runs) when
    the player reverses. Counts wrong cells after every swap and flip, and
    any upload that lands on a slot either phase on screen is using."""
    import random
    rng = random.Random(seed)
    n = len(framesA)
    vram = [None] * SLOTS
    for t, s in boot.items():
        vram[s] = t
    nt = list(wordsA[0])
    bad = 0
    cur = 0

    def check(fr):
        return sum(1 for c in range(COLS * ROWS)
                   if (1 if nt[c] & 0x0800 else 0, vram[nt[c] & 0x1FF]) != fr[c])

    def play(sp, words):
        for cy, x0, w in sp:
            for cx in range(x0, x0 + w):
                nt[cy * COLS + cx] = words[cy * COLS + cx]

    def upload(ups, frac=1.0):
        nonlocal bad
        on_screen = {w & 0x1FF for w in wordsA[cur] + wordsB[cur]}
        for slot, t in ups[:int(len(ups) * frac)]:
            if slot in on_screen:
                bad += 1000000
            vram[slot] = t
    d = 1
    for _ in range(steps):
        if rng.random() < 0.15:
            # Start a preload one way, then reverse before it finishes.
            other = uploads[(cur + 1) % n] if d < 0 else back[(cur - 1) % n]
            upload(other, rng.random())
            d = -d
        play(flips[cur], wordsB[cur])
        bad += check(framesB[cur])
        if d > 0:
            nxt = (cur + 1) % n
            upload(uploads[nxt])
            play(spans[nxt], wordsA[nxt])
        else:
            nxt = (cur - 1) % n
            upload(back[nxt])
            play(bspans[nxt], wordsA[nxt])
        cur = nxt
        bad += check(framesA[cur])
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


STORE_ADDR = 0x8000             # the store is read through mapper frame 2
BANK_BYTES = 16384
TABLE_BYTES = 1024              # 256 four-byte rows, stored as 4 planes


def arc_start(states, e, slot, t, n):
    """First angle of the arc that ends at angle e with tile t in slot."""
    i = e
    while states[(i - 1) % n].get(t) == slot and (i - 1) % n != e:
        i = (i - 1) % n
    return i


def tile_rows(t):
    return [t[r * 4:r * 4 + 4] for r in range(8)]


def encode_tile_rows(t, index):
    """Row codec: a mask byte (bit 7 = row 0) marking rows found in the
    bank's row table, then per row its table index (1 byte) or the row
    itself (4 bytes, planes 0-3)."""
    mask, body = 0, bytearray()
    for r, row in enumerate(tile_rows(t)):
        k = index.get(row)
        if k is None:
            body += row
        else:
            mask |= 0x80 >> r
            body.append(k)
    return bytes([mask]) + bytes(body)


def bank_layout(tiles):
    """Row table and encoded tiles for one store bank holding `tiles`
    (distinct). The table is the bank's 256 most common rows."""
    from collections import Counter
    cnt = Counter(row for t in tiles for row in tile_rows(t))
    table = [row for row, _ in cnt.most_common(256)]
    index = {row: k for k, row in enumerate(table)}
    return table, [encode_tile_rows(t, index) for t in tiles]


def build_store(boot_ups, uploads, back, states, entry_angles=()):
    """Lay every uploaded tile out once, in upload order (the boot image,
    then the arcs starting at each angle in turn), in 16 KB banks read
    through frame 2. Each bank starts with its own row table (plane p of
    entry k at 0x8000 + 256p + k) and holds as many consecutive tiles as
    fit, row-coded; a tile identical to one already in the bank is stored
    once. The forward stream of angle s and the backward stream of the
    arc's last angle point at the same copy. An entry point (every tile on
    screen at an angle) points at the copy its arc was uploaded from.
    Returns (bank images, boot refs, forward refs, backward refs, entry
    refs), refs being [(slot, (bank, addr))]."""
    n = len(uploads)
    seq = [t for _, t in boot_ups]
    fkey = []
    for s0 in range(n):
        for slot, t in uploads[s0]:
            fkey.append((s0, slot))
            seq.append(t)

    def fits(lo, hi):
        tiles = list(dict.fromkeys(seq[lo:hi]))
        _, enc = bank_layout(tiles)
        return TABLE_BYTES + sum(map(len, enc)) <= BANK_BYTES
    banks, where, lo = [], [None] * len(seq), 0
    while lo < len(seq):
        good, bad = lo + 1, min(len(seq), lo + 2048) + 1
        if fits(lo, bad - 1):
            good = bad - 1
        else:
            while bad - good > 1:          # largest count that fits
                mid = (good + bad) // 2
                if fits(lo, mid):
                    good = mid
                else:
                    bad = mid
        tiles = list(dict.fromkeys(seq[lo:good]))
        table, enc = bank_layout(tiles)
        img = bytearray(b"\xff" * BANK_BYTES)
        for k, row in enumerate(table):
            for pl in range(4):
                img[pl * 256 + k] = row[pl]
        addr, at = TABLE_BYTES, {}
        for t, e in zip(tiles, enc):
            at[t] = STORE_ADDR + addr
            img[addr:addr + len(e)] = e
            addr += len(e)
        for i in range(lo, good):
            where[i] = (len(banks), at[seq[i]])
        banks.append(bytes(img))
        lo = good
    nb = len(boot_ups)
    boot_refs = [(slot, where[i]) for i, (slot, _) in enumerate(boot_ups)]
    fpos = {key: where[nb + i] for i, key in enumerate(fkey)}
    fwd = [[(slot, fpos[(s0, slot)]) for slot, _ in uploads[s0]] for s0 in range(n)]
    bwd = [[(slot, fpos[(arc_start(states, e, slot, t, n), slot)])
            for slot, t in back[e]] for e in range(n)]
    boot_pos = {(slot, t): where[i] for i, (slot, t) in enumerate(boot_ups)}
    fup = {(s0, slot): t for s0 in range(n) for slot, t in uploads[s0]}

    def pos_of(i, slot, t):
        s0 = arc_start(states, i, slot, t, n)
        if fup.get((s0, slot)) == t:
            return fpos[(s0, slot)]
        return boot_pos[(slot, t)]
    ent = [sorted((slot, pos_of(i, slot, t)) for t, slot in states[i].items())
           for i in entry_angles]
    return banks, boot_refs, fwd, bwd, ent


def ref_stream(refs):
    """[(slot, (bank, addr))] -> upload stream: part count, then per part (one
    per store bank touched) its store bank relative to the store's first
    bank, its run count, and runs: VRAM lo, hi|0x40, tile count, and per tile
    its row-coded data's address in frame 2 (lo, hi)."""
    parts = {}
    for slot, (bank, addr) in refs:
        parts.setdefault(bank, []).append((slot, addr))
    out = bytearray([len(parts)])
    for bank in sorted(parts):
        runs = runs_of(sorted(parts[bank]))
        if len(runs) > 255:
            raise SystemExit("more than 255 runs in one part")
        out += bytes([bank, len(runs)])
        for slot, addrs in runs:
            va = slot * 32
            out += bytes([va & 0xFF, (va >> 8) | 0x40, len(addrs)])
            for a in addrs:
                out += bytes([a & 0xFF, a >> 8])
    return bytes(out)


def decode_tile(img, addr):
    """Host model of the ROM's row decoder."""
    p = addr - STORE_ADDR
    mask, p, out = img[p], p + 1, bytearray()
    for r in range(8):
        if mask & (0x80 >> r):
            k = img[p]
            p += 1
            out += bytes(img[pl * 256 + k] for pl in range(4))
        else:
            out += img[p:p + 4]
            p += 4
    return bytes(out)


def decode_stream(data, banks):
    """Host model of tt_upload: the (slot, tile bytes) a stream writes."""
    out, p = [], 1
    for _ in range(data[0]):
        bank, nruns = data[p], data[p + 1]
        p += 2
        for _ in range(nruns):
            addr = data[p] | (data[p + 1] & 0x3F) << 8
            cnt = data[p + 2]
            p += 3
            for j in range(cnt):
                a = data[p] | data[p + 1] << 8
                p += 2
                out.append((addr // 32 + j, decode_tile(banks[bank], a)))
    assert p == len(data)
    return out


def emit(out, cram, boot, boot_words, spans, flips, wordsA, wordsB, uploads,
         fpa, first_cap, cap, report, back, bspans, states, entry_step=0,
         prefix="tt"):
    n = len(wordsA)
    entry_angles = list(range(0, n, entry_step)) if entry_step else []
    hname = "turntable_data.h" if prefix == "tt" else prefix + "_data.h"

    def rename(text):
        # Another prefix renames every tt_ / TT_ symbol, but the shared
        # stream type and the header's name and guard follow the prefix.
        if prefix == "tt":
            return text
        text = text.replace("tt_stream_t", "\0S").replace("turntable_data.h", hname)
        text = text.replace("TURNTABLE_DATA_H", prefix.upper() + "_DATA_H")
        text = text.replace("tt_", prefix + "_").replace("TT_", prefix.upper() + "_")
        return text.replace("\0S", "tt_stream_t")

    def wr(name, text):
        open(os.path.join(out, name), "w").write(rename(text))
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
           "/* Boot: angle 0's name table (its tiles are tt_boot_stream). */",
           "extern const uint16_t tt_boot_names[%du];" % (COLS * ROWS),
           "/* Per angle: ROM bank; upload runs as above and their count; the",
           " * changed name-table spans (span count, then per span VRAM lo,",
           " * hi|0x40, byte count, words). */",
           "extern const void * const tt_bank_ref[TT_ANGLES];",
           "extern const uint8_t tt_boot_stream[];",
           "#define TT_BANK(i) ((uint8_t)(uint16_t)tt_bank_ref[i])",
           "/* Tile store: every uploaded tile once, row-coded, in 16 KB banks",
           " * read through mapper frame 2 (0x8000); each bank starts with its",
           " * 256-row table (plane p of row k at 0x8000 + 256p + k). Its first",
           " * bank is patched in after linking (build_turntable_rom.sh). */",
           "#ifndef TT_STORE_BASE",
           "#define TT_STORE_BASE 0xFFu",
           "#endif",
           "extern const uint8_t tt_store_base;",
           "/* Upload streams, forward (f) and backward (b), each in a bank of",
           " * its own: part count, then per part its store bank (relative), run",
           " * count, and runs (VRAM lo, hi|0x40, tile count, frame-2 address",
           " * of each tile). */",
           "#ifndef TURNTABLE_STREAM_T",
           "#define TURNTABLE_STREAM_T",
           "typedef struct { const void *bank; const uint8_t *data; } tt_stream_t;",
           "#endif",
           "extern const tt_stream_t tt_fstream[TT_ANGLES];",
           "extern const tt_stream_t tt_bstream[TT_ANGLES];",
           "/* Boot upload stream (in tt_boot's bank), same format. */",

           "extern const uint8_t * const tt_names[TT_ANGLES];",
           "/* Per angle: the cells that differ between its two temporal",
           " * phases, as spans in the same format, with phase A's and phase",
           " * B's words. The span count may be 0. */",
           "extern const uint8_t * const tt_flipa[TT_ANGLES];",
           "extern const uint8_t * const tt_flipb[TT_ANGLES];",
           "/* Turning backwards, per angle i (in its own banks): the upload",
           " * runs that bring i back from i+1, and the name spans from i+1's",
           " * phase B to i's phase A. */",
           "extern const void * const tt_bbank_ref[TT_ANGLES];",
           "#define TT_BBANK(i) ((uint8_t)(uint16_t)tt_bbank_ref[i])",

           "extern const uint8_t * const tt_bnames[TT_ANGLES];"]
    if entry_angles:
        hdr += ["/* Entry points, every TT_ENTRY_STEP angles: all of the angle's",
                " * tiles (an upload stream, as above) and its full phase-A name",
                " * table (rows of 20 words), in the same bank. */",
                "#define TT_ENTRY_STEP %du" % entry_step,
                "#define TT_ENTRIES %du" % len(entry_angles),
                "extern const tt_stream_t tt_entry[TT_ENTRIES];",
                "extern const uint16_t * const tt_entry_names[TT_ENTRIES];"]
    hdr += ["BANKREF_EXTERN(tt_boot)", "#endif", ""]

    fixed = ["/* GENERATED by tools/turntable/pack_turntable.py -- do not edit. */",
             '#include "turntable_data.h"',
             "const uint16_t tt_cram[32] = {\n%s\n};" % warray(cram)]
    for i in range(n):
        fixed.append("BANKREF_EXTERN(tt_angle_%03d)" % i)
        fixed.append("extern const uint8_t tt_names_%03d[];" % i)
        fixed.append("extern const uint8_t tt_flipa_%03d[];" % i)
        fixed.append("extern const uint8_t tt_flipb_%03d[];" % i)
        fixed.append("BANKREF_EXTERN(tt_back_%03d)" % i)
        for d in "fb":
            fixed.append("BANKREF_EXTERN(tt_up%s_%03d)" % (d, i))
            fixed.append("extern const uint8_t tt_up%s_%03d[];" % (d, i))
        fixed.append("extern const uint8_t tt_bnames_%03d[];" % i)
    # BANK() is not a constant expression, but the address of the bank symbol
    # is; its low byte is the bank number.
    fixed.append("const void * const tt_bank_ref[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    &__bank_tt_angle_%03d" % i for i in range(n)))
    fixed.append("const uint8_t * const tt_names[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    tt_names_%03d" % i for i in range(n)))
    for ph in "ab":
        fixed.append("const uint8_t * const tt_flip%s[TT_ANGLES] = {\n%s\n};" % (
            ph, ",\n".join("    tt_flip%s_%03d" % (ph, i) for i in range(n))))
    fixed.append("const void * const tt_bbank_ref[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    &__bank_tt_back_%03d" % i for i in range(n)))
    banks, boot_refs, fwd, bwd, ent = build_store(boot_ups, uploads, back, states,
                                                  entry_angles)
    entries = [ref_stream(r) for r in ent]
    streams = {"f": [ref_stream(r) for r in fwd], "b": [ref_stream(r) for r in bwd]}
    boot_stream = ref_stream(boot_refs)
    # The emitted bytes, decoded as the ROM will, must write exactly the
    # tiles the slot plan uploads.
    ok = sorted(decode_stream(boot_stream, banks)) == sorted((sl, t) for sl, t in boot_ups)
    for d, plan in (("f", uploads), ("b", back)):
        for i in range(n):
            ok = ok and sorted(decode_stream(streams[d][i], banks)) == sorted(plan[i])
    for k, i in enumerate(entry_angles):
        ok = ok and sorted(decode_stream(entries[k], banks)) == sorted(
            (sl, t) for t, sl in states[i].items())
    if not ok:
        raise SystemExit("store streams do not decode to the slot plan")
    store_banks = len(banks)
    with open(os.path.join(out, "tt_store.bin"), "wb") as f:
        f.write(b"".join(banks))
    for d in "fb":
        fixed.append("const tt_stream_t tt_%sstream[TT_ANGLES] = {\n%s\n};" % (d, ",\n".join(
            "    {&__bank_tt_up%s_%03d, tt_up%s_%03d}" % (d, i, d, i) for i in range(n))))
    fixed.append("const uint8_t tt_store_base = TT_STORE_BASE;")
    fixed.append("const uint8_t * const tt_bnames[TT_ANGLES] = {\n%s\n};" % ",\n".join(
        "    tt_bnames_%03d" % i for i in range(n)))
    if entry_angles:
        for k in range(len(entry_angles)):
            fixed.append("BANKREF_EXTERN(tt_entry_%03d)" % k)
            fixed.append("extern const uint8_t tt_entry_%03d[];" % k)
            fixed.append("extern const uint16_t tt_entry_names_%03d[];" % k)
        fixed.append("const tt_stream_t tt_entry[TT_ENTRIES] = {\n%s\n};" % ",\n".join(
            "    {&__bank_tt_entry_%03d, tt_entry_%03d}" % (k, k)
            for k in range(len(entry_angles))))
        fixed.append("const uint16_t * const tt_entry_names[TT_ENTRIES] = {\n%s\n};" % ",\n".join(
            "    tt_entry_names_%03d" % k for k in range(len(entry_angles))))
    wr("turntable_fixed.c", "\n".join(fixed) + "\n")
    wr(hname, "\n".join(hdr))
    for k, i in enumerate(entry_angles):
        e = ["/* GENERATED turntable entry point %d: angle %d of %d. */" % (k, i, n),
             "#pragma bank 255",
             '#include "turntable_data.h"',
             "BANKREF(tt_entry_%03d)" % k,
             "const uint8_t tt_entry_%03d[] = {\n%s\n};" % (k, carray(entries[k])),
             "const uint16_t tt_entry_names_%03d[%d] = {\n%s\n};" % (
                 k, COLS * ROWS, warray(wordsA[i]))]
        wr("tt_entry_%03d.c" % k, "\n".join(e) + "\n")

    boot_src = ["/* GENERATED turntable boot image. */",
                "#pragma bank 255",
                '#include "turntable_data.h"',
                "BANKREF(tt_boot)",
                "const uint8_t tt_boot_stream[] = {\n%s\n};" % carray(boot_stream),
                "const uint16_t tt_boot_names[%d] = {\n%s\n};" % (COLS * ROWS, warray(boot_words))]
    wr("tt_boot.c", "\n".join(boot_src) + "\n")

    for i in range(n):
        s = ["/* GENERATED turntable angle %d of %d. */" % (i, n),
             "#pragma bank 255",
             '#include "turntable_data.h"',
             "BANKREF(tt_angle_%03d)" % i,
             "const uint8_t tt_names_%03d[] = {\n%s\n};" % (
                 i, carray(name_stream(spans[i], wordsA[i]))),
             "const uint8_t tt_flipa_%03d[] = {\n%s\n};" % (
                 i, carray(name_stream(flips[i], wordsA[i]))),
             "const uint8_t tt_flipb_%03d[] = {\n%s\n};" % (
                 i, carray(name_stream(flips[i], wordsB[i])))]
        wr("tt_angle_%03d.c" % i, "\n".join(s) + "\n")
        b = ["/* GENERATED turntable angle %d of %d, turning backwards. */" % (i, n),
             "#pragma bank 255",
             '#include "turntable_data.h"',
             "BANKREF(tt_back_%03d)" % i,
             "const uint8_t tt_bnames_%03d[] = {\n%s\n};" % (
                 i, carray(name_stream(bspans[i], wordsA[i])))]
        wr("tt_back_%03d.c" % i, "\n".join(b) + "\n")
        for d in "fb":
            u = ["/* GENERATED turntable angle %d of %d: upload stream. */" % (i, n),
                 "#pragma bank 255",
                 '#include "turntable_data.h"',
                 "BANKREF(tt_up%s_%03d)" % (d, i),
                 "const uint8_t tt_up%s_%03d[] = {\n%s\n};" % (d, i, carray(streams[d][i]))]
            wr("tt_up%s_%03d.c" % (d, i), "\n".join(u) + "\n")
    names = sum(len(name_stream(spans[i], wordsA[i])) +
                2 * len(name_stream(flips[i], wordsA[i])) +
                len(name_stream(bspans[i], wordsA[i])) for i in range(n))
    ups = sum(len(streams[d][i]) for d in "fb" for i in range(n))
    used = sum(len(b.rstrip(b"\xff")) for b in banks)
    tiles_in = len(boot_ups) + sum(map(len, uploads))
    report["store_banks"] = store_banks
    report["store_tile_bytes_raw"] = 32 * tiles_in
    report["store_bytes_used"] = used
    ent_bytes = sum(len(e) + 2 * COLS * ROWS for e in entries)
    report["rom_bytes"] = {"tile_store": BANK_BYTES * store_banks, "upload_streams": ups,
                           "name_streams": names, "entry_points": ent_bytes,
                           "total": BANK_BYTES * store_banks + ups + names
                           + len(boot_stream) + ent_bytes}
    report["rom_stream_bytes"] = report["rom_bytes"]["total"]


if __name__ == "__main__":
    main()
