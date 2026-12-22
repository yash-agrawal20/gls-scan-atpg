"""apb_fifo functional tests (spec section 3). Port-level only: the same file runs
on the RTL, the gate-level netlist and the scan netlist (with scan inputs tied off).

Every test runs with the always-on checkers in env.Monitor (cycle-accurate model +
spec-level scoreboard). The explicit asserts below are spec-level expectations that
do not depend on the model.
"""
import math
import os
import random

import cocotb
from cocotb.triggers import FallingEdge, ReadOnly

from env import Env, val
from model import (A_CTRL, A_COUNT, A_IRQ_EN, A_SCRATCH, A_STATUS, DEPTH,
                   ST_AFULL, ST_EMPTY, ST_FULL, ST_OVF, ST_UDF)

RANDOM_TXNS = int(os.environ.get("RANDOM_TXNS", "2000"))   # push+pop beats in the random test
UNMAPPED = [a for a in range(0x14, 0x100, 4)]
# Simulated-time limit per test: the longest test needs ~50 us; a broken DUT
# (e.g. a mutant that never completes an APB write) must fail, not hang.
# whole microseconds (a fractional limit may not be representable at the 1 ps precision)
TEST_TIMEOUT_US = math.ceil(400 * max(1.0, float(os.environ.get("CLK_NS", "10")) / 10))


async def make_env(dut, **kw) -> Env:
    tie_off_test_inputs(dut)
    env = Env(dut, **kw)
    await env.start()
    return env


def tie_off_test_inputs(dut):
    """Scan / test-mode ports exist only on the DFT netlists; hold them inactive.
    Fault's chained netlist adds sin, shift, test (core clock = pclk when 0) and tck
    (boundary-cell clock, held low so the boundary cells stay idle)."""
    for name in ("scan_en", "test_mode", "scan_in", "test_se", "shift", "sin", "test", "tck"):
        if hasattr(dut, name):
            getattr(dut, name).value = 0


def bits(v, *pos):
    return tuple((v >> p) & 1 for p in pos)


async def ctrl(env, enable=1, thr=12, flush=0):
    return await env.apb.write(A_CTRL, (thr << 4) | (flush << 1) | enable)


async def push_words(env, words):
    """Offer `words` with in_valid held high (p_valid=1), pops disabled unless set."""
    env.push.enabled, env.push.p_valid = True, 1.0
    env.push.send(words)
    await env.wait_push_drained()


