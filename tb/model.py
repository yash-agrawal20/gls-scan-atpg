"""Cycle-accurate reference model of apb_fifo (rtl/apb_fifo.v, docs/rtl_design.md).

The model is written from the specification + the documented micro-architecture
(one-wait-state APB slave, FWFT FIFO). It is evaluated once per clock:

    outs = model.outputs(inp)   # combinational outputs for this cycle's inputs
    model.step(inp)             # state update at the rising edge

`inp` holds the input values that are stable before the rising edge.
Unwritten FIFO entries are None (X); outputs that depend on them are None.
"""
from dataclasses import dataclass, field
from typing import Optional

# Register map
A_CTRL, A_STATUS, A_COUNT, A_IRQ_EN, A_SCRATCH = 0x00, 0x04, 0x08, 0x0C, 0x10
REG_NAMES = {A_CTRL: "CTRL", A_STATUS: "STATUS", A_COUNT: "COUNT",
             A_IRQ_EN: "IRQ_EN", A_SCRATCH: "SCRATCH"}
DEPTH = 16
THR_RESET = 12

# STATUS bit positions
ST_EMPTY, ST_FULL, ST_AFULL, ST_OVF, ST_UDF = range(5)
STATUS_NAMES = ["empty", "full", "almost_full", "overflow", "underflow"]

IDLE, WAIT, ACCESS = "IDLE", "WAIT", "ACCESS"


@dataclass
class Inputs:
    presetn: int = 0
    psel: int = 0
    penable: int = 0
    pwrite: int = 0
    paddr: int = 0
    pwdata: int = 0
    in_valid: int = 0
    in_data: int = 0
    out_ready: int = 0


@dataclass
class Outputs:
    prdata: int
    pready: int
    pslverr: int
    in_ready: int
    out_valid: int
    out_data: Optional[int]   # None = X (never-written entry)
    irq: int


def decode(paddr: int):
    """Address decode: (register address or None, error flag)."""
    if paddr & 0x3:
        return None, True
    if paddr in REG_NAMES:
        return paddr, False
    return None, True


