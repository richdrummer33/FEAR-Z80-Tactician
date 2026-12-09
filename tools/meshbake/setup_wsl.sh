#!/usr/bin/env bash
# One-time WSL2 (Ubuntu) setup for the GPU mesh bake: compiler, a Python venv
# at ~/mbvenv with numpy, pillow and CUDA PyTorch. Safe to run again.
# Called by bake.ps1 (-Setup, or automatically when ~/mbvenv is missing).
set -euo pipefail
VENV=${MB_VENV:-$HOME/mbvenv}
TORCH_INDEX=${MB_TORCH_INDEX:-https://download.pytorch.org/whl/cu124}
say() { printf '\n\033[1;36m>> %s\033[0m\n' "$*"; }

need=()
command -v gcc >/dev/null || need+=(build-essential)
python3 -c "import venv, ensurepip" 2>/dev/null || need+=(python3-venv)
if [ ${#need[@]} -gt 0 ]; then
  say "Installing ${need[*]} (asks for your Linux password)"
  sudo apt-get update -q && sudo apt-get install -y -q "${need[@]}"
else
  say "gcc and python3-venv already installed"
fi

if [ ! -x "$VENV/bin/python" ]; then
  say "Creating Python environment at $VENV"
  python3 -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
say "Installing numpy and pillow"
pip install -q --upgrade pip numpy pillow
if python -c "import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)" 2>/dev/null; then
  say "PyTorch with CUDA already installed"
else
  say "Installing PyTorch for CUDA (about 2.5 GB download, a few minutes)"
  pip install --upgrade torch --index-url "$TORCH_INDEX"
fi

say "Checking the GPU"
if command -v nvidia-smi >/dev/null; then nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader || true; fi
python - <<'PY'
import torch
if torch.cuda.is_available():
    print("   PyTorch %s sees %s: the bake will run on the GPU." % (torch.__version__, torch.cuda.get_device_name(0)))
else:
    print("   PyTorch %s sees no CUDA GPU: the bake will run on the CPU." % torch.__version__)
    print("   Fix: update the NVIDIA driver on Windows (WSL uses it), then run: wsl --update")
PY
say "Setup done"
