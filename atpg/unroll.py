"""Two-time-frame expansion of a full-scan combinational core, for transition-delay ATPG.

A transition-delay fault (TDF) at net s is a slow-to-rise (STR) or slow-to-fall (STF) at s.
With the scan flops cut, a two-pattern test is two copies of the core logic:

    frame 1 : V1 (inputs + scan-flop values); sets the initial value of s
    launch  : the second state is produced on chip, so the tester cannot pick it freely
    frame 2 : the transition propagates; responses are captured at speed

The gross-delay model: STR at s is detected iff s = 0 in frame 1 and "s stuck-at-0 in frame 2"
is detected at a frame-2 observation point (STF: 1 and stuck-at-1). Frame 1 is fault-free.

How the frame-2 inputs are produced is the launch scheme:

  LOC (launch-on-capture, "broadside"): frame-2 flop values = frame-1 flop D inputs (one
       functional clock). Frame-2 primary inputs:
         hold=True  : equal to frame 1. This is what Fault's scan wrapper does: the core inputs
                      come from input boundary-scan cells, which hold their value in capture.
         hold=False : free (a tester that can change the pins at speed); a reference bound.
  LOS (launch-on-shift, "skewed-load"): frame-2 value of every scan cell = frame-1 value of its
       chain predecessor (the last shift is the launch); position 0 gets a free `sin` bit. In
       Fault's chain the input boundary cells shift too, so the core inputs change as well.

Observed in frame 2 (the capture): flop D inputs and primary outputs (output boundary cells
capture the core outputs). Frame-1 outputs are overwritten and never observed.
"""
from atpg.netlist import Circuit


def flop_pairs(c):
    """Cut-netlist convention: pseudo-input `_1741_` pairs with pseudo-output `_1741_.d`."""
    pis = set(c.pi_names)
    return {po[:-2]: po for po in c.po_names if po.endswith(".d") and po[:-2] in pis}


def unroll(c, scheme="LOC", hold=True, chain=None, observe_po=True):
    """-> Circuit c2 with attributes:
         f1, f2   : net maps (frame-1 / frame-2 copy of every net of c)
         sites    : frame-2 site nets (fault location), site1: frame-1 site nets (init value)
         frame1_pi: c2 PI index -> c PI index (the V1 values the scan load must supply)
         extra    : names of c2 PIs that are not frame-1 core inputs (free frame-2 bits)"""
    pairs = flop_pairs(c)
    po_idx = {n: i for i, n in enumerate(c.po_names)}
    c2 = Circuit()
    N = len(c.names)
    f1 = [c2.net(f"1:{c.names[n]}") for n in range(N)]
    for n in range(N):
        op = c.op[n]
        if op == "PI":
            c2.drive(f1[n], "PI", [])
        else:
            c2.drive(f1[n], op, [f1[f] for f in c.fanin[n]])
    c2.pis = [f1[n] for n in c.pis]
    c2.pi_names = [f"1:{c.names[n]}" for n in c.pis]
    extra = []

    # frame-2 source of each core input
    src = {}
    if scheme == "LOC":
        for i, n in enumerate(c.pis):
            name = c.pi_names[i]
            if name in pairs:
                src[n] = f1[c.pos[po_idx[pairs[name]]]]       # flop D of frame 1
            elif hold:
                src[n] = f1[n]
    elif scheme == "LOS":
        assert chain is not None, "LOS needs the scan chain order"
        pin = {nm: c.pis[i] for i, nm in enumerate(c.pi_names)}

        def core_net(e):
            if e["kind"] == "dff":
                return pin[e["name"]]
            if e["kind"] == "input":
                w = sum(1 for x in chain if x["kind"] == "input" and x["name"] == e["name"])
                return pin[e["name"] if w == 1 else f"{e['name']}[{e['bit']}]"]
            return None                                     # output cell: not a core input
        s = c2.net("sin_launch")                           # the bit shifted in at launch
        c2.drive(s, "PI", [])
        c2.pis.append(s)
        c2.pi_names.append("sin_launch")
        extra.append("sin_launch")
        prev, after_output = s, False
        for e in chain:
            n = core_net(e)
            if n is None:
                after_output = True                         # an output cell's load is free
                continue
            # a core cell behind an output cell would launch that cell's (unmodelled) load
            assert not after_output, "LOS: core scan cell after an output boundary cell"
            src[n] = prev
            prev = f1[n]
        missing = [c.names[n] for n in c.pis if n not in src]
        assert not missing, f"LOS: core inputs not fed by a chain predecessor: {missing[:5]}"
    else:
        raise ValueError(scheme)

    f2 = [None] * N
    for n in range(N):
        f2[n] = c2.net(f"2:{c.names[n]}")
    for n in range(N):
        op = c.op[n]
        if op == "PI":
            if n in src:
                c2.drive(f2[n], "BUF", [src[n]])
            else:
                c2.drive(f2[n], "PI", [])
                c2.pis.append(f2[n])
                c2.pi_names.append(f"2:{c.names[n]}")
                extra.append(f"2:{c.names[n]}")
        else:
            c2.drive(f2[n], op, [f2[f] for f in c.fanin[n]])
    for i, p in enumerate(c.pos):
        name = c.po_names[i]
        if observe_po or name.endswith(".d"):
            c2.pos.append(f2[p])
            c2.po_names.append(name)
    c2.finish()
    c2.f1, c2.f2 = f1, f2
    c2.sites = {s: f2[n] for s, n in c.sites.items()}
    c2.site1 = {s: f1[n] for s, n in c.sites.items()}
    c2.frame1_pi = {k: k for k in range(len(c.pis))}        # c2 PI k < len(c.pis) is c PI k
    c2.extra = extra
    c2.base = c
    c2.scheme, c2.hold = scheme, hold
    return c2


def tdf_list(c2, model="pin"):
    """(site, frame-1 net, frame-2 net, v): v=0 slow-to-rise, v=1 slow-to-fall.
    Pin model only: a cell input-pin fault is that pin's own net in both frames."""
    assert model == "pin"
    return [(s, c2.site1[s], c2.sites[s], v) for s in sorted(c2.sites) for v in (0, 1)]
