"""Stage 1 smoke test: same test on RTL and on the osu035 netlist (ports only)."""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge


@cocotb.test()
async def count_and_clear(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.en.value = 0
    dut.clr.value = 0
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    assert dut.q.value == 0, f"reset value {dut.q.value}"
    dut.rst_n.value = 1

    model = 0
    for _ in range(300):
        en, clr = random.random() < 0.7, random.random() < 0.05
        dut.en.value, dut.clr.value = int(en), int(clr)   # drive on the falling edge
        await RisingEdge(dut.clk)
        model = 0 if clr else (model + 1) & 0xFF if en else model
        await FallingEdge(dut.clk)
        assert dut.q.value == model, f"q={dut.q.value} expected {model}"