async def wait_quiet(env, n=2):
    await env.cycles(n)


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_01_reset_values(dut):
    """All registers and outputs at their reset values; async reset mid-operation."""
    env = await make_env(dut)
    await FallingEdge(dut.pclk)
    await ReadOnly()
    assert val(dut.in_ready) == 0 and val(dut.out_valid) == 0 and val(dut.irq) == 0
    await FallingEdge(dut.pclk)
    exp = {A_CTRL: 12 << 4, A_STATUS: 1 << ST_EMPTY, A_COUNT: 0, A_IRQ_EN: 0, A_SCRATCH: 0}
    for addr, want in exp.items():
        data, err = await env.apb.read(addr)
        assert err == 0 and data == want, f"reset value @{addr:#x}: {data} != {want:#x}"

    # Dirty every register and the FIFO, then assert presetn asynchronously.
    await ctrl(env, enable=1, thr=3)
    await env.apb.write(A_IRQ_EN, 0x1F)
    await env.apb.write(A_SCRATCH, 0xDEADBEEF)
    await push_words(env, range(20))           # full + overflow
    await env.reset(cycles=2)
    await env.cycles(1)
    for addr, want in exp.items():
        data, err = await env.apb.read(addr)
        assert err == 0 and data == want, f"post-reset value @{addr:#x}: {data:#x} != {want:#x}"
    await env.finish("test_01_reset_values")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_02_register_rw_and_errors(dut):
    """RW/RO semantics of every register, PSLVERR on unaligned/unmapped addresses,
    back-to-back and idle-separated transfers, aborted transfers."""
    env = await make_env(dut)
    for _ in range(60):
        gap = random.choice([0, 0, 0, 1, 2])
        v = random.getrandbits(32)
        reg = random.choice([A_CTRL, A_IRQ_EN, A_SCRATCH, A_COUNT, A_STATUS])
        if reg == A_CTRL:
            v &= ~0x2                           # no flush here (test 6)
        err = await env.apb.write(reg, v, idle_before=gap)
        assert err == 0
        data, err = await env.apb.read(reg, idle_before=random.choice([0, 1]))
        assert err == 0
        if reg == A_CTRL:
            assert data == v & 0xF1, f"CTRL {data:#x} vs written {v:#x}"
        elif reg == A_IRQ_EN:
            assert data == v & 0x1F
        elif reg == A_SCRATCH:
            assert data == v
        elif reg == A_COUNT:
            assert data == 0                    # RO: write ignored, FIFO empty
    # Illegal addresses: every unaligned offset of the mapped words, and every unmapped word
    for addr in [a + o for a in (0x00, 0x04, 0x08, 0x0C, 0x10) for o in (1, 2, 3)] + UNMAPPED:
        if random.random() < 0.5:
            err = await env.apb.write(addr, random.getrandbits(32), idle_before=random.choice([0, 1]))
            assert err == 1, f"write {addr:#x}: no PSLVERR"
        else:
            data, err = await env.apb.read(addr)
            assert err == 1 and data == 0, f"read {addr:#x}: err={err} data={data}"
    # An illegal write must not alias onto a real register
    before, _ = await env.apb.read(A_SCRATCH)
    await env.apb.write(A_SCRATCH | 1, ~before & 0xFFFFFFFF)
    after, _ = await env.apb.read(A_SCRATCH)
    assert after == before, "unaligned write to SCRATCH changed it"
    # Aborted transfer (PSEL dropped after SETUP) must not write
    await env.apb.abort(A_SCRATCH, write=True, data=0x12345678)
    after, _ = await env.apb.read(A_SCRATCH)
    assert after == before, "aborted write changed SCRATCH"
    # Read-only registers written while the FIFO holds data: no side effect
    # (found by mutant M15: a COUNT write that cleared the FIFO survived when
    # COUNT was only ever written with the FIFO empty).
    await ctrl(env, enable=1)
    await push_words(env, [random.getrandbits(8) for _ in range(6)])
    for reg in (A_COUNT, A_STATUS):
        err = await env.apb.write(reg, 0xFFFFFFE7)       # all bits except the W1C ones
        assert err == 0
        count, _ = await env.apb.read(A_COUNT)
        assert count == 6, f"write to RO {reg:#x} changed COUNT to {count}"
    env.pop.enabled, env.pop.p_ready = True, 1.0          # scoreboard checks the 6 words
    await env.cycles(12)
    assert env.mon.stats["pops_checked"] == 6
    await env.finish("test_02_register_rw_and_errors")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_03_fill_and_overflow(dut):
    """Fill to 16, then push 4 more: dropped, overflow set, data intact."""
    env = await make_env(dut)
    await ctrl(env, enable=1)
    words = [random.getrandbits(8) for _ in range(DEPTH + 4)]
    await push_words(env, words[:DEPTH])
    await wait_quiet(env)
    count, _ = await env.apb.read(A_COUNT)
    status, _ = await env.apb.read(A_STATUS)
    assert count == DEPTH and bits(status, ST_FULL, ST_EMPTY, ST_OVF) == (1, 0, 0), f"{count} {status:#x}"
    await push_words(env, words[DEPTH:])
    await wait_quiet(env)
    count, _ = await env.apb.read(A_COUNT)
    status, _ = await env.apb.read(A_STATUS)
    assert count == DEPTH and bits(status, ST_OVF) == (1,), f"overflow not set: {status:#x}"
    # Drain: the 16 oldest words, in order (the scoreboard checks each pop)
    env.pop.enabled, env.pop.p_ready = True, 0.7
    for _ in range(200):
        await FallingEdge(dut.pclk)
    count, _ = await env.apb.read(A_COUNT)
    assert count == 0 and env.mon.stats["pops_checked"] == DEPTH
    await env.finish("test_03_fill_and_overflow")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_04_drain_and_underflow(dut):
    """Partially fill, drain to empty, then a pop attempt while empty sets underflow."""
    env = await make_env(dut)
    await ctrl(env, enable=1)
    status, _ = await env.apb.read(A_STATUS)
    assert bits(status, ST_UDF) == (0,)
    await push_words(env, [random.getrandbits(8) for _ in range(5)])
    env.pop.enabled, env.pop.p_ready = True, 1.0
    await env.cycles(10)                        # 5 pops, then out_ready while empty
    env.pop.enabled = False
    await wait_quiet(env)
    count, _ = await env.apb.read(A_COUNT)
    status, _ = await env.apb.read(A_STATUS)
    assert count == 0 and bits(status, ST_EMPTY, ST_UDF) == (1, 1), f"{count} {status:#x}"
    # Disabled: out_ready while empty does NOT set underflow
    await env.apb.write(A_STATUS, 1 << ST_UDF)
    await ctrl(env, enable=0)
    env.pop.enabled = True
    await env.cycles(10)
    env.pop.enabled = False
    status, _ = await env.apb.read(A_STATUS)
    assert bits(status, ST_UDF) == (0,), "underflow set while disabled"
    await env.finish("test_04_drain_and_underflow")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_05_random_traffic(dut):
    """Random push/pop with random stalls and concurrent random APB traffic."""
    env = await make_env(dut)
    await ctrl(env, enable=1, thr=random.randrange(16))
    env.push.enabled = env.pop.enabled = True
    env.push.random_data = True
    done = False

    async def apb_traffic():
        while not done:
            r = random.random()
            gap = random.choice([0, 0, 1, 3, 7])
            if r < 0.35:
                await env.apb.read(random.choice([A_STATUS, A_COUNT]), idle_before=gap)
            elif r < 0.50:
                await env.apb.write(A_STATUS, random.getrandbits(5) << 3 & 0x18, idle_before=gap)
            elif r < 0.60:
                await env.apb.write(A_IRQ_EN, random.getrandbits(5), idle_before=gap)
            elif r < 0.67:
                await ctrl(env, enable=int(random.random() < 0.9), thr=random.randrange(16))
            elif r < 0.70:
                await env.apb.write(random.choice(UNMAPPED), random.getrandbits(32), idle_before=gap)
            elif r < 0.73:
                # read-only register writes under traffic (COUNT, STATUS RO bits)
                await env.apb.write(random.choice([A_COUNT, A_STATUS]),
                                    random.getrandbits(32) & ~0x18, idle_before=gap)
            else:
                await env.apb.read(random.choice([A_CTRL, A_IRQ_EN, A_SCRATCH]), idle_before=gap)

    cocotb.start_soon(apb_traffic())
    phases = 0
    while env.mon.stats["pushes"] + env.mon.stats["pops"] < RANDOM_TXNS:
        # New stall profile every 200 cycles: producer-heavy, consumer-heavy, balanced
        env.push.p_valid = random.choice([0.2, 0.5, 0.9, 1.0])
        env.pop.p_ready = random.choice([0.1, 0.5, 0.9, 1.0])
        phases += 1
        await env.cycles(200)
    done = True
    await ctrl(env, enable=1)
    env.push.random_data = False
    env.push.enabled = False
    env.pop.p_ready = 1.0
    await env.cycles(60)
    env.log.info(f"random traffic: {phases} stall phases")
    await env.finish("test_05_random_traffic")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_06_flush_mid_traffic(dut):
    """Flush at random points under traffic, including when full and with a
    same-cycle push and pop (flush wins)."""
    env = await make_env(dut)
    await ctrl(env, enable=1)
    env.push.enabled = env.pop.enabled = True
    env.push.random_data = True
    for k in range(25):
        env.push.p_valid = random.choice([0.5, 0.9, 1.0])
        env.pop.p_ready = random.choice([0.0, 0.2, 0.6, 1.0])
        await env.cycles(random.randrange(3, 40))
        await ctrl(env, enable=1, flush=1, thr=random.randrange(16))
        # After a flush the FIFO is empty unless a push landed after it
        ctrl_rd, _ = await env.apb.read(A_CTRL)
        assert (ctrl_rd >> 1) & 1 == 0, "flush bit did not self-clear"
    env.push.random_data = False
    env.push.enabled = False
    env.pop.p_ready = 1.0
    await env.cycles(40)
    await env.finish("test_06_flush_mid_traffic")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_07_almost_full_sweep(dut):
    """For every threshold 0..15: almost_full == (count >= thr) at every level."""
    env = await make_env(dut)
    for thr in range(16):
        await ctrl(env, enable=1, thr=thr, flush=1)
        for level in range(DEPTH + 1):
            status, _ = await env.apb.read(A_STATUS)
            assert bits(status, ST_AFULL) == (int(level >= thr),), \
                f"thr={thr} level={level} status={status:#x}"
            if level < DEPTH:
                await push_words(env, [random.getrandbits(8)])
                await wait_quiet(env, 1)
    await env.finish("test_07_almost_full_sweep")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_08_irq_and_w1c(dut):
    """irq follows (STATUS & IRQ_EN) for each source; W1C clears sticky bits; a
    same-cycle set wins over the clear; writing 0 does not clear."""
    env = await make_env(dut)
    await ctrl(env, enable=1, thr=4)

    async def irq():
        # APB calls return in the ReadOnly phase of the completing cycle; the
        # write takes effect at the next rising edge, so look after the next
        # falling edge.
        await FallingEdge(dut.pclk)
        await ReadOnly()
        return val(dut.irq)

    # empty source (empty after reset)
    await env.apb.write(A_IRQ_EN, 1 << ST_EMPTY)
    assert await irq() == 1
    await env.apb.write(A_IRQ_EN, 0)
    assert await irq() == 0
    # almost_full + full sources
    await env.apb.write(A_IRQ_EN, 1 << ST_AFULL)
    await push_words(env, range(4))
    await wait_quiet(env)
    assert await irq() == 1
    await env.apb.write(A_IRQ_EN, 1 << ST_FULL)
    assert await irq() == 0
    await push_words(env, range(12))
    await wait_quiet(env)
    assert await irq() == 1
    # overflow: sticky, W1C
    await env.apb.write(A_IRQ_EN, 1 << ST_OVF)
    assert await irq() == 0
    await push_words(env, [0xAA])
    await wait_quiet(env)
    assert await irq() == 1
    await env.apb.write(A_STATUS, 0)                    # writing 0 does not clear
    assert await irq() == 1
    await env.apb.write(A_STATUS, 0x07)                 # RO bits: no effect
    assert await irq() == 1
    await env.apb.write(A_STATUS, 1 << ST_OVF)
    assert await irq() == 0
    # set wins over a same-cycle clear: keep pushing into a full FIFO while clearing
    env.push.enabled, env.push.p_valid, env.push.random_data = True, 1.0, True
    for _ in range(5):
        await env.apb.write(A_STATUS, 1 << ST_OVF)
    status, _ = await env.apb.read(A_STATUS)
    assert bits(status, ST_OVF) == (1,), "overflow lost while being set and cleared"
    env.push.random_data = False
    await env.wait_push_drained()
    await env.apb.write(A_STATUS, 1 << ST_OVF)
    # underflow
    env.pop.enabled, env.pop.p_ready = True, 1.0
    await env.cycles(25)
    await env.apb.write(A_IRQ_EN, 1 << ST_UDF)
    assert await irq() == 1
    env.pop.enabled = False
    await wait_quiet(env)
    await env.apb.write(A_STATUS, 1 << ST_UDF)
    assert await irq() == 0
    # all sources together
    await env.apb.write(A_IRQ_EN, 0x1F)
    assert await irq() == 1                             # empty
    await env.finish("test_08_irq_and_w1c")


# -----------------------------------------------------------------------------
@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
async def test_09_xcheck_selftest(dut):
    """Checker self-test: X on in_valid must be reported by the monitor's X-input
    check (Stage 7). Passes only if the checker fires; the expected errors are
    then cleared. (Not expect_fail: that would also pass if the checker were dead.)"""
    from cocotb.handle import Force, Release
    from cocotb.types import LogicArray
    env = await make_env(dut)
    await ctrl(env, enable=1)
    await FallingEdge(dut.pclk)
    # Force: the push driver also writes in_valid every falling edge.
    dut.in_valid.value = Force(LogicArray("x"))
    await FallingEdge(dut.pclk)
    dut.in_valid.value = Release()
    await env.cycles(1)
    hits = [e for e in env.mon.errors if "X/Z on DUT input(s) in_valid" in e]
    assert hits, f"X on in_valid not reported (errors: {env.mon.errors[:3]})"
    env.log.info(f"X-check fired as expected: {hits[0]}")
    # The X push also corrupts DUT state (count/ptr X); reset before finishing.
    env.mon.errors.clear()
    env.mon.check_enabled = False
    await env.reset()
    await env.cycles(2)
    env.mon.check_enabled = True
    await env.finish("test_09_xcheck_selftest")
