# Running the E1M1 pool-room bake on your own PC (GPU tracer + pair-snap)

The bake has two halves, and on this branch both run on the GPU:

- **Tracer**: renders the 97,472 views (1,523 spots x 64 headings).
  `tools/meshbake/torch_trace.py` is a PyTorch port of the C tracer
  (`tools/panobake/pano_trace.c`) that rasterises every triangle into all
  64 headings of a spot at once, with the C tracer's exact ray-triangle test
  per sample, then shades on the GPU. Its output matches the C tracer
  (mean difference 0.000 levels over 16 test views; one sample in 37k off by
  11 levels on a triangle edge). The C tracer still builds the per-triangle
  light cache (sun shadows + AO) once at start-up, a few seconds on all
  cores, and hands it over as a file (`pano_trace -lcdump`).
  `--tracer auto` uses the GPU tracer when CUDA is there, otherwise the C one.
- **Pair-snap** (`tools/meshbake/meshbake.py bake`): matches each 8x8 cell
  of each view to the 384-tile set and picks the A/B dither pair. On the
  cloud box this ran on the CPU too and competed with the tracer. On this
  branch it runs on the GPU through PyTorch (`--device auto` picks CUDA
  when torch sees it). The output is the same as the numpy path; only float
  ties differ, under 0.01% of cells.

## Quick start on Windows: `bake.bat`

The kit has `bake.bat` and `bake.ps1` at the top (they're also in
`tools/meshbake/windows/`). Unzip the kit anywhere on Windows and double-click
`bake.bat`. It does the rest:

1. Checks that WSL2 has a Linux distro. If it doesn't, it tells you to run
   `wsl --install -d Ubuntu` and reboot.
2. Copies the project into WSL (`~/fear`) for fast disk. Later runs refresh
   only the code and keep your bake data.
3. First run only: installs gcc, a Python venv and CUDA PyTorch
   (`tools/meshbake/setup_wsl.sh`). This asks for your Linux password once
   and downloads ~2.5 GB.
4. Runs the bake with a live view: every stage listed with ✔ / spinner /
   pending, the running stage's sub-step ("step 2/5 · k-means over 200000
   tiles"), its counts and bar with time left, and a total bar with elapsed
   and time left. Full tool output goes to `bake_ui.log`.
5. Copies the ROM and previews to `out\` next to `bake.bat`, opens it and plays
   a soft Windows 11 chime (`Windows Notify Calendar`).

Ctrl-C stops it. Run it again and the bake resumes from its last checkpoint.

Options (`bake.bat -Help` lists them all):

| option | default | what |
|---|---|---|
| `-Scene pool/route/route12` | pool | `route` = the whole main route; `route12` = the route on a 12-unit grid with Doom-style motion (see below); `bake_route.bat` / `bake_route12.bat` do the same |
| `-Motion auto/classic/doom/doom-blend` | auto | doom = momentum + view bob; doom-blend adds blend (see below); auto = doom for route12, classic otherwise |
| `-CartMiB N` | per scene | cart size: pool 64, route 256, route12 512 (64-1024) |
| `-Fresh` | off | also re-fit sample views, palettes and the tile set |
| `-RestartBake` | off | throw away a half-done bake instead of resuming |
| `-Tracer auto/gpu/cpu` | auto | who renders the views |
| `-TileFit auto/gpu/cpu` | auto | who fits the tiles |
| `-MaxB N` | 64 | dither patches a view (fewer = smaller cart) |
| `-SampleSpots N` | 48 / 96 | spots used to fit palettes/tiles (with -Fresh) |
| `-OutDir PATH` | `.\out\<scene>` | where the ROM and previews land |
| `-Setup` | off | redo the Linux setup (e.g. after a driver update) |
| `-Reinstall` | off | re-copy the whole kit into WSL, data included |
| `-Distro NAME` | default | which WSL distro |
| `-Ascii` | off | plain symbols for old consoles |
| `-NoOpen` | off | don't open the output folder |
| `-Sound NAME` | soft Win 11 chime | the done sound: a `.wav` path or a file in `C:\Windows\Media` |
| `-NoSound` | off | no sound when done |

e.g. `bake.bat -Fresh -MaxB 48`

Inside WSL the same view runs with `python3 tools/meshbake/bake_ui.py --help`.

## Manual setup (Windows 10/11 + WSL2 Ubuntu)

The scripts are bash and the Game Gear compiler (GBDK) in the package is a
Linux build, so use WSL2. CUDA works there with the normal Windows NVIDIA
driver.

```powershell
wsl --install -d Ubuntu      # PowerShell (admin), then reboot and open Ubuntu
```

```bash
sudo apt update && sudo apt install -y build-essential python3-venv unzip
nvidia-smi                   # should list the RTX 3080 (Windows driver does this)
python3 -m venv ~/mbvenv && source ~/mbvenv/bin/activate
pip install numpy pillow
pip install torch --index-url https://download.pytorch.org/whl/cu124
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

Unzip the package **inside the Linux file system** (e.g. `~/fear`), not
under `/mnt/c`: WSL's Windows-drive access is many times slower for the
bake's memory-mapped outputs.

```bash
mkdir -p ~/fear && cd ~/fear && unzip /mnt/c/Users/<you>/Downloads/e1m1_gpu_bake_kit.zip
cd FEAR-Z80-Tactician
```

## Run

```bash
source ~/mbvenv/bin/activate
tools/meshbake/run_local.sh            # bake -> previews -> pack -> ROM
```

