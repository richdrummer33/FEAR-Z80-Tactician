#!/usr/bin/env python3
"""Hot slots into a finished route ROM (tools/meshbake/hotswap.py's test box),
without packing the whole route again.

  - the box's views get the hotswap fit's base layouts (base_ab.npy, no hot
    slot) and, after the B patch list, their upgrade lists: count, then per
    upgrade gap (cells on from the last), name word, pool tile | home slot
    << 10 (5 bytes). Their streams go into free banks past the ROM's data,
    the view index pointing at them. The rest of the hot area keeps today's
    views, which use the hot slots' own tiles: the runtime puts those back
    (hs_restore) before one of them is shown;
  - new banks: the node table (each node's first wish-list record, 0xFFFF
    none), the wish lists (128-byte records, one per spot and 45 degree
    sector: count, then up to 63 entries best first), the pool's tiles;
  - hs_data.h for the runtime (compile src/main_fr_persp_gg.c with
    -DFR_HOTSWAP=1 and it on the include path), and with --base the new 32 KiB
    base spliced over the ROM's first 32 KiB.

  hspatch.py --rom IN.gg --out OUT.gg --pack PACK_DIR --bake BAKE_DIR --work HOTSWAP_WORK
             [--base base.gg] [--hdr-out DIR]
  hspatch.py --splice base.gg --out OUT.gg       (the base only, once it is built
                                                  against the hs_data.h the first run wrote)
"""
import argparse, json, os, re, shutil, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "meshbake"), os.path.join(HERE, "..", "turntable")]
import pack_persp as pk          # noqa: E402
import pack_turntable as pt      # noqa: E402

BANK = 16384
MARKER_OFFSET, MARKER = 0x7FD0, b"GGX1-16K-BANKED!"
FILLER = (62 << 10) | 1023       # a tile id never in the pool: a gap-only entry


def defines(path):
    d = {}
    for l in open(path):
        m = re.match(r"#define (\w+) (.*)", l.strip())
        if m:
            d[m.group(1)] = m.group(2).strip()
    return d


def num(v):
    return int(v.split()[0].rstrip("u"), 0)


