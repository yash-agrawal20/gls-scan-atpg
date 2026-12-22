# E4: Formal sign-off of scan insertion and X-safety

E4 adds three formal results to the SVA property set of [formal.md](formal.md):

1. **Scan-mode equivalence.** Fault's scan-inserted netlist is proven to behave exactly like
   the netlist it was given whenever the test controls are inactive.
2. **Scan-chain integrity and capture.** The proof also checks the test-mode behaviour that
   Stage 9 and E1/E2 rely on: the shift path is exactly the chain in `chain.json`, and a
   capture cycle computes the original next-state function.
3. **Exact X-safety.** A two-copy miter proves that no output can depend on power-up state,
   for every input sequence. Stage 7 showed this only by simulation and E3 by a random check.

Together with Stage 5 (RTL to netlist) these give an unbroken proof chain:

```
RTL  ==(Stage 5 LEC, 275/275)==  netlist  ==(E4, test=shift=tck=0)==  scan netlist
```

The chain is proven for the baseline (osu035), the E3 `full` test-mode variant (osu035) and,
in E5, the sky130 netlist.

## 1. How the scan-equivalence proof works (`formal/scan_equiv.py`)

The method is register-correspondence combinational equivalence, the same argument
commercial LEC tools use.

1. **Cut every flop in both netlists.** A flop `F` becomes:
   - a free input `q_F`, its state;
   - observed functions `d_F` and `clk_F`, plus `r_F` and `s_F` for its async reset and set
     pins.

   Fault keeps the core's flop instance names (`_1748_` becomes `__uuf__._1748_`), and that
   gives the flop correspondence. The script asserts that no original flop is missing and
   that no flop type changed.
2. **Build a miter.** It shares every functional input and every corresponding state, ties
   the test controls, and leaves free the states of the scan-only flops (Fault's boundary
   cells) and `sin`.
3. **Prove it with Yosys `sat -prove`.** The proof holds for all values of the free inputs.

Equal next-state, clock and reset functions for every flop, plus equal outputs, give
sequential equivalence by induction over cycles. This holds from any common state, so it
also covers the FIFO storage, which has no reset.

The condition is sufficient, not necessary. A re-encoded state machine would need a
sequential proof, but scan insertion never re-encodes.

### Three proofs, three different questions

| Proof | Ties | What is compared | Why it is needed |
|---|---|---|---|
| **Functional mode** | `test = shift = tck = 0` | Every output, and d/clk/r/s of every corresponding flop, against the original netlist | Scan insertion did not change the function |
| **Shift** (chain integrity) | `test = shift = 1`, `presetn = 1` | Each chain cell's D equals the previous cell's Q (`sin` first); every chain cell is clocked by `tck`; reset/set are inactive; `sout` equals the last Q | The chain is exactly the one in `chain.json`, which the Stage 9 replay and E1/E2 vectors use |
| **Capture** | `test = 1`, `shift = 0`, `presetn = 1` | With the original netlist's inputs driven from the input boundary cells: every core flop's D/R/S equals the original's; each output boundary cell captures the original's output bit; each input boundary cell holds its value | The capture cycle computes the original next state, which formally justifies the LOC-hold model of E1/E2 |

The capture proof was added because two mutants got through the first two proofs. Both
moved the functional input of an output boundary cell. Functional mode doesn't look at
boundary cells, and shift mode doesn't use their functional leg, so only a capture-mode
check catches this. Each of the three proofs catches at least one mutant that the other
two miss (table below).

### Results

| Netlist pair | Flops (gold / gate) | Corresponding / scan-only | Functional | Shift | Capture | Mutants caught |
|---|---|---|---|---|---|---|
| osu035 baseline: `syn/apb_fifo_netlist.v` → `dft/out/apb_fifo.chained.v` | 225 / 323 | 225 / 98 | **proven** (651 signals) | **proven** (323 cells, 1037 checks) | **proven** (517) | **20/20** |
| osu035 E3 `full`: `build/e3/full/netlist.v` → its chained netlist | 278 / 377 | 278 / 99 | **proven** (757) | **proven** (377 cells, 1147) | **proven** (571) | **16/16** |
| sky130 (E5): `syn/sky130/apb_fifo_netlist.v` → `dft/out_sky130/apb_fifo.chained.v` | 225 / 323 | 225 / 98 | **proven** (554) | **proven** (323 cells, 842) | **proven** (420) | **16/16** |

Each set of three proofs takes about 4 s on osu035 and 40 s on sky130. The sky130 liberty
is much larger to read.