- The ROM goes to `build/meshbake/e1m1_pool_persp.gg`. In Windows it's at
  `\\wsl$\Ubuntu\home\<you>\fear\FEAR-Z80-Tactician\build\meshbake\`.
- Previews go to `build/meshbake/pool4/preview/`.
- Stop it any time with Ctrl-C. Rerun the same command and the bake resumes
  from its last 25-spot checkpoint.
- The package already has the lattice, the 2x16-colour palettes and the
  384-tile set for the new lighting. Add `--fresh` to redo them too (+3-4 min).
- Add `--device cpu` to run pair-snap on the CPU (numpy), and `--tracer c` to use
  the C tracer.

Each line is time-stamped. The bake prints `node N / 1523  R views/s  eta M min`
every 25 spots.

## Expected time (i7-13700K, RTX 3080)

| step | time |
|---|---|
| tracer build + light cache (C, all cores) | ~10 s |
| bake: GPU tracer + GPU pair-snap | ~2-4 min |
| previews, pack, ROM | ~2-3 min |
| **total** | **~4-7 min** |

The bake estimate is worked out on paper (it hasn't run on a 3080 yet): about
40M triangle-sample tests and 5.9M shaded samples a spot, roughly 50 ms of
GPU time a spot. The bake prints its real rate every 25 spots.

Fallbacks: `--tracer c` (C tracer on the CPU, GPU pair-snap) is ~6-10 min;
`--tracer c --device cpu` (all CPU) is ~10-15 min. For reference, the 4-vCPU
cloud box took 34 min.

If the GPU runs out of memory, lower `frag_chunk` in `torch_trace.py`
(default 8M fragments a pass, about 2 GB).

## If the pack is over 64 MiB

The brighter look has more detail, so views may code a little bigger.
`run_local.sh` checks this. If the pack doesn't fit, it trims the dither
patches from 64 to 48 a view (`meshbake.py trim-b`) and packs again.

## The main route (`bake_route.bat`, or `-Scene route`)

Start room to exit room: the three main doors (BIGDOOR2 out of the start
area, BIGDOOR4 at the end of the nukage walkway, EXITDOOR into the exit room)
are opened Doom-style by `level_edit.py`. Each door's ceiling is raised to
its lintel and DOORTRAK jambs are added. The secret doors stay shut, so the
walkable grid never reaches the secrets. Nukage (`NUKAGE3`) is not walkable.
The scene is `scenes/e1m1_route.json`. The first run makes
`build/meshbake/e1m1_route.soup` from `e1m1.soup` with the scene's `soup_edit`.

* ~6,100 spots x 64 headings = ~389,000 views, 4x the pool room.
* At ~700 bytes a view (A frame + dither patches) that is ~265 MiB. On a
  **256 MiB** cart the pack trims the dither patches a little to fit, the same
  way it fits 64 MiB. `-CartMiB 512` keeps all 64 patches a view.
* Time on the 3080: about 4x the pool room's bake, so ~18-22 min. The
  walkable grid (lattice, CPU) adds ~5 min on the first run. The ROM write
  is ~10 s.
* The grid is 286 x 177 cells: the runtime keeps grid x/y in 16 bits
  (up to 65,535 cells).

Cart size: the GG-X mapper's bank register is 16 bits of 16 KiB banks, so it
can reach **1 GiB** (65,536 banks). `ggx_build_rom.py` now takes 128, 256,
512 and 1024 MiB. The GG-X v1 drop as shipped accepted only up to 64 MiB, so
**the emulator must accept the bigger image**. In MesenCE's GG-X mapper that
means the size check and the bank mask (banks = file size / 16 KiB). A
mapper that masks the bank to 12 bits would wrap bank 4096 onto bank 0. The
ROM's boot check catches that and shows its error screen instead of garbage.

## Finer movement: `bake_route12.bat` (or `-Scene route12`)

The same route on a 12-unit grid (a new view every ~10.7 units of a straight
walk, against ~14 on the 16-unit grid) with Doom-style motion. The pack writes
these as flags for the ROM (`pack_persp.py --momentum --bob 2`):

* **Momentum.** Speed lives in world space. Friction takes 1/16 of it a
  frame, then thrust pushes where you face, so top speed is the walk speed.
  You slide to a stop in about 0.25 s (Doom's friction is 0.906 a tic).
  Turning doesn't swing your momentum round with the view. Into a wall you
  slide along it. `--fric-shift 3` in the pack makes it snappier.
* **View bob.** Doom's: a 0.57 s sine that grows with speed, up to +-2 px at
  full walk, through the vertical scroll. The ROM also writes map rows 2 and
  21 (the view's top and bottom rows again), so the pixels the bob uncovers
  are the view's own.

* About 11,000 spots, ~702,000 views, ~445 MiB: a **512 MiB** cart.
* The bake is about 1.8x the 16-unit route's, so 35-45 min on the 3080. The
  walkable grid uses every CPU core.
* The grid is 382 x 235 cells, over 65,535, so the pack switches the ROM to
  a 32-bit cell index (`FR_CELLS32`).
* `-Scene route -Motion doom` puts the same motion on the 16-unit route with
  no new bake: only the pack and the ROM run again (a few minutes).

### Why blend is off (`-Motion doom-blend` to try it)

Blend (`--blend`) shows the two nearest spots on alternate frames when you
are between them, meant to read as the picture half way between. On a sharp
60 Hz screen it doesn't: the eye sees every edge jumping between two places.
Momentum lets you stop anywhere, so it also kept going at rest and while
turning. Rendering every frame from real pool-room views, left/right
reversals of the picture in 1.5 s:

| | classic | doom-blend | doom |
|---|---|---|---|
| walking 30 deg to the grid | 5 | 48 | 5 |
| walking along the grid | 2 | 15 | 3 |
| turning in place | 0 | 35 | 0 |

It may still suit a real Game Gear, whose slow LCD smears the alternation.
