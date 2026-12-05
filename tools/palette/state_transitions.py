#!/usr/bin/env python3
"""How much pattern traffic a move costs, across the playable lattice.

Three different numbers get conflated when people say "it fits":

  occupancy  how many distinct patterns one state needs on screen at once.
             Bounded by the pattern pool (DOOM_PLAY_POOL_SIZE).
  full       what a double-buffered design uploads per move: the WHOLE next
             state into the pool that is not being displayed. Bounded by the
             VBlank upload budget, and independent of how similar the two
             states are.
  delta      what an incremental design would upload: only the patterns the
             next state needs that the current one does not. This is the one
             that benefits from two states looking alike, and the only one
             that can come in far under `full`.

Occupancy fitting the pool says nothing about whether the move fits the frame
budget -- those are separate constraints and it is the second that usually
bites. This reports all three so the distinction stays visible.

Reads the per-state dump written by ROOM_BUNDLE_PALETTE_STATE_SETS.
Usage: state_transitions.py STATES_FILE [--pool 180] [--per-vblank 48]
"""
import sys
from collections import defaultdict

args = sys.argv[1:]


def opt(flag, default):
    return int(args[args.index(flag) + 1]) if flag in args else default


path = args[0]
POOL = opt("--pool", 180)
PER_VBLANK = opt("--per-vblank", 48)

states = {}
for line in open(path):
    f = line.split()
    ix, iy, yaw, n = int(f[0]), int(f[1]), int(f[2]), int(f[3])
    hashes = set(f[4:4 + n])
    assert len(hashes) == n, (ix, iy, yaw, n, len(hashes))
    states[(ix, iy, yaw)] = hashes

positions = sorted({(ix, iy) for ix, iy, _ in states})
yaws = sorted({y for _, _, y in states})
nyaw = len(yaws)
print("lattice: %d positions x %d yaws = %d states"
      % (len(positions), nyaw, len(states)))

occ = {k: len(v) for k, v in states.items()}
worst_occ = max(occ.values())
print("\noccupancy   max %d of pool %d  (mean %.1f)"
      % (worst_occ, POOL, sum(occ.values()) / len(occ)))
if worst_occ > POOL:
    print("            OVER POOL by %d" % (worst_occ - POOL))

kinds = defaultdict(list)
for (ix, iy, yaw), cur in states.items():
    # A turn in place: the statue and the room both swing, so this is the
    # transition most likely to replace the whole screen.
    for d in (-1, 1):
        nxt = states.get((ix, iy, (yaw + d) % nyaw))
        if nxt is not None:
            kinds["turn"].append((len(nxt - cur), len(nxt), (ix, iy, yaw), d))
    # A step to an adjacent lattice cell, holding the facing.
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        nxt = states.get((ix + dx, iy + dy, yaw))
        if nxt is not None:
            kinds["step"].append((len(nxt - cur), len(nxt), (ix, iy, yaw),
                                  (dx, dy)))

print("\n%-6s %7s  %-28s  %-28s" % ("", "count", "full upload (double buffer)",
                                    "delta upload (incremental)"))
for kind in ("turn", "step"):
    rows = kinds[kind]
    if not rows:
        continue
    deltas = sorted(r[0] for r in rows)
    fulls = sorted(r[1] for r in rows)
    pct = lambda a, q: a[min(len(a) - 1, int(len(a) * q))]
    print("%-6s %7d  max %3d  p50 %3d  p95 %3d   max %3d  p50 %3d  p95 %3d"
          % (kind, len(rows), max(fulls), pct(fulls, 0.5), pct(fulls, 0.95),
             max(deltas), pct(deltas, 0.5), pct(deltas, 0.95)))

all_rows = kinds["turn"] + kinds["step"]
wd = max(r[0] for r in all_rows)
wf = max(r[1] for r in all_rows)
print("\nat %d tiles per VBlank:" % PER_VBLANK)
print("  full  %3d tiles -> %.1f frames (%.0f ms at 60Hz)"
      % (wf, wf / PER_VBLANK, 1000.0 * (wf / PER_VBLANK) / 60.0))
print("  delta %3d tiles -> %.1f frames (%.0f ms at 60Hz)"
      % (wd, wd / PER_VBLANK, 1000.0 * (wd / PER_VBLANK) / 60.0))
print("  incremental is %.1fx cheaper in the worst case" % (wf / max(wd, 1)))
print("TRANSITIONS occupancy_max=%d pool=%d full_max=%d delta_max=%d"
      % (worst_occ, POOL, wf, wd))
