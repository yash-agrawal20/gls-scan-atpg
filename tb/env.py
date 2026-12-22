"""cocotb environment for apb_fifo: drivers, monitor, checkers, coverage.

Timing convention (also what keeps zero-delay gate-level sim race free):
  * every driver changes DUT inputs right after the FALLING edge of pclk;
  * the monitor samples inputs and outputs in the ReadOnly phase of that same
    falling-edge time step, i.e. half a cycle before the rising edge that
    consumes them.

Only top-level ports are touched, so the same environment runs on the RTL,
the synthesized netlist and the scan-inserted netlist.

Two independent checks run every cycle:
  1. Cycle-accurate model (tb/model.py): every output compared every cycle.
  2. Spec-level scoreboard: FIFO order of accepted pushes vs pops and a
     register shadow updated from completed APB writes. It does not use the
     model, so a micro-architecture bug mirrored in the model is still caught
     at the transaction level.
"""
import os
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

import cocotb
from cocotb.clock import Clock
from cocotb.queue import Queue
from cocotb.triggers import Event, FallingEdge, ReadOnly, RisingEdge, Timer

from coverage import Coverage
from model import (A_CTRL, A_COUNT, A_IRQ_EN, A_SCRATCH, A_STATUS, DEPTH,
                   ApbFifoModel, Inputs, REG_NAMES)

# clock period; E5 sweeps it (CLK_NS env var) for the SDF-annotated timing runs
CLK_NS = float(os.environ.get("CLK_NS", "10"))
MAX_ERRORS = 20


def val(sig) -> Optional[int]:
    """Integer value of a signal, or None if it has any X/Z bit."""
    try:
        return int(sig.value)
    except ValueError:
        return None


# =============================================================================
# APB master driver
# =============================================================================
@dataclass
class ApbOp:
    write: bool
    addr: int
    data: int = 0
    idle_before: int = 0            # idle cycles before SETUP (0 = back-to-back)
    abort: bool = False             # drop PSEL after the first ACCESS cycle (protocol error)
    done: Event = field(default_factory=Event)
    rdata: Optional[int] = None
    slverr: Optional[int] = None


class ApbMaster:
    def __init__(self, dut):
        self.dut = dut
        self.q = Queue()
        self._idle()

    def _idle(self):
        d = self.dut
        d.psel.value = 0
        d.penable.value = 0
        d.pwrite.value = 0
        d.paddr.value = 0
        d.pwdata.value = 0

    def start(self):
        cocotb.start_soon(self._run())

    async def _run(self):
        d = self.dut
        while True:
            await FallingEdge(d.pclk)
            if self.q.empty():
                self._idle()
                continue
            op = self.q.get_nowait()
            for _ in range(op.idle_before):
                self._idle()
                await FallingEdge(d.pclk)
            # SETUP phase
            d.psel.value = 1
            d.penable.value = 0
            d.pwrite.value = int(op.write)
            d.paddr.value = op.addr
            d.pwdata.value = op.data if op.write else random.getrandbits(32)
            await FallingEdge(d.pclk)
            if op.abort:
                # Protocol error: PSEL dropped after SETUP, no ACCESS phase.
                # The slave must return to IDLE and write nothing.
                self._idle()
                op.done.set()
                continue
            # ACCESS phase: hold until PREADY
            d.penable.value = 1
            while True:
                await ReadOnly()
                if val(d.pready) == 1:
                    op.rdata, op.slverr = val(d.prdata), val(d.pslverr)
                    break
                await FallingEdge(d.pclk)
            op.done.set()
            # loop: the next FallingEdge is the first cycle after the transfer

    async def _do(self, op: ApbOp) -> ApbOp:
        self.q.put_nowait(op)
        await op.done.wait()
        return op

    async def write(self, addr, data, idle_before=0):
        op = await self._do(ApbOp(True, addr, data, idle_before))
        return op.slverr

    async def read(self, addr, idle_before=0):
        op = await self._do(ApbOp(False, addr, 0, idle_before))
        return op.rdata, op.slverr

    async def abort(self, addr, write=True, data=0):
        await self._do(ApbOp(write, addr, data, abort=True))

    def busy(self):
        return not self.q.empty()


