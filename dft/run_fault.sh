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
# E3: NETLIST / OUTDIR (repo-relative) select another netlist, e.g. a test-mode variant
NETLIST="${NETLIST:-syn/apb_fifo_netlist.v}"; OUTDIR="${OUTDIR:-dft/out}"
cp "$REPO/$NETLIST"                         apb_fifo.nl.v
# E5: LIB=sky130 selects the second library (default osu035)
if [ "${LIB:-osu035}" = sky130 ]; then
  cp "$REPO/lib/sky130/sky130_fd_sc_hd__tt_025C_1v80.lib" cells.lib
  # sky130 models need FUNCTIONAL (no specify/power pins) and a UNIT_DELAY value
  { echo '`define FUNCTIONAL'; echo '`define UNIT_DELAY #1'
    cat "$REPO/lib/sky130/primitives.v" "$REPO/lib/sky130/sky130_fd_sc_hd.v"; } > cells.v
  cp "$REPO/dft/sky130/config.yml"          scl.yml
else
  cp "$REPO/lib/osu035/osu035_stdcells.lib"   cells.lib
  cp "$REPO/lib/osu035/osu035_stdcells.v"     cells.v
  cp "$REPO/lib/osu035/config.yml"            scl.yml
fi

# Bypass options shared by every step: the clock, and the async reset
# (active-low: held inactive, i.e. high, during Fault's simulations).
BYP=(--clock pclk --reset presetn --activeLow)
# ATPG budget: ATPG_CHUNKS chunks of ATPG_CHUNK new pseudo-random vectors each.
ATPG_CHUNK="${ATPG_CHUNK:-256}"; ATPG_CHUNKS="${ATPG_CHUNKS:-8}"; ATPG_STEP="${ATPG_STEP:-128}"; ATPG_M="${ATPG_M:-99}"
# Why chunks: `fault atpg` runs its simulations on a thread pool and each one shells out
# through Foundation.Process (String.sh(): run(); waitUntilExit(); terminationStatus).
# With concurrent workers, swift-corelibs-foundation sometimes still reports the child
# as running after waitUntilExit() returns, and the terminationStatus getter traps:
# SIGILL, exit 132, kernel log "thpool-N ... trap invalid opcode ... in fault.exe",
# fault.exe+0x5678c1 = Foundation.Process.terminationStatus.getter. It hit after a few
# hundred vectors in 5 of 6 long runs. Each chunk continues from the previous chunk's
# vectors (--iterating-upon) with its own fixed seed, so a trapped chunk is simply rerun
# (identical vectors) and at most one chunk of work is lost. See docs/dft.md.
ATPG_SEED_BASE="${ATPG_SEED_BASE:-0123456789AB0000}"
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
      : > apb_fifo.atpg.log
      prev=""
      for k in $(seq 1 "$ATPG_CHUNKS"); do
        seed=$(printf '%016X' $(( 0x$ATPG_SEED_BASE + k )))
        iter=(); [ -n "$prev" ] && iter=(--iterating-upon "$prev")
        for try in 1 2 3 4; do
          log "atpg chunk $k/$ATPG_CHUNKS seed $seed try $try (+$ATPG_CHUNK vectors, step $ATPG_STEP)" | tee -a apb_fifo.atpg.log
          set +e
          ( time stdbuf -o0 fault atpg -c cells.v "${BYP[@]}" \
              -v "$ATPG_STEP" -r "$ATPG_STEP" -m "$ATPG_M" --ceiling "$ATPG_CHUNK" --rng-seed "$seed" \
              "${iter[@]}" -o "chunk$k.tv.json" apb_fifo.cut.v ) 2>&1 \
              | grep -v -E 'LALR|shift/reduce' | tee -a apb_fifo.atpg.log
          rc=${PIPESTATUS[0]}
          set -e
          [ "$rc" -eq 0 ] && break
          echo "chunk $k: fault atpg exit $rc (132 = Foundation.Process trap), retrying" | tee -a apb_fifo.atpg.log
          [ "$try" -eq 4 ] && { echo "chunk $k failed 4 times"; exit 1; }
        done
        prev="chunk$k.tv.json"
      done
      cp "$prev" apb_fifo.tv.json
      # every chunk's raw (pre-compaction) set = previous compacted set + its new vectors;
      # keep them all (outside git) so the report can check that compaction lost nothing
      mkdir -p "$REPO/build/atpg"
      rm -f apb_fifo.raw_tv.json "$REPO"/build/atpg/chunk*.raw_tv.json
      cp chunk*.raw_tv.json "$REPO/build/atpg/"
      ;;    chain)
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

mkdir -p "$REPO/$OUTDIR"
for f in apb_fifo.atpg.log apb_fifo.cut.v apb_fifo.tv.json apb_fifo.raw_tv.json apb_fifo.tv.svf apb_fifo.faults.yml \
         apb_fifo.coverage.yml apb_fifo.chained.v apb_fifo.chained.v.tb.sv.log apb_fifo.jtag.v \
         apb_fifo.jtag.v.tb.sv.log apb_fifo.vec.bin apb_fifo.out.bin; do
  [ -f "$f" ] && cp "$f" "$REPO/$OUTDIR/"
done
log "results copied to $OUTDIR/"
