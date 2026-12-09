#!/usr/bin/env python3
"""Re-shade a turntable bake offline and split it into two temporal phases.

The baker writes, per angle, the final colour ids (`tt-NNN.ids`) and the
statue's shading ingredients (`tt-NNN.cap`: incident term, light visibility,
openness, crease, depth, 4x4 coverage mask, family). This script recomputes
the statue's brightness from those ingredients and writes two id frames per
angle, `tt-NNN.a.ids` and `tt-NNN.b.ids`, which the ROM shows on alternate
frames. On the Game Gear's slow LCD (and to the eye at 60 Hz) a pixel that
alternates between two neighbouring stops reads as the shade between them, so:

  * brightness is quantized to HALF stops, and a half stop is shown as one
    stop in phase A and the next in phase B: no spatial (Bayer) dither, so no
    isolated dark "pepper" dots on flat areas;
  * the silhouette is anti-aliased the same way: a pixel the statue covers by
    about half shows the statue in one phase and the room in the other;
  * self-shading is strengthened: openness (AO) and creases weigh more, and a
    screen-space occlusion term darkens surfaces lying just behind a nearer
    part of the statue, which is what draws the edges between overlapping
    parts (wing over body);
  * the floor's soft cast-shadow edge (`tt-NNN.fcov`, the coverage the
    baker's 4x4 Bayer dither thresholds) is re-dithered with the complementary
    threshold in phase B, so its dots land in different places each frame and
    average to the coverage instead of standing still as grit;
  * the top stop is kept for the true highlights (`--peak` of the visible
    statue), so the statue is no longer a blanket of its brightest colour.

Usage: tt_shade.py BAKE_DIR OUT_DIR [options]
"""
import argparse
import collections
import glob
import json
import os
import re

import numpy as np

W, H = 160, 144
O = RGB = LO = HI = Q5 = None
DIGITS = 3
CAP = np.dtype([("incident", "<f4"), ("vis", "<f4"), ("open", "<f4"),
                ("crease", "<f4"), ("depth", "<f4"), ("cover", "<u2"),
                ("family", "u1"), ("hit", "u1")])
BAYER4 = np.array([0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5]).reshape(4, 4)
AMB_FLOOR, LIT_FLOOR = 2, 10
POP = np.array([bin(i).count("1") for i in range(1 << 16)], np.uint8)


def fname(a, ext):
    return "%s-%0*d%s" % (O.name, DIGITS, a, ext)


def load(bake, a):
    ids = np.fromfile(os.path.join(bake, fname(a, ".ids")), np.uint8).reshape(H, W)
    cap = np.fromfile(os.path.join(bake, fname(a, ".cap")), CAP).reshape(H, W)
    return ids, cap


def brightness(cap, o):
    b = (1 - o.incident_weight) * 0.5 + o.incident_weight * cap["incident"]
    b = b * (o.shadow_floor + (1 - o.shadow_floor) * cap["vis"])
    b = b * (1 - o.ao * (1 - cap["open"]))
    b = b * (1 - o.crease * cap["crease"])
    return np.clip(b, 0, 1)


def ssao(cap, statue, o):
    """Fraction of nearby statue pixels that are nearer to the camera by more
    than o.ssao_gap: high where this surface sits just behind another part."""
    d = np.where(statue, cap["depth"], np.inf)
    occ = np.zeros((H, W))
    n = 0
    r = o.ssao_radius
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if (dx or dy) and dx * dx + dy * dy <= r * r:
                sh = np.full((H, W), np.inf)
                ys, yd = slice(max(dy, 0), H + min(dy, 0)), slice(max(-dy, 0), H + min(-dy, 0))
                xs, xd = slice(max(dx, 0), W + min(dx, 0)), slice(max(-dx, 0), W + min(-dx, 0))
                sh[yd, xd] = d[ys, xs]
                occ += (sh < d - o.ssao_gap)
                n += 1
    return np.where(statue, occ / n, 0.0)


