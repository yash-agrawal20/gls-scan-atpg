#!/usr/bin/env bash
# Download the latest Linux x64 OSS CAD Suite into ~/tools (user level, no sudo).
set -euo pipefail
cd "$HOME/tools"
if [ ! -d oss-cad-suite ]; then
  url=$(curl -s https://api.github.com/repos/YosysHQ/oss-cad-suite-build/releases/latest \
        | grep -o '"browser_download_url": *"[^"]*linux-x64[^"]*\.tgz"' | head -1 | sed 's/.*"\(https[^"]*\)"/\1/')
  echo "URL: $url"
  curl -L --fail -o oss-cad-suite.tgz "$url"
  tar xzf oss-cad-suite.tgz
  rm oss-cad-suite.tgz
fi
source oss-cad-suite/environment
yosys -V
iverilog -V 2>&1 | head -1
du -sh oss-cad-suite
