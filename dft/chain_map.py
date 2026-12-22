"""Recover the scan chain of Fault's chained netlist by walking the gates.

Fault writes the chain order into a metadata comment, but it does not say in which
order the bits of a multi-bit port (paddr, prdata, ...) sit on the chain, and the
Stage 9 replay must know every bit's exact position. So this script ignores the
metadata for ordering and follows the actual scan muxes from `sin` to `sout`:

  internal flop   : D <- INVX1 <- MUX2X1(A = previous chain net, B = functional, S = shift)
  boundary cell   : D <- OAI21X1(shift, functional_n, NAND2X1(shift, previous chain net))

(MUX2X1 in osu035 is inverting: Y = !(S ? A : B).) Each chain flop is then labelled:
  input  boundary : its Q feeds a MUX2X1 whose other leg is a primary input bit and
                    whose select is `test` (in test mode the core sees the cell)
  output boundary : its functional leg is INVX1(primary output bit)
  internal flop   : named as in the cut netlist / test-vector JSON (`_1741_`), plus
                    the RTL-ish net on its Q (`count[0]`) for readability

The walk is cross-checked against Fault's metadata (same element sequence, same
counts), so a disagreement between the two fails loudly.

    python dft/chain_map.py [chained.v] [out.json]
"""
import json
import os
import re
import sys

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
NET = r"(\\\S+ |[\w\[\]\.\$']+)"
CELL_RE = re.compile(r"^\s*(\w+)\s+(\\\S+ |\w+)\s*\((.*?)\);", re.S | re.M)
SKY = "sky130_fd_sc_hd__"
PIN_RE = re.compile(r"\.(\w+)\(\s*" + NET + r"\s*\)")


def norm(n):
    return n.strip()


def parse(path):
    text = open(path).read()
    meta = json.loads(re.search(r"FAULT METADATA: '(.*?)' END FAULT METADATA", text).group(1))
    body = text[text.index("module "):]
    cells = []
    for m in CELL_RE.finditer(body):
        typ, name, pins = m.group(1), norm(m.group(2)), m.group(3)
        if typ in ("module", "input", "output", "wire", "assign"):
            continue
        cells.append((typ, name.lstrip("\\"), {p: norm(n) for p, n in PIN_RE.findall(pins)}))
    # `assign port = { msb_net , ... , lsb_net };` (or a single net): net -> "port[bit]"
    alias = {}
    for m in re.finditer(r"^\s*assign\s+(\w+)\s*=\s*(.*?);", body, re.M):
        port, rhs = m.group(1), m.group(2).strip()
        nets = [norm(n) for n in re.findall(NET, rhs.strip("{}") + " ")]
        for i, n in enumerate(reversed(nets)):
            alias[n] = f"{port}[{i}]" if len(nets) > 1 else port
    return meta, cells, alias


