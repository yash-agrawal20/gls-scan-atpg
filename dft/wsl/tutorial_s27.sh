#!/usr/bin/env bash
# Fault tutorial (docs/Source/usage.md) on ISCAS-89 s27, run in a scratch copy of the Fault repo.
set -euo pipefail
source "$1"
fault --version
rm -rf "$HOME/tools/s27" && mkdir -p "$HOME/tools/s27" && cd "$HOME/tools/s27"
cp -r "${FAULT_SRC:?set FAULT_SRC to a clone of https://github.com/AUCOHL/Fault}"/{Benchmarks,Tech} .
mkdir -p Netlists
set -x
fault synth -t s27 -l Tech/osu035/osu035_stdcells.lib -o Netlists/s27.nl.v Benchmarks/ISCAS_89/s27.v > synth.log 2>&1
fault cut Netlists/s27.nl.v --clock CK --reset reset --bypassing VDD=1 --bypassing GND=0
fault -c Tech/osu035/osu035_stdcells.v -v 100 -r 50 -m 95 --ceiling 1000 Netlists/s27.cut.v --clock CK --reset reset --bypassing VDD=1 --bypassing GND=0
nl2bench -o Netlists/s27.bench -l Tech/osu035/osu035_stdcells.lib Netlists/s27.cut.v
fault atpg -g Quaigh -c Tech/osu035/osu035_stdcells.v -b Netlists/s27.bench Netlists/s27.cut.v --clock CK --reset reset --bypassing VDD=1 --bypassing GND=0 -o Netlists/s27.quaigh.tv.json || echo "QUAIGH-FAILED"
fault chain --clock CK --reset reset --bypassing VDD=1 --bypassing GND=0 -l Tech/osu035/osu035_stdcells.lib -c Tech/osu035/osu035_stdcells.v Netlists/s27.nl.v
fault tap --clock CK --reset reset --bypassing VDD --bypassing GND -l Tech/osu035/osu035_stdcells.lib -c Tech/osu035/osu035_stdcells.v Netlists/s27.chained.v || echo "TAP-FAILED"
set +x
ls -la Netlists
