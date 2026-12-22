#!/usr/bin/env bash
# E5: build the OpenSTA image (once). wsl -d Ubuntu -e bash <repo>/sta/build_sta.sh <repo>
set -euo pipefail
cd "$1"
docker build -t gls-opensta sta/ 2>&1 | tail -20
docker run --rm gls-opensta sh -c 'cat /opt/opensta.version; sta -version'
