# Stage 5: equivalence check, RTL vs netlist

Open-source equivalence checking with Yosys (`equiv_make` / `equiv_simple` / `equiv_induct`);
this is the stand-in for commercial LEC (Formality/Conformal), which was not used.

Script: `lec/equiv.ys` (run: `yosys -l lec/reports/equiv.log -s lec/equiv.ys`).

## Result

**Proven: 275 of 275 compare points**, with 0 unproven (`lec/reports/equiv_status.txt`).

- Compare points (`$equiv` cells) are the outputs and every register that `equiv_make` matched by name
  between gold (RTL) and gate (netlist).
- `equiv_simple -seq 5` proved none on its own: the register compare points need their own
  equivalence as an assumption. `equiv_induct -seq 5` proved all 275 in one induction step
  (125k clauses, 48k variables), i.e. an **unbounded** proof: matched state equal at cycle n
  implies matched state and outputs equal at n+1.

## Setup choices (and why)

| Choice | Reason |
|---|---|
| Gate cell behaviour from `read_liberty` (not the Verilog models) | `osu035_stdcells.v` uses UDPs, which Yosys cannot read. The liberty `function`/`ff` groups give the same logic. All 39 cell types were imported (no blackboxes; checked in the log). |
| `memory -nomap; memory_map` on gold | Turns `mem[0:15]` into 128 individual flops so they match the netlist's `mem[i]` flops by name. |
| `async2sync` on both sides | The SAT-based equiv passes model clocked logic; async reset is converted to an equivalent synchronous form identically on both sides. Async behaviour *between* clock edges is therefore not covered by LEC; that is one reason the reset tests still run in GLS. |
| `flatten` + `-nofsm` synthesis | Name-based matching works only if hierarchy and state register names survive. |

## Negative control

A copy of the netlist with one `NAND2X1` changed to `NOR2X1` (`build/lec_neg/`) **fails**:
264 proven, 11 unproven (all `out_data` bits and their fan-in). So the proof is not vacuous:
the flow detects a single-gate change.

## What LEC does not cover (why GLS is still run)

- Behaviour from power-up with X state (LEC assumes matched state; GLS starts from X): Stage 7.
- Async reset timing between edges, glitches and SDF timing: Stages 6 and E5.
- Scan mode (after Stage 8 the scan netlist has extra inputs). E4 proves scan-mode-off equivalence separately.