# =============================================================================
# Stream drivers
# =============================================================================
class PushDriver:
    """Valid/ready source. Holds valid+data stable until accepted (in_ready=1).
    Note: in_ready stays high when the FIFO is full, so a beat offered while full
    is 'accepted' by the handshake and dropped by the FIFO (overflow)."""

    def __init__(self, dut, p_valid=0.5):
        self.dut, self.p_valid = dut, p_valid
        self.pending = deque()      # data words still to send
        self.sent = 0
        self.random_data = False    # when the queue is empty, generate random beats
        self.enabled = False
        dut.in_valid.value = 0
        dut.in_data.value = 0

    def start(self):
        cocotb.start_soon(self._run())

    def send(self, words):
        self.pending.extend(w & 0xFF for w in words)

    async def _run(self):
        d = self.dut
        offering = False
        while True:
            await FallingEdge(d.pclk)
            if offering:
                # was the beat consumed at the edge just passed?
                if self._last_accept:
                    offering = False
                    self.sent += 1
            if not offering:
                have = self.pending or self.random_data
                if self.enabled and have and random.random() < self.p_valid:
                    w = self.pending.popleft() if self.pending else random.getrandbits(8)
                    d.in_valid.value = 1
                    d.in_data.value = w
                    offering = True
                else:
                    d.in_valid.value = 0
                    d.in_data.value = random.getrandbits(8)   # junk while invalid
            await ReadOnly()
            self._last_accept = offering and val(d.in_ready) == 1

    _last_accept = False

    def idle(self):
        return not self.pending


class PopDriver:
    """Valid/ready sink: out_ready is random each cycle (may toggle freely)."""

    def __init__(self, dut, p_ready=0.5):
        self.dut, self.p_ready = dut, p_ready
        self.enabled = False
        dut.out_ready.value = 0

    def start(self):
        cocotb.start_soon(self._run())

    async def _run(self):
        d = self.dut
        while True:
            await FallingEdge(d.pclk)
            d.out_ready.value = int(self.enabled and random.random() < self.p_ready)


