#!/usr/bin/env bash
# User-level (no sudo) Fault environment in WSL: uv + Python 3.12 venv + fault-dft.
set -euo pipefail
if ! command -v uv >/dev/null && [ ! -x "$HOME/.local/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
export PATH="$HOME/.local/bin:$PATH"
uv --version
mkdir -p "$HOME/tools"
cd "$HOME/tools"
[ -d fault-venv ] || uv venv --python 3.12 fault-venv
uv pip install --python fault-venv/bin/python fault-dft
fault-venv/bin/python -m pip --version 2>/dev/null || true
ls fault-venv/bin
fault-venv/bin/fault --version || true
