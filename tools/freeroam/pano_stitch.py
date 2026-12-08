#!/usr/bin/env python3
"""Put a panorama bake's slices in panorama order, in place.

The baker (ROOM_BUNDLE_PANORAMA) writes each panorama as 32 slices of 144
rows x 16 columns, slice k being columns 72..87 of the render at yaw 8k
(k * 11.25 degrees), whose centre column 80 is the panorama's column 16k.
This rewrites pano-NNNNN.ids / .cap / .fcov as whole 144 x 512 frames, column
x looking along yaw x / 512 of a turn (x = 0 at yaw 0, column centre), the
same layouts the turntable tools read at width 160 (.fcov: the flag plane,
then the coverage plane).

Usage: pano_stitch.py DIR [IDS...]   (all unstitched panoramas by default)
"""
import glob
import os
import re
import sys

import numpy as np

H, SW, NS, W = 144, 16, 32, 512
CAP_BYTES = 24


def stitch(arr):
    """(32 slices, 144, 16, ...) -> (144, 512, ...): slice k column j is
    panorama column 16k - 8 + j."""
    out = np.concatenate([arr[k] for k in range(NS)], axis=1)
    return np.roll(out, -8, axis=1)


def main():
    d = sys.argv[1]
    marker = os.path.join(d, ".stitched")
    done = set(open(marker).read().split()) if os.path.exists(marker) else set()
    ids = sys.argv[2:] or sorted(re.search(r"pano-(\d+)\.ids$", f).group(1)
                                 for f in glob.glob(os.path.join(d, "pano-*.ids")))
    new = []
    for i in ids:
        if i in done:
            continue
        b = os.path.join(d, "pano-%s" % i)
        ids_ = np.fromfile(b + ".ids", np.uint8).reshape(NS, H, SW)
        cap = np.fromfile(b + ".cap", np.uint8).reshape(NS, H, SW, CAP_BYTES)
        fc = np.fromfile(b + ".fcov", np.uint8).reshape(NS, 2, H, SW)
        stitch(ids_).tofile(b + ".ids")
        stitch(cap).tofile(b + ".cap")
        np.stack([stitch(fc[:, 0]), stitch(fc[:, 1])]).tofile(b + ".fcov")
        new.append(i)
    with open(marker, "a") as f:
        f.write("".join(i + "\n" for i in new))
    print("stitched %d panoramas" % len(new))


if __name__ == "__main__":
    main()
