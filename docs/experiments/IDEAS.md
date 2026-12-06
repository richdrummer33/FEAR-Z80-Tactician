# Parked ideas

Things worth doing, recorded so they are not re-derived later. None of these
are started.

## Fixed camera frame, spinning statue

**Started -- see `DOOMGUY_TURNTABLE.md`.** Built as a Game Gear ROM and
verified pixel-exact against the host bake in an emulator. The notes below are
the original rationale, kept as written.

Drop free walk for a single fixed viewpoint and let the statue rotate in place.
The win is not the pattern count — it is that **almost the entire background
becomes one static image**. Only the region the statue casts shadow onto (the
far wall and the floor near its feet) changes per angle, so the per-angle cost
collapses to that patch plus the statue itself. Everything else is uploaded
once.

That is a much bigger saving than the orbit experiment measured, because the
orbit experiment kept the camera moving and so kept the whole room in the
per-state vocabulary. Worth measuring: how many patterns does the changing
region actually need, per angle, to represent the cast-shadow shape decently?

The transition measurement in DOOMGUY_BG_PALETTE_LOCK.md has since made this
the leading candidate rather than merely a nice idea. Incremental uploading
between neighbouring walkable states saves only about 6% over re-uploading
everything, because baked tiles encode position-dependent shading and so
almost all of them change when the camera moves. Fixing the camera is the
only lever measured so far that attacks the vocabulary itself instead of the
traffic between its entries.

The palette finding above is unaffected — fixing the camera does not change
the colour universe, as the orbit probe already showed (37 colours vs 36).

## Temporal dithering

The display refreshes at 60Hz, which is a resource the bake currently ignores
entirely. Alternating two tile variants per frame gives an effective
intermediate shade at no palette cost. The obvious application is **softening
shadow edges** — the dithered penumbra is currently spatial, which is what
makes it read as "peppery" at the periphery of shadowed regions, and a
temporal component would buy smoothness there without more colours.

Per-tile interleaving, rather than per-frame whole-screen flipping, so that
different parts of the penumbra can sit at different effective levels. The
existing `interleaveA` / `interleaveB` modes in
`tools/recolour_semantic_frames.py` are the starting point — they already model
two-phase palettes, but for colour rather than for shadow softness.

Costs to check: name-table bandwidth per frame, and how badly it flickers on
real hardware versus an emulator.

## Video compression as a framing

Touched on earlier and never pursued. The per-angle frame sequence is, in
effect, a video with a known camera path, and the tile dictionary is a crude
intra-only codec with no motion model. Standard techniques — predicted frames,
residual coding, motion vectors over the tile grid — may map onto the
name-table update budget better than the current dictionary does. Worth a
survey before more hand-tuning of the dictionary heuristics.
