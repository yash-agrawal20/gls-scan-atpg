"""Brute-force checks of the E1 engine on small netlists built from the real osu035 cells.

For every stuck-at fault of every circuit:
  * PODEM "detected"  -> the cube detects the fault under *every* fill of its X inputs
  * PODEM "redundant" -> exhaustive simulation of all 2^n input patterns confirms no test exists
  * PODEM never aborts on these sizes
and the bit-parallel fault simulator agrees with a one-pattern-at-a-time reference.

    python -m pytest atpg/test_atpg.py -q
"""
import itertools
import os
import random

import pytest

from atpg import faultsim as F
from atpg import netlist as N
from atpg.podem import Podem

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
LIB = N.parse_liberty_functions(os.path.join(ROOT, "lib", "osu035", "osu035_stdcells.lib"))
CELLS = ["INVX1", "NAND2X1", "NOR2X1", "AND2X1", "OR2X1", "AOI21X1", "OAI21X1", "AOI22X1",
         "OAI22X1", "MUX2X1", "NAND3X1", "NOR3X1", "XNOR2X1", "XOR2X1"]


def c17():
    insts = [("NAND2X1", "g10", {"A": "i1", "B": "i3", "Y": "n10"}),
             ("NAND2X1", "g11", {"A": "i3", "B": "i6", "Y": "n11"}),
             ("NAND2X1", "g16", {"A": "i2", "B": "n11", "Y": "n16"}),
             ("NAND2X1", "g19", {"A": "n11", "B": "i7", "Y": "n19"}),
             ("NAND2X1", "g22", {"A": "n10", "B": "n16", "Y": "o22"}),
             ("NAND2X1", "g23", {"A": "n16", "B": "n19", "Y": "o23"})]
    ports = [(p, "input", 1) for p in ("i1", "i2", "i3", "i6", "i7")] + \
            [("o22", "output", 1), ("o23", "output", 1)]
    return N.build(LIB, ports, insts, [])


def consensus():
    """f = a.b + !a.c + b.c: the b.c term is the consensus of the other two, so stuck-at-0
    on it (and on its pins) is redundant."""
    insts = [("INVX1", "ia", {"A": "a", "Y": "na"}),
             ("AND2X1", "t1", {"A": "a", "B": "b", "Y": "p1"}),
             ("AND2X1", "t2", {"A": "na", "B": "c", "Y": "p2"}),
             ("AND2X1", "t3", {"A": "b", "B": "c", "Y": "p3"}),
             ("OR2X1", "o1", {"A": "p1", "B": "p2", "Y": "q"}),
             ("OR2X1", "o2", {"A": "q", "B": "p3", "Y": "f"})]
    ports = [(p, "input", 1) for p in "abc"] + [("f", "output", 1)]
    return N.build(LIB, ports, insts, [])


def random_circuit(seed, n_in=6, n_cells=22, n_out=3):
    rnd = random.Random(seed)
    nets = [f"i{k}" for k in range(n_in)]
    insts = []
    for k in range(n_cells):
        typ = rnd.choice(CELLS)
        fn = LIB[typ]["Y"]
        pins = sorted(N.ast_vars(fn))
        conn = {p: rnd.choice(nets[-12:] if rnd.random() < 0.7 else nets) for p in pins}
        conn["Y"] = f"n{k}"
        insts.append((typ, f"u{k}", conn))
        nets.append(f"n{k}")
    used = {v for _, _, conn in insts for p, v in conn.items() if p != "Y"}
    outs = [n for n in nets[n_in:] if n not in used][-n_out:] or [nets[-1]]
    ports = [(f"i{k}", "input", 1) for k in range(n_in)] + [(o, "output", 1) for o in outs]
    return N.build(LIB, ports, insts, [])


def exhaustive(c):
    pats = [list(b) for b in itertools.product((0, 1), repeat=len(c.pis))]
    return pats, F.fault_simulate(c, pats)


def ref_detects(c, fault, pat):
    """One pattern, scalar simulation with the fault forced: the reference for PPSFP."""
    _, net, sv = fault
    val = [0] * len(c.names)
    for n, b in zip(c.pis, pat):
        val[n] = b
    good = F.simulate(c, [b for b in pat], 1)
    for n in c.order:
        if n == net:
            val[n] = sv
        elif c.op[n] != "PI":
            val[n] = F._eval(c.op[n], [val[f] for f in c.fanin[n]], 1)
        elif n == net:
            val[n] = sv
    return any(val[o] != good[o] for o in c.pos)


def check_circuit(c):
    pats, (good, det) = exhaustive(c)
    pod = Podem(c)
    verdicts = {"detected": 0, "redundant": 0, "aborted": 0}
    for fault in F.fault_list(c):
        _, net, sv = fault
        verdict, cube, _ = pod.run(net, sv, limit=100000)
        verdicts[verdict] += 1
        assert verdict != "aborted", fault
        if verdict == "redundant":
            assert det[fault] == 0, f"{fault} called redundant but pattern(s) detect it"
            continue
        free = [i for i in range(len(c.pis)) if i not in cube]
        fills = []
        for bits in itertools.product((0, 1), repeat=len(free)):
            p = [cube.get(i, 0) for i in range(len(c.pis))]
            for i, b in zip(free, bits):
                p[i] = b
            fills.append(p)
        _, d = F.fault_simulate(c, fills, [fault])
        assert d[fault] == (1 << len(fills)) - 1, f"{fault}: cube {cube} fails for some X fill"
    return verdicts


