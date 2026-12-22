# Implementation plan: GLS + Scan/ATPG flow for `apb_fifo` (Windows-native)

Source spec: `../Description/gls_scan_atpg_project.md`. This plan replaces the spec's WSL2 setup with a
native Windows flow. Only the tools that have no Windows build use a Linux fallback (see the "Windows
gaps" section at the end).

## Toolchain (checked 2026-12-21)

| Need | Windows tool | Status |
|---|---|---|
| RTL and gate-level sim | Icarus 14.0 (devel), from the OSS CAD Suite at `%USERPROFILE%\dv-tools\oss-cad-suite` | installed |
| Lint | Verilator 5.055 (same suite) | installed |
| Synthesis / LEC | Yosys 0.71, `eqy`, `sby` (same suite) | installed |
| Waves | GTKWave (same suite) | installed |
| Testbench | cocotb 2.x in a project venv (Python 3.13 at `C:\Python313`) | to install |
| Build driver | cocotb Python runner (`cocotb_tools.runner`), plus a thin `make` wrapper (scoop make) | to write |
| Cell library | OSU 0.35 um (`osu035`) from the Fault repo, liberty + Verilog models | to download |
| Scan stitch / ATPG | Fault: **no native Windows build** (see decision D1) | open |
| STA / SDF (stretch) | OpenSTA: no Windows build, so WSL Ubuntu (already present) | stretch only |

The suite's `bin` and `lib` folders go first in PATH (`scripts/env.ps1`), the same rule as the MooresLab setup.
Known Windows hazard: the apostrophe in `Winter'26` breaks some Git Bash/Make paths. The runner uses
relative paths and Python `subprocess` (no shell). The Stage 1 smoke test checks this before any real work.

## Stages

Each stage has deliverables and a "done when" gate. Nothing moves to the next stage until its gate passes.

### Stage 1: Environment (~2h)
- `scripts/env.ps1`: PATH for the suite, activates `.venv`.
- `.venv` with `cocotb`, `pytest`; record versions in `docs/env.md`.
- `lib/osu035/`: `osu035_stdcells.lib` + Verilog cell models; check that Icarus compiles the models
  (UDPs and `specify` blocks).
- Smoke test: an 8-bit counter driven by cocotb through the Python runner with Icarus, run from this
  path (apostrophe test), and also run against its Yosys/osu035 netlist.
- **Done when:** `iverilog -V`, `verilator --version`, `yosys -V` run; the smoke test passes on RTL and on the
  netlist; the Fault route from D1 runs its tutorial example end to end.

### Stage 2: RTL `rtl/apb_fifo.v` (~4h)
Single file, ~300 lines, one clock `pclk`, async active-low `presetn`.
- **APB slave:** a one-hot FSM `IDLE/SETUP/ACCESS` with a `default` branch; `PREADY` is always 1 (no wait states);
  `PSLVERR` on any address outside 0x00-0x10 or an unaligned one.
- **Register file:** CTRL (`enable`, self-clearing `flush`, `almost_full_thr[7:4]`), STATUS (RO + W1C sticky
  `overflow`/`underflow`), COUNT, IRQ_EN, SCRATCH (32-bit, reset).
- **FIFO core:** `reg [7:0] mem [0:15]` with **no reset** (deliberate), 4-bit pointers, 5-bit count;
  synchronous `flush` clears the pointers and count in one cycle.
- **`casez` priority encoder:** the address decode, written as `casez (paddr[7:2])`, so the X study has a real target.
- `irq = |(status[4:0] & irq_en[4:0])`.
- Lint clean with `verilator --lint-only -Wall` (waivers inline, each with a reason).
- **Done when:** lint is clean and a short directed test shows push, pop and register access.

### Stage 3: RTL verification with cocotb (~4h)
`tb/` layout:
- `apb_driver.py`: `write(addr, data)`, `read(addr) -> (data, slverr)`, with optional back-to-back.
- `stream.py`: push driver (random `in_valid` gaps), pop driver (random `out_ready` stalls), monitors.
- `model.py`: reference FIFO queue + register model (W1C, self-clearing flush, almost_full threshold, irq).
- `scoreboard.py`: checks every pop's data, every register read and `irq` every cycle.
- `coverage.py`: a dict of bins (count levels empty/1..15/full/almost-full, each STATUS bit set and cleared,
  back-to-back APB accesses, PSLVERR); dumped to JSON per run and merged into `docs/coverage.md`.
- `test_apb_fifo.py`: the 8 spec tests. **Port-only access** (no hierarchical peeks), so the same file
  runs unchanged on RTL, the gate netlist and the scan netlist.
- `run.py --mode rtl|gate|scan --test <t> --seed <n> --waves`; `regress.py --seeds 20` writes a summary.
- Optional: `sva/apb_fifo_props.sv` with 5-10 properties, proven with `sby` (immediate asserts under
  `` `ifdef FORMAL ``, the pattern that worked on the contest).
- **Done when:** 8 tests x 20 seeds pass on RTL, the random test runs 1,000+ transactions per seed, and coverage is reported.

### Stage 4: Synthesis (~2h)
- `syn/synth.ys` as in the spec, against `osu035_stdcells.lib`, with `dfflegalize` before `dfflibmap` if needed.
- Record cells, flops and area from `stat -liberty` into `syn/reports/`.
- Check the mapping: async reset goes to `DFFSR` (async set/reset flop); sync `flush` becomes mux logic in
  front of plain DFFs (osu035 has no sync-reset flop); the non-reset `mem` goes to `DFFPOSX1`. Write this up.
- **Done when:** `syn/apb_fifo_netlist.v` exists, the numbers are recorded and the flop types are explained.

### Stage 5: Equivalence (~2h)
- `lec/equiv.ys`: Option A from the spec (`equiv_make/simple/induct/status -assert`), cell behaviour from
  the osu035 Verilog models or `read_liberty`.
- Cross-check with `lec/apb_fifo.eqy` (`eqy`, partitioned, also native). Option B (sby miter) only if both stall.
- **Done when:** proven, or every unproven point is explained in `docs/lec.md` (the likely case is the non-reset `mem`
  under induction).

### Stage 6: Zero-delay GLS (~3h)
- `run.py --mode gate` compiles `syn/apb_fifo_netlist.v` + the osu035 models with Icarus; the tests are unchanged.
- Each mismatch: dump RTL and gate FST, find the first divergence in GTKWave, classify it (real / X-pessimism /
  TB race), fix it, and log it in `docs/failure_log.md` (symptom, first divergent signal and time, root cause, fix).
- Watch for the zero-delay race: drive on the falling edge or with a `#1` skew in the drivers, decided once in Stage 3.
- **Done when:** all tests pass at gate level and every failure hit is logged.

### Stage 7: X-propagation study (~3h)
- `tb/test_xprop.py`, mode-aware: internal handles differ between RTL (`mem[3]`) and netlist (Yosys flop
  names), so a small name map per mode lives in `tb/hier.py`. These are the only tests that peek inside.
- Experiments: read a never-written entry; X on the FSM state (one-hot `case`); SCRATCH without reset
  (`` `ifdef XPROP_NO_SCRATCH_RST ``); X into the `casez` decode.
- `docs/xprop_study.md`: the spec's table, with a decision per row: RTL fix / valid-qualify / waiver.
- **Done when:** the table is filled with observed results (not predictions) and each fix is justified.

### Stage 8: Scan insertion + ATPG (~5h)
Per decision D1, but the steps are the same: cut -> ATPG stuck-at + fault sim -> stitch chain -> (TAP if supported) -> compact.
- `dft/run_dft.*` drives the flow and stores the netlists, vectors and logs in `dft/out/`.
- Record total faults, detected, coverage %, vectors before and after compaction, and chain length.
- Analysis in `docs/dft.md`: undetected faults by net and cause (redundancy, tie-offs, async reset paths,
  non-reset storage); one or two fixes (e.g. a test point or async-reset control in test mode) with the coverage change.
- State the limits plainly: stuck-at only, no transition/at-speed faults, no memory BIST.
- **Done when:** all of the numbers above are recorded and the undetected faults are classified.

### Stage 9: Scan-chain GLS (~3h)
Native Icarus + cocotb, `run.py --mode scan`:
- `test_scan_flush`: `scan_en=1`, shift a `0011...` pattern of length chain+4, check that it comes out after exactly N cycles.
- `test_scan_capture`: for 10 or more Fault vectors: shift in, one capture clock with `scan_en=0`, shift out, compare
  with Fault's expected response (a vector-file parser in `tb/atpg_vectors.py`).
- The Stage 3 functional tests with `scan_en=0` (and test-mode inputs at their inactive values).
- **Done when:** the chain test passes and 10 or more ATPG patterns match.

### Stage 10 (stretch): SDF GLS (~5h)
- OpenSTA in WSL (the only option) reads the netlist + liberty and writes the SDF to `sta/`; Icarus on Windows
  annotates it with `$sdf_annotate` for a reduced test. Document what Icarus honoured. Skip if time is short.

### Stage 11: Wrap-up
- `README.md`: results table first (spec section 12), then how to run on Windows.
- Fill in the resume numbers; check the honesty guardrails (open-source, stuck-at, zero-delay).

## Order and estimates

| Week | Stages | Hours |
|---|---|---|
| 1 | 1-3 | ~10 |
| 2 | 4-7 | ~10 |
| 3 | 8-9, 11 | ~8 |
| opt | 10 | ~5 |

## Windows gaps and decisions

**D1: how to run Fault.** It ships only as a Nix package, Linux/macOS pip wheels (`fault-dft`) and, in the
latest docs only, a Docker image.
- **A (recommended): Fault alone in the existing WSL Ubuntu**, `pip install fault-dft` in a venv there. It reads
  the netlist from the Windows folder and writes the scan netlist and vectors back; everything else, including
  scan GLS, stays native. One Linux step, and it is the tool the resume bullet names.
- B: Docker Desktop on Windows. Heavy on 7.4 GB RAM, and the image route is not in the stable docs.
- C: fully native: a Python scan stitcher on the Yosys netlist + an ATPG (Atalanta built with scoop gcc, or
  hand-written PODEM). About 8-10 extra hours, and the bullet could no longer say "Fault".

**D2: spec gaps in push/pop semantics** (needed before the RTL is written). Proposed:
- `in_ready = enable` (it does not drop when full), so "a push while full is dropped and sets `overflow`" is a real event
  (`in_valid && full`).
- `out_valid = enable && !empty`; `underflow` sets on `out_ready && empty && enable` (a pop attempt while empty).
- `enable=0`: both ports are idle (no transfers, no overflow/underflow); registers stay accessible.
- Push and pop in the same cycle when full: the pop happens and the push is dropped (overflow); when empty, the push happens
  and no underflow.
- `almost_full = count >= almost_full_thr` (threshold 0 means always set; noted as a corner).
- Unaligned or out-of-range address: `PSLVERR=1`, write ignored, read data 0.

**D3: git.** The current git root is `%USERPROFILE%`, which has a public GitHub Pages remote. Proposed: `git init`
inside `gls-scan-atpg/` so the project is its own repo, with no remote until you add one.
