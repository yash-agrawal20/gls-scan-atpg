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
- **APB slave:** a one-hot FSM `IDLE/WAIT/ACCESS` with a `default` branch and one wait state: decode and
  read data are registered in `WAIT`, `PREADY=1` in `ACCESS` (changed while writing the RTL, see
  docs/rtl_design.md D1); `PSLVERR` on any address outside 0x00-0x10 or an unaligned one.
- **Register file:** CTRL (`enable`, self-clearing `flush`, `almost_full_thr[7:4]`), STATUS (RO + W1C sticky
  `overflow`/`underflow`), COUNT, IRQ_EN, SCRATCH (32-bit, reset).
- **FIFO core:** `reg [7:0] mem [0:15]` with **no reset** (deliberate), 4-bit pointers, 5-bit count;
  synchronous `flush` clears the pointers and count in one cycle.
- **`casez` priority encoder:** the address decode `casez (paddr)`: unaligned first, then the 0x00-0x1F
  window by word index; the priority is functional (D2), and the X study has a real target.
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
- **Status (2026-12-22): done as part of E5** ([e5_second_library.md](e5_second_library.md)): OpenSTA in
  Docker on WSL; Icarus honours IOPATH delays and the models' timing checks after four SDF adaptations.

### Stage 11: Wrap-up
- `README.md`: results table first (spec section 12), then how to run on Windows.
- Fill in the resume numbers; check the honesty guardrails (open-source, stuck-at, zero-delay).
- **Status (2026-12-22): done.** `README.md` has the spec section 12 table (every number linked to its
  report), the extensions, the findings and how to run it on Windows; `requirements.txt` pins cocotb and pytest.

## Master's-level extensions (approved 2026-12-21: E1-E5)

The spec's flow (Stages 1-9) is the **baseline**. The extensions add work that is designed, measured
and defended here, with Fault and the commercial-flow concepts as the reference.

### E1: Own ATPG engine + fault simulator (`atpg/`, Python)
- Read the Yosys JSON netlist of the cut (combinational) design; levelize; collapse faults by
  equivalence (checkpoint theorem / gate-level equivalence rules); report total vs collapsed fault counts.
- Fault simulator: parallel-pattern single-fault propagation (bit-parallel Python ints, 64+ patterns per word).
- Test generator: random phase, then **PODEM** (D-algebra, 5-valued) for the remaining faults with a
  backtrack limit; label each fault detected / redundant (proven untestable) / aborted.
- Static compaction (reverse-order fault simulation) + don't-care fill.
- **Cross-validation:** coverage and per-fault detection compared with Fault on the same netlist; each disagreement explained.
- Unit tests on ISCAS-85 c17 and ISCAS-89 s27 (known results) before `apb_fifo`.
- **Status (2026-12-22): done**, see [atpg_engine.md](atpg_engine.md). Departures from this plan:
  reads Fault's cut netlist instead of the Yosys JSON (identical fault universe, so the comparison
  is one-to-one), and uses two 3-valued machines instead of a 5-valued algebra (equivalent).
  Greedy set-cover compaction was added to reverse-order compaction.

