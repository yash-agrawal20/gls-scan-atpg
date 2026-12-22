"""Full-scan cut of a Yosys-mapped netlist (syn/*.v), without Fault.

Same convention as `fault cut`, so the result is interchangeable with dft/out/apb_fifo.cut.v:
every flop instance `_1741_` is removed; its Q net is driven by a new pseudo-input `_1741_`
and its D net observed by a new pseudo-output `_1741_.d`. Clock and async set/reset pins
disappear (in scan test the clock is the scan clock and the reset is held inactive).

Used by E3 to measure test-mode variants of the design without a WSL round trip; checked
against Fault's own cut on the baseline (identical fault universe and detection behaviour).
"""
import re

from atpg import netlist as N

FLOPS = {"DFFSR": ("D", "Q"), "DFFPOSX1": ("D", "Q"), "DFFNEGX1": ("D", "Q")}
# E5: sky130_fd_sc_hd scannable flops (async reset / async set / plain), every drive strength
for _k in ("dfrtp", "dfstp", "dfxtp"):
    for _x in (1, 2, 4):
        FLOPS[f"sky130_fd_sc_hd__{_k}_{_x}"] = ("D", "Q")


def parse_yosys(path, lib_path, bypass=("pclk", "presetn"), consts=None):
    """-> Circuit (as netlist.parse_cut). consts: {input port: 0/1} held in test mode."""
    text = open(path).read()
    ports, widths = [], {}
    for m in re.finditer(r"^\s*(input|output)\s+(?:\[(\d+):(\d+)\]\s*)?(\\\S+ |\w+)\s*;", text, re.M):
        w = abs(int(m.group(2)) - int(m.group(3))) + 1 if m.group(2) else 1
        ports.append((N._norm(m.group(4)), m.group(1), w))
    for m in re.finditer(r"^\s*(?:wire|input|output)\s+\[(\d+):(\d+)\]\s*(\\\S+ |\w+)\s*;", text, re.M):
        widths[N._norm(m.group(3))] = abs(int(m.group(1)) - int(m.group(2))) + 1
    lib = N.parse_liberty_functions(lib_path)
    insts, flops, other = [], [], []
    for m in N.CELL_RE.finditer(text):
        typ, name = m.group(1), N._norm(m.group(2))
        pins = {p: N._norm(n) for p, n in N.PIN_RE.findall(m.group(3))}
        if typ in FLOPS:
            flops.append((typ, name, pins))
        elif typ in lib:
            insts.append((typ, name, pins))
        else:
            other.append((typ, name))
    assert not other, f"cells that are neither combinational nor scannable flops: {other[:5]}"
    assigns = []
    for m in re.finditer(r"^\s*assign\s+(.+?)\s*=\s*(.+?)\s*;", text, re.M):
        lhs, rhs = N._blast(m.group(1), widths), N._blast(m.group(2), widths)
        assert len(lhs) == len(rhs), m.group(0)
        assigns += list(zip(lhs, rhs))
    # constants (1'h0 / 1'h1) on combinational pins become constant nets
    const_nets = set()
    for _, _, pins in insts:
        for p, n in pins.items():
            if re.fullmatch(r"1'[hb][01]", n):
                const_nets.add(n)
    cut_ports = [(name, "input", 1) for _, name, _ in flops] + \
                [(name + ".d", "output", 1) for _, name, _ in flops]
    for _, name, pins in flops:
        d, q = FLOPS[_][0], FLOPS[_][1]
        if q in pins:
            assigns.append((pins[q], name))          # Q net <- pseudo-input
        assigns.append((name + ".d", pins[d]))       # pseudo-output <- D net
    allports = cut_ports + ports
    byp = set(bypass) | set(consts or {})
    c = N.build(lib, allports + [(n, "input", 1) for n in sorted(const_nets)], insts, assigns,
                bypass=byp | const_nets,
                consts={**{n: int(n[-1]) for n in const_nets}, **(consts or {})})
    for n in const_nets:
        c.sites.pop(n, None)
    c.ports = allports
    c.consts = {"pclk": 0, "presetn": 1, **(consts or {})}
    c.flops = [(typ, name, pins) for typ, name, pins in flops]
    c.source = path
    return c
