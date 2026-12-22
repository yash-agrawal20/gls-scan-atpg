"""Equivalence fault collapsing on the primitive network.

Two faults are equivalent when every pattern detects both or neither; only one per class
needs a test. Structural rules, applied where the gate input is a fanout-free line (on a
line with fanout the stem fault is a different fault from each branch fault):

    BUF   in s-a-v  == out s-a-v          NOT  in s-a-v  == out s-a-!v
    AND   in s-a-0  == out s-a-0          NAND in s-a-0  == out s-a-1
    OR    in s-a-1  == out s-a-1          NOR  in s-a-1  == out s-a-0
    XOR   none

Classes are closed with union-find over every (net, value) of the primitive network, so a
chain through a cell's internal nodes (e.g. the AND inside an AOI21) is followed. The count
reported is the number of distinct classes among the universe faults (Fault's sites).
"""
RULES = {"AND": ((0, 0),), "NAND": ((0, 1),), "OR": ((1, 1),), "NOR": ((1, 0),),
         "BUF": ((0, 0), (1, 1)), "NOT": ((0, 1), (1, 0))}


def classes(c):
    parent = {}

    def find(x):
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for g in range(len(c.names)):
        rule = RULES.get(c.op[g])
        if not rule:
            continue
        for i in c.fanin[g]:
            if len(c.fanout[i]) != 1:
                continue
            for vin, vout in rule:
                union((i, vin), (g, vout))
    return find


def collapse(c, faults):
    """faults: [(site, net, v)] -> {representative fault: [members]} (representatives are
    universe faults; order follows the input list)."""
    find = classes(c)
    groups = {}
    for f in faults:
        groups.setdefault(find((f[1], f[2])), []).append(f)
    return {m[0]: m for m in groups.values()}
