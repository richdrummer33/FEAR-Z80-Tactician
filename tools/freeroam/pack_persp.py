#!/usr/bin/env python3
"""Pack the perspective free-roam into a GG-X data image.

Input: the lattice (persp_poses.py: lattice.json, with "headings"), the fixed
tile set and the snapped view layouts (persp_tiles.py: vocab.npy,
layouts.npy), the designed palette and the palette lock.

Output (OUT_DIR): fr_data.bin (banks from FR_DATA_BANK on), fr_data.h,
fr_motion.h, fr_pack.json.

Data, all read through slot 2 (0x8000) with 16-bit banks:

  node table   nx * ny little-endian words (y-major): node number, 0xFFFF
               where the camera may not stand. From FR_TABLE_BANK.
  tiles        the fixed set, 32 bytes a tile in GG planar 4bpp, loaded to
               VRAM tiles 0.. at boot. One bank, FR_TILE_BANK.
  view index   4 bytes a view (view = node * HEADINGS + heading): bank low,
               bank high, address low, address high. From FR_INDEX_BANK,
               4096 views a bank.
  view streams one per view, never across a bank boundary. 360 name words,
               row-major 18 x 20, coded as ops:
                 0TTLLLLL         copy L+1 words from back 1, 20, 21 or 19
                                  words (T = 0..3) -- a run may overlap
                 10HHHHHH LLLLLLLL  one literal word 0xHHLL
                 11IIIIII         one word from the 64-word short table
                                  (FR_SHORT, in the ROM's header)
               From FR_VIEW_BANK.
               With temporal dither (TILES_DIR/layouts_b.npy, FR_DITHER) the
               A stream is followed by B's patches: a count byte, then per
               patch a gap byte (words on from the last patch, or from word
               0) and the word, little-endian. B = A with the patches. A gap
               over 255 takes a filler patch that rewrites A's own word.
               With edge masks (TILES_DIR/edges.npy, FR_EDGE) the patches are
               followed by the view's masked cells: a count, then 5 bytes a
               cell -- the high bits (bit 0 the cell's bit 8, bit 1 P's, bit
               2 Q's, bits 3-5 the mask's bits 8-10), then the cell, P, Q
               and mask low bytes.
  edge banks   with edge masks, a bank per area: the area's tile set (shared,
               then own), 32 bytes a tile, then the mask table from
               FR_EDGE_MOFS, 8 bytes a mask (a row a byte, bit 7 left).

DESIGN_JSON "-" takes LOCK_JSON as a palettes.json with a "cram" list (32
words), as tools/meshbake/meshbake.py fits for a textured level.

Usage: pack_persp.py DESIGN_JSON LOCK_JSON LATTICE_DIR TILES_DIR OUT_DIR
           [--data-bank 16] [--start X Y DEG] [--walk 8] [--strafe 6]
           [--turn 2] [--ramp 10] [--sprint 2]
"""
import argparse
import json
import math
import os
import sys
from collections import Counter

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "turntable"))
import pack_turntable as pt  # noqa: E402

BANK = 16384
BACK = (1, 20, 21, 19)


def parse(e):
    """Greedy ops for one view: [('c', type, len) | ('l', word)]."""
    ops, i = [], 0
    while i < 360:
        best, bt = 0, 0
        for t, b in enumerate(BACK):
            if i - b < 0:
                continue
            n = 0
            while i + n < 360 and n < 32 and e[i + n] == e[i + n - b]:
                n += 1
            if n > best:
                best, bt = n, t
        if best:
            ops.append(("c", bt, best))
            i += best
        else:
            ops.append(("l", int(e[i])))
            i += 1
    return ops


def encode(ops, short):
    out = bytearray()
    for op in ops:
        if op[0] == "c":
            out.append((op[1] << 5) | (op[2] - 1))
        elif op[1] in short:
            out.append(0xC0 | short[op[1]])
        else:
            assert op[1] < 0x4000
            out += bytes((0x80 | (op[1] >> 8), op[1] & 0xFF))
    return bytes(out)


