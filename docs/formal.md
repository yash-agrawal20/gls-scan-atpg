# Formal verification: SVA property set (Stage 3 option, first half of E4)

Tools: SymbiYosys + Yosys 0.71 (open source, no Verific front end), solvers yices (k-induction,
BMC, cover) and ABC PDR. Properties: `sva/apb_fifo_props.svh`. Tasks: `formal/apb_fifo.sby`.

```powershell
sby -f -d build/formal/prove formal/apb_fifo.sby prove   # also: bmc, pdr, cover, bmc_abort, prove_abort
python formal/mutants.py                                # mutation check of the properties
```

## How the properties are attached (and why)

Open-source Yosys rejects both `bind` and clocked concurrent assertions
(`assert property (@(posedge clk) a |=> b)`: "syntax error, unexpected '@'"; `bind`: "unexpected TOK_ID",
both checked with a probe). The properties are therefore immediate `assert`/`assume`/`cover`
statements in clocked or combinational blocks, with `$past` for time, kept in their own file and
`` `include ``d at the end of the module under `` `ifdef FORMAL ``. That gives them access to internal
signals without hierarchical references. Simulation, lint and synthesis never define `FORMAL`
(Verilator `-Wall` stays clean).

## Property set

| Group | Count | What it states |
|---|---|---|
| AS (assumptions) | 7 per environment | APB3 master behaviour: idle in reset, `PENABLE` only with `PSEL`, SETUP followed by ACCESS, ACCESS held with stable address/control/data until `PREADY`, `PENABLE` low after completion. The **abort** environment (`-DF_ALLOW_ABORT`) replaces "SETUP followed by ACCESS" with "SETUP followed by ACCESS *or by dropping PSEL*" |
| A (APB protocol) | 14 | one-hot state; exactly one wait state; `PSLVERR` only with `PREADY` and exactly on illegal addresses; `PRDATA` 0 outside ACCESS; read data equal to the register at the capture edge (SCRATCH, IRQ_EN, COUNT); CTRL/IRQ_EN/SCRATCH change **only** through a completed write to their own address, and take the written value |
| F (FIFO) | 10 | `count <= 16`; `count == wr_ptr - rd_ptr (mod 16)`; `out_valid`, `in_ready`, flags and `almost_full` equations; `out_data == 0` while not valid (the Stage 7 fix); push while full is dropped; flush empties in one cycle; count moves by at most one per cycle |
| R (status/irq/reset) | 10 | `irq` equation; every register, pointer and the state machine at its reset value one cycle after reset (`R_RESET_VALUES`); overflow/underflow set, sticky, W1C clear, set wins over clear, and are set **only** by their cause |
| D (data integrity) | 3 | an arbitrary tracked byte (`anyseq` pick) stays unchanged in storage, and is the head of the FIFO exactly when the entries ahead of it are gone |
| C (covers) | 9 | full, overflow and underflow set, flush when full, back-to-back transfers, `PSLVERR`, irq rise, a tracked byte 15 entries deep, read-pointer wrap |

The D group is the strongest statement: because the tracked push is chosen freely by the solver,
the proof covers **every** byte. FIFO ordering and data integrity are proven for all input
sequences, not sampled as in simulation.

## Results

| Task | Engine | Result | Time |
|---|---|---|---|
| bmc (depth 30) | smtbmc yices | PASS | 34 s |
| cover (depth 40) | smtbmc yices | 9/9 covers reached (deepest: step 21) | 7 s |
| prove | smtbmc yices, k-induction | **PASS (unbounded)**: induction closed within depth 24 | 13 s |
| pdr | ABC IC3/PDR | **PASS (unbounded)**, second independent engine | 179 s (before `R_RESET_VALUES` was added) |
| bmc_abort (depth 30) | smtbmc yices | PASS | 34 s |
| prove_abort | smtbmc yices, k-induction | **PASS (unbounded)** | 17 s |

37 assertions in total (A 14, F 10, R 10, D 3) plus 9 covers. The abort tasks show that the
design is also correct for a master that abandons a transfer after SETUP; that is outside the
APB3 specification, so it is a robustness result, not a compliance one.

The k-induction step closes quickly because several properties are inductive strengtheners
(`F_PTR_COUNT`, `D_AHEAD_IN_RANGE`, `D_STORED_UNCHANGED`): without them, induction could start from
unreachable states (e.g. a count that disagrees with the pointers).

## Bugs found while bringing the properties up

| Counterexample | Root cause | Fix |
|---|---|---|
| BMC, step 1: `A_PSLVERR_DECODE` fails | The master assumptions were only active after two cycles out of reset, so the "master" could start in ACCESS at reset release. (Environment bug, not RTL.) | `AS_IDLE_IN_RESET` (`!psel` in reset); protocol assumptions active from the first cycle after reset |
| Formal mutation check: M10 (THR reset value 11) and M20 (enable not reset) **survived** | No property mentioned reset values: every assertion was relative ("changes only by a write", "takes the written value"), so a wrong reset value was a consistent alternative world | `R_RESET_VALUES` |
| Formal mutation check: M11 (aborted transfer still completes) **survived** | The strict environment assumes SETUP is always followed by ACCESS, so the bug's trigger is excluded by assumption. Simulation catches it because `ApbMaster.abort()` exists | Second environment `F_ALLOW_ABORT` (`bmc_abort`, `prove_abort`); the mutation script retries survivors there |
| `sby` "Missing mode" on every task | `[options]` lines prefixed with two task names (`bmc bmc_abort:`) are not accepted by this sby | Tags in `[tasks]` (`bmc bmcm`, `bmc_abort bmcm abort`) and tag-prefixed options |

## Mutation check of the properties

The same 21 injected RTL bugs as the simulation check (`gls/mutants.py`), each run through
`bmc` with no simulation at all. Survivors are retried in the abort environment.

**21/21 killed** (20 in the strict environment, M11 in the abort environment); full table in
[mutation_formal.md](mutation_formal.md). The first run killed 18/21. The three survivors were
exactly the two gaps in the table above, which shows what the mutation check is for: a passing proof
only says the properties hold, and the mutants measure whether they say enough.

## What formal does not cover here

- **X-propagation.** Formal here is two-valued (`setundef`-free, but every bit is 0 or 1); the
  "no X on qualified inputs" checks from the Stage 7 study live in the simulation monitor
  (`_x_inputs` in `tb/env.py`), not in SVA.
- **The netlist.** The properties are proven on the RTL; the netlist is tied to the RTL by the
  equivalence check (`docs/lec.md`), and scan-mode equivalence is part of E4.