def nearest(mask, values, fill):
    """For every pixel, the value of the nearest pixel in mask (3x3, then 5x5)."""
    out = np.full((H, W), fill, values.dtype)
    got = mask.copy()
    out[mask] = values[mask]
    for r in (1, 2):
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                ys, yd = slice(max(dy, 0), H + min(dy, 0)), slice(max(-dy, 0), H + min(-dy, 0))
                xs, xd = slice(max(dx, 0), W + min(dx, 0)), slice(max(-dx, 0), W + min(-dx, 0))
                src_ok = np.zeros((H, W), bool)
                src_ok[yd, xd] = got[ys, xs]
                src_v = np.zeros((H, W), values.dtype)
                src_v[yd, xd] = out[ys, xs]
                take = src_ok & ~got
                out[take] = src_v[take]
                got |= take
    return out, got


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("bake")
    ap.add_argument("out")
    ap.add_argument("--incident-weight", type=float, default=0.75)
    ap.add_argument("--shadow-floor", type=float, default=0.45)
    ap.add_argument("--ao", type=float, default=0.95)
    ap.add_argument("--crease", type=float, default=0.80)
    ap.add_argument("--ssao", type=float, default=0.9,
                    help="how much the screen-space occlusion darkens")
    ap.add_argument("--ssao-radius", type=int, default=3)
    ap.add_argument("--ssao-gap", type=float, default=1.5,
                    help="depth step (world units) that counts as occluding")
    ap.add_argument("--peak", type=float, default=0.15,
                    help="share of visible statue pixels on the top stop")
    ap.add_argument("--dark", type=float, default=0.25,
                    help="share of visible statue pixels on the bottom stop")
    ap.add_argument("--stops", type=int, default=3, choices=(3, 5),
                    help="5: use all five design stops statically (needs a "
                         "palette that carries them); no temporal phases")
    ap.add_argument("--half", action="store_true",
                    help="with --stops 5: half stops as A/B temporal phases")
    ap.add_argument("--no-temporal", action="store_true",
                    help="whole stops only, phases identical (for comparison)")
    ap.add_argument("--no-aa", action="store_true")
    ap.add_argument("--design", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "generated",
        "hero_colour_palette.json"))
    ap.add_argument("--aa-cells", type=int, default=0,
                    help="temporal edge AA: at most this many cells per angle "
                         "get a phase-B variant (each costs VRAM); 0 = spatial "
                         "AA only, phases identical")
    ap.add_argument("--floor", action="store_true",
                    help="also re-dither the floor shadow's soft edge "
                         "temporally (needs far more VRAM than a 256-angle "
                         "turntable at this framing has; see the notes)")
    ap.add_argument("--width", type=int, default=160,
                    help="frame width (512 for free-roam panoramas)")
    ap.add_argument("--name", default="tt",
                    help="frame file prefix: NAME-NNN.cap etc. (any digit count)")
    ap.add_argument("--save-thresholds",
                    help="write the stop thresholds solved over this bake")
    ap.add_argument("--thresholds",
                    help="use these stop thresholds (from --save-thresholds) "
                         "instead of solving them: the same shading as that "
                         "bake, and frames are shaded one at a time")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--truth", action="store_true",
                    help="also write NAME-N.truth: the continuous-tone RGB "
                         "(uint8 = 16 x the 0-15 GG level, H x W x 3) before stops and dither, with "
                         "partial coverage and the floor shadow edge blended; "
                         "the reference for dither experiments (5 stops)")
    return ap


