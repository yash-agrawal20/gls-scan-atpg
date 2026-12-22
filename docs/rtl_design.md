# `apb_fifo` design notes

What the block does is in the spec (`../Description/gls_scan_atpg_project.md`, section 2) and the
header of `rtl/apb_fifo.v`. This document explains **why** each implementation choice was made, so
every line can be defended in a review. Tags `[Dn]` match the comments in the RTL.

## Block diagram

```
            +------------------------- apb_fifo (pclk, presetn) --------------------------+
 PSEL  ---->| APB FSM (one-hot)  --st_wait-->  casez decode --sel/err--> [sel_q, err_q]   |
 PENABLE -->| IDLE -> WAIT -> ACCESS            |                        [rdata_q] ------>|--> PRDATA
 PADDR ---->|      PREADY = ~st_wait            +--> read mux (AND-OR)                    |--> PREADY, PSLVERR
 PWDATA --->|                                                                            |
            |  CTRL{enable,thr} IRQ_EN SCRATCH  STATUS{ovf,udf sticky}  <- write decode   |
            |        |               |                  ^                                |
            |        v               v                  | ovf_set / udf_set              |
 in_valid ->|  push = in_valid & enable & ~full   mem[16][8] (no reset)   pop = out_valid & out_ready
 in_data -->|      wr_ptr[3:0]  rd_ptr[3:0]  count[4:0]   (async reset, sync flush)      |--> out_valid, out_data
 out_ready->|                                                                            |--> in_ready = enable
            |  irq = |(STATUS & IRQ_EN)                                                  |--> irq
            +----------------------------------------------------------------------------+
```

Flop inventory (osu035 synthesis): 128 storage flops (`DFFPOSX1`, no reset) and 97 reset flops
(`DFFSR`). `sel_q[COUNT]` is removed by synthesis because COUNT is never written.

## [D1] APB slave: one-hot FSM with one wait state

- **States:** `IDLE` (no transfer, or the bus's SETUP phase), `WAIT` (first ACCESS-phase cycle,
  `PREADY=0`), `ACCESS` (second ACCESS cycle, `PREADY=1`, the write commits at its edge).
- **Why a wait state:** the read data and the decode are **registered** (captured in `WAIT`). That
  takes the address decode and the 5-way read mux off the `PADDR -> PRDATA` combinational path, which
  is what a real peripheral does when the APB bridge's timing budget is tight. It also gives the
  FSM a real job (it generates `PREADY`) instead of being decorative. Cost: one extra cycle per
  transfer (3 cycles per transfer including SETUP) and 38 flops.
- **Why one-hot:** each state is one flop, the outputs are single bits (`pready = ~state[1]`,
  `st_access = state[2]`), and it is the encoding the spec asks to study under X. One-hot has illegal
  encodings (000, 011, ...); the `default` branch sends them to `IDLE`, so a glitched state recovers
  in one cycle in RTL. At gate level an X state does **not** recover that way (the X study in Stage 7).
- **Protocol errors:** if `PSEL`/`PENABLE` drop in `WAIT`, the FSM aborts to `IDLE` and nothing is
  written (`wr_fire` requires `ACCESS & PSEL & PENABLE`).
- **Back-to-back:** after `ACCESS` the FSM always goes to `IDLE`; a new SETUP in that cycle moves it
  to `WAIT` at the next edge, so back-to-back transfers need no extra idle cycle.

## [D2] Address decode: `casez` priority encoder

