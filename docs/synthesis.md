# Stage 4: synthesis (Yosys 0.71, osu035)

Script: `syn/synth.ys` (run: `yosys -l syn/reports/synth.log -s syn/synth.ys`).
Outputs: `syn/apb_fifo_netlist.v` (+ `.json` for the ATPG work), reports in `syn/reports/`.

## Results

| Metric | Value |
|---|---|
| RTL | 278 lines (161 non-comment) |
| Cells | 1,121 (1,098 before the Stage 7 `out_data` fix) |
| Flops | 225 = 128 `DFFPOSX1` + 97 `DFFSR` |
| Area (liberty units) | 215,224 (212,044 before the Stage 7 fix: +1.5 %) |
| Flop area | 117,440 (55 % of total): `DFFPOSX1` 49,152, `DFFSR` 68,288 |
| Largest comb. cells | 250 `INVX1`, 178 `OAI21X1`, 164 `MUX2X1`, 112 `NAND2X1`, 94 `NOR2X1` |
| `check -assert` | 0 problems |

## How each reset style mapped

| RTL construct | Netlist | Why |
|---|---|---|
| `always @(posedge pclk or negedge presetn)`, reset to 0 (94 flops) | `DFFSR` with `R = presetn`, `S = 1'b1` | osu035's only async-control flop is `DFFSR` (active-low set and reset). `dfflibmap` maps a reset-to-0 flop to it and ties the unused set pin inactive. |
| Same, reset to 1 (3 flops: `state[0]`, `thr_q[3:2]`) | `DFFSR` with `S = presetn`, `R = 1'b1` | IDLE = `3'b001` and `THR_RESET = 12 = 4'b1100` need set-type flops. |
| `mem` (no reset, 128 flops) | `DFFPOSX1` | Plain D flop: 384 vs 704 area units each (45 % saving on the storage). |
| Synchronous `flush` | Logic in front of `D` (no special flop) | osu035 has no sync-clear flop, so the clear becomes AND/mux logic on the D input of the pointer and count flops. Contrast: the async reset uses a dedicated pin and costs no logic. |
| Write enables (`if (push) mem[wr_ptr] <= ...`) | Most of the 164 `MUX2X1` (feedback mux D = en ? new : Q) | osu035 has no enable flop, so every enable becomes a mux in front of a plain flop. |

The async reset needed **no workaround** here because the library has an async set/reset flop.
(Not tested here, expected behaviour:) in a library without one, `dfflibmap` cannot map the
`$_DFF_PN0_` cells and they stay as generic Yosys cells, which no simulator cell model or
place-and-route flow accepts. The options are then a library with async flops, or a synchronous
reset in RTL (a functional change: reset then needs a running clock).

## FSM encoding

`synth -nofsm` keeps the RTL one-hot `state[2:0]` (otherwise Yosys' `fsm` pass may re-encode it).
The netlist still has `wire [2:0] state`, so the LEC compare points and the X-study probes
(Stage 7) use the RTL names.

## Notes

- ABC prints `merged SCL conversion failed, falling back to liberty format`: harmless, ABC reads
  the liberty directly instead of its binary SCL form.
- `read_liberty -lib` at the start only declares the cell interfaces, so that `check` knows the cells'
  pin directions; without it, `check` reports every output port as undriven.
- `sel_q[COUNT]` is optimized away (COUNT is read-only, so its select is never used): 98 reset flops in
  RTL, 97 in the netlist.