def shorten(data, short):
    """A stream encoded with no short table -> the same with `short`: each
    long literal whose word is in the table becomes its one-byte code."""
    out, i, n = bytearray(), 0, len(data)
    while i < n:
        b = data[i]
        if b < 0x80:
            out.append(b)
            i += 1
        else:
            w = ((b & 0x3F) << 8) | data[i + 1]
            k = short.get(w)
            if k is None:
                out += data[i:i + 2]
            else:
                out.append(0xC0 | k)
            i += 2
    return bytes(out)


def decode(data, table):
    """Host model of the ROM's decoder."""
    w, i = [], 0
    while len(w) < 360:
        b = data[i]
        i += 1
        if b < 0x80:
            back, n = BACK[b >> 5], (b & 31) + 1
            for _ in range(n):
                w.append(w[-back])
        elif b < 0xC0:
            w.append(((b & 0x3F) << 8) | data[i])
            i += 1
        else:
            w.append(table[b & 0x3F])
    assert len(w) == 360
    return w, i


def patches(a, b):
    """B's patch list against A: count, then (gap, lo, hi) per patch."""
    out, pos, n = bytearray(), 0, 0
    for i in np.nonzero(a != b)[0]:
        i = int(i)
        while i - pos > 255:                      # filler: A's own word
            pos += 255
            out += bytes((255, int(a[pos]) & 255, int(a[pos]) >> 8))
            n += 1
        out += bytes((i - pos, int(b[i]) & 255, int(b[i]) >> 8))
        pos = i
        n += 1
    assert n <= 255, n
    return bytes((n,)) + bytes(out)


def apply_patches(words, data):
    """Host model of the ROM's patcher: data starts at the count byte."""
    w, pos = list(words), 0
    for k in range(data[0]):
        g, lo, hi = data[1 + 3 * k:4 + 3 * k]
        pos += g
        w[pos] = lo | hi << 8
    return w, 1 + 3 * data[0]


def edge_list(e):
    """A view's masked cells (E, 4) int (cell, P, Q, mask; -1 unused) -> bytes."""
    e = [r for r in np.asarray(e).tolist() if r[0] >= 0]
    out = bytearray((len(e),))
    for c, p, q, m in e:
        assert c < 512 and p < 512 and q < 512 and m < 2048
        out += bytes(((c >> 8) | ((p >> 8) << 1) | ((q >> 8) << 2) | ((m >> 8) << 3),
                      c & 255, p & 255, q & 255, m & 255))
    return bytes(out)


def read_edges(data):
    """Host model of the ROM's list reader -> [(cell, P, Q, mask)], bytes used."""
    out = []
    for k in range(data[0]):
        hi, c, p, q, m = data[1 + 5 * k:6 + 5 * k]
        out.append((c | (hi & 1) << 8, p | (hi >> 1 & 1) << 8, q | (hi >> 2 & 1) << 8, m | (hi >> 3 & 7) << 8))
    return out, 1 + 5 * data[0]


def mask_rows(m):
    """(n, 64) bool -> bytes, 8 a mask, bit 7 the left pixel."""
    r = np.asarray(m, bool).reshape(-1, 8, 8).astype(np.uint8)
    return (r * (1 << np.arange(7, -1, -1))).sum(2).astype(np.uint8).tobytes()