def test_c17_all_detected():
    v = check_circuit(c17())
    assert v["redundant"] == 0 and v["detected"] == len(F.fault_list(c17()))


def test_consensus_redundancy():
    c = consensus()
    v = check_circuit(c)
    assert v["redundant"] >= 1
    pod = Podem(c)
    assert pod.run(c.sites["t3.Y"], 0)[0] == "redundant"


@pytest.mark.parametrize("seed", range(12))
def test_random_circuits_match_brute_force(seed):
    check_circuit(random_circuit(seed))


@pytest.mark.parametrize("seed", range(3))
def test_ppsfp_matches_scalar_reference(seed):
    c = random_circuit(100 + seed)
    pats, (good, det) = exhaustive(c)
    for fault in F.fault_list(c):
        for p, pat in enumerate(pats[:: max(1, len(pats) // 16)]):
            k = pats.index(pat)
            assert bool((det[fault] >> k) & 1) == ref_detects(c, fault, pat), (fault, pat)


def test_liberty_expansion_matches_function():
    """Each used cell, expanded to primitives, equals its liberty function on every input."""
    for typ in CELLS:
        fn = LIB[typ]["Y"]
        pins = sorted(N.ast_vars(fn))
        conn = {p: p.lower() for p in pins}
        conn["Y"] = "y"
        c = N.build(LIB, [(p.lower(), "input", 1) for p in pins] + [("y", "output", 1)],
                    [(typ, "u", conn)], [])
        for bits in itertools.product((0, 1), repeat=len(pins)):
            env = dict(zip(pins, bits))
            order = [c.pi_names.index(p.lower()) for p in pins]
            pat = [0] * len(pins)
            for p, b in zip(pins, bits):
                pat[c.pi_names.index(p.lower())] = b
            good = F.simulate(c, pat, 1)
            assert good[c.pos[0]] == N.eval_ast(fn, env), (typ, env)


@pytest.mark.parametrize("seed", range(6))
def test_larger_random_circuits_match_brute_force(seed):
    """10 inputs, 60 cells: deeper reconvergence; still small enough for 2^10 exhaustive."""
    v = check_circuit(random_circuit(1000 + seed, n_in=10, n_cells=60, n_out=5))
    assert v["detected"] and v["redundant"]


def s27_fullscan():
    """ISCAS-89 s27 with its 3 flops cut (full scan): flop Q = pseudo-input, flop D =
    pseudo-output, gates as in Benchmarks/ISCAS_89/s27.v of the Fault repo."""
    insts = [("INVX1", "NOT_0", {"A": "G0", "Y": "G14"}),
             ("INVX1", "NOT_1", {"A": "G11", "Y": "G17"}),
             ("AND2X1", "AND2_0", {"A": "G14", "B": "G6", "Y": "G8"}),
             ("OR2X1", "OR2_0", {"A": "G12", "B": "G8", "Y": "G15"}),
             ("OR2X1", "OR2_1", {"A": "G3", "B": "G8", "Y": "G16"}),
             ("NAND2X1", "NAND2_0", {"A": "G16", "B": "G15", "Y": "G9"}),
             ("NOR2X1", "NOR2_0", {"A": "G14", "B": "G11", "Y": "G10"}),
             ("NOR2X1", "NOR2_1", {"A": "G5", "B": "G9", "Y": "G11"}),
             ("NOR2X1", "NOR2_2", {"A": "G1", "B": "G7", "Y": "G12"}),
             ("NOR2X1", "NOR2_3", {"A": "G2", "B": "G12", "Y": "G13"})]
    ports = [(p, "input", 1) for p in ("G0", "G1", "G2", "G3", "G5", "G6", "G7")] + \
            [(p, "output", 1) for p in ("G17", "G10", "G11", "G13")]
    return N.build(LIB, ports, insts, [])


def test_s27_fullscan():
    """Known results: the combinational core of s27 has 32 collapsed stuck-at faults and no
    redundant one."""
    from atpg.collapse import collapse
    c = s27_fullscan()
    assert len(collapse(c, F.fault_list(c))) == 32
    v = check_circuit(c)
    assert v["redundant"] == 0 and v["aborted"] == 0


def test_c17_collapsed_count():
    """Textbook: c17 has 22 equivalence-collapsed stuck-at faults."""
    from atpg.collapse import collapse
    c = c17()
    assert len(collapse(c, F.fault_list(c))) == 22


@pytest.mark.parametrize("seed", range(8))
def test_collapsed_classes_are_equivalent(seed):
    """Every member of a collapsed class has the same detection set over all 2^n patterns."""
    from atpg.collapse import collapse
    c = random_circuit(500 + seed, n_in=8, n_cells=40, n_out=4)
    _, (good, det) = exhaustive(c)
    groups = collapse(c, F.fault_list(c))
    for rep, members in groups.items():
        assert len({det[m] for m in members}) == 1, (rep, members)
    assert len(groups) < len(F.fault_list(c))
