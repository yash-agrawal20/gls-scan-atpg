#!/usr/bin/env bash
# E5: run sta/run_sta.tcl in the gls-opensta image (WSL docker; built by sta/build_sta.sh).
#   wsl -d Ubuntu -e bash sta/run_sta.sh <repo-path-in-wsl> <lib> <netlist> <period-ns> <tag>
# Paths are repo-relative. The repo is mounted at /work; output goes to build/e5/sta/.
set -euo pipefail
REPO="$1"; LIB="$2"; NETLIST="$3"; PERIOD="$4"; TAG="$5"
mkdir -p "$REPO/build/e5/sta"
docker run --rm -v "$REPO":/work -w /work \
  -e LIB="$LIB" -e NETLIST="$NETLIST" -e PERIOD="$PERIOD" -e OUT=build/e5/sta -e TAG="$TAG" \
  gls-opensta sta -no_init -no_splash -exit sta/run_sta.tcl