def main():
    ap = parser()
    o = ap.parse_args()
    global W, O, RGB, LO, HI, Q5
    W = o.width
    O = o
    os.makedirs(o.out, exist_ok=True)
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from ttcolours import gg_colours
    RGB = gg_colours(o.design)
    angles = sorted(int(re.match(re.escape(o.name) + r"-(\d+)\.cap$", os.path.basename(p)).group(1))
                    for p in glob.glob(os.path.join(o.bake, o.name + "-*.cap"))
                    if re.match(re.escape(o.name) + r"-(\d+)\.cap$", os.path.basename(p)))
    global DIGITS
    DIGITS = len(re.match(re.escape(o.name) + r"-(\d+)\.cap$", os.path.basename(
        glob.glob(os.path.join(o.bake, o.name + "-*.cap"))[0])).group(1))

    if o.thresholds:
        t = json.load(open(o.thresholds))
        LO, HI, Q5 = t["lo"], t["hi"], np.array(t["q5"])
        shaded = None
    else:
        # Pass 1: brightness of every visible statue pixel, all angles, so the
        # stop thresholds are global and cannot shimmer from angle to angle.
        shaded = {}
        pool = []
        for a in angles:
            ids, cap = load(o.bake, a)
            statue = ids >= 16
            b = brightness(cap, o) * (1 - o.ssao * ssao(cap, statue, o))
            shaded[a] = (ids, cap, statue, b)
            pool.append(b[statue & (cap["hit"] > 0)])
        pool = np.concatenate(pool)
        LO, HI = np.quantile(pool, [o.dark, 1 - o.peak])
        mid = 1 - o.dark - o.peak
        Q5 = np.quantile(pool, [o.dark, o.dark + mid / 3, o.dark + 2 * mid / 3, 1 - o.peak])
        if o.save_thresholds:
            json.dump({"lo": float(LO), "hi": float(HI), "q5": [float(v) for v in Q5]},
                      open(o.save_thresholds, "w"), indent=1)

    stats = {"angles": len(angles), "thresholds": [float(LO), float(HI)],
             "flicker_px": 0, "aa_px": 0, "statue_px": 0}
    if shaded is not None or o.jobs <= 1:
        results = [shade_one(a, shaded[a] if shaded else None) for a in angles]
    else:
        import multiprocessing
        with multiprocessing.Pool(o.jobs) as pool_:
            results = pool_.map(shade_one, angles, chunksize=4)
    for r in results:
        for k, v in r.items():
            stats[k] = stats.get(k, 0) + v
    stats["flicker_share_of_statue"] = stats["flicker_px"] / max(stats["statue_px"], 1)
    print(json.dumps(stats, indent=1))


def shade_one(a, pre=None):
    o = O
    if pre is None:
        ids, cap = load(o.bake, a)
    else:
        ids, cap = pre[0], pre[1]
    fpath = os.path.join(o.bake, fname(a, ".fcov"))
    fraw = np.fromfile(fpath, np.uint8) if os.path.exists(fpath) else None
    A, B, T, stats = shade_core(ids, cap, fraw, pre)
    if T is not None:
        T.tofile(os.path.join(o.out, fname(a, ".truth")))
    A.astype(np.uint8).tofile(os.path.join(o.out, fname(a, ".a.ids")))
    B.astype(np.uint8).tofile(os.path.join(o.out, fname(a, ".b.ids")))
    return stats


def setup(o, thresholds):
    """Module state for shade_core without main() (streaming callers)."""
    global W, O, RGB, LO, HI, Q5
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from ttcolours import gg_colours
    W, O = o.width, o
    RGB = gg_colours(o.design)
    th = json.load(open(thresholds))
    LO, HI, Q5 = th["lo"], th["hi"], np.array(th["q5"])


