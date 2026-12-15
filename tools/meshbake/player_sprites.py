#!/usr/bin/env python3
"""The player's walking sprites (PLAY frames A-D, rotations 1-8) from a Doom
WAD, as shadow masks for the tracer's -pshadow (torch_trace.py).

Nothing from the WAD goes in the repository: run this once with the path of
your WAD (a doom.wad / doom1.wad file, or a folder of its lumps), and it
writes the masks to build/ (git-ignored).

    python3 tools/meshbake/player_sprites.py WAD [--out build/meshbake/play_shadow.npz]

The npz holds A (32, H, W) float alpha, C (32, H, W, 3) the sprites'
colours (for -mirror's reflection of the player) (index frame*8 + rotation-1, every
sprite padded to one size) and anchor (32, 2): Doom's left and top offsets
(the feet's column, and how far above the feet the top row is), plus
headrow: the row, counted from the top of the tallest standing sprite, of
the upper middle of the head, where the eye goes.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "freeroam"))
import doom_wad  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("wad", help="doom.wad / doom1.wad, or a folder of its lumps")
    ap.add_argument("--out", default="build/meshbake/play_shadow.npz")
    o = ap.parse_args()
    w = doom_wad.Wad(o.wad)
    fr = w.frames("PLAY", "ABCD")
    missing = [(f, r) for f in "ABCD" for r in range(1, 9) if (f, r) not in fr]
    assert not missing, "PLAY sprites missing from the WAD: %s" % missing
    # one canvas: anchors line up at (L, T)
    L = max(left for _, mk, left, _ in fr.values())
    T = max(top for _, mk, _, top in fr.values())
    R = max(mk.shape[1] - left for _, mk, left, _ in fr.values())
    B = max(mk.shape[0] - top for _, mk, _, top in fr.values())
    H, W = T + max(B, 0), L + R
    A = np.zeros((32, H, W), np.float32)
    C = np.zeros((32, H, W, 3), np.uint8)
    for (f, r), (rgb, mk, left, top) in fr.items():
        i = "ABCD".index(f) * 8 + r - 1
        y0, x0 = T - top, L - left
        A[i, y0:y0 + mk.shape[0], x0:x0 + mk.shape[1]] = mk
        C[i, y0:y0 + mk.shape[0], x0:x0 + mk.shape[1]] = rgb
    rows = np.nonzero(A.max((0, 2)) > 0)[0]
    top_row = int(rows[0])
    head = top_row + 4                    # the upper middle of the helmet
    os.makedirs(os.path.dirname(os.path.abspath(o.out)), exist_ok=True)
    np.savez_compressed(o.out, A=A, C=C, anchor=np.array([L, T], np.float32), headrow=np.float32(head))
    print("%s: 32 sprites %dx%d, feet at column %d row %d, eye row %d (%d px above the feet)"
          % (o.out, W, H, L, T, head, T - head))


if __name__ == "__main__":
    main()