def walk(meta, cells, alias):
    # osu035 flops are DFF*, sky130 flops sky130_fd_sc_hd__df*; sky130 outputs are X or Y
    def is_flop(typ):
        return typ.startswith("DFF") or typ.startswith(SKY + "df")
    out_names = {o["name"] for o in meta["order"] if o["kind"] == "output"}
    driver = {}                 # net -> (type, name, pins)
    users = {}                  # net -> [(type, name, pins, pin)]
    flops = []
    for typ, name, pins in cells:
        y = pins.get("Q") if is_flop(typ) else (pins.get("Y") or pins.get("X"))
        if y:
            driver[y] = (typ, name, pins)
        for p, n in pins.items():
            if p not in ("Y", "Q", "X"):
                users.setdefault(n, []).append((typ, name, pins, p))
        if is_flop(typ):
            flops.append((typ, name, pins))

    def prev_and_func(fl):
        """Return (previous chain net, functional net, functional is inverted)."""
        d = fl[2]["D"]
        typ, _, p = driver[d]
        if typ == SKY + "mux2_1" and p["S"] == "shift":      # sky130: X = S ? A1 : A0
            return p["A1"], p["A0"], False
        if typ == "INVX1":
            mt, _, mp = driver[p["A"]]
            if mt == "MUX2X1" and mp["S"] == "shift":
                return mp["A"], mp["B"], False
        if typ == "OAI21X1":
            ab = [p["A"], p["B"]]
            if "shift" in ab:
                func_n = ab[1 - ab.index("shift")]
                nt, _, np_ = driver[p["C"]]
                if nt == "NAND2X1" and "shift" in (np_["A"], np_["B"]):
                    prev = np_["B"] if np_["A"] == "shift" else np_["A"]
                    return prev, func_n, True
        raise SystemExit(f"unrecognised scan mux in front of flop {fl[1]} (D={d}, driver {typ})")

    by_prev = {}
    info = {}
    for fl in flops:
        prev, func, inv = prev_and_func(fl)
        if prev in by_prev:
            raise SystemExit(f"two flops shift from {prev}")
        by_prev[prev] = fl
        info[fl[1]] = (func, inv)

    chain, net = [], "sin"
    while net in by_prev:
        typ, name, pins = by_prev[net]
        func, inv = info[name]
        q = pins["Q"]
        e = {"pos": len(chain), "cell": name, "q": q}
        bsr = re.match(r"\\__BoundaryScanRegister_(input|output)__(\d+)__\.sout", q)
        if name.startswith("__uuf__."):
            e.update(kind="dff", name=name.split(".", 1)[1], label=q.lstrip("\\").replace("__uuf__.", "").strip())
        else:
            # boundary cell: classify by what it touches
            port = None
            for ut, _, up, upin in users.get(q, []):
                if ut == "MUX2X1" and up.get("S") == "test" and upin == "A":
                    port = ("input", up["B"])
                if ut == SKY + "mux2_1" and up.get("S") == "test" and upin == "A1":
                    port = ("input", up["A0"])
            if port is None and inv:
                dt, _, dp = driver.get(func, (None, None, None))
                if dt == "INVX1":
                    port = ("output", alias.get(dp["A"], dp["A"]))
            if port is None and not inv:                     # sky130: functional leg = PO net
                pn = alias.get(func, func)
                if re.match(r"(\w+)", pn).group(1) in out_names:
                    port = ("output", pn)
            if port is None:
                raise SystemExit(f"cannot classify boundary flop {name} (Q={q}, func={func})")
            kind, pnet = port
            m = re.match(r"(\w+)(?:\[(\d+)\])?$", pnet)
            e.update(kind=kind, name=m.group(1), bit=int(m.group(2) or 0), label=pnet)
        chain.append(e)
        net = q
    if net != "sout":
        raise SystemExit(f"chain walk stopped at {net}, not sout ({len(chain)} flops)")
    if len(chain) != len(flops) - 0 and len(chain) != meta["internalCount"] + meta["boundaryCount"]:
        raise SystemExit(f"walked {len(chain)} flops, metadata says "
                         f"{meta['internalCount']}+{meta['boundaryCount']}")

    # cross-check against Fault's metadata: same element sequence (bits collapsed)
    seq = []
    for e in chain:
        if not seq or seq[-1] != (e["kind"], e["name"]) or e["kind"] == "dff":
            seq.append((e["kind"], e["name"]))
    mseq = [(o["kind"], o["name"]) for o in meta["order"]]
    if seq != mseq:
        raise SystemExit("chain walk disagrees with Fault's metadata order")
    for o in meta["order"]:
        bits = [e["bit"] for e in chain if e["kind"] == o["kind"] and e["name"] == o["name"] and o["kind"] != "dff"]
        if o["kind"] != "dff" and sorted(bits) != list(range(o["width"])):
            raise SystemExit(f"port {o['name']}: bits {bits} on chain, width {o['width']}")
    return chain


def rtl_names(cut_path):
    """Flop name -> RTL-ish name from the cut netlist (`assign count[0] = _1741_;`).
    The chained netlist renames some Q nets (the last internal flop's Q becomes the
    first output boundary cell's `.sin`), so the cut netlist is the reliable source."""
    names = {}
    if os.path.exists(cut_path):
        for m in re.finditer(r"^\s*assign\s+([\w\[\]]+)\s*=\s*(_\d+_)\s*;", open(cut_path).read(), re.M):
            names.setdefault(m.group(2), m.group(1))
    return names


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "dft", "out", "apb_fifo.chained.v")
    dst = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "dft", "out", "apb_fifo.chain.json")
    meta, cells, alias = parse(src)
    chain = walk(meta, cells, alias)
    names = rtl_names(os.path.join(os.path.dirname(src), "apb_fifo.cut.v"))
    for e in chain:
        if e["kind"] == "dff" and e["name"] in names:
            e["label"] = names[e["name"]]
    with open(dst, "w") as f:
        json.dump({"length": len(chain), "internal": meta["internalCount"],
                   "boundary": meta["boundaryCount"], "chain": chain}, f, indent=1)
    kinds = {k: sum(e["kind"] == k for e in chain) for k in ("input", "dff", "output")}
    print(f"chain length {len(chain)} (sin -> sout): {kinds}; matches Fault metadata")
    for k in ("input", "output"):
        ports = {}
        for e in chain:
            if e["kind"] == k:
                ports.setdefault(e["name"], []).append(e["bit"])
        print(f"  {k} bit order from sin:", {p: ("LSB first" if b == sorted(b) else "MSB first" if b == sorted(b, reverse=True) else b)
                                            for p, b in ports.items() if len(b) > 1})
    print(f"wrote {dst}")


if __name__ == "__main__":
    main()
