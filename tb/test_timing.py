"""E5: reset release near the clock edge (recovery / removal), observed in GLS.

presetn drives the async clear of every reset flop (osu035 DFFSR). Releasing it too close to a
rising pclk edge violates the flop's removal (release just after the edge) or recovery (just
before) window: in silicon the flop may leave reset in this cycle or the next, or go
metastable. The osu035 cell models check the windows with $removal / $recovery and, on a
violation, toggle NOTIFIER, which drives the flop's UDP to X.

The test releases presetn at offsets `delta` (ns) from a rising edge, then counts X bits in the
reset registers two cycles later. It records the table (TIMING_OUT=<json>) and asserts only that
the safe offsets (|delta| >= 1 ns) leave no X. Run it on the SDF netlist and zero-delay netlist:

    python gls/run.py --mode gate --module test_timing --sdf build/e5/sta/osu035.sdf --tag e5-rst-sdf
    python gls/run.py --mode gate --module test_timing --tag e5-rst-zd
"""
import json
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge, Timer

CLK_NS = float(os.environ.get("CLK_NS", "10"))
DELTAS = [float(x) for x in os.environ.get(
    "TIMING_DELTAS", "-2,-0.5,-0.1,0.02,0.1,0.2,0.25,0.3,0.4,1,2").split(",")]
REGS = ["state", "rd_cap", "enable_q", "thr_q", "irq_en_q", "ovf_q", "udf_q", "wr_ptr", "rd_ptr", "count",
        "scratch_q", "sel_q", "err_q", "rdata_q", "irq_lat"]


def xbits(h):
    # X only: an undriven bit (e.g. sel_q[2], a constant flop Yosys removed) reads Z
    return str(h.value).lower().count("x")


@cocotb.test(timeout_time=200, timeout_unit="us")
async def test_reset_release_window(dut):
    for n in ("psel", "penable", "pwrite", "paddr", "pwdata", "in_valid", "in_data", "out_ready"):
        getattr(dut, n).value = 0
    dut.presetn.value = 0
    cocotb.start_soon(Clock(dut.pclk, CLK_NS, unit="ns").start())
    regs = [r for r in REGS if hasattr(dut, r)]
    rows = []
    for bus, d in [(b, d) for b in ("idle", "psel") for d in DELTAS]:
        await FallingEdge(dut.pclk)
        dut.psel.value = 0
        dut.presetn.value = 0                     # (re)assert: clears any X left by the last try
        # "psel": a master starts a transfer as reset releases, so the APB state flops' D differ
        # from their reset values at the release edge (the models' removal / recovery checks
        # are conditioned on that: &&& D&S for a reset flop, &&& ~D&R for a set flop)
        dut.psel.value = int(bus == "psel")
        for _ in range(2):
            await FallingEdge(dut.pclk)
        if d >= 0:                                # release d ns after a rising edge (removal)
            await RisingEdge(dut.pclk)
            if d > 0:
                await Timer(d, "ns")
        else:                                     # release |d| ns before a rising edge (recovery)
            await FallingEdge(dut.pclk)
            await Timer(CLK_NS / 2 + d, "ns")
        dut.presetn.value = 1
        seen = []                                 # X bits at the next two falling edges
        for _ in range(2):
            await FallingEdge(dut.pclk)
            await ReadOnly()
            seen.append({r: xbits(getattr(dut, r)) for r in regs})
            await Timer(1, "ps")
        dut.psel.value = 0
        tot = [sum(x.values()) for x in seen]
        rows.append(dict(bus=bus, delta=d, x_bits=tot[-1], x_bits_first=tot[0],
                         x_regs_first={k: v for k, v in seen[0].items() if v},
                         x_regs={k: v for k, v in seen[-1].items() if v}))
        dut._log.info(f"bus {bus}: release at {d:+.2f} ns from the rising edge: X bits "
                      f"{tot[0]} then {tot[1]}  {rows[-1]['x_regs_first'] or ''}")
    out = os.environ.get("TIMING_OUT")
    if out:
        json.dump(dict(clk_ns=CLK_NS, regs=regs, rows=rows), open(out, "w"), indent=1)
    bad = [r for r in rows if abs(r["delta"]) >= 1 and r["x_bits"]]
    assert not bad, f"X after a safe reset release: {bad}"
