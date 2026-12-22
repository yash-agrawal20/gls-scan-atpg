# E5: Second library (sky130) and timing (STA + SDF GLS)

E5 runs the same RTL through two technologies and compares them at each step. It then adds
timing, which every earlier stage left out, because all earlier simulation was zero-delay:

1. **sky130_fd_sc_hd**. Synthesis, LEC, gate-level regression, Fault scan insertion, the E4
   scan-equivalence proofs, and stuck-at and LOC transition coverage with the E1/E2 engines,
   compared against osu035.
2. **Static timing with OpenSTA**, constrained like the testbench: osu035, plus sky130 at
   three corners.
3. **SDF-annotated GLS** on osu035. A clock-period sweep checks the STA minimum period in
   simulation, and a reset-release experiment provokes real removal violations.

The same RTL (`rtl/apb_fifo.v`, default build) is used throughout. Tools and versions:
- sky130 PDK c6d73a35 through volare (`lib/sky130/VERSION`);
- OpenSTA 3.2.0 (git d7b8614) in Docker on WSL;
- Icarus 14 and Yosys 0.71 natively on Windows.

## 1. Library comparison

| | osu035 (0.35 µm, 3.3 V) | sky130_fd_sc_hd (130 nm, 1.8 V, tt) |
|---|---|---|
| Synthesis script | `syn/synth.ys` | `syn/synth_sky130.ys` |
| Cells | 1121 | 713 |
| Area (liberty units; µm² for sky130) | 215,224 | 9,213.8 |
| Sequential share of area | 55 % | 54 % |
| Flops | 97 `DFFSR` + 128 `DFFPOSX1` | 94 `dfrtp_1` + 3 `dfstp_1` + 128 `dfxtp_1` |
| LEC against the RTL | 275/275 proven | 275/275 proven |
| Zero-delay GLS regression (20 seeds × 9 tests) | 180/180 | **180/180**, 90/90 coverage bins |
| Fault scan chain (internal + boundary) | 225 + 98 = 323, verified | 225 + 98 = 323, **verified** |
| Area after scan insertion | 376,940 (+75.1 %) | 15,911.5 (+72.7 %) |
| E4 proofs (functional / shift / capture) | proven, 20/20 mutants | **proven, 16/16 mutants** |
| Collapsed-pin fault sites (E1 cut) | 3,430 (depth 33) | 2,514 (depth 31) |
| Stuck-at coverage, E1 PODEM (vectors) | 6860/6860 = **100 %** (102) | 5027/5028 = **99.98 %** (99); 1 redundant |
| LOC-hold transition coverage, E2 (vectors) | 5366/6860 = **78.22 %** (156) | 3829/5028 = **76.15 %** (170) |
| TDF untestable / aborted | 1472 / 22 | 1157 / 42 |
| STA minimum period (testbench constraints) | 10.29 ns | 4.93 ns (tt), 9.52 ns (ss), 3.19 ns (ff) |

The coverage settings match E3: same seed, backtrack limit 2000, pin fault model
(`dft/e5_coverage.py`, `build/e5/coverage.json`).

### What the comparison shows

- **The flow is library-independent, after four fixes.** Each one was a hidden assumption
  that only failed once a second library came in:
  1. The liberty parser could not handle sky130's nested groups and quoted names. It found
     0 sky130 cells and is now brace-matched (`atpg/netlist.py`).
  2. The netlist cell regex assumed upper-case cell names.
  3. The scan-chain walker (`dft/chain_map.py`) only recognised osu035's inverting
     `MUX2X1`. Fault builds sky130 chains from the non-inverting `mux2_1`.
  4. The E4 proof script (`formal/scan_equiv.py --lib sky130`) hard-coded the osu035 flop
     pins `R`/`S`. sky130 uses `RESET_B`/`SET_B`.
- **sky130 maps the design into fewer, more complex cells**: `a311oi`, `o2111ai`, `mux4`
  and `maj3`, where osu035 has only 2–3-input gates. That means 27 % fewer fault sites and
  shallower logic.
- **Transition coverage is 2 points lower on sky130.** The large-cell structure gives LOC
  fewer independent launch conditions, and PODEM aborts twice as many faults (42 against
  22) at the same backtrack limit.