def anim_block(ar, k):
    """Area k's palette animation (tools/meshbake/areas.py, torch_trace.py
    -poison / -lamp), 135 bytes: flags (1 poison, 2 lamps); the 4 poison
    entries; the lamp core and glow entries; the 4 poison colours (CRAM
    words, in phase order); 30 steps of the lamps' breath (core, glow)."""
    an = ar["anim"][k] if "anim" in ar else [-1] * 6
    cram = ar["cram"][k]
    rgb = lambda w: np.array([w & 15, (w >> 4) & 15, (w >> 8) & 15], float)
    word = lambda c: int(c[0]) | int(c[1]) << 4 | int(c[2]) << 8
    pz, lm = an[0] >= 0, an[4] >= 0
    b = bytes([pz | lm << 1] + [max(int(i), 0) for i in an])
    b += b"".join(int(cram[i] if pz else 0).to_bytes(2, "little") for i in an[:4])
    for s in range(30):
        pulse = 0.72 + 0.28 * math.cos(2 * math.pi * s / 30)       # torch_trace.anim_colours: a 2 s breath
        for i in an[4:]:
            b += (word(np.round(rgb(int(cram[i])) * pulse)) if lm else 0).to_bytes(2, "little")
    assert len(b) == 135
    return b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("design")
    ap.add_argument("lock")
    ap.add_argument("lattice")
    ap.add_argument("tiles")
    ap.add_argument("out")
    ap.add_argument("--data-bank", type=int, default=16)
    ap.add_argument("--cart-mib", type=int, default=64,
                    help="cartridge size the data must fit (64; 128..1024 need an emulator that takes them)")
    ap.add_argument("--start", type=float, nargs=3, default=(78.0, -14.0, 90.0),
                    metavar=("X", "Y", "DEG"))
    ap.add_argument("--walk", type=float, default=8.0, help="world units / s")
    ap.add_argument("--strafe", type=float, default=6.0, help="world units / s")
    ap.add_argument("--turn", type=float, default=2.0, help="1/512 turns / frame")
    ap.add_argument("--ramp", type=int, default=10, help="frames to full speed")
    ap.add_argument("--sprint", type=float, default=2.0, help="speed factor while sprint is on (Start toggles it)")
    ap.add_argument("--blend", action="store_true",
                    help="between two spots show both, one a frame (a 50/50 mix): half-spot steps on screen")
    ap.add_argument("--momentum", action="store_true",
                    help="Doom-style movement: world-space momentum, thrust where you face, friction")
    ap.add_argument("--thrust-ramp", type=float, default=0.0,
                    help="momentum: frames for the thrust to build up (0 = full at once); a short tap then nudges")
    ap.add_argument("--fric-shift", type=int, default=4,
                    help="momentum: friction keeps 1 - 1/2^N of the speed a frame (4: ~0.26 s to settle)")
    ap.add_argument("--bob", type=float, default=0.0, help="view bob at full walk speed, pixels (0 = off)")
    ap.add_argument("--bob-period", type=float, default=0.57, help="view bob cycle, seconds (Doom: 20 tics)")
    ap.add_argument("--step-px", type=float, default=0.5,
                    help="steps: screen px the content moves per world unit of eye height")
    ap.add_argument("--step-subf", type=int, default=3,
                    help="steps: frames per sub-height per 8 world units")
    a = ap.parse_args()
    lat = json.load(open(os.path.join(a.lattice, "lattice.json")))
    H = lat["headings"]
    nnodes = lat["nodes"]
    vocab = np.load(os.path.join(a.tiles, "vocab.npy"))
    lay = np.load(os.path.join(a.tiles, "layouts.npy"))
    bpath = os.path.join(a.tiles, "layouts_b.npy")
    layb = np.load(bpath) if os.path.exists(bpath) else None
    if layb is not None:
        assert len(vocab) <= 384, "dither needs VRAM 0x3000 for the B name table"
    assert len(lay) == nnodes * H, (len(lay), nnodes * H)
    # areas (tools/meshbake/areas.py): each area its own first palette and
    # tiles SHARED..359; boot loads the start area's
    apath = os.path.join(a.tiles, "areas.npz")
    ar = dict(np.load(apath)) if os.path.exists(apath) else None
    if ar is not None:
        assert len(ar["area"]) == nnodes and len(ar["area"]) <= BANK
        start_area = int(ar["area"][lat["start_node"]])
        vocab = np.concatenate([ar["shared"], ar["own"][start_area]])
        assert len(vocab) == len(np.load(os.path.join(a.tiles, "vocab.npy")))
    epath = os.path.join(a.tiles, "edges.npy")
    edges = np.load(epath, mmap_mode="r") if os.path.exists(epath) else None
    if edges is not None:
        assert layb is not None and ar is not None, "edge masks: written for the dither and areas"
        ej = json.load(open(os.path.join(a.tiles, "edges.json")))
        emasks = np.load(os.path.join(a.tiles, "edge_masks.npy"))
        assert len(edges) == len(lay) and edges.shape[1] == ej["E"]
        assert ej["base"] == len(vocab) and ej["base"] + 3 * ej["E"] <= 360, "built tiles: 3 sets after the tile set"
    if a.design == "-":           # fitted palettes (tools/meshbake): LOCK is palettes.json
        _cram = json.load(open(a.lock))["cram"]
        if ar is not None:
            _cram = [int(c) for c in ar["cram"][start_area][:16]] + list(_cram[16:])
        pal = type("FittedPalettes", (), {"cram": lambda self: _cram})()
    else:
        pal = pt.Palettes(a.design, a.lock)

    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "meshbake"))
        from progress import step, report
    except ImportError:
        step = report = lambda *a, **k: None
    # Ops, then the 64 most common literals become the short table.
    # Kept as bytes (long literals only) rather than op lists: a route's
    # 700,000 views as Python tuples would take over 10 GB.
    step("parsing %d views into copy/literal ops" % len(lay))
    lit = Counter()
    streams = []
    for i_, e in enumerate(lay):
        ops = parse(e)
        lit.update(op[1] for op in ops if op[0] == "l")
        streams.append(encode(ops, {}))
        report(i_ + 1, len(lay))
    step("short table + encoding streams")
    table = [w for w, _ in lit.most_common(64)]
    table += [0] * (64 - len(table))
    short = {w: k for k, w in enumerate(table)}
    for i_ in range(len(streams)):
        streams[i_] = shorten(streams[i_], short)
        report(i_ + 1, len(streams))
    a_lens = np.array([len(s) for s in streams], np.int32)
    nbs = []
    if layb is not None:
        step("dither patch lists (B table)")
        pl = []
        for v in range(len(lay)):
            pl.append(patches(lay[v], layb[v]))
            report(v + 1, len(lay))
        nbs = [p[0] for p in pl]
        streams = [s + p for s, p in zip(streams, pl)]
    nes = []
    if edges is not None:
        step("masked cells")
        for v in range(len(lay)):
            el = edge_list(edges[v])
            nes.append(el[0])
            streams[v] += el
            report(v + 1, len(lay))
    step("decode check (every %dth view)" % max(1, len(lay) // 3000))
    check = set(range(0, len(lay), max(1, len(lay) // 3000)))
    if nes:                       # and some views with masked cells
        check |= set(np.nonzero(np.array(nes))[0][::max(1, int(np.count_nonzero(nes)) // 3000)].tolist())
    for v in sorted(check):     # host check
        report(v + 1, len(lay))
        w, used = decode(streams[v], table)
        assert w == lay[v].tolist(), v
        if layb is not None:
            wb, n = apply_patches(w, streams[v][used:])
            assert wb == layb[v].tolist(), v
            used += n
        if edges is not None:
            el, n = read_edges(streams[v][used:])
            assert el == [tuple(r) for r in np.asarray(edges[v]).tolist() if r[0] >= 0], v
            for k, (c, *_) in enumerate(el):
                assert w[c] & 0x1FF == ej["base"] + k and wb[c] == w[c], v
            used += n
        assert used == len(streams[v]), v

    step("laying out 16 KiB banks")
    # Banks
    nx, ny = lat["nx"], lat["ny"]
    assert nx * ny < 1 << 24 and nx < 32768 and ny < 32768, "grid over the runtime's cell index"
    grid = np.full(nx * ny, 0xFFFF, np.uint16)
    for y, row in enumerate(lat["grid"]):
        for x, v in enumerate(row):
            if v >= 0:
                grid[y * nx + x] = v
    tbytes = grid.astype("<u2").tobytes()
    tbanks = -(-len(tbytes) // BANK)
    tiles = b"".join(pt.encode_tile(list(t[1:])) for t in vocab)
    assert len(tiles) <= BANK
    nviews = len(streams)
    ibanks = -(-nviews * 4 // BANK)
    table_bank = a.data_bank
    tile_bank = table_bank + tbanks
    index_bank = tile_bank + 1
    abytes = b""
    if ar is not None:
        # one bank: the area byte per node (area | 0x80 in a buffer); then a
        # bank per area: its own tiles, then its first palette (16 CRAM words)
        nab = len(ar["own"])
        abytes = (ar["area"].astype(np.uint8) | (ar["buffer"].astype(np.uint8) << 7)).tobytes()
        abytes += b"\xff" * (BANK - len(abytes))
        for k in range(nab):
            t = b"".join(pt.encode_tile(list(r[1:])) for r in ar["own"][k])
            t += b"".join(int(c).to_bytes(2, "little") for c in ar["cram"][k][:16])
            t += anim_block(ar, k)
            abytes += t + b"\xff" * (BANK - len(t))
        area_bank = index_bank
        index_bank += len(abytes) // BANK
    ebytes = b""
    if edges is not None:
        # a bank per area: its tile set, then the mask table
        mofs = len(vocab) * 32
        mt = mask_rows(emasks)
        assert mofs + len(mt) <= BANK, "edge bank: %d tile bytes + %d mask bytes" % (mofs, len(mt))
        for k in range(len(ar["own"])):
            t = b"".join(pt.encode_tile(list(r[1:])) for r in np.concatenate([ar["shared"], ar["own"][k]]))
            assert len(t) == mofs
            ebytes += t + mt + b"\xff" * (BANK - mofs - len(mt))
        edge_bank = index_bank
        index_bank += len(ebytes) // BANK
    view_bank = index_bank + ibanks
    vbanks, cur, index = [], bytearray(), bytearray()
    for s in streams:
        if len(cur) + len(s) > BANK:
            vbanks.append(bytes(cur) + b"\xff" * (BANK - len(cur)))
            cur = bytearray()
        b = view_bank + len(vbanks)
        index += bytes((b & 255, b >> 8, (0x8000 + len(cur)) & 255, (0x8000 + len(cur)) >> 8))
        cur += s
    if cur:
        vbanks.append(bytes(cur) + b"\xff" * (BANK - len(cur)))
    sig_bank = max(view_bank + len(vbanks), 256)
    end_bank = sig_bank + 1
    nbanks = a.cart_mib * 2 ** 20 // BANK
    assert nbanks <= 65536, "the 16-bit bank register reaches 1024 MiB"
    if end_bank > nbanks:
        # what a fit needs (tools/meshbake/bake_ui.py picks the dither cap
        # from it): each view's A stream size and the first free view bank
        os.makedirs(a.out, exist_ok=True)
        np.save(os.path.join(a.out, "fit_a_lens.npy"), a_lens)
        json.dump({"view_bank": view_bank, "last_bank": nbanks - 1, "cart_mib": a.cart_mib, "bank": BANK},
                  open(os.path.join(a.out, "fit.json"), "w"))
    assert end_bank <= nbanks, "data exceeds %d MiB: %d banks" % (a.cart_mib, end_bank)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "fr_data.bin"), "wb") as f:
        f.write(tbytes + b"\xff" * (tbanks * BANK - len(tbytes)))
        f.write(tiles + b"\xff" * (BANK - len(tiles)))
        f.write(abytes)
        f.write(ebytes)
        f.write(bytes(index) + b"\xff" * (ibanks * BANK - len(index)))
        for b in vbanks:
            f.write(b)
        f.write(b"\xff" * BANK * (sig_bank - view_bank - len(vbanks)))
        sig = b"GGX1-FREEROAM-OK" + sig_bank.to_bytes(2, "little")
        f.write(sig + b"\xff" * (BANK - len(sig)))

    ox, oy = lat["origin"]
    sp = lat["spacing"]
    cram = pal.cram()
    hdr = ["/* GENERATED by tools/freeroam/pack_persp.py -- do not edit. */",
           "#ifndef FR_DATA_H", "#define FR_DATA_H",
           "#define FR_NX %du" % nx, "#define FR_NY %du" % ny,
           "#define FR_NODES %du" % nnodes,
           "#define FR_CELLS32 %d" % (nx * ny > 0xFFFF),
           "#define FR_HEADINGS %du" % H,
           "#define FR_HEADING_SHIFT %du" % (9 - int(math.log2(H))),
           "/* lattice: node (gx, gy) stands at world (%.3f + %.3f gx, %.3f + %.3f gy) */"
           % (ox, sp, oy, sp),
           "#define FR_DATA_BANK %du" % a.data_bank,
           "#define FR_TABLE_BANK %du" % table_bank,
           "#define FR_TILE_BANK %du" % tile_bank,
           "#define FR_TILES %du" % len(vocab),
           "#define FR_DITHER %du" % (layb is not None),
           "#define FR_INDEX_BANK %du" % index_bank,
           "#define FR_VIEW_BANK %du" % view_bank,
           "#define FR_SIG_BANK %du" % sig_bank,
           "#define FR_END_BANK %du" % end_bank,
           "#define FR_CRAM {%s}" % ",".join("0x%04X" % w for w in cram),
           "#define FR_AREAS %d" % (len(ar["own"]) if ar is not None else 0)]
    if ar is not None:
        hdr += ["/* areas: FR_AREA_BANK holds the area byte of each node (bit 7: a buffer"
                " spot, its views on tiles 0..FR_AREA_SHARED-1 only); area k's own tiles"
                " (FR_AREA_OWN, VRAM slots FR_AREA_SHARED..) and first palette are bank"
                " FR_AREA_BANK + 1 + k */",
                "#define FR_AREA_BANK %du" % area_bank,
                "#define FR_AREA_SHARED %du" % len(ar["shared"]),
                "#define FR_AREA_OWN %du" % ar["own"].shape[1],
                "#define FR_AREA_START %du" % start_area]
    if edges is not None:
        hdr += ["/* edge masks: up to FR_EDGE built tiles a view, in three sets of"
                " FR_EDGE VRAM slots from FR_EDGE_BASE; bank FR_EDGE_BANK + area holds the"
                " area's tile set (32 bytes a tile) and the masks from FR_EDGE_MOFS */",
                "#define FR_EDGE %d" % ej["E"],
                "#define FR_EDGE_BASE %du" % ej["base"],
                "#define FR_EDGE_BANK %du" % edge_bank,
                "#define FR_EDGE_MOFS %d" % mofs]
    hdr += [
           "#define FR_SHORT {%s}" % ",".join("0x%04X" % w for w in table)]
    floor = lat.get("node_floor")
    if floor is not None and layb is not None and len(set(round(z / 2) for z in floor)) > 1:
        zq = [round(z / 2) for z in floor]
        zq = [z - min(zq) for z in zq]
        assert max(zq) < 256, "floor range over 510 units"
        hdr += ["/* steps: floor height per node, 2 world units a count; content shift"
                " FR_STEP_PX_X16 / 16 px per world unit of eye height; FR_STEP_SUBF"
                " frames per sub-height per 8 units */",
                "#define FR_STEPS 1",
                "#define FR_STEP_PX_X16 %du" % round(a.step_px * 16),
                "#define FR_STEP_SUBF %du" % a.step_subf,
                "static const uint8_t fr_zq[%d]={%s};" % (len(zq), ",".join(map(str, zq)))]
    hdr += ["#endif", ""]
    open(os.path.join(a.out, "fr_data.h"), "w").write("\n".join(hdr))

    sx, sy, deg = a.start
    gx, gy = (sx - ox) / sp, (sy - oy) / sp
    best = min(((x, y) for y, row in enumerate(lat["grid"]) for x, v in enumerate(row) if v >= 0),
               key=lambda q: (q[0] - gx) ** 2 + (q[1] - gy) ** 2)
    if (round(gx), round(gy)) != best:
        gx, gy = best
    fwd = round(a.walk / sp / 60 * 256)
    stf = round(a.strafe / sp / 60 * 256)
    trn = round(a.turn * 128)
    assert fwd * a.sprint * 127 < 32768, "walk speed too fast for 16-bit motion"
    mot = ["/* GENERATED by tools/freeroam/pack_persp.py -- do not edit. */",
           "#ifndef FR_MOTION_H", "#define FR_MOTION_H",
           "/* speeds: lattice units / frame in 1/256 (walk %.2f, strafe %.2f world"
           " units / s at spacing %.3f, x%.2f with Start held); turn in 1/128 of a"
           " 1/512 turn / frame */" % (a.walk, a.strafe, sp, a.sprint),
           "#define FR_FWD %d" % fwd, "#define FR_FWD_ACC %d" % max(1, round(fwd / a.ramp)),
           "#define FR_STRAFE %d" % stf, "#define FR_STRAFE_ACC %d" % max(1, round(stf / a.ramp)),
           "#define FR_TURN %d" % trn, "#define FR_TURN_ACC %d" % max(1, round(trn / (a.ramp * 0.8))),
           "#define FR_SPRINT_X16 %d" % round(a.sprint * 16),
           "/* blend: two spots on alternate frames between them; momentum: speed in"
           " world space, thrust FR_FWD / 2^FR_FRIC_SHIFT a frame, friction 1/2^FR_FRIC_SHIFT;"
           " bob: FR_BOB_PX16 / 16 px at full walk, FR_BOB_RATE / 512 of a cycle a frame */",
           "#define FR_BLEND %d" % a.blend, "#define FR_MOMENTUM %d" % a.momentum,
           "#define FR_FRIC_SHIFT %d" % a.fric_shift,
           "#define FR_FWD_TACC %d" % (max(1, round(fwd / a.thrust_ramp)) if a.thrust_ramp > 0 else fwd),
           "#define FR_STRAFE_TACC %d" % (max(1, round(stf / a.thrust_ramp)) if a.thrust_ramp > 0 else stf),
           "#define FR_BOB_PX16 %d" % round(a.bob * 16),
           "#define FR_BOB_RATE %d" % max(1, round(512 / (a.bob_period * 60))),
           "#define FR_START_X %dL" % round(gx * 65536), "#define FR_START_Y %dL" % round(gy * 65536),
           "#define FR_START_YAW %du" % (round(deg / 360 * 512) % 512 * 128),
           "/* sin, Q7, 512 steps a turn */",
           "static const int8_t fr_sin[512]={%s};" % ",".join(
               str(round(127 * math.sin(2 * math.pi * k / 512))) for k in range(512)),
           "#endif", ""]
    open(os.path.join(a.out, "fr_motion.h"), "w").write("\n".join(mot))
    sizes = np.array([len(s) for s in streams])
    rep = {"nodes": nnodes, "headings": H, "views": nviews, "tiles": int(len(vocab)),
           "stream_bytes": {"mean": round(float(sizes.mean()), 1),
                            "p95": int(np.percentile(sizes, 95)), "max": int(sizes.max())},
           "banks": {"table": table_bank, "tiles": tile_bank, "index": index_bank,
                     "views": view_bank, "view_banks": len(vbanks), "end": end_bank},
           "image_used_mib": round(end_bank * BANK / 2 ** 20, 2), "cart_mib": a.cart_mib}
    if nes:
        rep["masked_cells"] = {"mean": round(float(np.mean(nes)), 2), "max": int(max(nes))}
    if nbs:
        rep["b_patches"] = {"mean": round(float(np.mean(nbs)), 1),
                            "p95": int(np.percentile(nbs, 95)), "max": int(max(nbs))}
    json.dump(rep, open(os.path.join(a.out, "fr_pack.json"), "w"), indent=2)
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
