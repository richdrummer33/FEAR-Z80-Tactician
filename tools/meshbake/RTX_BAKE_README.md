# GG-RTX Baker — Future Reference

A hardware-accelerated 3D scene baker for the Game Gear. It replaces PyTorch's
software ray tracing with NVIDIA OptiX so the bake runs on the RTX 3080's
dedicated ray-tracing cores. It runs natively on Windows, shares GPU memory
directly with PyTorch, and keeps the existing visual effects: volumetric light
beams, moving sunlight, soft shadows, fog and bloom. Ray intersection is roughly
20–22× faster with virtually identical output; 734,016 perspectives of DOOM's
E1M1 were baked in about 51 minutes before packing and compiling a playable
Game Gear ROM.

```text
GAME GEAR 3D ROM BAKER — RTX / OPTIX
Implemented and successfully tested: December 13, 2026.

PURPOSE
Bake textured 3D geometry (currently DOOM E1M1) into pre-rendered
perspectives for real-time tile-based reconstruction on Game Gear.

WHAT CHANGED
- Replaced PyTorch's software ray-triangle intersection engine
  with NVIDIA OptiX hardware-accelerated RT core traversal.
- Build the geometry BVH once; reuse it throughout the bake.
- Native C++ extension shares CUDA tensors directly with PyTorch.
  No CPU round-trip for ray or intersection data.
- OptiX returns triangle IDs, distances and barycentric coordinates.
  Eliminates redundant intersection calculations during shading.
- Retained textures, AO, moving sun, soft shadows, volumetric
  window beams, bloom, fog, palettes and A/B temporal dithering.
- Rendering and tile fitting now run natively on Windows.
- Cartridge packing and GBDK ROM compilation remain in WSL2.
- Original PyTorch renderer retained for A/B validation.

VERIFIED ENVIRONMENT
  GPU:       RTX 3080 10GB
  Python:    C:\Python311\python.exe
  PyTorch:   2.8.0+cu126
  CUDA:      12.6
  OptiX:     9.1.0
  MSVC:      19.43, x64
  Win SDK:   10.0.22621.0
  WSL:       Ubuntu-22.04

IMPORTANT FIXES MADE DURING DEVELOPMENT
- bake_rtx.bat: explicitly select Python 3.11 and CUDA 12.6.
- Clear stale VS 2003/2019 environment variables before
  initialising MSVC x64 via vcvars64.bat.
- Link Advapi32.lib for the OptiX Windows driver loader.
- rtx_bake.py: automatically hoist C loop declarations for
  MSVC OpenMP compatibility.
- rtx_bake.py: use wsl.exe --exec instead of -- to prevent
  Windows path backslashes being interpreted by the Linux shell.
- Updated pano_trace.c and e1m1_route12.json from the -npc repo.
  Older -gpu versions lacked volumetric lighting support.
- Enabled C tracer stderr for useful failure diagnostics.

PERFORMANCE RESULTS
  Actual DOOM mesh: 1,836 triangles
  Visibility acceleration: approximately 20-22x
  Synthetic OptiX benchmark: 7.11 billion rays/sec
  Visual equivalence: PASS
  Lattice positions: 11,469
  Headings per position: 64
  Total views: 734,016
  Supersampled primary rays: 67.65 billion
  Full render/tile-fitting stage: 51 min 18 sec
  Throughput: 238.5 views/sec
  Cartridge target: 512 MiB

Full bake and ROM compilation successfully completed.
```

## Files

| File | Role |
|---|---|
| `bake_rtx.bat` | Windows launcher: picks Python 3.11 / CUDA 12.6, sets up MSVC x64, runs `rtx_bake.py` |
| `rtx_bake.py` | Driver: `ab`, `bake`, `pack` modes; builds the C tracer and hands packing to WSL |
| `rtx_meshbake.py`, `rtx_trace.py` | Perspective bake driver and planar-view tracer for the RTX path |
| `rtx_native/` | OptiX C++/CUDA extension source (`host.cpp`, `device.cu`, `params.h`) |
| `rtx_ab.py` | A/B on real geometry: identical rays, lighting and shading through both backends |
| `rtx_smoke.py` | Standalone OptiX/PyTorch smoke test, no baker dependencies |
| `test_rtx_cpu.py` | CPU regression of the Python integration only (not a GPU benchmark) |

`.rtx_build/` (compiled PTX, `.pyd`, tracer `.exe`) and `windows/out/` (bakes, ROMs)
are build outputs and are not committed.

## Shared shading

`rtx_trace.py` is a thin subclass of `torch_trace.py`: OptiX finds the hits,
and torch_trace's own shading runs on them. A new effect (the player's
shadow, `-shaftphase`, ...) added to torch_trace works in the RTX bake at
once; there is no second copy to keep in step.

The route12 scene casts the player's shadow (`-pshadow`), from Doom's own
player sprites. They come from your WAD, never the repo: make them once
(any Python with numpy and Pillow, from the repo root):

```powershell
python tools\meshbake\player_sprites.py "PATH\TO\doom.wad"
```

That writes `build\meshbake\play_shadow.npz` (git-ignored); the bake stops
with this hint if it is missing.

## Commands — PowerShell

Working directory:

```powershell
cd G:\Git\FEAR-Z80-Tactician-npc\tools\meshbake
```

Set paths for the atmospheric DOOM bake:

```powershell
$cfg = "G:\Git\FEAR-Z80-Tactician-npc\tools\meshbake\scenes\e1m1_route12.json"

$out = "G:\Git\FEAR-Z80-Tactician-npc\build\meshbake\route12_rtx_shadow"
```

A/B validation — compare original renderer against OptiX:

```powershell
.\bake_rtx.bat ab --cfg $cfg --out $out
```

Full bake, reusing existing palettes and tile vocabulary:

```powershell
.\bake_rtx.bat bake --reuse-tiles --cfg $cfg --out $out
```

Omit `--reuse-tiles` and use a fresh output directory to train new palettes and tiles.

Quick single-position test:

```powershell
.\bake_rtx.bat bake --reuse-tiles --cfg $cfg --out $out --limit 1 --no-pack
```

Pack and compile ROM only — NO rebaking:

```powershell
.\bake_rtx.bat pack --cfg $cfg --out $out
```

Locate finished ROMs and previews:

```powershell
Get-ChildItem $out -Recurse -Filter *.gg

Invoke-Item "$out\preview\sheet.png"
```

## Remember for future development

```text
The expensive primary-ray visibility problem has been solved.

Potential next optimisations:
- Move CPU sunlight, AO and shaft-grid visibility queries to OptiX.
- Accelerate the volumetric ray marcher.
- Compact the eight moving-sun lighting grids.
- Batch multiple lattice positions to improve GPU utilisation.

Do not optimise blindly. Profile shading, volumetric integration,
tile fitting and memory transfers separately.

Keep the original renderer as a correctness reference.
Use separate output directories when changing rendering settings.
Do not discard completed bake data if ROM compilation fails:
the pack-only command exists specifically for recovery.

OptiX is native Windows deliberately. WSL2 exposed only CPU
Vulkan (llvmpipe) during testing, not the RTX hardware.
```