### E2: Transition-delay faults (`atpg/tdf.py`)
- Slow-to-rise / slow-to-fall faults with **launch-on-capture** (two-frame unrolling of the cut netlist via
  the scan flops' D->Q mapping): V1 initializes, V2 launches, PODEM on frame 2 with an initialization constraint on frame 1.
- Report TDF coverage vs stuck-at coverage on the same design; show which faults stuck-at patterns miss.
- Gate-level simulation of a few LOC patterns on the scan netlist (Icarus, two capture pulses).
- **Status (2026-12-22): done**, see [tdf.md](tdf.md). Beyond the plan: LOS and a LOC-free reference
  alongside LOC; every untestable verdict proven by an independent Yosys SAT miter, with SAT as the
  fallback test generator for PODEM aborts; all LOC and LOS vectors (not a few) replayed in Icarus
  with transition-fault injection.

### E3: DFT rule checks + test-mode fixes (`dft/drc.py`)
- Checker on the synthesized netlist: async set/reset reachable from non-PI logic, flops not on a chain,
  X sources (non-reset flops feeding observe points), clock driven by logic, combinational loops.
- Fixes in RTL behind a `test_mode` input: async reset controllable in test mode, X-bounding of the
  non-reset storage at observe points, and one or two test points chosen from E1's hard-fault list.
- Measure: DRC violations before and after, stuck-at and TDF coverage before and after, and the area cost.
- **Status (2026-12-22): done**, see [dft_rules.md](dft_rules.md).
  - **DRC.** Seven rules: CLK, RST, SEQ, LOOP, DRV, CONST, and a dynamic three-valued XSAFE
    check. Each of six seeded violations trips exactly its own rule, and the shipped design
    is clean. Every async reset already comes from `presetn`, so no reset fix was needed.
  - **Fixes.** The test points were chosen from E2's untestable-fault classes rather than
    E1's list (E1 reached 100 % stuck-at): launch registers for the held inputs, plus a
    read-data observe point.
  - **Measured.** Six variants, each LEC-proven unchanged in functional mode and measured
    with two pattern sets (test_mode = 1 and 0). The chosen variant reaches 90.58 % LOC-hold
    TDF coverage, up from 78.22 %, for +8.8 % area, with stuck-at still at 100 %. It went
    through Fault chain insertion and Icarus replay.

### E4: Formal sign-off (`formal/`)
- SVA property set (protocol, FIFO invariants, register semantics, irq equation) proven **unbounded**
  with SymbiYosys k-induction (with strengthening invariants where induction fails); covers reached.
- Equivalence of the **scan-inserted netlist with `scan_en=0`/`test_mode=0`** against the pre-scan netlist
  (Yosys equiv / eqy, or an sby miter), i.e. proving scan insertion did not change the function.
- **Status (2026-12-22): done**, see [e4_formal_signoff.md](e4_formal_signoff.md).
  - **Property set.** Proven unbounded with k-induction and with PDR (see [formal.md](formal.md)).
  - **Scan equivalence.** Register-correspondence SAT proofs in three modes: functional
    (test = shift = tck = 0), shift (chain integrity against `chain.json`) and capture. All
    three are proven for the osu035 baseline, the E3 `full` variant and the sky130 netlist.
    20/20, 16/16 and 16/16 scan-insertion mutants are caught, and each mode catches some
    that the other two miss.
  - **X-safety.** A two-copy miter proves every output independent of power-up state,
    unbounded with PDR. Both Stage 7 X bugs are caught as negative controls.

### E5: Second library + timing GLS (`sky130/`, `sta/`)
- Re-run synthesis -> LEC -> GLS -> DFT on SkyWater `sky130_fd_sc_hd`; compare area, flop count, fault
  coverage (Fault and E1) with osu035.
- OpenSTA (WSL) timing report + SDF; Icarus `$sdf_annotate` GLS of a reduced regression; provoke and explain a
  setup or recovery/removal violation (e.g. reset release near the clock edge).
- **Status (2026-12-22): done**, see [e5_second_library.md](e5_second_library.md).
  - **sky130.** Synthesis gives 713 cells, 9,214 µm². LEC is 275/275, the 20-seed GLS
    regression passes 180/180, Fault's chain is verified, and the E4 proofs pass. Stuck-at
    coverage is 99.98 % (one fault, redundant by hand analysis) and LOC TDF 76.15 %, against
    osu035's 100 % and 78.22 %.
  - **STA** (OpenSTA in Docker on WSL, testbench constraints). The minimum period is
    10.29 ns on osu035, so the 10 ns testbench clock is too fast for the output path. On
    sky130 it is 4.93 ns (tt), 9.52 ns (ss) and 3.19 ns (ff).
  - **SDF GLS on osu035.** The failure boundary is 10.27–10.29 ns, against STA's
    10.292 ns. Reset released inside the 0.28 ns removal window gives `$removal`
    violations on the APB state flops, at the same boundary STA reports.

## Order and estimates

| Phase | Stages | Hours |
|---|---|---|
| 1 | 1-3 (env, RTL, cocotb + SVA) | ~12 |
| 2 | 4-7 (synth, LEC, GLS, X study) | ~10 |
| 3 | 8-9 (Fault baseline, scan GLS) | ~8 |
| 4 | E1, E2 (own ATPG, TDF) | ~20 |
| 5 | E3, E4 (DRC + test-mode fixes, formal sign-off) | ~11 |
| 6 | E5, 11 (sky130 + SDF, README) | ~10 |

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

**D3: git.** The current git root is the home folder, which already has a remote for another project. Proposed: `git init`
inside `gls-scan-atpg/` so the project is its own repo, with no remote until you add one.
