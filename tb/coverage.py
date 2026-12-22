"""Functional coverage: a plain dict of named bins -> hit counts.

Sampled once per clock by the monitor from the model's view of the cycle
(inputs + pre-edge state + the events taken at the edge). Bins are declared
up front so unhit bins show up as 0 in the report.
"""
import json
from pathlib import Path

from model import DEPTH, REG_NAMES, STATUS_NAMES, ST_OVF, ST_UDF


def _declare():
    bins = {}
    for n in range(DEPTH + 1):
        bins[f"level.count_{n}"] = 0
    for name in ("empty", "full", "almost_full", "almost_full_not_full"):
        bins[f"level.{name}"] = 0
    for b in STATUS_NAMES:
        bins[f"status.{b}.set"] = 0
        bins[f"status.{b}.clear"] = 0
    for b in ("overflow", "underflow"):
        bins[f"status.{b}.w1c_clear"] = 0
        bins[f"status.{b}.set_and_w1c_same_cycle"] = 0
    for reg in REG_NAMES.values():
        bins[f"apb.read.{reg}"] = 0
        bins[f"apb.write.{reg}"] = 0
    for k in ("read.err_unaligned", "read.err_unmapped", "write.err_unaligned",
              "write.err_unmapped", "back_to_back", "back_to_back_rw_mix", "aborted",
              "write_ro_while_nonempty"):
        bins[f"apb.{k}"] = 0
    for k in ("push", "pop", "push_and_pop", "push_while_full", "pop_while_empty",
              "push_pop_when_full", "in_valid_while_disabled", "wrap_wr_ptr", "wrap_rd_ptr"):
        bins[f"stream.{k}"] = 0
    for k in ("flush_empty", "flush_nonempty", "flush_full", "flush_with_push", "flush_with_pop"):
        bins[f"ctrl.{k}"] = 0
    for t in range(16):
        bins[f"ctrl.thr_{t}_reached"] = 0
    for b in STATUS_NAMES:
        bins[f"irq.source_{b}"] = 0
    bins["irq.assert"] = 0
    bins["irq.deassert"] = 0
    return bins


class Coverage:
    def __init__(self):
        self.bins = _declare()
        self._prev_status = None
        self._prev_irq = None
        self._prev_apb_complete = None   # (cycle, pwrite) of the last completed transfer
        self._cycle = 0

    def hit(self, name, n=1):
        if name not in self.bins:
            raise KeyError(f"undeclared coverage bin {name}")
        self.bins[name] += n

    def sample(self, m, i, ev, outs):
        """m: model BEFORE step, i: inputs, ev: model.events(i), outs: model outputs."""
        self._cycle += 1
        if not i.presetn:
            self._prev_status = self._prev_irq = None
            return
        c = m.count
        self.hit(f"level.count_{c}")
        if m.empty:
            self.hit("level.empty")
        if m.full:
            self.hit("level.full")
        if m.almost_full:
            self.hit("level.almost_full")
            if not m.full:
                self.hit("level.almost_full_not_full")
            self.hit(f"ctrl.thr_{m.thr}_reached")

        st = m.status
        if self._prev_status is not None:
            for b, name in enumerate(STATUS_NAMES):
                was, now = (self._prev_status >> b) & 1, (st >> b) & 1
                if now and not was:
                    self.hit(f"status.{name}.set")
                if was and not now:
                    self.hit(f"status.{name}.clear")
        self._prev_status = st
        for b, key in ((ST_OVF, "overflow"), (ST_UDF, "underflow")):
            w1c = ev["wr_status"] and (i.pwdata >> b) & 1
            set_ = ev["ovf_set"] if b == ST_OVF else ev["udf_set"]
            if w1c and (st >> b) & 1 and not set_:
                self.hit(f"status.{key}.w1c_clear")
            if w1c and set_:
                self.hit(f"status.{key}.set_and_w1c_same_cycle")

        # APB
        if ev["complete"]:
            name = REG_NAMES.get(m.sel_q)
            kind = "write" if i.pwrite else "read"
            if m.err_q:
                self.hit(f"apb.{kind}.err_unaligned" if i.paddr & 3 else f"apb.{kind}.err_unmapped")
            elif name:
                self.hit(f"apb.{kind}.{name}")
                if i.pwrite and name in ("COUNT", "STATUS") and not m.empty:
                    self.hit("apb.write_ro_while_nonempty")
            prev = self._prev_apb_complete
            if prev is not None and self._cycle - prev[0] == 3:
                self.hit("apb.back_to_back")
                if prev[1] != i.pwrite:
                    self.hit("apb.back_to_back_rw_mix")
            self._prev_apb_complete = (self._cycle, i.pwrite)
        if m.state == "WAIT" and not (i.psel and i.penable):
            self.hit("apb.aborted")

        # Stream
        if ev["push"]:
            self.hit("stream.push")
            if m.wr_ptr == DEPTH - 1:
                self.hit("stream.wrap_wr_ptr")
        if ev["pop"]:
            self.hit("stream.pop")
            if m.rd_ptr == DEPTH - 1:
                self.hit("stream.wrap_rd_ptr")
        if ev["push"] and ev["pop"]:
            self.hit("stream.push_and_pop")
        if ev["ovf_set"]:
            self.hit("stream.push_while_full")
            if ev["pop"]:
                self.hit("stream.push_pop_when_full")
        if ev["udf_set"]:
            self.hit("stream.pop_while_empty")
        if i.in_valid and not m.enable:
            self.hit("stream.in_valid_while_disabled")

        # Flush
        if ev["flush"]:
            self.hit("ctrl.flush_empty" if m.empty else "ctrl.flush_nonempty")
            if m.full:
                self.hit("ctrl.flush_full")
            if ev["push"]:
                self.hit("ctrl.flush_with_push")
            if ev["pop"]:
                self.hit("ctrl.flush_with_pop")

        # IRQ
        for b, name in enumerate(STATUS_NAMES):
            if (st >> b) & 1 and (m.irq_en >> b) & 1:
                self.hit(f"irq.source_{name}")
        if self._prev_irq is not None:
            if outs.irq and not self._prev_irq:
                self.hit("irq.assert")
            if self._prev_irq and not outs.irq:
                self.hit("irq.deassert")
        self._prev_irq = outs.irq

    # ---------------------------------------------------------------- output
    def dump(self, path: Path, meta: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"meta": meta, "bins": self.bins}, indent=1))

    @staticmethod
    def merge(paths):
        total = _declare()
        for p in paths:
            for k, v in json.loads(Path(p).read_text())["bins"].items():
                total[k] = total.get(k, 0) + v
        return total
