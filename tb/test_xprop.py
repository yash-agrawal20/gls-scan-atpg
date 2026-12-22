"""Stage 7: X-propagation experiments (observational).

Each test drives a controlled X scenario and RECORDS what the design shows; it does
not assert an expected result. gls/xprop_report.py runs this module on the RTL and
on the gate netlist and builds docs/xprop_study.md from the recorded values.

X injection into a flop: force the flop's D-side net to X across one rising
edge, so the flop itself captures X (identical mechanism in RTL and netlist).
Observation of internal state uses tb/hier.py (RTL and netlist names differ only
for the storage array).
"""
import json
import os
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import FallingEdge, ReadOnly, Timer
from cocotb.types import LogicArray

from hier import sig

MODE = os.environ.get("SIM_MODE", "rtl")
TAG = os.environ.get("XPROP_TAG", "")


# ----------------------------------------------------------------- helpers
def show(handle):
    """Value as text: hex if fully known, else the binary string with x/z."""
    s = str(handle.value).lower()
    if set(s) <= {"0", "1"}:
        return hex(int(s, 2)) if len(s) > 1 else s
    if set(s) <= {"x"}:
        return "X" if len(s) == 1 else f"X[{len(s)}]"
    return s


def record(exp, obs):
    out = os.environ.get("XPROP_DIR")
    if not out:
        return
    p = Path(out) / f"{exp}__{MODE}{('__' + TAG) if TAG else ''}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"exp": exp, "mode": MODE, "tag": TAG, "obs": obs}, indent=1))


async def start(dut):
    for name in ("scan_en", "test_mode", "scan_in"):
        if hasattr(dut, name):
            getattr(dut, name).value = 0
    dut.presetn.value = 0
    dut.psel.value = dut.penable.value = dut.pwrite.value = 0
    dut.paddr.value = 0
    dut.pwdata.value = 0
    dut.in_valid.value = 0
    dut.in_data.value = 0
    dut.out_ready.value = 0
    cocotb.start_soon(Clock(dut.pclk, 10, unit="ns").start())
    for _ in range(3):
        await FallingEdge(dut.pclk)
    dut.presetn.value = 1
    await FallingEdge(dut.pclk)


async def edge(dut):
    """Advance to the next falling edge (inputs may be driven after this)."""
    await FallingEdge(dut.pclk)


async def look(dut):
    """Settle in the current time step so outputs can be sampled."""
    await ReadOnly()


async def apb(dut, write, addr, data=0, max_wait=4, trace=None):
    """One APB transfer from the current falling edge. `addr` may be an int or a
    LogicArray (to drive X). Returns (prdata, pslverr, pready trace)."""
    dut.psel.value, dut.penable.value, dut.pwrite.value = 1, 0, int(write)
    dut.paddr.value = addr
    dut.pwdata.value = data
    await edge(dut)
    dut.penable.value = 1
    readies = []
    result = (None, None)
    for _ in range(max_wait):
        await look(dut)
        readies.append(show(dut.pready))
        if trace is not None:
            trace.append(show(sig(dut, "state")))
        if show(dut.pready) == "1":
            result = (show(dut.prdata), show(dut.pslverr))
            await edge(dut)
            break
        await edge(dut)
    else:
        result = ("no-PREADY", show(dut.pslverr))
    dut.psel.value = dut.penable.value = 0
    dut.paddr.value = 0
    await edge(dut)
    return result[0], result[1], readies


async def inject_x(dut, d_net, width):
    """Force `d_net` (a flop D-side net) to X across one rising edge, then release.

    RTL subtlety: in the RTL, `state_nxt` is a variable driven by `always @(*)`.
    After `release` a forced variable KEEPS the forced value until its process
    runs again, which only happens when one of its inputs changes. With an idle
    bus nothing changes, so the RTL would stay X purely because of the injection
    method. A 1 ns pulse on PENABLE while PSEL=0 (no protocol meaning) re-runs
    the process. In the netlist `state_nxt` is a net, which returns to its
    driver on release, so the pulse changes nothing there."""
    h = sig(dut, d_net)
    h.value = Force(LogicArray("x" * width))
    await edge(dut)              # rising edge in between captures X
    h.value = Release()
    await Timer(1, unit="ns")
    if str(dut.psel.value) == "0":
        dut.penable.value = 1
        await Timer(1, unit="ns")
        dut.penable.value = 0


# ============================================================== experiments
@cocotb.test()
async def x1_unwritten_fifo_entry(dut):
    """Non-reset storage: out_data while empty after reset; after one write; and with
    the read pointer forced onto an entry that was never written."""
    await start(dut)
    obs = {}
    await look(dut)
    obs["out_data, empty after reset"] = show(dut.out_data)
    obs["out_valid, empty after reset"] = show(dut.out_valid)
    await edge(dut)
    await apb(dut, True, 0x00, 0xC1)                       # enable
    dut.in_valid.value, dut.in_data.value = 1, 0x5A
    await edge(dut)
    dut.in_valid.value = 0
    await look(dut)
    obs["out_data after 1 push (entry 0)"] = show(dut.out_data)
    obs["out_valid after 1 push"] = show(dut.out_valid)
    await edge(dut)
    rp = sig(dut, "rd_ptr")
    rp.value = Force(LogicArray("0101"))                     # point at entry 5
    await edge(dut)
    await look(dut)
    obs["out_data, rd_ptr forced to 5 (never written)"] = show(dut.out_data)
    obs["out_valid, rd_ptr forced to 5"] = show(dut.out_valid)
    await edge(dut)
    rp.value = Release()
    record("x1_unwritten_fifo_entry", obs)