# =============================================================================
# Monitor + checkers
# =============================================================================
class Monitor:
    def __init__(self, dut, model: ApbFifoModel, cov: Coverage, log):
        self.dut, self.m, self.cov, self.log = dut, model, cov, log
        self.errors = []
        self.cycles = 0
        self.stats = dict(pushes=0, pops=0, pops_checked=0, reads_checked=0,
                          writes=0, flushes=0, cycle_checks=0)
        # spec-level scoreboard state (independent of the cycle model)
        self.sb_queue = deque()
        self.sb_regs = {A_SCRATCH: 0, A_IRQ_EN: 0, A_CTRL: (12 << 4)}
        self.sb_scratch_known = model.scratch_has_reset
        self.check_enabled = True

    def start(self):
        cocotb.start_soon(self._run())

    def error(self, msg):
        if len(self.errors) < MAX_ERRORS:
            self.log.error(f"[cycle {self.cycles}] {msg}")
        self.errors.append(msg)

    def _x_inputs(self):
        """Names of DUT inputs that are X/Z in a cycle where their value matters.
        (Stage 7 finding: sampling X as 0 here would be testbench X-optimism and
        would hide exactly the integration bugs that experiments x4/x5 show.)"""
        d = self.dut
        known = lambda n: val(getattr(d, n)) is not None
        bad = [n for n in ("presetn",) if not known(n)]
        if val(d.presetn) != 1:
            return bad
        bad += [n for n in ("psel", "in_valid", "out_ready") if not known(n)]
        if val(d.psel) == 1:
            bad += [n for n in ("penable", "pwrite", "paddr") if not known(n)]
            if val(d.pwrite) == 1 and not known("pwdata"):
                bad.append("pwdata")
        if val(d.in_valid) == 1 and not known("in_data"):
            bad.append("in_data")
        return bad

    def _sample_inputs(self) -> Inputs:
        d = self.dut
        # Don't-care inputs (e.g. paddr while psel=0) may be X; they are only
        # sampled as 0 after _x_inputs() has confirmed they do not matter.
        g = lambda s: val(s) if val(s) is not None else 0
        return Inputs(presetn=g(d.presetn), psel=g(d.psel), penable=g(d.penable),
                      pwrite=g(d.pwrite), paddr=g(d.paddr), pwdata=g(d.pwdata),
                      in_valid=g(d.in_valid), in_data=g(d.in_data), out_ready=g(d.out_ready))

    async def _run(self):
        d = self.dut
        while True:
            await FallingEdge(d.pclk)
            await ReadOnly()
            self.cycles += 1
            if self.check_enabled:
                bad = self._x_inputs()
                if bad:
                    self.error(f"X/Z on DUT input(s) {', '.join(bad)} in a cycle where they matter")
            i = self._sample_inputs()
            exp = self.m.outputs(i)
            ev = self.m.events(i)
            if self.check_enabled and i.presetn:
                self._check_cycle(i, exp)
                self._scoreboard(i, ev, exp)
            self.cov.sample(self.m, i, ev, exp)
            if ev["push"]:
                self.stats["pushes"] += 1
            if ev["pop"]:
                self.stats["pops"] += 1
            if ev["flush"]:
                self.stats["flushes"] += 1
            self.m.step(i)

    # ---- 1. cycle-accurate comparison of every output
    def _check_cycle(self, i, exp):
        d = self.dut
        self.stats["cycle_checks"] += 1
        checks = [("pready", exp.pready), ("pslverr", exp.pslverr), ("prdata", exp.prdata),
                  ("in_ready", exp.in_ready), ("out_valid", exp.out_valid), ("irq", exp.irq),
                  ("out_data", exp.out_data)]   # every cycle: 0 while out_valid is low
        for name, e in checks:
            got = val(getattr(d, name))
            if e is None:
                continue                      # model says X: nothing to compare
            if got != e:
                self.error(f"{name}: DUT={_fmt(getattr(d, name))} model={e:#x}")

    # ---- 2. spec-level scoreboard
    def _scoreboard(self, i, ev, exp):
        d = self.dut
        # Stream: FIFO order. A beat is stored iff the handshake fires while the
        # scoreboard's own queue has room.
        enable = (self.sb_regs[A_CTRL] & 1)
        pre_len = len(self.sb_queue)                 # occupancy before this edge
        if i.in_valid and enable and pre_len < DEPTH:
            self.sb_queue.append(i.in_data)
        if val(d.in_ready) != enable:
            self.error(f"SB: in_ready={_fmt(d.in_ready)} but CTRL.enable={enable}")
        if val(d.out_valid) != int(bool(enable) and pre_len > 0):
            self.error(f"SB: out_valid={_fmt(d.out_valid)} with enable={enable}, occupancy={pre_len}")
        if val(d.out_valid) == 0 and val(d.out_data) != 0:
            self.error(f"SB: out_data={_fmt(d.out_data)} while out_valid=0 (must be 0)")
        dut_pop = val(d.out_valid) == 1 and bool(i.out_ready)
        if dut_pop:
            got = val(d.out_data)
            if pre_len == 0:
                self.error("SB: DUT popped while the scoreboard queue was empty")
            else:
                want = self.sb_queue[0]
                if got != want:
                    self.error(f"SB: pop data {_fmt(d.out_data)} expected {want:#04x}")
                self.stats["pops_checked"] += 1
        # APB transfer completing at this edge (seen from the DUT's PREADY)
        if i.psel and i.penable and val(d.pready) == 1:
            addr = i.paddr
            legal = (addr & 3) == 0 and addr in REG_NAMES
            if val(d.pslverr) != int(not legal):
                self.error(f"SB: PSLVERR={_fmt(d.pslverr)} for addr {addr:#04x}")
            if i.pwrite:
                self.stats["writes"] += 1
            if i.pwrite and legal:
                if addr == A_CTRL:
                    self.sb_regs[A_CTRL] = i.pwdata & 0xF1
                    if (i.pwdata >> 1) & 1:
                        self._sb_flush = True
                elif addr == A_IRQ_EN:
                    self.sb_regs[A_IRQ_EN] = i.pwdata & 0x1F
                elif addr == A_SCRATCH:
                    self.sb_regs[A_SCRATCH] = i.pwdata
                    self.sb_scratch_known = True
            elif not i.pwrite:
                got = val(d.prdata)
                if not legal:
                    want = 0
                elif addr in (A_CTRL, A_IRQ_EN) or (addr == A_SCRATCH and self.sb_scratch_known):
                    want = self.sb_regs[addr]
                else:
                    want = None          # STATUS/COUNT: checked by the cycle model
                if want is not None:
                    self.stats["reads_checked"] += 1
                    if got != want:
                        self.error(f"SB: read {REG_NAMES.get(addr, hex(addr))} = {_fmt(d.prdata)} "
                                   f"expected {want:#x}")
        if dut_pop and self.sb_queue:
            self.sb_queue.popleft()
        if getattr(self, "_sb_flush", False):
            self.sb_queue.clear()
            self._sb_flush = False

    def sb_reset(self):
        """Scoreboard view of an async reset."""
        self.sb_queue.clear()
        self.sb_regs = {A_SCRATCH: 0 if self.m.scratch_has_reset else self.sb_regs[A_SCRATCH],
                        A_IRQ_EN: 0, A_CTRL: (12 << 4)}


