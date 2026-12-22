# Stage 7: X-propagation study (RTL vs zero-delay gate-level simulation)

Simulator: Icarus Verilog 14 (devel). Gate level: `syn/apb_fifo_netlist.v` + osu035 UDP cell models.
Experiments: `tb/test_xprop.py`, run on both by `gls/xprop_report.py`. Every value below was
**observed** in simulation (raw tables: `docs/xprop_observations.md`), not predicted.

## Summary table

| # | Experiment | RTL result | GLS result | Why | Verdict | Action |
|---|---|---|---|---|---|---|
| x1 | Read a FIFO entry never written (`out_data` after reset while empty; `rd_ptr` forced onto entry 5) | `out_data = X[8]` while empty (`out_valid=0`); X with the forced pointer | Same | Non-reset storage. RTL and gates agree: the X is real, not a simulator artifact. | **Real, but protocol-masked** (only visible while `out_valid=0`, or with a corrupted pointer, which no functional path produces) | **RTL fix (valid-qualify)**: `out_data = mem[rd_ptr] & {8{out_valid}}`. Now `0x0` after reset in both. Cost +23 cells / +1.5 % area. |
| x2a | X captured into the one-hot FSM state, bus idle | X for 1 cycle, then IDLE (`default` branch) | X for 1 cycle, then IDLE | With `PSEL=0` every next-state bit has a controlling 0 input, so the gates resolve X as well. | No difference | None |
| x2b | X in the FSM state, **an APB read starts in the same cycle** | State goes to IDLE (`default`), the SETUP is missed, `PREADY=1` at once, **`PRDATA=0x0`, `PSLVERR=0`**: a silent wrong read (SCRATCH holds `0x1234ABCD`) | State `0xx` then `x0x`, `PREADY = X` then 1, `PRDATA` partly X | RTL `case` with an X selector matches no item and takes `default` (**X-optimism**: a definite, wrong answer). Gates propagate X (pessimistic, but honest). | **GLS exposes what RTL hides**. Only reachable if the state flop is X (no reset, or an upset). | No RTL change: `state` is async-reset, so it is X only by injection (waiver, see below). Add an `$onehot(state)` assertion (E4). |
| x3 | SCRATCH without reset (`XPROP_NO_SCRATCH_RST`) | Read before write: `PRDATA = X[32]`, no error. Reads of other registers: known (AND-OR mux masks it). | Same | An uninitialised flop seen by software. Identical in RTL and gates. | **Real bug** (software can read X / random data) | **Keep the reset** (the shipping RTL has it). The define exists only for this study. |
| x4 | X on `PADDR` into the `casez` priority decode (read and write with `paddr = 000xxx00`, and a read with all bits X) | `PSLVERR=1`, `PRDATA=0`, **the write is ignored**, all registers intact | `PSLVERR = X`, `PRDATA` partly X; **after the write CTRL.thr/enable, IRQ_EN and SCRATCH are X**, and so are `in_ready` and `irq` | `casez` treats only `z`/`?` as wildcards, so an X address bit matches no item and the `default` (error) branch runs. In silicon an "unknown" address is some definite address, so the write may land in **any** register. Gates show exactly that. | **RTL optimism masks a real integration bug.** The root cause is outside the slave (the master drives X). | **Testbench/integration fix**: the monitor now flags X on any input that matters (it used to sample X as 0, testbench optimism). The equivalent of `assert property (psel |-> !$isunknown(paddr))` is a simulation-time check: the formal tools are two-valued, so they cannot see X (see docs/formal.md). No slave change: a slave cannot make an undefined address safe. |
| x5 | X on `in_valid` for one cycle (enabled, empty) | `wr_ptr = 0` and `mem[0]` unchanged (`if (push)` with X takes the else branch: **optimism**), but `count = X[5]` (`+` with an X operand gives all-X: **pessimism**). STATUS has 3 X bits. | `wr_ptr = 000x`, `count = 0000x`, `mem[0] = 01x1xx1x` (bits where old = new data stay known), STATUS has 1 X bit (empty) | RTL mixes optimism (`if`) and pessimism (vector `+`) in the **same cycle**, leaving an inconsistent state (pointer says "no push", count says "unknown"). The gate adder is exact (0 + X gives only bit 0 X) and the osu035 `MUX2X1` UDP has X-reduction rows (`0 0 x : 0`). | **GLS is the more accurate model here.** Root cause: X on a protocol input. | Same as x4: X-input check in the monitor (with self-test `test_09_xcheck_selftest`). |

## The three questions the study answers

