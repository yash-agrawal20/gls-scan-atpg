# Gate-level simulation and scan/ATPG flow for an APB-programmable FIFO

An APB3-programmable, 16 × 8-bit FIFO with a valid/ready stream port, taken through an
**open-source** implementation and test flow:

RTL → cocotb verification → Yosys synthesis → equivalence check → zero-delay GLS →
X-propagation study → Fault scan insertion and stuck-at ATPG → scan-chain GLS.

Five extensions follow:
- **E1**: an own PODEM ATPG and fault simulator;
- **E2**: transition-delay faults;
- **E3**: DFT rule checks and test-mode fixes;
- **E4**: formal sign-off of scan insertion;
- **E5**: a second library (sky130), static timing and SDF-annotated GLS.

Tools: Yosys 0.71, Icarus Verilog 14, Verilator (lint), cocotb 2.1, SymbiYosys, Fault 0.10
(stuck-at ATPG and scan insertion), OpenSTA 3.2. Cell libraries: OSU 0.35 µm and SkyWater
`sky130_fd_sc_hd`. No commercial tool (Tessent, DFTMAX, Formality, VCS) was used.

## Results

All numbers below come from runs of the committed scripts, and each links to its report.
Unless a row says otherwise, the library is osu035.

| Metric | Value | Report |
|---|---|---|
| RTL | `rtl/apb_fifo.v`: 278 lines for the shipped design (377 with the E3 test-mode and seeded-violation `ifdef` variants) | [rtl_design.md](docs/rtl_design.md) |
| Tests / seeds / traffic | 9 cocotb tests × 20 seeds = 180 runs: 120,061 cycles, 119,361 cycle-accurate output checks, 64,426 stream beats, 7,282 APB writes, 4,915 scoreboard-checked reads | [regression_rtl.md](docs/regression_rtl.md) |
| Functional coverage | **90/90 bins** (100 %) | [coverage_rtl.md](docs/coverage_rtl.md) |
| Testbench quality | 21/21 seeded RTL bugs killed by the tests; the same 21/21 killed by the formal properties alone | [mutation_rtl.md](docs/mutation_rtl.md), [mutation_formal.md](docs/mutation_formal.md) |
| Synthesis | 1,121 cells, **225 flops** (97 `DFFSR` + 128 `DFFPOSX1`), area 215,224 | [synthesis.md](docs/synthesis.md) |
| Equivalence (RTL vs netlist) | **275/275 compare points proven** (Yosys `equiv_induct`, unbounded) | [lec.md](docs/lec.md) |
| Zero-delay GLS | **180/180** on the netlist and **180/180** on the scan-inserted netlist; 0 functional mismatches | [regression_gate.md](docs/regression_gate.md), [failure_log.md](docs/failure_log.md) |
| GLS mismatches root-caused | 4, from the controlled X experiments: 3 RTL X-optimism/pessimism, 1 testbench artifact, 0 real synthesis mismatches | [failure_log.md](docs/failure_log.md) |
| X-propagation cases documented | 6 experiments, RTL vs gate. Result: **1 RTL change** (`out_data` valid-qualified), the rest waived with reasons | [xprop_study.md](docs/xprop_study.md) |
| Formal property set | 37 assertions + 9 covers, proven **unbounded** (k-induction and IC3/PDR) | [formal.md](docs/formal.md) |
| Scan chain | **323 cells** = 225 internal + 98 boundary (Fault), verified by Fault and by Icarus | [dft.md](docs/dft.md) |
| Stuck-at faults (Fault) | 6,860 total, 6,802 detected, **99.15 %** | [dft.md](docs/dft.md) |
| ATPG vectors before / after compaction | 1,536 → **90** | [dft.md](docs/dft.md) |
| Coverage gain from own work | Stuck-at **99.15 % → 100 %** (E1 PODEM top-off, +12 vectors). Transition (LOC) **78.22 % → 90.58 %** (E3 test points, +8.8 % area) | [e1_atpg_results.md](docs/e1_atpg_results.md), [e3_dft_results.md](docs/e3_dft_results.md) |
| Scan patterns verified in simulation | All **90** Fault vectors × 323 bits bit-exact on the scan netlist; **40/40** injected faults caught; the E3 pattern sets (4 sets) also replayed bit-exact | [dft.md](docs/dft.md), [e3_dft_results.md](docs/e3_dft_results.md) |

### Extensions

| | What was built | Headline result |
|---|---|---|
| **E1** | PODEM ATPG, parallel-pattern fault simulator and fault collapsing in Python (`atpg/`) | Fault simulator matches Fault on all 90 vectors (90/90 responses, 180/180 detection lists). The 58 faults Fault missed are all detected; **100 % stuck-at in 102 vectors** |
| **E2** | Transition-delay faults: two-frame unrolling, LOC and LOS, every undetected fault re-checked with SAT | LOC-hold **78.24 %**, LOC-free 93.57 %, LOS 96.73 %. Test coverage is **100 %** in all three: every remaining fault is SAT-proven untestable. E1's stuck-at vectors reach only 47 % LOC |
| **E3** | Scan DFT rule checker (7 rules, incl. a dual-rail X-safety rule) and RTL test-mode fixes behind `test_mode` | 6 seeded violations each trip exactly their rule. Chosen fix: TDF **90.58 %** (from 78.22 %), stuck-at 100 %, +8.8 % area, function unchanged (LEC 275/275) |
| **E4** | Formal sign-off of scan insertion (SAT) and exact X-safety (two-copy miter) | Scan netlist ≡ original in functional, shift and capture modes; **20/20** scan-insertion mutants caught. All outputs proven independent of power-up state (PDR, unbounded) |
| **E5** | sky130 port, OpenSTA timing, SDF-annotated GLS | sky130: 713 cells, 9,214 µm², GLS 180/180, stuck-at 99.98 % (1 redundant fault), TDF 76.15 %. STA Tmin osu035 **10.29 ns**: the SDF sweep fails at 10.27 ns and passes at 10.29 ns. Reset-release removal violations reproduce the STA window |

