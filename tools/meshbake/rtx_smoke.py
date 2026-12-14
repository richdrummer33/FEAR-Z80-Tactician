"""Standalone OptiX/PyTorch smoke test; native Windows, no baker dependencies."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent
NATIVE = ROOT / "rtx_native"
BUILD = ROOT / ".rtx_build"


def section(number, name):
    print(f"\n[{number}/5] {name}\n" + "-" * 58)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def optix_include():
    candidates = []
    for key in ("OPTIX_ROOT", "OptiX_INSTALL_DIR", "OPTIX_PATH", "OPTIX_INCLUDE_DIR", "OPTIX91_PATH", "OPTIX90_PATH", "OPTIX81_PATH"):
        if os.getenv(key):
            candidates.append(Path(os.environ[key].strip('"')))
    candidates += [ROOT / "OptiX", ROOT / "optix-sdk", ROOT / "optix-dev"]
    for base in (Path(os.getenv("ProgramData", r"C:\ProgramData")) / "NVIDIA Corporation",
                 Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation",
                 Path.home() / "Downloads", ROOT):
        if base.is_dir():
            candidates.extend(sorted(base.glob("NVIDIA-OptiX-SDK*"), reverse=True))
            candidates.extend(sorted(base.glob("OptiX SDK*"), reverse=True))
    for root in candidates:
        for inc in (root / "include", root):
            if (inc / "optix.h").is_file() and (inc / "optix_stubs.h").is_file():
                header = (inc / "optix.h").read_text(errors="replace")
                match = re.search(r"#\s*define\s+OPTIX_VERSION\s+(\d+)", header)
                if match and int(match.group(1)) >= 80000:
                    return inc.resolve(), int(match.group(1))
    raise RuntimeError("OptiX SDK 8.0+ headers not found. Install SDK or set OPTIX_ROOT to its extracted directory (see README).")


def setup(args):
    require(sys.platform == "win32", "Run run.bat using native Windows Python, not WSL.")
    require(sys.maxsize > 2**32, "64-bit Python is required.")
    try:
        import torch
    except ImportError as e:
        raise RuntimeError("CUDA-enabled PyTorch is missing from this Python. See README for install instructions.") from e
    require(torch.cuda.is_available(), "PyTorch cannot access CUDA. Install a CUDA-enabled PyTorch wheel and check nvidia-smi.")
    from torch.utils.cpp_extension import CUDA_HOME, load
    require(shutil.which("cl.exe"), "MSVC compiler not on PATH. Run run.bat or use x64 Native Tools Command Prompt.")
    require(shutil.which("ninja"), "Ninja missing. Run this Python with -m pip install ninja.")
    require(CUDA_HOME, "CUDA Toolkit not found. The PyTorch wheel alone does not include nvcc. Install matching toolkit; set CUDA_PATH if needed.")
    cuda = Path(CUDA_HOME)
    nvcc = cuda / "bin" / "nvcc.exe"
    require(nvcc.is_file(), f"nvcc not found: {nvcc}")
    inc, version = optix_include()
    nvcc_version = subprocess.check_output([str(nvcc), "--version"], text=True, errors="replace")
    m = re.search(r"release (\d+\.\d+)", nvcc_version)
    toolkit = m.group(1) if m else "unknown"
    if toolkit != "unknown":
        require(toolkit.split('.')[0] == torch.version.cuda.split('.')[0], f"CUDA Toolkit {toolkit} and PyTorch CUDA {torch.version.cuda} major versions differ. Use a matching toolkit.")
    device = torch.device(f"cuda:{args.device}")
    torch.cuda.set_device(device)
    prop = torch.cuda.get_device_properties(device)
    major, minor = torch.cuda.get_device_capability(device)
    print(f"  Python       : {sys.version.split()[0]} ({sys.executable})")
    print(f"  GPU          : {prop.name}  |  SM {major}.{minor}  |  {prop.total_memory / 2**30:.2f} GiB")
    print(f"  PyTorch      : {torch.__version__}  |  CUDA {torch.version.cuda}")
    print(f"  CUDA Toolkit : {toolkit}  |  {cuda}")
    print(f"  OptiX SDK    : {version}  |  {inc}")
    if toolkit != torch.version.cuda:
        print("  [NOTE] Toolkit and wheel CUDA versions differ; matching versions are preferable.")
    print("  [PASS] Prerequisites detected")
    return torch, load, cuda, nvcc, inc, version, major, minor, device


def build_extension(args, load, cuda, nvcc, inc, version, major, minor):
    BUILD.mkdir(exist_ok=True)
    # Compile device PTX separately. Never pass torch headers through nvcc.
    ptx = BUILD / f"device_optix{version}_sm{major}{minor}.ptx"
    print("  Compiling OptiX raygen / closest-hit / miss programs to PTX...")
    subprocess.run([str(nvcc), "--ptx", "-std=c++17", f"-arch=compute_{major}{minor}",
                    "-I", str(inc), "-I", str(NATIVE), str(NATIVE / "device.cu"), "-o", str(ptx)], check=True)
    print("  Building/loading C++ PyTorch extension (first run is slower)...")
    # Separate extension names/build dirs for different OptiX SDK versions.
    ext_dir = BUILD / f"host_optix{version}"
    ext_dir.mkdir(exist_ok=True)
    os.environ.setdefault("MAX_JOBS", "2")
    extension = load(name=f"gg_optix_bake_{version}", sources=[str(NATIVE / "host.cpp")],
                     extra_include_paths=[str(inc), str(NATIVE)],
                     extra_cflags=["/O2"],
                     extra_ldflags=["cuda.lib", "Advapi32.lib"],
                     with_cuda=True, build_directory=str(ext_dir), verbose=args.verbose)
    require(extension.sdk_version() == version, "Native module SDK version mismatch")
    print(f"  [PASS] Native extension loaded (OptiX {extension.sdk_version()})")
    return extension, ptx.read_text(encoding="ascii")


def close_enough(torch, tri, tuv, ids, expected):
    require(tri.is_cuda and tuv.is_cuda, "OptiX returned CPU storage")
    require(tri.dtype == torch.int32 and tuv.dtype == torch.float32, "Unexpected output types")
    torch.testing.assert_close(tri.cpu(), torch.tensor(ids, dtype=torch.int32))
    torch.testing.assert_close(tuv.cpu(), torch.tensor(expected, dtype=torch.float32), rtol=1e-5, atol=1e-5)


def correctness(torch, ext, ptx, device):
    def tensor(x):
        return torch.tensor(x, device=device, dtype=torch.float32)
    # Primitive 0 is farther away; primitive 1 occludes it for some rays.
    vertices = tensor([[[0,0,2],[4,0,2],[0,4,2]], [[0,0,1],[1,0,1],[0,1,1]]])
    scene = ext.Scene(vertices, ptx)
    print(f"  GAS built: 2 triangles, {scene.gas_bytes():,} bytes")
    origin = tensor([0,0,0])
    dirs = tensor([[.2,.3,1],[.8,.6,1],[-.2,.1,1],[.4,.6,2]])
    tri, tuv = scene.trace(origin, dirs)
    close_enough(torch, tri, tuv, [1,0,-1,1], [[1,.2,.3],[2,.4,.3],[float('inf'),0,0],[.5,.2,.3]])
    print("  [PASS] Closest hit, original primitive ID, miss, t/u/v, non-unit ray")
    print("          ray    tri       t          u          v")
    for i, (idx, values) in enumerate(zip(tri.cpu().tolist(), tuv.cpu().tolist())):
        print(f"          {i:3d}    {idx:3d}    {values[0]:9.5f}  {values[1]:9.5f}  {values[2]:9.5f}")
    tri, tuv = scene.trace(tensor([.2,.3,3]), tensor([[0,0,-1]]))
    close_enough(torch, tri, tuv, [0], [[1,.05,.075]])
    print("  [PASS] Double-sided geometry / backface hit")
    tri, tuv = scene.trace(tensor([.2,.3,.9995]), tensor([[0,0,1]]))
    close_enough(torch, tri, tuv, [0], [[1.0005,.05,.075]])
    tri, tuv = scene.trace(origin, dirs[:1], tmax=.9)
    close_enough(torch, tri, tuv, [-1], [[float('inf'),0,0]])
    print("  [PASS] Near and far ray clipping")
    # Produce inputs, trace, then consume outputs on a non-default stream.
    stream = torch.cuda.Stream(device=device)
    with torch.cuda.stream(stream):
        o = torch.zeros(3, device=device)
        d = torch.zeros((32,3), device=device)
        d[:,0] = .2; d[:,1] = .3; d[:,2] = 1
        tri, tuv = scene.trace(o, d)
        assert_gpu = (tri.eq(1).all() & (tuv[:,0] - 1).abs().lt(1e-5).all())
    stream.synchronize()
    require(bool(assert_gpu.item()), "Non-default stream input/trace/output ordering failed")
    print("  [PASS] Non-default PyTorch CUDA stream: GPU producer -> OptiX -> GPU consumer")
    print(f"  Device pointers: dirs=0x{d.data_ptr():x}, tri=0x{tri.data_ptr():x}, tuv=0x{tuv.data_ptr():x}")
    print("  Ray arrays and hit arrays stay in GPU memory; only small test results read back.")


def benchmark(torch, ext, ptx, device, args):
    # Planar tessellated scene; synthetic, deliberately NOT a real level benchmark.
    side = args.grid
    axis = torch.linspace(-1, 1, side+1, device=device)
    y, x = torch.meshgrid(axis[:-1], axis[:-1], indexing="ij")
    step = 2 / side
    z = torch.ones_like(x)
    a = torch.stack((x,y,z), -1)
    b = torch.stack((x+step,y,z), -1)
    c = torch.stack((x,y+step,z), -1)
    d = torch.stack((x+step,y+step,z), -1)
    vertices = torch.stack((torch.stack((a,b,c),-2),torch.stack((b,d,c),-2)), -3).reshape(-1,3,3).contiguous()
    origin = torch.zeros(3, device=device)
    # Ordered raster-like ray directions: hit roughly 64% of the plane.
    n = args.rays
    width = min(2048, n)
    height = (n + width - 1) // width
    idx = torch.arange(n, device=device, dtype=torch.int64)
    rx = ((idx % width).float()+.5) * (2.5/width) - 1.25
    ry = ((idx // width).float()+.5) * (2.5/height) - 1.25
    dirs = torch.stack((rx, ry, torch.ones_like(rx)), -1).contiguous()
    torch.cuda.synchronize(device)
    t0 = time.perf_counter()
    scene = ext.Scene(vertices, ptx)
    init_ms = (time.perf_counter()-t0)*1000
    print(f"  Triangles     : {vertices.shape[0]:,}")
    print(f"  GAS size      : {scene.gas_bytes()/2**20:.2f} MiB")
    print(f"  Scene setup   : {init_ms:.1f} ms (GAS + pipeline, not per launch)")
    print(f"  Rays / launch : {n:,} | {args.repeats} timed launches")
    for _ in range(3):
        tri,tuv = scene.trace(origin,dirs)
    torch.cuda.synchronize(device)
    times = []
    torch.cuda.reset_peak_memory_stats(device)
    wall_start = time.perf_counter()
    for i in range(args.repeats):
        start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
        start.record()
        tri,tuv = scene.trace(origin,dirs)
        end.record()
        end.synchronize()
        ms = start.elapsed_time(end)
        times.append(ms)
        print(f"  Run {i+1:02d}        : {ms:9.3f} ms  |  {n/ms/1000:9.2f} Mrays/s")
    wall = time.perf_counter()-wall_start
    # Entire expected hit mask and t checked on GPU. Read back just scalars.
    expected = (rx.abs() < 1) & (ry.abs() < 1)
    # Exclude exact boundary coordinates where tie/edge semantics may differ.
    interior = ((rx.abs()-1).abs()>1e-5) & ((ry.abs()-1).abs()>1e-5)
    mismatch = ((tri.ge(0) != expected) & interior).sum().item()
    hit_count = tri.ge(0).sum().item()
    bad_t = ((tri.ge(0)) & ((tuv[:,0]-1).abs()>1e-5)).sum().item()
    require(mismatch == 0 and bad_t == 0, f"Benchmark correctness failed: mask mismatches={mismatch}, bad distances={bad_t}")
    med = statistics.median(times)
    print("\n  Results")
    print(f"    Median launch   : {med:.3f} ms")
    print(f"    Best launch     : {min(times):.3f} ms")
    print(f"    Median rate     : {n/med/1000:,.2f} million rays/s")
    print(f"    Loop wall rate  : {n*args.repeats/wall/1e6:,.2f} million rays/s (includes print + sync)")
    print(f"    Hit rate        : {100*hit_count/n:.2f}% ({hit_count:,} hits)")
    print(f"    Hit outputs     : {n*16/2**20:.2f} MiB / launch")
    print(f"    PyTorch peak    : {torch.cuda.max_memory_allocated(device)/2**20:.2f} MiB allocated (not total driver VRAM)")
    print("    [PASS] Full benchmark hit mask and distances")
    print("  NOTE: Synthetic visibility only; not a Game Gear bake-time estimate.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rays", type=int, default=1_048_576)
    parser.add_argument("--repeats", type=int, default=6)
    parser.add_argument("--grid", type=int, default=64, help="mesh cells per side (2 triangles per cell)")
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--verbose", action="store_true", help="show extension build commands")
    args = parser.parse_args()
    require(1 <= args.rays <= 50_000_000 and 1 <= args.repeats <= 100 and 1 <= args.grid <= 1024, "Invalid benchmark dimensions")
    print("="*58 + "\n  GAME GEAR | RTX / OPTIX SMOKE TEST\n  Native Windows  |  PyTorch CUDA  |  zero-copy rays\n" + "="*58)
    section(1,"Environment")
    torch, load, cuda, nvcc, inc, version, major, minor, device = setup(args)
    section(2,"Build native module")
    ext,ptx = build_extension(args, load, cuda, nvcc, inc, version, major, minor)
    section(3,"Known-answer tests")
    correctness(torch,ext,ptx,device)
    section(4,"Synthetic throughput benchmark")
    benchmark(torch,ext,ptx,device,args)
    section(5,"Final verdict")
    print("  PASS - OptiX built-in triangle traversal works with PyTorch CUDA tensors.")
    print("  PASS - Hit IDs, t/u/v, misses, clipping, and stream ordering verified.")
    print("  Next: compare against _visible() using actual bake geometry and rays.")
    print("  Note: no hardware-counter measurement; RT path inferred from OptiX built-in triangles.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[STOP] Interrupted.")
        sys.exit(130)
    except Exception as e:
        print(f"\n[FAIL] {e}\n", file=sys.stderr)
        traceback.print_exc()
        print("See README.md for setup. Use run.bat --verbose for build diagnostics.", file=sys.stderr)
        sys.exit(1)
