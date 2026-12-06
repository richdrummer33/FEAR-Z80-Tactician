# Project memory / durable conventions

## Response/reporting convention — prominent

For every technical development/implementation reply in this project, begin with a descriptive title that immediately identifies the subject. When reporting implementation work, the title must explicitly say it is an update and include the current stage plus whether that stage is IN PROGRESS or COMPLETED (for example: "Implementation Update — Stage 23 — IN PROGRESS — Retained edge deltas"). For non-update technical replies, use the same descriptive-title principle with an appropriate subject label.

Immediately under the title, include a normal-sentence **bold-italic nutshell summary** of current status/progress. This is a status header, not a substitute for any later TL;DR or requested summary; TL;DRs may still appear separately when useful.

> # IMPORTANT: PROJECT MEMORY IS NOT THE SCRATCHPAD
>
> Use the project's transient scratchpad / working notes for on-the-fly measurements, hypotheses, partial experiments, profiler dumps, and things that may be wrong tomorrow.
>
> **This file is the promotion layer.** Put ideas here once they have become durable decisions, validated lessons, explicitly approved next directions, or high-value concepts that future work must not forget. Consolidate rather than dumping every intermediate measurement here.
>
> The exact scratchpad filename/path is intentionally not hard-coded here unless independently confirmed; do not invent one.

Current checkpoint: **v0.5.0 — Stage 5, banked persistent individual GOAP**.

Durable decisions for future work:

1. Keep authored world data compact and simulation-centric. Static wall occupancy is bit-packed; doors and other sparse dynamic features live in separate compact tables/state.
2. Preserve room-graph long-range navigation plus cheap local steering/BFS fallback. Do not regress to full-map BFS for every actor every tick.
3. Keep individual GOAP persistent: reuse valid plans across ticks and replan only on invalidation or goal change.
4. Keep squad HTN out until the individual brain/combat layer is stable and profiled.
5. Use GBDK autobanking / Sega mapper rather than fighting the 16 KiB fixed bank. Bank high-level AI by subsystem and minimize mapper transitions (currently one brain-bank entry per actor round).
6. Treat the SD flashcart as ROM storage, not extra Game Gear RAM. The challenge target remains a conventional single cartridge image where practical.
7. Curated Game Gear ROM builds are part of the development record and stay committed under `roms/` with versioned filenames. Do not globally ignore `*.gg`.
8. Versioning follows `vMAJOR.MINOR.PATCH`; pre-1.0 capability stages map to the minor number. Current Stage 5 is `v0.5.0`; patch releases are bug/perf/build-only changes.
9. Deterministic reference seeds: seed 2 exercises max 4v7 / eleven actors; seed 42 is the secondary cross-check.
10. Current next direction: enrich autonomous individual combat/GOAP semantics while retaining the compact room-graph foundation; task bindings and shallow squad HTN come afterward.

Deferred renderer TODOs:

- **Offline near-mesh / curved-architecture bake direction:** because the host baker owns geometry complexity and the GG only replays final tile/name-table changes, allow authored bake-only shapes to expand into tens of small polygonal/sub-face pieces for cylinders, rounded pillars/platforms, dome-like caps and other curved forms. Do NOT assume every sub-face boundary should become a visible line. Instead, derive final visible silhouettes/creases from exact host geometry per baked camera sample and optionally apply a cel-shaded-style outline only at the viewed outer contour or intentional hard crease. Internal tessellation seams should normally disappear. Treat VBlank tile-pattern/name-table churn and the authored route/camera-state graph - not host polygon count - as the practical runtime constraint. This should be explored after solid-wall/window horizontal surfaces and stair-derived faces are proven.