def _fmt(sig):
    v = val(sig)
    return f"{v:#x}" if v is not None else str(sig.value)


# =============================================================================
# Environment
# =============================================================================
class Env:
    def __init__(self, dut, scratch_has_reset=True):
        self.dut = dut
        self.log = dut._log
        self.model = ApbFifoModel(scratch_has_reset=scratch_has_reset)
        self.cov = Coverage()
        self.apb = ApbMaster(dut)
        self.push = PushDriver(dut)
        self.pop = PopDriver(dut)
        self.mon = Monitor(dut, self.model, self.cov, self.log)

    async def start(self, reset_cycles=3):
        d = self.dut
        d.presetn.value = 0
        cocotb.start_soon(Clock(d.pclk, CLK_NS, unit="ns").start())
        self.apb.start()
        self.push.start()
        self.pop.start()
        self.mon.start()
        await self.reset(reset_cycles)

    async def reset(self, cycles=3):
        """Assert presetn (async) after a falling edge, release after a falling edge."""
        d = self.dut
        await FallingEdge(d.pclk)
        d.presetn.value = 0
        self.mon.sb_reset()
        for _ in range(cycles):
            await FallingEdge(d.pclk)
        d.presetn.value = 1

    async def cycles(self, n):
        for _ in range(n):
            await FallingEdge(self.dut.pclk)

    async def wait_push_drained(self, timeout=100000):
        for _ in range(timeout):
            if self.push.idle() and not self._push_offering():
                return
            await FallingEdge(self.dut.pclk)
        raise TimeoutError("push driver did not drain")

    def _push_offering(self):
        return val(self.dut.in_valid) == 1

    async def finish(self, test_name):
        """Settle, dump coverage, fail the test on any checker error."""
        await self.cycles(3)
        base_seed = os.environ.get("COCOTB_RANDOM_SEED") or os.environ.get("RANDOM_SEED") or str(cocotb.RANDOM_SEED)
        meta = dict(test=test_name, seed=base_seed, mode=os.environ.get("SIM_MODE", "rtl"),
                    cycles=self.mon.cycles, **self.mon.stats)
        out = os.environ.get("COV_DIR")
        if out:
            from pathlib import Path
            self.cov.dump(Path(out) / f"{test_name}_s{base_seed}.json", meta)
        self.log.info("stats: " + ", ".join(f"{k}={v}" for k, v in meta.items()))
        assert not self.mon.errors, f"{len(self.mon.errors)} checker error(s); first: {self.mon.errors[0]}"