- **The sky130 enable flops (`edfxtp`) are excluded on purpose.** Fault's chain insertion
  expects a plain D flop with the scan mux in front of D, so the FIFO's write enable is
  built from a `mux2` instead. That costs a little area and keeps the scan flow uniform.

### The single untestable sky130 stuck-at fault, checked by hand

`_0532_.A_N` stuck-at-0 sits in the almost-full comparator, in the logic comparing
`count` against `thr_q` at bit 3:

- `_0316_ = nor2b(thr_q[3], count[3]) = !thr_q[3] & count[3]`
- `_0532_ = nand2b(A_N = _0316_, B = _0317_)`

1. Activating the fault needs `_0316_ = 1`.
2. But `_0316_` also drives `B1` of `a311oi _0533_`, whose output then goes to 0.
3. That 0 is the `B1` input of `o31ai _0534_`, which is `_0534_`'s only path to an
   observable point, so `_0534_`'s output is forced to 1 whatever `_0532_` does.

The fault can be activated or propagated, but never both. ABC left a logically redundant
input in place, and PODEM proved it untestable. On osu035 ABC produced different logic for
the same comparison, with no redundancy, so coverage there is 100 %.

## 2. Static timing (`sta/run_sta.tcl`, `sta/e5_timing.py sta`)

**Constraints follow the testbench.** cocotb drives every input on the falling edge of
`pclk` and samples every output on the falling edge (`tb/env.py`). In STA terms:
- `set_input_delay` and `set_output_delay` are both P/2;
- flop-to-flop paths get the whole period;
- `presetn` has its own path group, checked by recovery (max) and removal (min) at the async
  pins.

The clock is ideal, since there is no clock-tree synthesis in this flow. Inputs get a
0.1 ns transition and outputs a 0.02 pF load.

The analysis runs at P = 20 ns, and each group's slack is converted to a minimum period:
`P − s` for reg2reg and `P − 2s` for the half-period groups.

| Run | reg2reg Tmin | in2reg Tmin | reg2out Tmin | Overall Tmin | Worst hold slack | DRV violations |
|---|---|---|---|---|---|---|
| osu035 | 5.42 ns | 7.09 ns | **10.29 ns** (`_1924_` → `out_data[3]`) | **10.29 ns** | 0.437 ns | max cap: 8 nets |
| sky130 tt 25 °C 1.80 V | 2.59 ns | 4.66 ns | **4.93 ns** (`out_data[0]`) | **4.93 ns** | 0.427 ns | none |
| sky130 ss 100 °C 1.60 V | 5.39 ns | **9.52 ns** (`paddr[7]` → `_1115_`) | 9.12 ns | **9.52 ns** | 0.873 ns | max slew 105, max cap 3 |
| sky130 ff −40 °C 1.95 V | 1.62 ns | 2.80 ns | **3.19 ns** | **3.19 ns** | 0.263 ns | none |

The table has no in2out paths (checked: there are no combinational input-to-output paths).
Hold is met everywhere, and reset removal and recovery are met with more than 9 ns of
slack.

Points for review:
- **The testbench's 10 ns clock is too fast for the osu035 netlist.** The worst output
  path arrives at 5.146 ns against a 5.000 ns budget (half of 10 ns). Every zero-delay GLS
  run passed at 10 ns only because zero-delay simulation has no notion of time. Section 3
  shows the SDF simulation failing exactly here.
- **The limit is the I/O protocol, not the logic.** Flop to flop, osu035 would run at
  5.42 ns (184 MHz). The half-period I/O convention doubles the cost of every
  input-to-flop and flop-to-output path. A real APB system launches and captures on the
  same edge, which would move osu035 to the reg2reg limit.
- **osu035 has 8 max-capacitance violations and no buffering.** Yosys and ABC do no fanout
  buffering. The worst offender, `_1924_/Q` (a read-pointer bit driving the 16:1 read mux),
  carries 1.71 pF against a 0.41 pF limit, with 5 ns slews, and it starts the critical
  output path. Physical synthesis or `abc -D` with buffering would fix it. It is reported
  here, not fixed.