- Preserve camera translation precision through rendering. `TSState.x_q4/y_q4` retain 4 fractional bits (1/16 world-unit), but the current TileSector render path truncates them with `>> 4` before camera transform. Carry Q4 (or an equivalently cheap fractional correction) through projection so slow translation does not visually advance in whole world-unit steps.
- Exploit **temporal coherence / no-visible-change suppression** after Q4 projection is preserved: if camera motion/rotation does not move a projected boundary enough to change any output pixel/tile, leave the existing tilemap entries untouched. For straight projected edges, consider carrying the edge equation/error state so the renderer can cheaply predict the next column/row at which a pixel-level change becomes possible instead of re-rasterizing every covered tile each update. Profile whether this saves more than the bookkeeping costs before adopting it broadly.
- Revisit a deliberately fixed render cadence (for example ~30 unique rendered updates/sec while simulation/input may tick faster) only after the visibility and VRAM bottlenecks are measured. Treat it as a later budget/latency trade rather than an early architectural assumption.
- Keep **portal/sector traversal** and **selective intra-tile compositing** conceptually separate. Portal traversal/topology prunes which farther geometry can be visible and carries screen-space apertures outward; the selective compositor is a general final-output mechanism for meaningful visible-boundary conflicts that land inside the same 8x8 hardware tile.
- Treat selective intra-tile compositing as a **general visible-boundary conflict mechanism**, not only a portal special case. It must cover front-to-back combinations such as player -> foreground pillar -> room wall / portal frame -> farther room walls, including conflicts where unrelated visible boundaries land in the same 8x8 hardware tile.
- Handle both screen-space boundary axes in the selective compositor: vertical-ish boundaries (pillar sides, jambs, wall endpoints) and horizontal/sloped boundaries (wall tops/bottoms, lintels, sills, raised-floor transitions). Corner cells may require both masks in one tile; a small window-like portal is a canonical stress case.
- `clipTop[20]` + `clipBottom[20]` encode one contiguous vertical aperture per coarse screen column. This is sufficient for the current room/arch/window geometry. If future maps allow multiple disconnected vertical openings in the same screen column (for example stacked windows), prefer a tiny per-column interval stack / recursive aperture representation rather than falling back to a generalized 20x18 Z field.
- Gate intra-tile splits by projected visual significance / representable precision. Tiny slivers that are below the current projection precision or below a chosen perceptual threshold should collapse to the nearer surface instead of spending compositor work or producing unstable shimmer.
- Explore **selective generative 8x8 line/composite tiles** only for rare sub-tile conflicts where precomputed edge/corner tiles cannot represent the visible split cleanly. Keep precomputed LUT-selected tiles as the normal fast path; profile CPU + VRAM cost before adopting any dynamic tile generation.
- Improve projected edge continuity with an error-carry / tile-scale Bresenham-style selector: choose precomputed 8x8 edge pieces so adjacent tile endpoints remain connected while accumulated error converges toward the ideal projected line. Extend the slope vocabulary only as needed; exploit H/V flip and palette reuse.
- Tooling idea: build a repeatable Gearsystem desktop-debugger recording layout using its Dear ImGui dockspace. Keep game view, disassembly/trace, registers/memory and VRAM/tile/background viewers in one persistent layout and record the whole GUI window; optionally add a live pane for TileSector profiling symbols later.

Current renderer performance / architecture priorities:

### Polar renderer carry-over invariants — do not re-learn these

These are accepted lessons from the mature TileSector branches that MUST be checked before adding new polar runtime machinery:

- **Persistent authoritative name table:** do not restore a full 20x18 base map every frame. `g_map` is persistent desired state; only geometry that disappeared is restored. The first polar GG implementation accidentally reintroduced a 360-word reset (~14K T/update). The retained polar begin-frame is ~1.4K T/update and removes the old 720-byte `g_prev_map` shadow.
- **Dirty state is produced where the final renderer changes state:** do not finish a frame and scan 360 words against a second map to rediscover changes. The renderer/materializer already knows when a name-table word changes.
- **Dirty representation should match the VDP transaction:** Stage19 row bursts are only a valid test after dirty state is already known during rendering. With that prerequisite restored in polar, the dirty-bit -> one row burst uploader reduced VBlank upload from ~50.6K to ~20.0K T/update. The earlier polar "scan then burst" regression did NOT falsify Stage19.
- **Hot dirty/lifetime addressing must be amortized:** never call a general row/column dirty helper for every changed tile from the fast materializer. Precompute column mask/group or an equivalent run-native representation once and update local state directly.
- **Final-owner work beats hidden intermediate writes:** the current polar far->near whole-cell overwrite can create dirty work for farther walls that a nearer wall later replaces. Prefer a representation/order where the final owner is known first (or baked), so hidden writes never happen.
- **Connected authored vertices are shared corners:** compute a unique corner bearing once/update at most; connected runs reuse it. Do not regress to two endpoint calculations per span.
- **One connected run crosses C/ASM once:** no per-column C helper/assembly bridge. Z80 walks the complete coarse-column run.
- **Generic C materialization is not the GG path:** direct name-table word generation is the accepted fast path. Do not reintroduce `put_cell` / row-floor / generic profile helpers into geometry/shade mode.
- **Start + step, not recompute:** wall reciprocal is once/span; depth advances incrementally across the run. Continue pushing this principle upstream into baked bearing/range coefficients.
- **Use narrow arithmetic deliberately:** the old reported ~40K `__mullong` polar bucket was a stale profiler-address bug, not linked code. The real surviving generic arithmetic target is ~33K T/update of `__mul16` from byte-sized products promoted through generic math. Profiler helper ranges must follow current linked symbols, never hardcoded addresses.
- **Runtime sort is not blindly deletable from the current pack:** one-byte index sort is accepted, but the current recipe stream is not a universal draw order. On the 360-frame demo, collection order was already far->near only ~42.8% of frames; 15/41 encountered topology signatures had multiple runtime orders. Eliminate this only with a stronger baked angular-event/chain representation.
- **Polar self-hash and legacy visual oracle answer different questions:** exact polar hashes gate optimization equivalence. Repaired legacy comparison currently differs substantially (mean ~51.6% name-table words; framebuffer ~37% at tick64 and ~9.7% at tick128). First-divergence tracing shows the earliest sample cell is never written by polar while legacy projects geometry into it, so that divergence is upstream visibility/projection behavior, not dirty-state corruption.
- **Profiler tax is closed:** profiled/raw ROM A/B is typically only a few tenths of a percent; keep both builds, but do not attribute large renderer costs to the hooks.
- **Before new local-bearing/depth bake work:** retained name-table/dirty machinery and visual/profiler harnesses must be green and measured. Then resume the missing original polar feature: cell-local baked bearing/range coefficients with adaptive refinement/fallback.
- Treat the richer TileSector renderer as the **visual/correctness oracle, not a sacred implementation**. Preserve arches, raised geometry, connected angular edges, fog/shading, portal visibility and Q4 movement while allowing the Game Gear runtime path to become aggressively hardware-specific.
- Performance gates are architectural: roughly **179K Z80 T-states/update for 20 unique rendered FPS** is the solid target and **119K T/update for 30 FPS** is aspirational. Prefer representation/dataflow/platform wins that delete whole classes of work; 5-15% micro-optimizations are only worthwhile inside a surviving measured hotspot.
- During the current ceiling-finding phase, runtime rendering is **name-table only**. All ordinary 8x8 tile graphics/patterns are preloaded in VRAM. Do not add dynamic pattern generation or per-frame pattern uploads while chasing the renderer ceiling; scale such effects back in only after the core path is fast.
- Converged next architecture: collapse `candidate visibility -> depth/interpolation state -> raster -> dirty detection` into a compact GG-native path that emits final **name-table words**. Prefer compressed contiguous surface runs/spans over 360 independent cell decisions where possible. A winning solid run should be recoverable from segment id + compact depth state; derive connected edge interpolation once per run rather than storing left/right Q6 reciprocals for every column.
- Strong experiment: let the GG materializer maintain the authoritative desired name-table shadow and a tiny dirty bitset/coverage representation, so current surface writes mark changed name-table cells directly and stale cells are restored from the base ceiling/horizon/floor template. This could remove full-frame map clear plus broad 360-word dirty comparison. Keep the host/C renderer as the reference oracle while profiling this path.
- Keep temporal-coherence opportunities compatible with the new representation: if a column/run descriptor is unchanged at final pixel/tile quantization, the GG materializer should be able to skip that column/run without reconstructing a generic intermediate frame.
- Future load-time experiment: consider **on-device per-level Adaptive Polar Visibility Field baking** so many/maps levels need not carry fully prebaked spatial fields in ROM. Standard cartridge ROM is read-only, so generated current-level data would have to live in WRAM (or explicitly supported cartridge SRAM/flash hardware), with compactness treated as a hard constraint. Benchmark a screen-disabled loading mode (VDP display disabled; CPU dedicated to baker, unrestricted VRAM access when needed) plus infrequent progress-bar refreshes. Estimate/measure bake T-states, load duration, WRAM footprint, and whether a hybrid ROM seed + on-device refinement is more practical than a full bake.
- Reporting convention for renderer/performance implementation updates: immediately after the title/status header, add a concise **BLUF** section. Include the big-picture result and, when more than one quantitative resource/performance item was measured, a tiny table covering items such as T-states/update, FPS/update rate, ROM/data bytes, WRAM/VRAM footprint, host bake time, and relevant GG capacity/budget. If only one quantitative item matters, state it inline instead of forcing a table.
- Adaptive Polar Field appearance features (AO, directional fake lighting, material/shade variants) must remain **optional/maskable** during GG implementation so geometry-only vs appearance-on performance can be compared. Prefer a runtime debug toggle/button combination or a trivially bypassable branch/jump in the profiling build; do not let optional appearance work obscure core geometry measurements.
- Hybrid load-time Polar Field variant to test later: ROM holds the expensive immutable map seed (authored vertices/segments, reusable critical constraints/chains/configs); a loading-time baker generates only the cheap/bulky current-sector or nearby-sector working tables into WRAM. Ordinary cartridge ROM is not writable. Compare this against fully prebaked per-map ROM fields only after topology packing is mature.
- Adaptive Polar Field V2.2 host POC checkpoint: exact authored-corner angular events + shared leaf-recipe packing produced a **4,635-byte (4.53 KiB)** topology field for the current TileSector demo map, including only **4 bytes** of 2-bit per-corner AO metadata. Host Python bake is ~2.6-3.0 s on the current development environment. Treat these as POC measurements, not GG runtime measurements.
- V2.2 strict 20x18 / 8x8 name-word proxy over the GG demo path: ~10.53% geometry-word mismatch (~37.9/360 words), ~11.81% with material/shade, ~12.90% with AO. This proxy is intentionally stricter than raw pixel mismatch because any edge difference marks the affected 8x8 output descriptor different.
- V2.2 AO decision: fake AO is static authored-geometry metadata, **2 bits per concave corner** (none/mild/medium/strong), with intensity derived offline from free-space corner angle. Runtime only selects preloaded edge/cap tile variants at projected physical corner IDs. Narrow wall/ceiling and wall/floor AO can live inside the existing edge tile as a one-pixel cap variant; do not add a separate ceiling/floor rendering pass for AO.
- V2.2 coarse runtime model (NOT measured Z80 timing): ~21.3K T/update core field path, ~+0.97K T material/shade, ~+0.24K T AO on the current demo trajectory. Use only as go/no-go evidence; authoritative cycle counts must come from GG C/ASM profiler instrumentation.