def shade_core(ids, cap, fraw, pre=None):
    """One view in memory: baked ids, capture, floor-coverage bytes (or None)
    -> phase A ids, phase B ids, truth (uint8 RGB x16, or None), stats."""
    o, rgb, lo, hi, q5 = O, RGB, LO, HI, Q5
    if pre is None:
        statue = ids >= 16
        b = brightness(cap, o) * (1 - o.ssao * ssao(cap, statue, o))
    else:
        ids, cap, statue, b = pre
    stats = {"flicker_px": 0, "aa_px": 0, "statue_px": 0}
    # Continuous stop position 0..2 (stop 0, 2, 4 of the design ramp),
    # placed so `dark` of the statue sits under stop 0's band and `peak`
    # above stop 2's, then quantized to half stops.
    t = np.where(b <= lo, b / max(lo, 1e-6) * 0.5,
                 np.where(b >= hi, 1.5 + (b - hi) / max(1 - hi, 1e-6) * 0.5,
                          0.5 + (b - lo) / max(hi - lo, 1e-6)))
    t = np.clip(t, 0, 2)
    h = np.clip(np.floor(t * 2 + 0.5), 0, 4).astype(int)   # half stops 0..4
    if o.stops == 5 and o.half:
        # Five stops and the half stops between them: a half stop shows the
        # stop above in phase A and the one below in phase B.
        q = np.asarray(q5, float)
        xs = np.concatenate([[q[0] - (q[1] - q[0])], q, [q[3] + (q[3] - q[2])]])
        p5 = np.clip(np.interp(b, xs, [0, .5, 1.5, 2.5, 3.5, 4]), 0, 4)
        h5 = np.clip(np.floor(p5 * 2 + 0.5), 0, 8).astype(int)
        sa, sb = np.minimum(h5 // 2 + h5 % 2, 4), h5 // 2
    elif o.stops == 5:
        # Five real stops: `dark` of the statue on stop 0, `peak` on stop
        # 4, the middle split evenly between stops 1-3.
        sa = sb = np.searchsorted(q5, b)
    elif o.no_temporal:
        sa = sb = np.clip(np.floor(t + 0.5), 0, 2).astype(int)
    else:
        sa = h // 2 + (h % 2)          # phase A rounds the half stop up
        sb = h // 2                    # phase B rounds it down
    fam = np.where(statue, (ids.astype(int) - 16) // 2 // 5, 0)
    lit = np.where(statue, (ids.astype(int) - 16) % 2, 0)
    # Pixels the statue covers but whose centre the bake gave to the room:
    # borrow the nearest statue pixel's family and stops.
    cov = POP[cap["cover"]] / 16.0
    famn, _ = nearest(statue, fam, 0)
    san, _ = nearest(statue, sa, 0)
    sbn, _ = nearest(statue, sb, 0)
    roomn, okr = nearest(~statue, ids.astype(int), 0)

    def sid(f, s):
        return 16 + (f * 5 + s * (1 if o.stops == 5 else 2)) * 2

    A = ids.astype(int).copy()
    B = A.copy()
    A[statue] = sid(fam, sa)[statue] + lit[statue]
    B[statue] = sid(fam, sb)[statue] + lit[statue]
    if not o.no_aa:
        # Silhouette anti-aliasing from the 4x4 coverage mask. A pixel
        # the statue only partly covers takes whichever available colour
        # -- a stop of the statue's family or the room colour behind --
        # is nearest the coverage-weighted mix of the two (spatial AA).
        # With --aa-cells, the cells where that is furthest from the mix
        # also get a phase B that rounds the other way (temporal AA).
        # The capture records the statue wherever it covers a pixel, even
        # behind a wall: only blend next to statue pixels the bake actually
        # showed, so an occluded statue cannot leak its outline.
        near = statue.copy()
        near[1:] |= statue[:-1]
        near[:-1] |= statue[1:]
        near[:, 1:] |= near[:, :-1].copy()
        near[:, :-1] |= near[:, 1:].copy()
        part = (cov > 0) & (cov < 1) & okr & near
        ys, xs = np.nonzero(part)
        errs = {}
        if len(ys):
            # Whole-array form of the per-pixel choice: identical results,
            # including ties (the smaller colour id wins, as with sorted()).
            pal = np.array([rgb.get(i, (0, 0, 0)) for i in range(256)], float)
            nst = 5 if o.stops == 5 else 3
            fq = famn[ys, xs]
            st = np.where(statue[ys, xs], sa[ys, xs], san[ys, xs])
            cv = cov[ys, xs][:, None]
            bg = roomn[ys, xs]
            want = cv * pal[sid(fq, st)] + (1 - cv) * pal[bg]
            oid = np.concatenate([sid(fq[:, None], np.arange(nst)[None, :]),
                                  bg[:, None]], 1)                        # n x m
            ocol = pal[oid]                                                # n x m x 3
            d1 = ((ocol - want[:, None, :]) ** 2).sum(-1)
            n, m = oid.shape
            # argmin of (d, id): smallest d, ties to the smallest id
            key_best = np.full(n, np.inf)
            best = np.zeros(n, int)
            for k in range(m):
                better = (d1[:, k] < key_best) | ((d1[:, k] == key_best) & (oid[:, k] < oid[np.arange(n), best]))
                best = np.where(better, k, best)
                key_best = np.where(better, d1[:, k], key_best)
            pick = oid[np.arange(n), best]
            A[ys, xs] = pick
            B[ys, xs] = pick
            if o.aa_cells:
                # best ordered pair (d, i, j), i != j
                bd = np.full(n, np.inf)
                bi = np.zeros(n, int)
                bj = np.zeros(n, int)
                for a_ in range(m):
                    for b_ in range(m):
                        if a_ == b_:
                            continue
                        d2 = ((((ocol[:, a_] + ocol[:, b_]) / 2) - want) ** 2).sum(-1)
                        ia, ib = oid[:, a_], oid[:, b_]
                        better = (d2 < bd) | ((d2 == bd) & ((ia < bi) | ((ia == bi) & (ib < bj))))
                        bd = np.where(better, d2, bd)
                        bi = np.where(better, ia, bi)
                        bj = np.where(better, ib, bj)
                for k in np.nonzero(bd < key_best)[0]:
                    errs[(int(ys[k]), int(xs[k]))] = (float(key_best[k] - bd[k]), int(bi[k]), int(bj[k]))
        stats["aa_px"] += int(part.sum())
        if o.aa_cells:
            gain = collections.Counter()
            for (y, x), (g, _, _) in errs.items():
                gain[(y // 8, x // 8)] += g
            pick = {c for c, _ in gain.most_common(o.aa_cells)}
            for (y, x), (g, i, j) in errs.items():
                if (y // 8, x // 8) in pick:
                    # Checkerboard the order so neighbours are out of step
                    # and an edge never blinks as one block.
                    A[y, x], B[y, x] = (i, j) if (x + y) & 1 else (j, i)
            stats["aa_temporal_cells"] = stats.get("aa_temporal_cells", 0) + len(pick)
    if o.floor and fraw is not None:
        raw = fraw
        flag, fc = raw[:H * W].reshape(H, W), raw[H * W:].reshape(H, W).astype(int)
        yy, xx = np.indices((H, W))
        bay = BAYER4[yy & 3, xx & 3]
        soft = (flag > 0) & ((A == AMB_FLOOR) | (A == LIT_FLOOR))
        # Same rule as the baker (cov > b*255/15, hard ends kept), and the
        # mirrored threshold in phase B.
        litA = (fc >= 250) | ((fc > 5) & (fc > bay * 255 // 15))
        litB = (fc >= 250) | ((fc > 5) & (fc > (15 - bay) * 255 // 15))
        A[soft] = np.where(litA, LIT_FLOOR, AMB_FLOOR)[soft]
        B[soft] = np.where(litB, LIT_FLOOR, AMB_FLOOR)[soft]
        stats["floor_flicker_px"] = stats.get("floor_flicker_px", 0) + int(
            (soft & (litA != litB)).sum())
    T = None
    if o.truth:
        T = make_truth(o, fraw, rgb, ids, cap, statue, b, q5, fam, lit, famn, roomn, okr, cov, sid)
    stats["flicker_px"] += int((A != B).sum())
    stats["statue_px"] += int(statue.sum())
    return A, B, T, stats


def make_truth(o, fraw, rgb, ids, cap, statue, b, q5, fam, lit, famn, roomn, okr, cov, sid):
    """Continuous-tone reference: the statue's brightness placed between the
    five stops (stop k is centred between thresholds k-1 and k), each stop's
    colour interpolated; room pixels as baked; partial coverage mixed."""
    pal = np.array([rgb.get(i, (0, 0, 0)) for i in range(256)], float)
    q = np.asarray(q5, float)
    xs = np.concatenate([[q[0] - (q[1] - q[0])], q, [q[3] + (q[3] - q[2])]])
    p = np.clip(np.interp(b, xs, [0, .5, 1.5, 2.5, 3.5, 4]), 0, 4)
    lo_ = np.floor(p).astype(int)
    hi_ = np.minimum(lo_ + 1, 4)
    fr = (p - lo_)[..., None]
    f = np.where(statue, fam, famn)
    lt = np.where(statue, lit, 0)
    col = (1 - fr) * pal[sid(f, lo_) + lt] + fr * pal[sid(f, hi_) + lt]
    T = pal[ids.astype(int)]
    T[statue] = col[statue]
    near = statue.copy()
    near[1:] |= statue[:-1]
    near[:-1] |= statue[1:]
    near[:, 1:] |= near[:, :-1].copy()
    near[:, :-1] |= near[:, 1:].copy()
    part = (cov > 0) & (cov < 1) & okr & near
    T[part] = cov[part, None] * col[part] + (1 - cov[part, None]) * pal[roomn[part]]
    if fraw is not None:
        raw = fraw
        flag, fc = raw[:H * W].reshape(H, W), raw[H * W:].reshape(H, W) / 255.0
        soft = (flag > 0) & ((ids == AMB_FLOOR) | (ids == LIT_FLOOR)) & ~statue
        mix = fc[..., None] * pal[LIT_FLOOR] + (1 - fc[..., None]) * pal[AMB_FLOOR]
        T[soft] = mix[soft]
    return np.clip(T * 16 + 0.5, 0, 255).astype(np.uint8)


if __name__ == "__main__":
    main()