@cocotb.test()
async def x2_fsm_state_x(dut):
    """X captured into the one-hot APB FSM state; then (a) idle bus, (b) a read."""
    await start(dut)
    obs = {}
    # (a) X state, bus idle
    await inject_x(dut, "state_nxt", 3)
    trace = []
    for _ in range(3):
        await look(dut)
        trace.append(f"state={show(sig(dut, 'state'))} pready={show(dut.pready)}")
        await edge(dut)
    obs["(a) idle bus after X injection, 3 cycles"] = " | ".join(trace)
    # back to a known state
    dut.presetn.value = 0
    await edge(dut)
    dut.presetn.value = 1
    await edge(dut)
    await apb(dut, True, 0x10, 0x1234ABCD)
    # (b) X state, and a READ of SCRATCH starts in the same cycle
    h = sig(dut, "state_nxt")
    h.value = Force(LogicArray("xxx"))
    await edge(dut)
    h.value = Release()
    st = []
    rd, err, readies = await apb(dut, False, 0x10, trace=st)
    obs["(b) read SCRATCH right after X: state per ACCESS cycle"] = " | ".join(st)
    obs["(b) PREADY per ACCESS cycle"] = " | ".join(readies)
    obs["(b) PRDATA / PSLVERR"] = f"{rd} / {err}"
    rd2, err2, _ = await apb(dut, False, 0x10)
    obs["(b) next read of SCRATCH"] = f"{rd2} / {err2}"
    record("x2_fsm_state_x", obs)


@cocotb.test()
async def x3_scratch_without_reset(dut):
    """Uninitialised flop: read SCRATCH before any write, read another register,
    then write and read SCRATCH. Meaningful with +define+XPROP_NO_SCRATCH_RST."""
    await start(dut)
    obs = {}
    rd, err, _ = await apb(dut, False, 0x10)
    obs["read SCRATCH before any write"] = f"{rd} / err {err}"
    rd, err, _ = await apb(dut, False, 0x0C)
    obs["read IRQ_EN (SCRATCH is X in the read mux)"] = f"{rd} / err {err}"
    await apb(dut, True, 0x10, 0xCAFEF00D)
    rd, err, _ = await apb(dut, False, 0x10)
    obs["read SCRATCH after write"] = f"{rd} / err {err}"
    await look(dut)
    obs["irq (SCRATCH not an irq source)"] = show(dut.irq)
    await edge(dut)
    record("x3_scratch_without_reset", obs)


@cocotb.test()
async def x4_casez_x_address(dut):
    """X on PADDR into the casez priority decode: a read and a write with X address
    bits, then read back the registers to see whether the X write landed."""
    await start(dut)
    obs = {}
    await apb(dut, True, 0x0C, 0x00)                     # IRQ_EN known 0
    await apb(dut, True, 0x10, 0x11111111)               # SCRATCH known
    # read with paddr = 000x_xx00 (inside the 0x00-0x1F window, word index unknown)
    rd, err, _ = await apb(dut, False, LogicArray("000xxx00"))
    obs["read, paddr=000xxx00: PRDATA / PSLVERR"] = f"{rd} / {err}"
    # read with every bit X
    rd, err, _ = await apb(dut, False, LogicArray("xxxxxxxx"))
    obs["read, paddr=xxxxxxxx: PRDATA / PSLVERR"] = f"{rd} / {err}"
    # write with paddr = 000x_xx00
    rd, err, _ = await apb(dut, True, LogicArray("000xxx00"), 0xFFFFFFFF)
    obs["write 0xFFFFFFFF, paddr=000xxx00: PSLVERR"] = err
    for name, a in (("CTRL", 0x00), ("IRQ_EN", 0x0C), ("SCRATCH", 0x10)):
        rd, err, _ = await apb(dut, False, a)
        obs[f"read back {name} after the X-address write"] = f"{rd} / {err}"
    await look(dut)
    obs["in_ready (CTRL.enable) after"] = show(dut.in_ready)
    obs["irq after"] = show(dut.irq)
    await edge(dut)
    record("x4_casez_x_address", obs)


@cocotb.test()
async def x5_in_valid_x(dut):
    """X on in_valid for one cycle (FIFO enabled, empty): RTL `if (push)` vs the
    arithmetic `count + push - pop`, and the netlist."""
    await start(dut)
    obs = {}
    await apb(dut, True, 0x00, 0xC1)                     # enable
    dut.in_valid.value = LogicArray("x")
    dut.in_data.value = 0x77
    await edge(dut)
    dut.in_valid.value = 0
    await look(dut)
    for n in ("wr_ptr", "count"):
        obs[f"{n} after X push"] = show(sig(dut, n))
    obs["mem[0] after X push"] = show(sig(dut, "mem[0]"))
    obs["out_valid after X push"] = show(dut.out_valid)
    obs["status.overflow path: irq (IRQ_EN=0)"] = show(dut.irq)
    await edge(dut)
    rd, err, _ = await apb(dut, False, 0x08)
    obs["read COUNT"] = f"{rd} / {err}"
    rd, err, _ = await apb(dut, False, 0x04)
    obs["read STATUS"] = f"{rd} / {err}"
    record("x5_in_valid_x", obs)
