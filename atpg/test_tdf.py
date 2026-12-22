"""Brute-force checks of the E2 transition-delay engine on small sequential circuits.

The reference never builds the two-frame circuit: it simulates frame 1 on the single-frame
netlist, forms the frame-2 inputs by hand (flop D -> Q; primary inputs held / free / shifted
along a scan chain), simulates frame 2 with the fault forced, and compares. For every fault:
  * tdf.simulate's detection mask == the reference over all frame-1 assignments
  * PODEM "detected" -> the cube detects under every fill; "redundant" -> no assignment does

    python -m pytest atpg/test_tdf.py -q
"""
import itertools
import random

import pytest

from atpg import faultsim as F
from atpg import netlist as N
from atpg import tdf as T
from atpg import unroll as U
from atpg.podem import Podem
from atpg.test_atpg import CELLS, LIB


def seq_circuit(seed, n_pi=3, n_ff=3, n_cells=24, n_po=2):
    """Random netlist of real cells; flops cut into pseudo-input q<k> / pseudo-output q<k>.d."""
    rnd = random.Random(seed)
    ins = [f"i{k}" for k in range(n_pi)] + [f"q{k}" for k in range(n_ff)]
    nets = list(ins)
    insts = []
    for k in range(n_cells):
        typ = rnd.choice(CELLS)
        pins = sorted(N.ast_vars(LIB[typ]["Y"]))
        conn = {p: rnd.choice(nets[-10:] if rnd.random() < 0.7 else nets) for p in pins}
        conn["Y"] = f"n{k}"
        insts.append((typ, f"u{k}", conn))
        nets.append(f"n{k}")
    inner = nets[len(ins):]
    pos = inner[-n_po:]
    assigns = [(f"q{k}.d", rnd.choice(inner[:-n_po] or inner)) for k in range(n_ff)]
    ports = [(n, "input", 1) for n in ins] + [(n, "output", 1) for n in pos] + \
            [(f"q{k}.d", "output", 1) for k in range(n_ff)]
    c = N.build(LIB, ports, insts, assigns)
    chain = [{"kind": "input", "name": f"i{k}", "bit": 0} for k in range(n_pi)] + \
            [{"kind": "dff", "name": f"q{k}"} for k in range(n_ff)]
    return c, chain


def scalar(c, assign, force=None):
    """One-pattern simulation of the single-frame circuit; assign: {pi name: bit}."""
    val = [0] * len(c.names)
    for i, n in enumerate(c.pis):
        val[n] = assign[c.pi_names[i]]
    for n in c.order:
        if force and n == force[0]:
            val[n] = force[1]
        elif c.op[n] != "PI":
            val[n] = F._eval(c.op[n], [val[f] for f in c.fanin[n]], 1)
    return val


def reference(c, chain, scheme, hold, f1_assign, extra, fault):
    """Is the TDF (site, v) detected by this two-pattern test?"""
    site, v = fault
    net = c.sites[site]
    g1 = scalar(c, f1_assign)
    if g1[net] != v:
        return False
    po = {nm: g1[c.pos[i]] for i, nm in enumerate(c.po_names)}
    a2 = {}
    if scheme == "LOC":
        for nm in c.pi_names:
            if nm + ".d" in po:
                a2[nm] = po[nm + ".d"]
            else:
                a2[nm] = f1_assign[nm] if hold else extra["2:" + nm]
    else:
        prev = extra["sin_launch"]
        for e in chain:
            a2[e["name"]] = prev
            prev = f1_assign[e["name"]]
    g2 = scalar(c, a2)
    b2 = scalar(c, a2, force=(net, v))
    obs = [p for i, p in enumerate(c.pos) if hold or True]
    return any(g2[p] != b2[p] for p in obs)


SCHEMES = [("LOC", True), ("LOC", False), ("LOS", True)]
TALLY = {k: [] for k in SCHEMES}


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("scheme,hold", SCHEMES)
def test_tdf_engine_matches_two_step_reference(seed, scheme, hold):
    c, chain = seq_circuit(seed)
    c2 = U.unroll(c, scheme=scheme, hold=hold, chain=chain)
    faults = U.tdf_list(c2)
    npi = len(c2.pis)
    pats = [list(b) for b in itertools.product((0, 1), repeat=npi)]
    _, det = T.simulate(c2, pats, faults)
    names = c2.pi_names

    def split(p):
        f1 = {names[k][2:]: p[k] for k in range(len(c.pis))}
        ex = {names[k]: p[k] for k in range(len(c.pis), npi)}
        return f1, ex

    for f in faults:
        ref = 0
        for k, p in enumerate(pats):
            f1, ex = split(p)
            if reference(c, chain, scheme, hold, f1, ex, (f[0], f[3])):
                ref |= 1 << k
        assert det[f] == ref, (scheme, hold, f)
    pod = Podem(c2)
    seen = {"detected": 0, "redundant": 0}
    for f in faults:
        v, cube, _ = T.podem_tdf(pod, f, 100000)
        assert v != "aborted", f
        seen[v] += 1
        if v == "redundant":
            assert det[f] == 0, f"{f} called untestable but a pattern detects it"
            continue
        free = [i for i in range(npi) if i not in cube]
        fills = []
        for bits in itertools.product((0, 1), repeat=len(free)):
            p = [cube.get(i, 0) for i in range(npi)]
            for i, b in zip(free, bits):
                p[i] = b
            fills.append(p)
        _, d = T.simulate(c2, fills, [f])
        assert d[f] == (1 << len(fills)) - 1, f"{f}: cube fails for some fill"
    TALLY[(scheme, hold)].append((seen["detected"], seen["redundant"]))


def test_both_verdicts_exercised():
    """Across the random circuits each scheme produced both detected and untestable faults
    (so both branches of the check above really ran). Runs after the parametrized tests."""
    for k, rows in TALLY.items():
        if rows:
            assert sum(d for d, _ in rows) and sum(r for _, r in rows), (k, rows)


def test_held_input_cone_is_untestable_under_loc_hold():
    """A net that depends only on held primary inputs never transitions in LOC-hold."""
    c, chain = seq_circuit(3)
    c2 = U.unroll(c, scheme="LOC", hold=True)
    pod = Podem(c2)
    for s in ("i0", "i1", "i2"):
        for v in (0, 1):
            f = (s, c2.site1[s], c2.sites[s], v)
            assert T.podem_tdf(pod, f, 1000)[0] == "redundant"