Item order is the priority: (1) unaligned addresses, (2) the window `0x00-0x1F` decoded by word
index `paddr[4:2]`, (3) everything else. Item 2's pattern `8'b000?_????` also matches unaligned
addresses (0x11 would select SCRATCH), so the priority of item 1 is **functional**, not cosmetic.
Mutant M16 (item 1 removed) checks that the testbench notices.

A first draft decoded exact addresses (`8'h00`, `8'h04`, ...). There the unaligned items were
redundant (an unaligned address cannot equal an aligned constant), and the "priority" changed
nothing. Writing the mutant showed that, which is why the decode was restructured.

Verilator's `CASEOVERLAP` warning is waived inline for exactly this overlap.

X behaviour (Stage 7): `casez` treats only `z`/`?` as wildcards. An `x` on `paddr` matches no item in RTL,
so the `default` branch runs and the access is reported as an error (optimism). The gate netlist
instead propagates X into `sel`/`addr_err`.

## [D3] Registered decode and read data

`sel_q`, `err_q` and `rdata_q` are captured in `WAIT` and used in `ACCESS`. All decisions about a
transfer (which register, error or not, what data) come from one sample of `PADDR`, so the write
enable and `PSLVERR` cannot disagree. Read data is a **snapshot** taken at the end of the `WAIT` cycle; for
COUNT/STATUS under traffic the value can be one cycle old by the time `PREADY` is high. That is
documented behaviour, and the reference model implements the same snapshot rule.

## [D4] Flush: synchronous, self-clearing, no storage

`flush = wr_ctrl & pwdata[1]` is a pulse in the write cycle itself: there is no flush flop, so CTRL[1]
always reads 0 ("self-clearing" by construction). It acts as a **synchronous** clear of `wr_ptr`,
`rd_ptr` and `count`; `presetn` is an **asynchronous** clear of the same flops. After synthesis the
async reset lands on the `DFFSR` `R` pin, while the flush becomes logic in front of `D` (osu035 has no
sync-clear flop). That contrast is item 4 of the spec's "things to put in on purpose".

Priority: flush wins over a same-cycle push or pop. A beat accepted by the handshake in the flush
cycle is discarded together with the rest of the FIFO (the storage write still happens, but the
pointers are cleared, so it is invisible).

## [D5] Pointers and count

Depth 16 means 4-bit pointers that wrap naturally (15 + 1 = 0) and a 5-bit count (0..16). Full and
empty come from `count`, not from pointer comparison, so there is no "extra wrap bit" scheme to get
wrong; this costs 5 flops and an adder. `full = count[4]` relies on count never exceeding 16
(push is blocked when full); that invariant is one of the formal properties (E4).

## [D6] almost_full threshold

`almost_full = (count >= thr)`, with reset value `thr = 12` (75 %). With `thr = 0` the flag is
always 1: a legal but degenerate setting, kept rather than special-cased because the spec defines
the flag as a comparison. Swept for all 16 values in test 7.

## [D7] Handshakes, overflow and underflow (decision D2 in docs/plan.md)

- `in_ready = enable`. It does **not** drop when full. This is what makes "a push while full is
  dropped and sets overflow" a real event: the producer completes a handshake and the beat is
  lost. (If `in_ready` dropped when full, no push could ever be "dropped" and overflow could not
  happen.)
- `overflow` sets on `enable & in_valid & full` (a push attempt while full).
- `out_valid = enable & ~empty`; `underflow` sets on `enable & out_ready & empty` (a pop attempt while
  empty). With `enable = 0` both ports are idle and neither flag can set.
- A push and a pop in the same cycle while full: the pop happens and the push is dropped (full is
  evaluated before the edge), so overflow sets.
- Sticky bits: **set wins over a same-cycle W1C clear**, so an event that happens while software is
  clearing the previous one is never lost. Writing 0 to a bit leaves it unchanged; writes to the
  read-only STATUS bits [2:0] are ignored.

## [D8] SCRATCH and the `XPROP_NO_SCRATCH_RST` switch

SCRATCH is reset to 0 in the real design. The define removes the reset so Stage 7 can compare an
uninitialised flop in RTL (X until written) against the gate level. It is used only by the X-study tests.

## [D9] FIFO storage without reset; first-word fall-through output

- `mem[0:15]` has no reset (area: in osu035 a `DFFPOSX1` is 384 area units and a `DFFSR` 704, so
  the 128 storage flops cost 49,152 instead of 90,112, a 45 % saving on the storage; see Stage 4). It is safe **functionally** because an entry can only become visible
  (`out_valid`) after it has been written.
- `out_data` is combinational from `mem[rd_ptr]` (first-word fall-through: the head is visible
  without a read request). As first written (`out_data = mem[rd_ptr]`), an empty FIFO showed a stale
  or never-written entry, which is **X** after power-up. The valid/ready protocol allows that (data is
  only meaningful with valid), but Stage 7 measured it in RTL and GLS and chose to **valid-qualify**
  the output (`mem[rd_ptr] & {8{out_valid}}`: 0 while `out_valid` is low). Cost +23 cells (+1.5 % area).
  See `docs/xprop_study.md` (x1). `XPROP_UNGATED_OUT_DATA` restores the original for the study.
- For DFT, non-reset storage is an X source at scan capture. That is handled in E3 (X-bounding).

## Verification hooks

- The testbench (`tb/`) touches only top-level ports, so it runs unchanged on the netlists.
- The reference model (`tb/model.py`) implements D1-D9 cycle-accurately; a separate spec-level
  scoreboard (FIFO order, register shadow, handshake rules) does not use the model.
- Mutation check (`gls/mutants.py`): 21 injected bugs, each required to fail the regression.
