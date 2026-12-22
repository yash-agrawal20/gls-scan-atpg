"""Bit-parallel logic simulation and parallel-pattern single-fault propagation (PPSFP).

A Python int holds one net's value for every pattern at once (bit p = pattern p), so one
pass over the levelized network simulates the whole pattern set. For each fault the
difference is pushed event-driven through its fanout cone only, in level order, and dies
out as soon as the faulty value equals the good one again. The result per fault is a
detection mask: bit p set <=> pattern p propagates the fault to some observation point.
"""
import heapq


def _eval(op, vals, M):
    if op == "BUF":
        return vals[0]
    if op == "NOT":
        return ~vals[0] & M
    if op in ("AND", "NAND"):
        r = M
        for v in vals:
            r &= v
        return r if op == "AND" else ~r & M
    if op in ("OR", "NOR"):
        r = 0
        for v in vals:
            r |= v
        return r if op == "OR" else ~r & M
    if op in ("XOR", "XNOR"):
        r = 0
        for v in vals:
            r ^= v
        return r if op == "XOR" else ~r & M
    if op == "CONST0":
        return 0
    if op == "CONST1":
        return M
    raise ValueError(op)


def simulate(c, pi_words, npat):
    """pi_words[i] = int with bit p = value of c.pis[i] in pattern p. -> per-net words."""
    M = (1 << npat) - 1
    val = [0] * len(c.names)
    for n, w in zip(c.pis, pi_words):
        val[n] = w & M
    op, fanin = c.op, c.fanin
    for n in c.order:
        o = op[n]
        if o == "PI":
            continue
        val[n] = _eval(o, [val[f] for f in fanin[n]], M)
    return val


def fault_detect_mask(c, good, net, stuck, M):
    """Patterns (as a bit mask) that detect `net` stuck-at `stuck`, given good values."""
    fv = M if stuck else 0
    if fv == good[net]:
        return 0
    faulty = {net: fv}
    det = (fv ^ good[net]) if c.is_po[net] else 0
    heap = []
    queued = set()
    for g in c.fanout[net]:
        heapq.heappush(heap, (c.level[g], g))
        queued.add(g)
    op, fanin, fanout, level, is_po = c.op, c.fanin, c.fanout, c.level, c.is_po
    while heap:
        _, g = heapq.heappop(heap)
        v = _eval(op[g], [faulty.get(f, good[f]) for f in fanin[g]], M)
        if v == good[g]:
            continue
        faulty[g] = v
        if is_po[g]:
            det |= v ^ good[g]
        for h in fanout[g]:
            if h not in queued:
                queued.add(h)
                heapq.heappush(heap, (level[h], h))
    return det


def fault_list(c, model="pin"):
    """Every (site name, net, stuck value).

    model="pin"  : a cell input-pin fault affects that pin only (the standard pin-fault
                   model; what a tester sees for an open/short at that pin).
    model="fault": reproduces Fault 0.10 exactly. Fault injects `force uut.<cell>.<pin>` in
                   Icarus; Icarus collapses a scalar net into the cell's port, so the force
                   hits the whole net (a stem fault), while a pin on one bit of a vector net
                   gets its own port net (a true pin fault). Verified on a 5-cell netlist.
    """
    out = []
    for s, n in sorted(c.sites.items()):
        m = n
        if model == "fault" and s in c.in_pins and s not in c.pin_vecbit:
            m = c.fanin[n][0]
        out += [(s, m, 0), (s, m, 1)]
    return out


def fault_simulate(c, patterns, faults=None):
    """patterns: list of dicts or lists of PI values (list order = c.pis).
    -> (good per-net words, {fault: detection mask})."""
    npat = len(patterns)
    if npat == 0:
        return None, {}
    M = (1 << npat) - 1
    words = [0] * len(c.pis)
    for p, pat in enumerate(patterns):
        for i, b in enumerate(pat):
            if b:
                words[i] |= 1 << p
    good = simulate(c, words, npat)
    faults = fault_list(c) if faults is None else faults
    res = {}
    for f in faults:
        res[f] = fault_detect_mask(c, good, f[1], f[2], M)
    return good, res


def responses(c, good, npat):
    """-> list over patterns of PO bit lists (order = c.pos)."""
    return [[(good[o] >> p) & 1 for o in c.pos] for p in range(npat)]