- **Corner spread on sky130 is 3×** (3.19 to 9.52 ns). At the slow corner the in2reg
  address-decode path becomes critical, and 105 pins exceed max slew, again from
  unbuffered fanout.

## 3. SDF-annotated GLS (`gls/run.py --sdf`, `sta/e5_timing.py sweep`)

OpenSTA writes the SDF from the same analysis. Four adaptations were needed for Icarus 14,
each made in a copy under the build directory:

| Problem | Icarus message | Fix |
|---|---|---|
| OpenSTA writes `(min::max)` triples with an empty typ, and Icarus annotates typ | `Chosen value not defined` | typ := max (the setup/slow delays) |
| 2578 `INTERCONNECT` entries, all 0 (no parasitics without layout) | `Could not find intermodpath` | Dropped; the script asserts they are all zero |
| `TIMINGCHECK` entries carry `COND`/edge qualifiers that Icarus cannot match to the models' `$setup(... &&& cond)` | `Unable to match SETUP D -> CLK` | Dropped; the models' own specparams (the same library limits) remain in force |
| osu035 has negative hold (−0.094 ns) and recovery limits | `$hold limit must be a finite nonnegative constant` | Clamped to 0 in a copy of the cell models (7 limits), the usual treatment in simulators without negative-limit support |

After these fixes the annotation reports **0 SDF errors**. Every run also shows about 1,800
`$width` violations of exactly 1 ps, at test boundaries only: cocotb restarts the clock in
every test. The sweep counts them separately; they are a testbench artifact, not a design
event.

### Clock-period sweep (seed 1, 9 tests; `build/e5/sta/sweep.json`)

| Period | Relative to STA Tmin | SDF GLS | Failing outputs |
|---|---|---|---|
| 15.44 ns | 1.5 × | **9/9** | — |
| 12.35 ns | 1.2 × | **9/9** | — |
| 10.81 ns | 1.05 × | **9/9** | — |
| 10.29 ns | 1.0 × | **9/9** | — |
| 10.27 ns | 0.998 × | 5/9 | `out_data` (tests 03, 05, 06, 08) |
| 10.25 / 10.2 / 10.1 ns | 0.99–0.98 × | 5/9 | `out_data` |
| 10.00 ns (the testbench default) | 0.97 × | 4/9 | `out_data` (tests 02, 03, 05, 06, 08) |
| 9.78 / 9.26 ns | 0.95 / 0.9 × | 4/9 | `out_data`, with more errors as the period shrinks (108 → 304 in test 05) |
| 8.23 / 7.20 ns | 0.8 / 0.7 × | 3/9 | `out_data` (686 errors in test 05 at 7.2 ns) |
| 5.15 / 4.12 / 3.09 ns | 0.5–0.3 × | 1/9 | Reset-value reads fail (`prdata` late), the APB handshake breaks (`pready`), and tests time out |
| 3.09 ns, **zero-delay** control | — | **9/9** | — |

**The simulated limit is 10.27–10.29 ns, and STA says 10.292 ns.** The SDF simulation
starts failing exactly where STA says it should, within the 0.02 ns sweep resolution, and
on the output STA names (`out_data`). The zero-delay control passes at 3.09 ns, which shows
the failures come from the annotated delays.

**Why no `$setup` violation appears, even at 3 ns:**
- The checks do work. A standalone test of a `DFFPOSX1` and a `DFFSR` with D changing
  0.05 ns before the edge reports both `$setup` violations.
- In the regression, though, the output-timing failures break the tests before the
  flop-to-flop paths are stressed. Once the APB handshake fails, the bus goes idle, and
  static inputs never move a D pin near an edge.

This is the general lesson about timing simulation: it checks only the paths its stimulus
happens to exercise. STA checks all of them, which is why STA is the sign-off and SDF GLS
the cross-check.

### Reset release near the clock edge (`tb/test_timing.py`; `build/e5/reset_*.json`)

The test releases `presetn` at offsets δ from a rising edge, from −2 ns to +2 ns. It runs
two scenarios:
- an **idle bus**;
- a **busy bus**, where `psel` is held high, so a master starts a transfer as reset
  releases.

