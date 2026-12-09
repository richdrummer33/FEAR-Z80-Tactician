# Running the E1M1 pool-room bake on your own PC (GPU pair-snap)

The bake has two halves that run side by side:

- **Tracer** (`tools/panobake/pano_trace.c`): C + OpenMP, renders the
  97,472 views (1,523 spots x 64 headings). It uses every CPU thread.
- **Pair-snap** (`tools/meshbake/meshbake.py bake`): matches each 8x8 cell
  of each view to the 384-tile set and picks the A/B dither pair. On the
  cloud box this ran on the CPU too and competed with the tracer. On this
  branch it runs on the GPU through PyTorch (`--device auto` picks CUDA
  when torch sees it). The output is the same as the numpy path; only float
  ties differ, under 0.01% of cells.

## One-time setup (Windows 10/11 + WSL2 Ubuntu)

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
- Add `--device cpu` to skip the GPU (numpy).

Each line is time-stamped. The bake prints `node N / 1523  R views/s  eta M min`
every 25 spots.

## Expected time (i7-13700K, RTX 3080)

| step | time |
|---|---|
| tracer build + light cache | ~10 s |
| bake (tracer-bound once pair-snap is on the GPU) | ~6-10 min |
| previews, pack, ROM | ~2-3 min |
| **total** | **~9-13 min** |

With `--device cpu` the bake is about 1.5-2x slower, since numpy pair-snap
takes CPU time from the tracer. For reference, the 4-vCPU cloud box ran the
same bake in 34 min.

## If the pack is over 64 MiB

The brighter look has more detail, so views may code a little bigger.
`run_local.sh` checks this. If the pack doesn't fit, it trims the dither
patches from 64 to 48 a view (`meshbake.py trim-b`) and packs again.
