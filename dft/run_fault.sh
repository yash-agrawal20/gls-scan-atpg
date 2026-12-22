#!/usr/bin/env bash
# Stage 8: Fault flow on the LEC-proven netlist (runs inside WSL; see docs/env.md).
#   wsl -d Ubuntu -e bash dft/run_fault.sh <repo-path-in-wsl> [step ...]
# Steps (default: all): cut atpg chain tap asm
# The work happens in ~/tools/apb_dft (a path without an apostrophe); results are
# copied back to <repo>/dft/out/.
set -euo pipefail
REPO="$1"; shift
STEPS="${*:-cut atpg chain tap asm}"
source "$REPO/dft/fault_env.sh"

W="${FAULT_WORK:-$HOME/tools/apb_dft}"   # override to run steps in parallel
mkdir -p "$W"
cd "$W"
cp "$REPO/syn/apb_fifo_netlist.v"           apb_fifo.nl.v
cp "$REPO/lib/osu035/osu035_stdcells.lib"   cells.lib
cp "$REPO/lib/osu035/osu035_stdcells.v"     cells.v
cp "$REPO/lib/osu035/config.yml"            scl.yml

# Bypass options shared by every step: the clock, and the async reset
# (active-low: held inactive, i.e. high, during Fault's simulations).
BYP=(--clock pclk --reset presetn --activeLow)
ATPG_V="${ATPG_V:-256}"; ATPG_R="${ATPG_R:-256}"; ATPG_M="${ATPG_M:-99}"; ATPG_CEIL="${ATPG_CEIL:-4096}"
log() { echo "[$(date +%T)] $*"; }
# Run a Fault command, drop the pyverilog parser-generator noise, keep Fault's exit status.
q() { "$@" 2>&1 | { grep -v -E 'LALR|shift/reduce' || true; }; return ${PIPESTATUS[0]}; }

for s in $STEPS; do
  case "$s" in
    cut)
      log "cut"
      q fault cut -s scl.yml "${BYP[@]}" -o apb_fifo.cut.v apb_fifo.nl.v
      grep -cE '^\s*input'  apb_fifo.cut.v | sed 's/^/cut inputs: /'
      grep -cE '^\s*output' apb_fifo.cut.v | sed 's/^/cut outputs: /'
      ;;
    atpg)
      log "atpg (PRNG: -v $ATPG_V -r $ATPG_R -m $ATPG_M --ceiling $ATPG_CEIL)"
      time q fault atpg -c cells.v "${BYP[@]}" \
          -v "$ATPG_V" -r "$ATPG_R" -m "$ATPG_M" --ceiling "$ATPG_CEIL" \
          --output-fault-points apb_fifo.faults.yml \
          --output-coverage-metadata apb_fifo.coverage.yml \
          -o apb_fifo.tv.json apb_fifo.cut.v
      ;;
    chain)
      log "chain"
      q fault chain -l cells.lib -c cells.v -s scl.yml "${BYP[@]}" \
          -o apb_fifo.chained.v apb_fifo.nl.v
      ;;
    tap)
      log "tap"
      q fault tap -l cells.lib -c cells.v "${BYP[@]}" -o apb_fifo.jtag.v apb_fifo.chained.v \
          || echo "TAP step failed (optional)"
      ;;
    asm)
      log "asm"
      q fault asm -o apb_fifo.vec.bin -O apb_fifo.out.bin apb_fifo.tv.json apb_fifo.chained.v
      ;;
    *) echo "unknown step $s"; exit 2 ;;
  esac
done

mkdir -p "$REPO/dft/out"
for f in apb_fifo.cut.v apb_fifo.tv.json apb_fifo.raw_tv.json apb_fifo.tv.svf apb_fifo.faults.yml \
         apb_fifo.coverage.yml apb_fifo.chained.v apb_fifo.chained.v.tb.sv.log apb_fifo.jtag.v \
         apb_fifo.jtag.v.tb.sv.log apb_fifo.vec.bin apb_fifo.out.bin; do
  [ -f "$f" ] && cp "$f" "$REPO/dft/out/"
done
log "results copied to dft/out/"