@dataclass
class ApbFifoModel:
    scratch_has_reset: bool = True
    # APB slave
    state: str = IDLE
    sel_q: Optional[int] = None
    err_q: bool = False
    rdata_q: int = 0
    # registers
    enable: int = 0
    thr: int = THR_RESET
    ovf: int = 0
    udf: int = 0
    irq_en: int = 0
    scratch: Optional[int] = 0
    # FIFO
    mem: list = field(default_factory=lambda: [None] * DEPTH)
    wr_ptr: int = 0
    rd_ptr: int = 0
    count: int = 0

    def __post_init__(self):
        self.reset(power_on=True)

    # ------------------------------------------------------------------ reset
    def reset(self, power_on: bool = False):
        """Async reset. FIFO storage is not reset (keeps old contents)."""
        self.state, self.sel_q, self.err_q, self.rdata_q = IDLE, None, False, 0
        self.enable, self.thr, self.ovf, self.udf, self.irq_en = 0, THR_RESET, 0, 0, 0
        if self.scratch_has_reset:
            self.scratch = 0
        elif power_on:
            self.scratch = None
        self.wr_ptr = self.rd_ptr = self.count = 0
        if power_on:
            self.mem = [None] * DEPTH

    # ------------------------------------------------------- derived values
    @property
    def empty(self):
        return int(self.count == 0)

    @property
    def full(self):
        return int(self.count == DEPTH)

    @property
    def almost_full(self):
        return int(self.count >= self.thr)

    @property
    def status(self):
        return (self.empty << ST_EMPTY | self.full << ST_FULL | self.almost_full << ST_AFULL
                | self.ovf << ST_OVF | self.udf << ST_UDF)

    def reg_value(self, addr) -> Optional[int]:
        """Read value of a register as the read mux would return it now."""
        if addr == A_CTRL:
            return (self.thr << 4) | self.enable
        if addr == A_STATUS:
            return self.status
        if addr == A_COUNT:
            return self.count
        if addr == A_IRQ_EN:
            return self.irq_en
        if addr == A_SCRATCH:
            return self.scratch
        return 0

    # --------------------------------------------------------------- outputs
    def outputs(self, i: Inputs) -> Outputs:
        st_access = self.state == ACCESS
        out_valid = self.enable & (self.count != 0)
        return Outputs(
            prdata=self.rdata_q if st_access else 0,
            pready=int(self.state != WAIT),
            pslverr=int(st_access and self.err_q),
            in_ready=self.enable,
            out_valid=out_valid,
            # valid-qualified output (Stage 7 fix): 0 while out_valid is low
            out_data=self.mem[self.rd_ptr] if out_valid else 0,
            irq=int((self.status & self.irq_en) != 0),
        )

    # ----------------------------------------------------- events this cycle
    def events(self, i: Inputs) -> dict:
        """Decisions taken at the coming rising edge (also used for coverage)."""
        st_access = self.state == ACCESS
        wr_fire = st_access and i.psel and i.penable and i.pwrite and not self.err_q
        wr = (lambda a: wr_fire and self.sel_q == a)
        flush = bool(wr(A_CTRL) and (i.pwdata >> 1) & 1)
        in_ready = self.enable
        out_valid = self.enable and self.count != 0
        push = bool(i.in_valid and in_ready and not self.full)
        pop = bool(out_valid and i.out_ready)
        return dict(
            wr_fire=wr_fire, wr_ctrl=wr(A_CTRL), wr_status=wr(A_STATUS),
            wr_irq_en=wr(A_IRQ_EN), wr_scratch=wr(A_SCRATCH), flush=flush,
            push=push, pop=pop,
            ovf_set=bool(self.enable and i.in_valid and self.full),
            udf_set=bool(self.enable and i.out_ready and self.count == 0),
            rd_capture=self.state == WAIT,
            complete=st_access and bool(i.psel and i.penable),
        )

    # ------------------------------------------------------------------ step
    def step(self, i: Inputs):
        if not i.presetn:
            self.reset()
            return
        ev = self.events(i)

        # APB slave: capture decode + read data in WAIT (uses pre-edge values)
        nxt_rdata, nxt_sel, nxt_err = self.rdata_q, self.sel_q, self.err_q
        if self.state == WAIT:
            sel, err = decode(i.paddr)
            nxt_sel, nxt_err = sel, err
            if i.pwrite or sel is None:
                nxt_rdata = 0
            else:
                nxt_rdata = self.reg_value(sel)

        if self.state == IDLE:
            nxt_state = WAIT if (i.psel and not i.penable) else IDLE
        elif self.state == WAIT:
            nxt_state = ACCESS if (i.psel and i.penable) else IDLE
        else:
            nxt_state = IDLE

        # Registers
        if ev["wr_ctrl"]:
            self.enable = i.pwdata & 1
            self.thr = (i.pwdata >> 4) & 0xF
        if ev["wr_irq_en"]:
            self.irq_en = i.pwdata & 0x1F
        if ev["wr_scratch"]:
            self.scratch = i.pwdata & 0xFFFFFFFF
        clr_ovf = ev["wr_status"] and (i.pwdata >> 3) & 1
        clr_udf = ev["wr_status"] and (i.pwdata >> 4) & 1
        self.ovf = int(ev["ovf_set"] or (self.ovf and not clr_ovf))
        self.udf = int(ev["udf_set"] or (self.udf and not clr_udf))

        # FIFO (storage write happens even in a flush cycle, as in the RTL)
        if ev["push"]:
            self.mem[self.wr_ptr] = i.in_data & 0xFF
        if ev["flush"]:
            self.wr_ptr = self.rd_ptr = self.count = 0
        else:
            if ev["push"]:
                self.wr_ptr = (self.wr_ptr + 1) % DEPTH
            if ev["pop"]:
                self.rd_ptr = (self.rd_ptr + 1) % DEPTH
            self.count += int(ev["push"]) - int(ev["pop"])

        self.state, self.sel_q, self.err_q, self.rdata_q = nxt_state, nxt_sel, nxt_err, nxt_rdata
