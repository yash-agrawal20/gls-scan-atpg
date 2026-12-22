#!/usr/bin/env bash
# E5: fetch the SkyWater sky130_fd_sc_hd standard cells (Apache-2.0) with volare, in WSL
# (volare's temp-file cleanup fails on Windows), and copy the files the flow uses into
# <repo>/lib/sky130/ (git-ignored, ~30 MB).
#   wsl -d Ubuntu -e bash <repo-in-wsl>/scripts/fetch_sky130.sh <repo-in-wsl>
set -euo pipefail
REPO="$1"
PDK_VERSION=c6d73a35f524070e85faff4a6a9eef49553ebc2b      # open_pdks build used for E5
cd ~/tools
[ -x volare-venv/bin/volare ] || { ~/.local/bin/uv venv -q -p 3.12 volare-venv;
  VIRTUAL_ENV=~/tools/volare-venv ~/.local/bin/uv pip install -q volare; }
volare-venv/bin/volare enable --pdk sky130 --pdk-root ~/tools/pdk -l sky130_fd_sc_hd "$PDK_VERSION"
L=~/tools/pdk/sky130A/libs.ref/sky130_fd_sc_hd
mkdir -p "$REPO/lib/sky130"
cp "$L/lib/sky130_fd_sc_hd__tt_025C_1v80.lib" "$L/lib/sky130_fd_sc_hd__ss_100C_1v60.lib" \
   "$L/lib/sky130_fd_sc_hd__ff_n40C_1v95.lib" \
   "$L/verilog/sky130_fd_sc_hd.v" "$L/verilog/primitives.v" "$REPO/lib/sky130/"
echo "$PDK_VERSION" > "$REPO/lib/sky130/VERSION"
ls -la "$REPO/lib/sky130"
