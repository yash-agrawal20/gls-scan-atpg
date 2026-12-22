# Stage 6: gate-level simulation failure log

Zero-delay GLS: `syn/apb_fifo_netlist.v` + `lib/osu035/osu035_stdcells.v` (UDP models, `specify`
delays ignored by Icarus), same cocotb tests as RTL (`python gls/run.py --mode gate`).

## Functional regression: no mismatches

| Run | Result |
|---|---|
| First gate-level run (seed 1, before any GLS-specific change) | 8/8 passed |
| 20-seed regression, netlist after the Stage 7 fix | 180/180 passed, 90/90 coverage bins (`docs/regression_gate.md`) |

Why the functional GLS was clean from the first run (decided up front, not by luck):

1. **No zero-delay race by construction.** All drivers change inputs right after the **falling**
   edge and the monitor samples half a cycle later (`tb/env.py` header). At zero delay, a testbench
   that drives on the rising edge races the flops' own update; this one never does.
2. **Equivalence first.** LEC (Stage 5) had proven the netlist equal to the RTL, which removes the
   "real synthesis mismatch" class before GLS starts.
3. **No X reaches a checked output in normal operation.** The only X source is the non-reset
   storage, which is observable only through `out_data`, and the testbench compared `out_data` only
   while `out_valid`. (After the Stage 7 fix, `out_data` is 0 while `out_valid=0` and is compared every cycle.)

So the mismatches below come from the **controlled X experiments** of Stage 7, which were designed
to provoke them. They are logged here in the spec's format.

## Mismatch log (RTL vs gate, from `tb/test_xprop.py`)

Classes: (1) real synthesis/RTL mismatch, (2) X-pessimism / RTL X-optimism, (3) testbench race or artifact.

| ID | Symptom (first divergence) | Class | Root cause | Fix / disposition |
|---|---|---|---|---|
| GLS-01 | x2b: after X in `state`, a read of SCRATCH returns `PRDATA=0x0, PREADY=1` in RTL; gate shows `state=0xx`, `PREADY=X`, `PRDATA` partly X | 2 (RTL optimism) | RTL `case (state)` with X takes `default` (IDLE); the SETUP is missed and IDLE drives `PREADY=1`. Gates propagate the X. | Waived: `state` is async-reset, X only by injection. `$onehot(state)` assertion planned (E4). |
| GLS-02 | x4: write with `paddr=000xxx00`: RTL `PSLVERR=1`, registers intact; gate `PSLVERR=X` and CTRL/IRQ_EN/SCRATCH become X | 2 (RTL optimism) | `casez` does not treat X as a wildcard: no item matches, `default` (error) runs. The netlist decodes X to X write-enables. | Integration requirement (inputs known when qualified); the monitor now flags X inputs (`test_09_xcheck_selftest`); SVA in E4. |
| GLS-03 | x5: X on `in_valid`: RTL `wr_ptr=0`, `count=X[5]`; gate `wr_ptr=000x`, `count=0000x`, `mem[0]=01x1xx1x` | 2 (RTL optimism in `if`, RTL pessimism in `+`) | `if (push)` with X takes the else branch; a vector `+` with an X operand is all-X; the gate adder and the `MUX2X1` UDP keep known bits known. | Same as GLS-02. |
| GLS-04 | x2a (first run): RTL `state` stayed X for every observed cycle, gate recovered to IDLE after one | 3 (testbench artifact) | After `release`, an RTL variable keeps the forced value until its `always @(*)` re-runs; with an idle bus it never did. A net (gate) returns to its driver at once. | Injection fixed (1 ns `PENABLE` pulse while `PSEL=0` re-runs the process); RTL and gate now agree. |

No class-1 mismatch was found (consistent with the LEC result).

## Testbench issues hit while bringing up RTL and GLS (not DUT bugs)

| Issue | Symptom | Fix |
|---|---|---|
| ReadOnly re-entry | `Attempted illegal transition: awaiting ReadOnly in ReadOnly phase` in test 8 | APB calls return in the ReadOnly phase of the completing cycle; helpers now wait for the next falling edge first. |
| Hang on a broken DUT | Mutant M06 (`PREADY` stuck at 1) made the random test loop forever | Simulated-time timeout (400 us) on every test. |
| X sampled as 0 | X on inputs silently treated as 0 by the monitor (X-optimism in the testbench) | `Monitor._x_inputs()` + self-test (Stage 7). |