### Hero-mesh shading invariants — do not re-learn these

Accepted lessons from the Doomguy statue lighting repair. Evidence, the measured
cost table and the rejected alternatives are in
`docs/experiments/DOOMGUY_HERO_CHAMBER.md`.

- **Never shade a hero mesh from a separately decimated lighting proxy.** Quadric decimation minimizes POSITIONAL error while shading depends on the NORMAL field, and independently simplified meshes share no surface correspondence, so the lit/unlit boundary lands off the anatomy. An 18-triangle proxy for a 500,086-triangle figure produced flat straight-edged wedges cutting through helmet, shoulder and chest as one facet. Buy cost reductions in screen space or in the shade ramp, never by decimating the geometry the lighting is derived from.
- **Overlay depth-testing must consider the target's depth.** `tsp_host_composite_pixel_overlay_depth()` tests overlay facets only against each other, so a facet behind the visible shell surface still paints it. Owner clipping stops overlays reaching the background but does NOT make them agree with the surface they land on.
- **Measure surface curvature on the SOURCE mesh, never the decimated shell.** Decimation removes folds first. On the 5,184-triangle shell the concavity field was 89% convex, maximum 0.34, and drove 482 pixels across 2,500 frames. `tools/glb_rmb/recess.mjs` measures on the welded 500k source and stencils onto the shell over a world-space radius matched to shell triangle size. Sign convention matches `analyze_seams.mjs`: positive = concave.
- **The surface brightness ramp is five stops.** `SEM_FAR_MID` (6) and `SEM_MID_NEAR` (7) fill the two largest gaps in the old three-stop ramp. Walls address it in steps of two and the hard-light transform is +2 stops, so wall output stays bit-identical and only meshes use the finer stops. The 4bpp shadow alias `v+7` must keep fitting: ambient 1..7 map to 8..14, leaving index 15 spare. Any future band must preserve that.
- **Static lighting is a per-vertex bake.** Where light and object are both fixed, self-shadow visibility and cavity openness are properties of geometry alone. Solve once per vertex against the object's own full-resolution triangles and interpolate; per pixel per frame is billions of ray tests for the same answer, and the shadow proxy is too coarse to answer it.
- **Occlusion goes into brightness BEFORE quantization.** Applied as post-quantization darkening it clips, because recesses mostly fall where no ramp stops remain below them.
- **Normalize shading fields by their own distribution.** Multiplied shading terms bunch: with plausible constants 88% of the figure landed on the darkest stop. The recess field has a long tail (p90 0.026 against max 0.125), so normalize it by RANK, not value. Cut ramp thresholds at equal quantiles. Controls then mean "what fraction of the surface reads as folded", which transfers across assets and light rigs instead of needing a per-asset magnitude.
- **Cap the light's share of the ranking.** At full incident weight a strongly directional source saturates the lit side and crushes the dark side, leaving no tonal room for occlusion or crease to describe form. 0.6 lets those carry it, so the figure reads from every orbit angle.
- **Occlusion cues must never reach `SEM_BLACK`.** That is the edge-boundary value; an occlusion cue drawn at it reads as ink over the model, not as shade. Creases stay inside the brightness ramp as a gradation. A hard screen-space silhouette outline was built, measured and REJECTED for exactly this reason — the silhouette is legible without it.
- **Ordered dither is how sub-stop gradation is obtained**, reusing the existing 4x4 coverage vocabulary shared with one-sided penumbra and cavity overlays. Judge it at hardware pitch: at 9x zoom it reads as noise, at 2x it resolves to intermediate tone.
- **Screen-space shade consolidation is a vocabulary knob, not the fix.** A majority vote over same-owner neighbours removes unsupported single-pixel noise but only moved 111 -> 87, so boundary cells, not speckle, dominate tile cost. It also erodes the crease dither, so the two are alternatives rather than a stack.
- **Diagnose shading fields with images, not inference.** `ROOM_BUNDLE_CAPTURE_OWNER=<object index>` writes owner-masked and false-colour recess frames so a weak or misplaced field is visible as a field, including sub-threshold values that will never be drawn. Both wrong turns above were found this way and would have been very hard to reason out from the final picture.