**1. Is GLS always more pessimistic than RTL?** No. In x5 the RTL is *more* pessimistic than the
gates on `count` and STATUS, because Verilog's vector `+` turns the whole result X, while the real adder,
and the UDP mux with identical data inputs, keep known bits known. RTL is optimistic in `if`/`case`
(x2b, x4, x5's `wr_ptr`) and pessimistic in arithmetic.

**2. Which differences are real?** A difference is real when silicon could behave like the
pessimistic side:
- x2b: silicon with a corrupted state could drop the transfer *or* respond strangely. The RTL's clean `0x0`
  with `PREADY=1` is a fiction.
- x4: silicon with an unknown address writes *some* register. The RTL's "error, ignored" is a fiction.
- x3: silicon returns whatever the flop powered up with. RTL and gate agree, so it is real.

Differences that are only simulation artifacts: none of the gate-level X in these experiments is a
pure artifact. Each traces back to an X that could exist in silicon as an unknown 0/1 (non-reset
flop, unknown state, undriven input).

**3. Waiver or RTL change?**

| Item | Decision | Justification |
|---|---|---|
| x1 `out_data` X while `out_valid=0` | **RTL change** (would also be an acceptable waiver) | The valid/ready protocol allows any data while valid is low, so a waiver ("protocol-qualified, X allowed") is legitimate. Fixed anyway because it is cheap (+1.5 % area) and removes an X source from a primary output: system-level GLS of the integrating SoC and the scan/ATPG flow (E3) no longer have to mask it. |
| x1 X with a corrupted `rd_ptr` | Waiver | Not reachable functionally: the pointer is reset and only moves on handshakes. Protecting storage against pointer upsets (parity/ECC) is outside this design's scope. |
| x2 FSM X | Waiver | `state` is async-reset; X only by injection. The study still records that RTL would have **hidden** an X state (silent wrong read), which is why the gate-level run and an `$onehot(state)` assertion are kept. |
| x3 SCRATCH without reset | **RTL change** (reset kept) | Software-visible X: a real bug class, never waivable. |
| x4/x5 X on inputs | Not a slave issue; **testbench + assertion change** | The slave cannot repair an undefined input. Requirement on the integration: inputs known whenever they are qualified (`PSEL`, `in_valid`); checked in simulation by the monitor. Two-valued formal cannot check X, so this stays a simulation assertion. |

## Testbench finding (X-optimism in my own monitor)

The first version of `tb/env.py` sampled DUT inputs with `int()` and **mapped X to 0**. With that,
the x4/x5 scenarios would have produced a model prediction for "address 0 / no push" and the
comparison against the RTL's optimistic behaviour would have **passed**. Fix: `Monitor._x_inputs()`
reports X/Z on any input in a cycle where it matters (`presetn` always; `psel`, `in_valid`,
`out_ready` after reset; `penable`/`pwrite`/`paddr` while `PSEL`; `pwdata` on writes; `in_data` while
`in_valid`). `test_09_xcheck_selftest` proves the check fires (it injects X on `in_valid` and requires the error).

## Method notes (so the results can be trusted)

- **Injection into a flop:** force the flop's **D-side net** to X across one rising edge, so the flop
  itself captures X (same mechanism in RTL and netlist). Forcing the flop output instead behaves
  differently in the two models: a released RTL `reg` keeps the forced value, a released net
  returns to its driver.
- **Release artifact found and removed:** in RTL, `state_nxt` is a variable driven by `always @(*)`.
  After `release` it keeps the forced X until the process re-runs, which with an idle bus never happens.
  The first x2a run showed "RTL stays X forever" for that reason alone. A 1 ns pulse on `PENABLE`
  while `PSEL=0` (no protocol effect) re-runs the process; after that, RTL and gate agree (x2a).
- **Shared simulation:** the five experiments run in one simulation, and the FIFO storage is never
  reset. That is why x5's RTL `mem[0]` still holds `0x5A` from x1. It is a live demonstration that
  non-reset storage survives `presetn`.
- **Variants:** the SCRATCH-without-reset and ungated-`out_data` cases use netlists synthesized with
  the corresponding define (`build/xprop/`), so the gate side is the real synthesized logic.

## Fixes applied (verified)

| Fix | Where | Verification |
|---|---|---|
| `out_data` valid-qualified | `rtl/apb_fifo.v` (D9) | x1 now `0x0` after reset (RTL and gate); model and scoreboard check `out_data == 0` while `out_valid=0` every cycle; mutant M21 (fix undone) is killed by all 8 functional tests |
| X-input check in the monitor | `tb/env.py` | `test_09_xcheck_selftest` |
| Re-verification after the RTL change | | LEC 275/275 proven; 20-seed regressions RTL and gate 180/180, coverage 90/90; mutants 21/21 |