def upgrade_bytes(cells, words, tids):
    out, pos, n = bytearray(), 0, 0
    for c, w, t in zip(cells, words, tids):
        c, w, t = int(c), int(w), int(t)
        while c - pos > 255:
            pos += 255
            out += bytes((255, 0, 0, FILLER & 255, FILLER >> 8))
            n += 1
        out += bytes((c - pos, w & 255, w >> 8, t & 255, t >> 8))
        pos = c
        n += 1
    assert n <= 32, n
    return bytes((n,)) + bytes(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rom"); ap.add_argument("--out", required=True)
    ap.add_argument("--pack"); ap.add_argument("--bake")
    ap.add_argument("--work"); ap.add_argument("--base", default="")
    ap.add_argument("--splice", default="")
    ap.add_argument("--hdr-out", default="")
    ap.add_argument("--walk-tiles", type=int, default=3); ap.add_argument("--rest-tiles", type=int, default=25)
    a = ap.parse_args()
    if a.splice:
        with open(a.out, "r+b") as rom:
            splice(rom, a.splice)
        return
    D = defines(os.path.join(a.pack, "fr_data.h"))
    E = defines(os.path.join(a.pack, "fr_enemy.h")) if os.path.exists(os.path.join(a.pack, "fr_enemy.h")) else {}
    hd = num(D["FR_HEADINGS"]); nnodes = num(D["FR_NODES"])
    index_bank = num(D["FR_INDEX_BANK"])
    short_tab = [int(x, 0) for x in D["FR_SHORT"].strip("{}").split(",")]
    short = {}
    for k, w in enumerate(short_tab):
        short.setdefault(w, k)
    work = a.work
    ids = np.load(os.path.join(work, "ids.npy"))
    BAB = np.load(os.path.join(work, "base_ab.npy"), mmap_mode="r")
    U = dict(np.load(os.path.join(work, "upgrades.npz")))
    LST = np.load(os.path.join(work, "lists.npy")); home = np.load(os.path.join(work, "homes.npy"))
    pool = np.load(os.path.join(work, "pool.npy"))
    hot_slots, area_id = U["hot_slots"], int(U["area"])
    P = len(pool)
    assert P <= 1024
    if P == 1024:                               # tile 1023 is the filler's: not loadable
        LST[LST == 1023] = -1
    ar = dict(np.load(os.path.join(a.bake, "areas.npz")))

    area = ar["area"]
    spots = np.nonzero(area == area_id)[0]
    at = {int(c): k for k, c in enumerate(ids)}
    print("area %d: %d spots, %d of them the box's; pool %d tiles" % (area_id, len(spots), len(ids), P), flush=True)

    shutil.copyfile(a.rom, a.out)
    rom = open(a.out, "r+b")
    size = os.path.getsize(a.out)
    nb = size // BANK
    # the first free bank: past every bank that is not all 0xFF
    last = num(D["FR_SIG_BANK"])
    if "FR_EN_END_BANK" in E:
        last = max(last, num(E["FR_EN_END_BANK"]))
    b = last + 1
    rom.seek(b * BANK)
    used = last
    while b < nb:
        blk = rom.read(BANK)
        if blk.strip(b"\xff"):
            used = b
        b += 1
    free = used + 1
    print("free banks from %d of %d" % (free, nb), flush=True)

    cur, curbank, nviews, changed = bytearray(), free, 0, 0
    index_patch = {}

    def flush():
        nonlocal cur, curbank
        rom.seek(curbank * BANK)
        rom.write(bytes(cur) + b"\xff" * (BANK - len(cur)))
        curbank += 1
        cur = bytearray()

    for c in spots:
        k = at.get(int(c), -1)
        for h in range(hd):
            v = int(c) * hd + h
            if k < 0:
                continue
            A, B = np.asarray(BAB[0, k, h]), np.asarray(BAB[1, k, h])
            m = U["cell"][k, h] != 0xFFFF
            up = upgrade_bytes(U["cell"][k, h][m], U["word"][k, h][m], tid_of(U, k, h, home)[m])
            s = pk.encode(pk.parse(A), short) + pk.patches(A, B) + up
            w, used_ = pk.decode(s, short_tab)
            assert w == A.tolist(), v
            wb, n = pk.apply_patches(w, s[used_:])
            assert wb == B.tolist(), v
            if len(cur) + len(s) > BANK:
                flush()
            index_patch[v] = (curbank, 0x8000 + len(cur))
            cur += s
            changed += 1
        nviews += hd
    if cur:
        flush()
    print("%d of the area's %d views rewritten, into banks %d..%d" % (changed, nviews, free, curbank - 1), flush=True)
    for v, (bk, ad) in index_patch.items():
        rom.seek((index_bank + (v >> 12)) * BANK + (v & 4095) * 4)
        rom.write(bytes((bk & 255, bk >> 8, ad & 255, ad >> 8)))

    # node table: 8192 nodes a bank
    node_bank = curbank
    ntab = np.full(((nnodes + 8191) // 8192) * 8192, 0xFFFF, np.uint16)
    list_bank = node_bank + len(ntab) // 8192
    recs = bytearray()
    for k, c in enumerate(ids):
        ntab[int(c)] = len(recs) // 128
        for s_ in range(LST.shape[1]):
            l = [int(t) for t in LST[k, s_] if t >= 0][:63]
            r = bytearray([len(l)]) + b"".join(int(t | (int(home[t]) << 10)).to_bytes(2, "little") for t in l)
            recs += r + b"\xff" * (128 - len(r))
    rom.seek(node_bank * BANK)
    tb = ntab.astype("<u2").tobytes()
    rom.write(tb + b"\xff" * (-len(tb) % BANK))
    rom.seek(list_bank * BANK)
    rom.write(recs + b"\xff" * (-len(recs) % BANK))
    pool_bank = list_bank + -(-len(recs) // BANK)
    pb = b"".join(pt.encode_tile(list(t[1:])) for t in pool)
    rom.seek(pool_bank * BANK)
    rom.write(pb + b"\xff" * (-len(pb) % BANK))
    end_bank = pool_bank + -(-len(pb) // BANK)
    assert end_bank <= nb, "out of cart"
    print("node table bank %d, lists %d (%d records), pool %d (%d tiles), end %d (%.1f MiB of new data)" % (
        node_bank, list_bank, len(recs) // 128, pool_bank, P, end_bank, (end_bank - free) * BANK / 2 ** 20), flush=True)

    hdr = ["/* GENERATED by tools/freeroam/hspatch.py -- do not edit. */",
           "#define HS_AREA %du" % area_id,
           "#define HS_NODE_BANK %du" % node_bank,
           "#define HS_LIST_BANK %du" % list_bank,
           "#define HS_POOL_BANK %du" % pool_bank,
           "#define HS_WALK_TILES %du" % a.walk_tiles,
           "#define HS_REST_TILES %du" % a.rest_tiles,
           "#define HS_SLOTS {%s}" % ",".join(str(int(s) - 200) for s in hot_slots), ""]
    assert all(200 <= int(s) < 456 for s in hot_slots)
    hp = os.path.join(a.hdr_out or os.path.dirname(os.path.abspath(a.out)), "hs_data.h")
    open(hp, "w").write("\n".join(hdr))
    print("wrote", hp, flush=True)
    if a.base:
        splice(rom, a.base)
    rom.close()
    json.dump({"free": free, "views_rewritten": changed, "node_bank": node_bank, "list_bank": list_bank,
               "pool_bank": pool_bank, "end_bank": end_bank}, open(os.path.splitext(a.out)[0] + ".hs.json", "w"), indent=1)


def splice(rom, path):
    base = bytearray(open(path, "rb").read())
    assert len(base) == 0x8000, len(base)
    prior = base[MARKER_OFFSET:MARKER_OFFSET + len(MARKER)]
    assert prior == MARKER or all(x in (0, 255) for x in prior), "the base runs into the GG-X marker"
    base[MARKER_OFFSET:MARKER_OFFSET + len(MARKER)] = MARKER
    rom.seek(0)
    rom.write(base)
    print("spliced", path, flush=True)


def tid_of(U, k, h, home):
    """Each upgrade's pool tile | home slot << 10 (upgrades.npz "tile")."""
    t = U["tile"][k, h].astype(np.int64)
    return np.where(t >= 0, t | (home[np.maximum(t, 0)].astype(np.int64) << 10), 0)


if __name__ == "__main__":
    main()