**Mutants.** Every mutant is an edit that a broken scan insertion could plausibly make:
- **Targeted:**
  - swap the two legs of a scan mux;
  - feed `tck` instead of `pclk` into the core clock-source logic;
  - tie an input boundary mux's select to 1;
  - exchange the scan inputs of two neighbouring chain cells.
- **Random:**
  - move one input of a core cell to another net;
  - move one input of a scan-path cell to another net.

Which proof caught each mutant, for the osu035 baseline, 20 mutants
(`build/e4/scan_equiv.json`):

| Caught by | Count | Examples |
|---|---|---|
| functional only | 2 | `pclk` → `tck` in the clock source; boundary mux select tied to 1 |
| shift only | 2 | Two chain cells' scan inputs exchanged; a scan-mux scan leg moved |
| capture only | 2 | The functional leg of an output boundary cell moved |
| functional + capture | 11 | Random core rewires |
| all three | 3 | Scan-mux legs swapped; a scan-mux select moved off `shift` |

## 2. Exact X-safety (`formal/xsafe_top.v`, `formal/xsafe.sby`)

The miter holds two copies of `apb_fifo` that receive the same inputs.

- SymbiYosys leaves uninitialised state free, so every register starts at an arbitrary,
  independent value in each copy.
- Reset is assumed in the first cycle. After it, only the non-reset storage (the FIFO
  entries, or an `XPROP_*` variant's unreset register) can differ between the copies.
- The miter asserts that all seven outputs are equal in every later cycle.
- The inputs are completely free, with no APB protocol assumptions.

If an output can differ, it depends on power-up state: in silicon it is undefined, and in
simulation X. Proving equality is therefore exact. There is no X-pessimism, as in Stage 7's
simulations, and no sampling, as in E3's random XSAFE rule.

| Task | Design | Engine | Result | Time |
|---|---|---|---|---|
| `xsafe_bmc` | RTL | smtbmc yices, depth 12 | PASS | 65 s |
| `xsafe_pdr` | RTL | ABC IC3/PDR | **PASS (unbounded)** | 414 s |
| `xsafe_prove` | RTL | smtbmc yices, k-induction, depth 20 | **induction step fails** (not a bug, see below); run stopped | 3 min |
| `xsafe_bug_out` | `-DXPROP_UNGATED_OUT_DATA` (Stage 7 bug) | smtbmc, depth 12 | **FAIL as expected**: `out_data` differs at step 1 | 8 s |
| `xsafe_bug_scr` | `-DXPROP_NO_SCRATCH_RST` (Stage 7 bug) | smtbmc, depth 12 | **FAIL as expected**: `prdata` differs at step 3 (write, then read SCRATCH) | 64 s |

The two negative controls are the X bugs Stage 7 found by simulation. The miter finds each
one in a few steps. The real design is proven X-safe with no bound.

**Why k-induction does not close here, while PDR does.** The induction step may start from
any state where the outputs agreed for 20 cycles, including unreachable ones. An example:
both copies hold different bytes in an entry that the read pointer will reach later, while
the count says the entry is valid. Ruling such states out needs a *relational* invariant,
"every valid entry is equal in both copies", which plain k-induction cannot state.
PDR constructs inductive invariants of exactly this kind by itself, which is why it closes
the proof in 7 minutes. The alternative would be to add that invariant to the miter by hand.

The depth-12 BMC is only a quick check. A depth of 30 did not finish within a reasonable
time, because each step doubles the state, so PDR is the result that counts.

The PDR rerun of the main property set also passed, after `R_RESET_VALUES` was added
(`pdr`, 193 s).

## How to rerun

From the repo junction, after `. .\scripts\env.ps1`:

```
make -C gls e4
```

`make -C gls e4` runs the following commands, which can also be run one at a time:

```
python formal/scan_equiv.py --mutants 16 --json build/e4/scan_equiv.json
python formal/scan_equiv.py --gold build/e3/full/netlist.v --gate build/e3/full/apb_fifo.chained.v \
       --chain build/e3/full/chain.json --out build/e4/scan_equiv_full --json build/e4/scan_equiv_full.json
python formal/run_all.py xsafe_bmc xsafe_bug_out xsafe_bug_scr   # xsafe_pdr adds about 7 min
```

## Limits

- The proof starts from Fault's netlist. Fault's own post-insertion simulation check and
  the Stage 9 replay were already passing; E4 turns "the simulations passed" into "proven
  for all inputs and states".
- The clock pins are compared as logic functions (`clk_F`), not as timing: a glitch on the
  clock-source mux when `test` toggles is outside the proof. In this flow `test` is static
  during a test session, so this does not arise.
- The X-safety proof covers the RTL. The netlist is tied to it by Stage 5's LEC, which also
  compares the non-reset flops, so the result carries over.