## Doom-style Game Gear 2.5D renderer — next major architecture

### Compiled state-transition / name-table patch renderer

**NEXT BIG STEP — APPROVED DIRECTION:** Move the static-world renderer toward a host-compiled transition system. The Z80 should increasingly stop answering "what changed?" and instead be told the already-computed answer by ROM.

Core model:

```text
HOST / PC BAKE:
camera/view state A -> exact final GG name table A
camera/view state B -> exact final GG name table B
A vs B -> locate changed words -> compress/deduplicate patch

ROM:
state A + crossed transition -> state B + patch ID
no visible change -> zero/empty patch

Z80:
update/identify state -> fetch transition -> if patch non-empty, apply exact name-table patch -> upload known dirty row bursts
```

Important consequences and rules:

- This is **not corner-specific**. Convex/reflex occluding corners, portal edges, depth changes, camera translation, rotation, and screen quantization can all *cause* transitions, but the runtime representation should be the general state/transition graph and its output deltas.
- Bake three layers conceptually: **(1) world visibility events**, **(2) quantized display events**, **(3) exact transition output patches**.
- The host should do the expensive comparison. If two adjacent/reachable baked states produce the same final 20x18 name table, runtime should not XOR/scan/re-render to rediscover that fact. Store an empty transition or equivalent "same answer" result.
- If a transition changes output, precompute the exact affected name-table words and, where useful, row spans/min-max extents. The runtime should preferably replay the patch rather than project, sort, resolve ownership, walk spans, rasterize, materialize, then discover dirty cells.
- Preserve the exact host renderer as the oracle. A compiled patch transition is accepted only if replay reproduces the exact expected name table for the tested state transition.
- Measure state entropy before committing to a final ROM representation: number of unique display states, outgoing transitions/state, mean and 95th-percentile changed words, zero-patch rate, patch-dictionary reuse, and total packed ROM size.
- Near geometry may create more frequent transitions, but that should mean **more frequent cheap patches**, not a return to the full general renderer.
- Dynamic actors/projectiles/effects can remain a separate sprite/overlay/exception layer rather than multiplying the static-world state graph.
- After this architecture is measured and stable, the surviving tiny transition/patch executor is a strong candidate for hand-written/generated Z80 assembly. Do not first rewrite the present general renderer wholesale in assembly.
- Keep mapper changes coarse: organize transition/state data into phase/cell/region packets where practical rather than bank-switching per primitive.

### Perceptual motion cheats — deliberately later

Keep a separate back-pocket presentation idea: when true static geometry quantizes to the same name-table result across small movement, cheap visual activity may still communicate motion without waking the full 3D renderer. Candidates include tiny hardware-scroll adjustments, velocity-dependent floor/edge tile cycling, palette/light shimmer, or other deliberately non-geometric temporal cues. These are **presentation experiments after the raw transition renderer is validated** and must not contaminate geometry-performance benchmarks.