### Things the flow found

- **An X on `out_data` while `out_valid` was low.** It came from the FIFO storage, which has no reset, and was found by the X study. It was fixed in the RTL by valid-qualifying `out_data` (+1.5 % area). The fix is guarded by mutant M21 and the formal property `F_OUT_DATA_QUALIFIED`.
- **RTL simulation hides X.** `case` and `casez` on an X state or address take the `default` branch in RTL, giving a clean-looking but wrong read and a silently ignored write. The gate-level netlist shows X. Documented as RTL optimism (GLS-01 and GLS-02).
- **Every fault Fault's ATPG missed was testable.** All 58 undetected stuck-at faults sit on the APB read-data path and need one exact address and state combination; PODEM found each with 0 backtracks.
- **Why transition coverage stopped at 78 %.** The cause is held primary inputs and the pointer counter sequence, all SAT-proven. E3 fixes it with launch registers and an observe point.
- **A test hole in the formal properties.** No property checked reset values, so two seeded bugs survived. Fixed with `R_RESET_VALUES`.
- **The testbench's 10 ns clock is too fast for the osu035 netlist.** The `out_data` output path needs 10.29 ns. Zero-delay GLS cannot see this. STA and the SDF simulation agree to 0.02 ns.
- **Releasing reset close to the clock edge is a hazard.** With a pending APB transfer, a release within 0.28 ns of the edge violates the state flops' removal window. Recommendation: a reset synchroniser at integration.

## Repository layout

```
rtl/apb_fifo.v           design (explained decision by decision in docs/rtl_design.md)
tb/                      cocotb: model, drivers, monitor/scoreboard, coverage, tests
                         (functional, X study, scan replay, reset timing)
sva/                     SVA property set (formal/apb_fifo.sby)
syn/  lec/               Yosys synthesis (osu035, sky130) and equivalence scripts
gls/                     run.py / regress.py / Makefile (SIM_MODE=rtl|gate|scan|sky130)
dft/                     Fault scripts (WSL), chain map, DRC checker, E3 / E5 drivers
atpg/                    own PODEM, fault simulator, transition faults, SAT checks (E1, E2)
formal/                  sby tasks, scan-equivalence proofs, X-safety miter (E4)
sta/                     OpenSTA Docker image, constraints, SDF sweep (E5)
docs/                    one report per stage; plan.md is the index
```

## How to run (Windows)

The flow is Windows-native. Only Fault and OpenSTA, which have no Windows builds, run in
WSL Ubuntu. Setup details and every tool quirk are in [docs/env.md](docs/env.md).

**Prerequisites:**
- [OSS CAD Suite](https://github.com/YosysHQ/oss-cad-suite-build) unpacked (Yosys, Icarus, Verilator, SymbiYosys);
- Python 3.13;
- GNU make (e.g. from scoop);
- WSL Ubuntu with Docker, for Fault and OpenSTA.

```powershell
py -3.13 -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
. .\scripts\env.ps1                    # tools on PATH, venv on, cd into an apostrophe-free junction
make -C gls regress SIM_MODE=rtl       # 20-seed RTL regression + coverage
make -C gls synth lec                  # synthesis, equivalence
make -C gls regress SIM_MODE=gate      # zero-delay GLS
make -C gls formal                     # SVA proofs
make -C gls scan-test                  # scan-chain GLS (after the Fault flow, docs/dft.md)
make -C gls e1 e2 e3 e4                # extensions
make -C gls e5-sta e5-sweep            # timing (needs the OpenSTA image, docs/env.md)
```

`scripts/env.ps1` uses `C:\Users\<you>\dv-tools\...` defaults for the OSS CAD Suite and the
junction. Override them with `$env:OSS_CAD_SUITE` and `$env:GLS_LINK`.

## Scope and limits

- **Fault models.** Single stuck-at, plus gross-delay transition faults from the own E2
  engine. There are no small-delay, bridging or cell-aware faults.
- **Timing.** The GLS regression is zero-delay. Timing comes from STA and from one
  SDF-annotated osu035 sweep, without layout: wire delays are zero, the clock is ideal, and
  the netlist has no buffering.
- **Fault's ATPG** is pseudo-random. Deterministic ATPG here is the own PODEM (E1/E2), not a
  production tool.
- **The equivalence and formal proofs** use open-source engines (Yosys `equiv`/`sat`,
  SymbiYosys with yices and ABC PDR). They stand in for Formality or Conformal; they are not
  claimed to be those tools.

## License

MIT, see [LICENSE](LICENSE). The osu035 cell library in `lib/osu035/` comes from the
[Fault](https://github.com/AUCOHL/Fault) repository and keeps its Apache 2.0 licence
([lib/osu035/FAULT_LICENSE.txt](lib/osu035/FAULT_LICENSE.txt)). The sky130 library is not
included; `scripts/fetch_sky130.sh` downloads it.
