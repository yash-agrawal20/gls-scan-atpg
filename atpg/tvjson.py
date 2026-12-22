"""Read and write Fault's test-vector JSON (`fault atpg` output), so vectors move freely
between Fault, this engine, `fault asm` and the cocotb scan-chain replay (tb/test_scan.py).

Format (as observed in dft/out/apb_fifo.tv.json):
  inputs/outputs : port entries {name, from, to, ...}; a multi-bit port is one entry
  coverageList[k]: {vector: [["+", int], ...] one int per input entry, bit i = port bit i,
                    goldenOutput: hex of the outputs concatenated in list order, each
                    LSB first (bit i of the output at offset o is (gold >> (o+i)) & 1),
                    coverage: {sa0: [sites], sa1: [sites]}}
"""


def _w(p):
    return abs(int(p.get("to", 0)) - int(p.get("from", 0))) + 1


def _clean(name):
    return name.lstrip("\\").strip()


def _bits(name, w):
    return [name] if w == 1 else [f"{name}[{i}]" for i in range(w)]


def input_map(c, tvj):
    """-> list over input entries of [pi index per bit, LSB first]."""
    pos = {n: i for i, n in enumerate(c.pi_names)}
    out = []
    for p in tvj["inputs"]:
        out.append([pos[b] for b in _bits(_clean(p["name"]), _w(p))])
    assert sorted(i for e in out for i in e) == list(range(len(c.pis))), "input set mismatch"
    return out


def output_map(c, tvj):
    """-> list of (bit offset in goldenOutput, po index)."""
    pos = {n: i for i, n in enumerate(c.po_names)}
    out, off = [], 0
    for p in tvj["outputs"]:
        for i, b in enumerate(_bits(_clean(p["name"]), _w(p))):
            out.append((off + i, pos[b]))
        off += _w(p)
    assert sorted(i for _, i in out) == list(range(len(c.pos))), "output set mismatch"
    return out


def decode(c, tvj):
    """-> (patterns as PI bit lists in c.pis order, golden PO bit lists in c.pos order)."""
    imap, omap = input_map(c, tvj), output_map(c, tvj)
    pats, golds = [], []
    for tv in tvj["coverageList"]:
        vals = [int(v[1]) if isinstance(v, list) else int(v) for v in tv["vector"]]
        pat = [0] * len(c.pis)
        for e, val in zip(imap, vals):
            for i, pi in enumerate(e):
                pat[pi] = (val >> i) & 1
        g = int(tv["goldenOutput"], 16)
        gold = [0] * len(c.pos)
        for off, po in omap:
            gold[po] = (g >> off) & 1
        pats.append(pat)
        golds.append(gold)
    return pats, golds


def encode(c, template, pats, resp, cover):
    """Build a Fault-format tv JSON. resp[k] = PO bits (c.pos order), cover[k] = (sa0, sa1)."""
    imap, omap = input_map(c, template), output_map(c, template)
    width = sum(_w(p) for p in template["outputs"])
    cl = []
    for pat, r, (s0, s1) in zip(pats, resp, cover):
        vec = []
        for e in imap:
            v = 0
            for i, pi in enumerate(e):
                v |= pat[pi] << i
            vec.append(["+", v])
        g = 0
        for off, po in omap:
            g |= r[po] << off
        cl.append({"vector": vec, "goldenOutput": format(g, "x").zfill((width + 3) // 4),
                   "coverage": {"sa0": sorted(s0), "sa1": sorted(s1)}})
    return {"coverageList": cl, "inputs": template["inputs"], "outputs": template["outputs"]}