### VDP / VBlank-aware patch scheduling — deliberately later

Once the exact patch representation is stable and its cost can be cheaply predicted from baked metadata such as changed-word count and dirty row spans, investigate scheduling work around the Game Gear's display cadence. Possible experiments include front-loading patch preparation when a cheap update leaves CPU time available, deferring non-urgent work until a safe later display interval, and choosing when to perform the actual row bursts so the Z80/VDP pipeline wastes as little time as practical. Keep this as a **late optimization only**: respect proven VDP access/VBlank constraints, do not treat hidden/off-screen rows as free bandwidth, and do not complicate the transition architecture until its raw CPU/ROM behaviour is measured.


## Doom-style Game Gear 2.5D renderer — level-design/world-generation pillar

**IMPORTANT REMINDER RULE:** Whenever discussing level layout, room purpose, atmosphere, traversal, encounter-space design, or other actual game/level design for the Game Gear Doom-style 2.5D/3D renderer, surface this concept near the top of the response before getting lost in ordinary room-by-room design: we have explicitly discussed making the world *effectively infinite and traversable* by assembling deterministic procedural geometry blocks. This is not merely a rendering/storage optimization; it is a core creative level-design possibility worth actively considering.

### 1. Deterministic streaming / effectively infinite traversable world

- Author a vocabulary of compact, pre-baked geometry blocks: straight halls, 90-degree turns, rooms, junctions, T-junctions, transitions, stair modules, special spaces, etc.
- Give blocks explicit connection/end nodes or traversal thresholds.
- Crossing an appropriate threshold deterministically chooses/generates the next connected block from a very cheap seeded pseudo-random/index/hash scheme.
- Different branch choices can therefore produce genuinely different traversed worlds.
- Do not require the entire explored world to accumulate in RAM. Keep only a small rolling window of recent/current blocks if useful (for example a handful of previous zones plus upcoming ones).
- Backtracking should regenerate prior geometry deterministically from compact state rather than storing everything. Implementation may use reversible/indexable PRNG state, a path/chunk index + seed/hash, a tiny breadcrumb history, or another cheap deterministic scheme; the design goal matters more than committing now to a specific PRNG mechanism.
- A starting seed/index can define an entire reproducible world/path family.
- Preserve continuity and gameplay state where required with tiny semantic records rather than retaining full geometry.
- Treat this as both a memory/ROM technique *and* a game-design tool: mysterious endless facilities, divergent routes, impossible-feeling architectures, replayable layouts, and worlds that seem vastly larger than cartridge resources imply.

### 2. Elevation, stairwells, and vertically repeating spaces

- The baked renderer may make elevation surprisingly cheap enough to become an actual design primitive, not merely visual decoration.
- Explore true traversal height changes using stairs/landings/floors while keeping the renderer's compact baked representation.
- If a single node/block has a geometry/data limit, design around it deliberately: e.g. 2–3 steps, 90-degree landing, another short run; spiral/switchback stair modules; repeated vertical chunks.
- Stairwells can themselves be deterministic procedural chains and therefore effectively unbounded in height.
- They may contain biased/random optional exits, continuing stairs, branching floors, or different floor-selection choices.
- Reuse the existing hierarchical/node visibility approach where possible: nearby vertical geometry is still represented by the nodes that can see it, analogous to existing archway/raised-geometry work.
- Explore camera/world vertical offset as the cheap runtime degree of freedom: changing player/camera elevation is conceptually equivalent to shifting projected world geometry vertically relative to the camera.
- Existing screen-centre wall mirroring was introduced as an optimization, not a sacred renderer rule. Re-evaluate it if arbitrary vertical projection/elevation conflicts with it. If the later renderer tick budget permits, writing/choosing independent top and bottom wall tile/name-table results may be preferable to preserving mirroring.
- The table being referred to in the original discussion is the VDP **name table / tilemap**: entries select which tile pattern (plus attributes) appears at each screen tile location. Keep exact implementation details open until the current baked renderer/data structures are measured.

### Design intent

The exciting target is not simply “procedural corridors.” It is a cartridge-scale world that can feel spatially enormous, branch permanently according to player choices, support backtracking without retaining the whole world, and exploit baked geometry to add vertical spaces such as seemingly endless stair towers. When level-design discussions arise, actively remind Rich of this possibility and ask whether the current room/area should participate in this larger streaming grammar rather than assuming every level is a finite authored map.