| δ (release after the edge) | Idle bus | `psel` held high |
|---|---|---|
| −2.0, −0.5, −0.1 ns (before the edge) | none | none |
| +0.02 ns | none | `$removal` on `_1781_` (`state[1]`, SETUP) **and** `_1780_` (`state[0]`, IDLE) |
| +0.10, +0.20, +0.25 ns | none | `$removal` on `_1781_` |
| +0.30, +0.40, +1.0, +2.0 ns | none | none |
| Zero-delay netlist, any δ | none | **none (no timing checks at all)** |

What the table shows:
- **The osu035 checks are conditional.** In the model,
  `$removal(posedge R, posedge CLK &&& D&S, ...)` fires only if the flop would capture
  something other than its reset value. With an idle bus every D already equals the reset
  value, so a late release is harmless, and the model correctly says so. Holding `psel`
  high makes the APB state machine's next state differ from reset, and the violations
  appear.
- **The window matches the library.**
  - `DFFSR` removal from `R` is 0.28 ns: violations at δ ≤ 0.25 ns, none at δ ≥ 0.30 ns.
  - `_1780_` is a set flop (IDLE resets to 1), with removal from `S` of 0.094 ns, so it
    violates only at δ = 0.02 ns.
  - STA's removal check on the same pins gives the same boundary: `presetn` must arrive at
    least 0.27 ns after the edge.
- **Recovery never fires.** The library's recovery limits for `R`/`S` against `CLK` are
  −0.094 ns and 0. The first is clamped to 0, so neither can be violated by a release
  before the edge.
- **An Icarus limitation, verified separately:** a violation toggles `NOTIFIER`, but
  Icarus does not drive the flop's UDP to X. In a commercial simulator the state flop
  would go X, and the X-propagation behaviour of Stage 7 would take over. Here the
  violation message is the only signal. The test therefore records the table and asserts
  only that safe releases (|δ| ≥ 1 ns) leave no X.
- **Design takeaway:** `presetn` is asynchronous. A board-level reset that releases at an
  arbitrary time will eventually land inside this window with a transfer pending. The
  standard fix is a **reset synchroniser**: assert asynchronously, release through two
  flops on `pclk`. The spec's async-reset interface leaves that to the integrator, and the
  review notes should say so.

## How to rerun

Each step depends on the ones before it. Run from the repo junction after
`. .\scripts\env.ps1`.

```
wsl -d Ubuntu -e bash scripts/fetch_sky130.sh <repo-in-wsl>   # once: lib/sky130
wsl -d Ubuntu -e bash sta/build_sta.sh <repo-in-wsl>          # once: OpenSTA image (over an hour)
make -C gls e5-synth        # sky130 synthesis + LEC (syn/sky130/)
make -C gls e5-gls          # 20-seed sky130 GLS regression -> docs/regression_sky130.md
make -C gls e5-cov          # stuck-at + LOC coverage, both libraries -> build/e5/coverage.json
#   Fault on sky130 (WSL): LIB=sky130 NETLIST=syn/sky130/apb_fifo_netlist.v OUTDIR=dft/out_sky130
#   wsl -d Ubuntu -e bash dft/run_fault.sh <repo-in-wsl> cut chain   (WSLENV passes the variables)
make -C gls e5-dft          # sky130 chain map + E4 proofs
make -C gls e5-sta          # OpenSTA: osu035 + sky130 tt/ss/ff -> build/e5/sta/
make -C gls e5-sweep        # SDF GLS period sweep (~25 min)
make -C gls e5-reset        # reset-release experiment
```

## Limits

- **No layout.** Wire delays are zero, the clock is ideal, and there is no buffering or
  sizing. The numbers compare the libraries' cell delays, not finished implementations.
- **SDF GLS runs on osu035 only.** The sky130 Verilog models build their timing on
  `specify` blocks with power pins and `COND`-heavy checks. Icarus could only use them in
  `FUNCTIONAL` mode, which has no delays, so sky130 timing is covered by STA alone.
- **No sky130 ATPG from Fault.** sky130 coverage comes from the E1/E2 engines. Fault's own
  random-pattern ATPG ran on osu035 only (Stage 8).
- **One corner per SDF.** typ := max gives a setup-oriented simulation. A hold-oriented
  run would use the min values. Hold slack is at least 0.26 ns in every corner, so it
  was not run.
