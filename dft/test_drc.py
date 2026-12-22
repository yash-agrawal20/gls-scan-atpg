"""Unit tests for dft/drc.py:  python -m pytest dft/test_drc.py -q   (from the repo root)."""
import itertools
import json
import os
import random
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from atpg import faultsim as F          # noqa: E402
from dft import drc                     # noqa: E402

OPS = ("BUF", "NOT", "AND", "NAND", "OR", "NOR", "XOR", "XNOR")
X = "x"


def ref3(op, vals):
    """Scalar three-valued reference: enumerate every 0/1 completion of the X inputs."""
    outs = set()
    xs = [i for i, v in enumerate(vals) if v == X]
    for comb in itertools.product((0, 1), repeat=len(xs)):
        v = list(vals)
        for i, b in zip(xs, comb):
            v[i] = b
        outs.add(F._eval(op, v, 1))
    return outs.pop() if len(outs) == 1 else X


def enc(v, M=1):
    return {0: (0, M), 1: (M, 0), X: (M, M)}[v]


def dec(p):
    return {(0, 1): 0, (1, 0): 1, (1, 1): X}[p]


def test_dual_rail_single_gates_exact():
    """One gate: dual-rail result equals the exact three-valued result (no pessimism)."""
    for op in OPS:
        n = 1 if op in ("BUF", "NOT") else 3
        for vals in itertools.product((0, 1, X), repeat=n):
            assert dec(drc._ev(op, [enc(v) for v in vals], 1)) == ref3(op, list(vals)), (op, vals)


def test_dual_rail_matches_binary_sim_when_known():
    """On the baseline cut with fully known inputs, dual-rail == the binary fault simulator."""
    from atpg import cutnl
    c = cutnl.parse_yosys(os.path.join(ROOT, "syn", "apb_fifo_netlist.v"), os.path.join(ROOT, drc.LIB))
    L = 32
    M = (1 << L) - 1
    rng = random.Random(7)
    w = [rng.getrandbits(L) for _ in c.pis]
    good = F.simulate(c, w, L)
    val = [None] * len(c.names)
    for n, x in zip(c.pis, w):
        val[n] = (x, ~x & M)
    for n in c.order:
        if val[n] is None:
            val[n] = drc._ev(c.op[n], [val[f] for f in c.fanin[n]], M)
    assert all(val[n] == (good[n], ~good[n] & M) for n in range(len(c.names)))


def _mini(cells, ports):
    """Tiny Yosys-JSON module for the structural rules."""
    return {"modules": {"apb_fifo": {"ports": ports, "cells": cells, "netnames": {}}}}


def _write(tmp_path, js):
    p = tmp_path / "n.json"
    p.write_text(json.dumps(js))
    return str(p)


PORTS = {"pclk": {"direction": "input", "bits": [2]}, "presetn": {"direction": "input", "bits": [3]},
         "a": {"direction": "input", "bits": [4]}, "y": {"direction": "output", "bits": [9]}}


def ff(d, q, clk=2, r=3):
    return {"type": "DFFSR", "port_directions": {"CLK": "input", "D": "input", "R": "input",
                                                  "S": "input", "Q": "output"},
            "connections": {"CLK": [clk], "D": [d], "R": [r], "S": ["1"], "Q": [q]}}


def gate(typ, ins, out):
    pins = ["A", "B", "C"][:len(ins)]
    return {"type": typ, "port_directions": {**{p: "input" for p in pins}, "Y": "output"},
            "connections": {**{p: [b] for p, b in zip(pins, ins)}, "Y": [out]}}


def rules(tmp_path, cells):
    nl = drc.Netlist(_write(tmp_path, _mini(cells, PORTS)), os.path.join(ROOT, drc.LIB))
    return {r for r, sev, _ in drc.structural(nl) if sev == "error"}


def test_clean_through_inverters(tmp_path):
    cells = {"i1": gate("INVX1", [2], 5), "i2": gate("INVX1", [5], 6),
             "f": ff(4, 9, clk=6), "b": gate("BUFX2", [3], 7), "g": ff(4, 8, r=7),
             "o": gate("AND2X1", [8, 4], 10)}
    PORTS["z"] = {"direction": "output", "bits": [10]}
    try:
        assert rules(tmp_path, cells) == set()
    finally:
        PORTS.pop("z")


def test_gated_clock_and_logic_reset(tmp_path):
    cells = {"g": gate("AND2X1", [2, 4], 5), "f": ff(4, 9, clk=5)}
    assert rules(tmp_path, cells) == {"CLK"}
    cells = {"g": gate("AND2X1", [3, 4], 5), "f": ff(4, 9, r=5)}
    assert rules(tmp_path, cells) == {"RST"}


def test_loop_and_undriven(tmp_path):
    cells = {"n1": gate("NAND2X1", [4, 6], 5), "n2": gate("NAND2X1", [5, 4], 6), "f": ff(5, 9)}
    assert rules(tmp_path, cells) == {"LOOP"}
    cells = {"f": ff(77, 9)}
    assert rules(tmp_path, cells) == {"DRV"}


def test_latch_is_seq(tmp_path):
    cells = {"l": {"type": "LATCH", "port_directions": {"CLK": "input", "D": "input", "Q": "output"},
                   "connections": {"CLK": [2], "D": [4], "Q": [9]}}}
    assert rules(tmp_path, cells) == {"SEQ"}
