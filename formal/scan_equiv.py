"""E4: scan insertion preserves the function (scan-mode equivalence), proven with SAT.

  python formal/scan_equiv.py [--gold syn/apb_fifo_netlist.v] [--gate dft/out/apb_fifo.chained.v]
                              [--mutants N]

Claim: with the test controls inactive (test = shift = tck = 0), Fault's scan-inserted netlist
behaves exactly like the netlist it was given, from any common state, for every input sequence.

Method: register-correspondence combinational equivalence.
  1. Both netlists are cut at every flop. A flop `F` becomes a free input `q_F` (its state) and
     four observed functions: `d_F`, `clk_F`, `r_F`, `s_F` (data, clock and async reset/set pins).
     Fault keeps the core's flop instance names (`_1748_` -> `__uuf__._1748_`), which gives the
     flop correspondence. The flop types must match (checked).
  2. A miter shares every functional input and every corresponding flop state, ties test, shift
     and tck to 0, and leaves `sin` and the states of the scan-only flops (boundary cells) free.
  3. Yosys `sat -prove` shows that all functional outputs and all d/clk/r/s functions of the
     corresponding flops are equal, for every assignment of the free inputs.
Equal next-state, clock and reset functions for every flop, plus equal outputs that do not depend
on the scan-only flops, give sequential equivalence by induction over cycles, for any common
initial state (so also for the non-reset storage, which starts arbitrary). This is the standard
argument of commercial LEC flows; it is sufficient, not necessary (a re-encoded state machine
would need sequential equivalence instead, which scan insertion never does).

Negative controls (--mutants): targeted edits that a broken scan insertion would make, plus random
rewires of core cells; each must give a counterexample.
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LIBS = {"osu035": "lib/osu035/osu035_stdcells.lib",
        "sky130": "lib/sky130/sky130_fd_sc_hd__tt_025C_1v80.lib"}
LIB = LIBS["osu035"]
SKY = "sky130_fd_sc_hd__"
# type -> (clock, D, Q, async reset (active low), async set (active low))
FLOPS = {"DFFSR": ("CLK", "D", "Q", "R", "S"), "DFFPOSX1": ("CLK", "D", "Q", None, None),
         "DFFNEGX1": ("CLK", "D", "Q", None, None)}
for _w in (1, 2, 4):
    FLOPS[f"{SKY}dfrtp_{_w}"] = ("CLK", "D", "Q", "RESET_B", None)
    FLOPS[f"{SKY}dfstp_{_w}"] = ("CLK", "D", "Q", None, "SET_B")
    FLOPS[f"{SKY}dfxtp_{_w}"] = ("CLK", "D", "Q", None, None)
# scan-mux legs: (leg selected when S=1, leg selected when S=0); output pins
MUX_LEGS = {"MUX2X1": ("A", "B"), f"{SKY}mux2_1": ("A1", "A0")}
OUT_PINS = ("Y", "X")


def ptags(typ):
    """Cut-port tags a flop of this type has: d, clk, and r / s if it has that async pin."""
    _, _, _, r, s = FLOPS[typ]
    return ("d", "clk") + (("r",) if r else ()) + (("s",) if s else ())
TEST_TIES = {"test": "1'b0", "shift": "1'b0", "tck": "1'b0"}
CELL_RE = re.compile(r"^\s*(\w+)\s+(\\\S+\s|\w+)\s*\((.*?)\);\s*$", re.S | re.M)
NET = r"(\\\S+\s(?:\s*\[\d+\])?|[\w$]+(?:\s*\[\d+\])?|\d+'[hb][0-9a-fA-F]+)"
PIN_RE = re.compile(r"\.(\w+)\(\s*" + NET + r"\s*\)")
PORT_RE = re.compile(r"^\s*(input|output)\s+(?:\[(\d+):(\d+)\]\s*)?(\\\S+\s|\w+)\s*;", re.M)
WRAP = "__uuf__."


def key(name):
    n = name.strip()
    n = n[1:] if n.startswith("\\") else n
    return n[len(WRAP):] if n.startswith(WRAP) else n


def ident(s):
    return re.sub(r"\W", "_", s)


def cut(path, modname):
    """-> (verilog text of the cut module, ports [(dir, msb, lsb, name)], flops {key: type})."""
    text = open(path).read()
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    m = re.search(r"\bmodule\s+(\w+)\s*\((.*?)\);", text, re.S)
    head, body_start = m.group(0), m.end()
    body = text[body_start:text.rindex("endmodule")]
    ports = [(d, int(a) if a else None, int(b) if b else None, n.strip())
             for d, a, b, n in PORT_RE.findall(body)]
    flops, newports, newdecl, out = {}, [], [], []
    pos = 0
    for cm in CELL_RE.finditer(body):
        typ, inst = cm.group(1), cm.group(2)
        if typ not in FLOPS:
            continue
        k = key(inst)
        pins = {p: n for p, n in PIN_RE.findall(cm.group(3))}
        clk, d, q, r, s = FLOPS[typ]
        flops[k] = typ
        out.append(body[pos:cm.start()])
        pos = cm.end()
        nm = ident(k)
        newports.append(f"q_{nm}")
        newdecl.append(f"  input q_{nm};")
        repl = []
        if q in pins:
            repl.append(f"  assign {pins[q]} = q_{nm};")
        for tag, pin in (("d", d), ("clk", clk), ("r", r), ("s", s)):
            if pin is None:
                continue
            newports.append(f"{tag}_{nm}")
            newdecl.append(f"  output {tag}_{nm};")
            repl.append(f"  assign {tag}_{nm} = {pins.get(pin, "1'bx")};")
        out.append("\n".join(repl) + "\n")
    out.append(body[pos:])
    plist = re.sub(r"\s+", " ", m.group(2)).strip()
    v = (f"module {modname}({plist}, {', '.join(newports)});\n" + "\n".join(newdecl) + "\n"
         + "".join(out) + "endmodule\n")
    return v, ports, flops


def miter(gold_ports, gate_ports, gflops, tflops, ties):
    """-> top module text, and the list of compared signals."""
    gp = {n: (d, a, b) for d, a, b, n in gold_ports}
    tp = {n: (d, a, b) for d, a, b, n in gate_ports}
    common = sorted(set(gflops) & set(tflops))
    only_gate = sorted(set(tflops) - set(gflops))
    decl, gconn, tconn, cmp = [], [], [], []

    def w(a, b):
        return f"[{a}:{b}] " if a is not None else ""
    for n, (d, a, b) in gp.items():
        if d == "input":
            decl.append(f"  input {w(a, b)}{n};")
            gconn.append(f".{n}({n})")
            assert n in tp and tp[n][0] == "input", f"gate lacks input {n}"
            tconn.append(f".{n}({n})")
        else:
            decl.append(f"  wire {w(a, b)}g_{n}, t_{n};")
            gconn.append(f".{n}(g_{n})")
            tconn.append(f".{n}(t_{n})")
            cmp.append((f"g_{n}", f"t_{n}", n))
    for n, (d, a, b) in tp.items():
        if n in gp:
            continue
        if d == "input":
            if n in ties:
                tconn.append(f".{n}({ties[n]})")
            else:
                decl.append(f"  input {w(a, b)}x_{n};")        # free (e.g. sin)
                tconn.append(f".{n}(x_{n})")
    for k in common:
        nm = ident(k)
        decl.append(f"  input q_{nm};")
        gconn.append(f".q_{nm}(q_{nm})")
        tconn.append(f".q_{nm}(q_{nm})")
        pins = ptags(gflops[k])
        for tag in pins:
            decl.append(f"  wire g_{tag}_{nm}, t_{tag}_{nm};")
            gconn.append(f".{tag}_{nm}(g_{tag}_{nm})")
            tconn.append(f".{tag}_{nm}(t_{tag}_{nm})")
            cmp.append((f"g_{tag}_{nm}", f"t_{tag}_{nm}", f"{tag}({k})"))
    for k in only_gate:
        nm = ident(k)
        decl.append(f"  input q_{nm};")
        tconn.append(f".q_{nm}(q_{nm})")
    eqs = [f"({g} == {t})" for g, t, _ in cmp]
    top = ("module miter(" + ", ".join(
        [re.sub(r"^\s*input\s+(\[\d+:\d+\]\s*)?", "", x).rstrip(";").strip()
         for x in decl if x.strip().startswith("input")] + ["ok"]) + ");\n"
        + "\n".join(decl) + "\n  output ok;\n"
        + f"  gold g({', '.join(gconn)});\n  gate t({', '.join(tconn)});\n"
        + f"  wire [{len(eqs) - 1}:0] eq;\n"
        + "".join(f"  assign eq[{i}] = {e};\n" for i, e in enumerate(eqs))
        + "  assign ok = &eq;\nendmodule\n")
    return top, cmp, common, only_gate


def prove(workdir, gold_v, gate_v, top_v, yosys, tag):
    os.makedirs(workdir, exist_ok=True)
    for nm, txt in (("gold.v", gold_v), ("gate.v", gate_v), ("miter.v", top_v)):
        open(os.path.join(workdir, nm), "w").write(txt)
    wd = workdir.replace("\\", "/")
    ys = (f"read_liberty -ignore_miss_func {LIB}\n"
          f"read_verilog {wd}/gold.v {wd}/gate.v {wd}/miter.v\n"
          "hierarchy -top miter\nflatten\nopt_clean\n"
          "sat -prove ok 1 -show-inputs -verify\n")
    open(os.path.join(workdir, "prove.ys"), "w").write(ys)
    t = time.time()
    r = subprocess.run([yosys, "-q", "-l", f"{wd}/prove.log", "-s", f"{wd}/prove.ys"],
                       capture_output=True, text=True)
    log = open(os.path.join(workdir, "prove.log")).read()
    if "SAT proof finished - no model found: SUCCESS!" in log and r.returncode == 0:
        return "proven", time.time() - t, ""
    if "model found: FAIL!" in log or "SAT proof finished - model found" in log:
        return "counterexample", time.time() - t, log
    return f"error (rc {r.returncode})", time.time() - t, (r.stdout + r.stderr)[-1500:]


def mutate(gate_text, rng, kind):
    """One edit of the scan-inserted netlist. -> (text, description) or None."""
    cells = [(m.group(1), m.group(2), m.start(3), m.end(3), m.group(3))
             for m in CELL_RE.finditer(gate_text) if m.group(1) not in FLOPS and m.group(1) != "module"]
    if kind == "scan_mux_swap":            # functional and scan legs of a scan mux swapped
        c = [x for x in cells if "_scanchain_mux" in x[1] or "scanchain" in x[1]]
        if not c:
            return None
        typ, inst, a, b, pins = rng.choice(c)
        l1, l0 = MUX_LEGS[typ]
        new = re.sub(r"\." + l1 + r"\(", ".TMPA(", pins)
        new = re.sub(r"\." + l0 + r"\(", f".{l1}(", new).replace(".TMPA(", f".{l0}(")
        return gate_text[:a] + new + gate_text[b:], f"swap A/B of {inst.strip()}"
    if kind == "clock_source":             # the core clock-source logic reads tck, not pclk
        c = [x for x in cells if re.search(r"\.\w+\(\s*pclk\s*\)", x[4])]
        if not c:
            return None
        typ, inst, a, b, pins = c[0]
        new = re.sub(r"\(\s*pclk\s*\)", "(tck)", pins)
        return gate_text[:a] + new + gate_text[b:], f"{typ} {inst.strip()}: input pclk -> tck"
    if kind == "boundary_select":          # an input boundary mux selects the scan cell
        c = [x for x in cells if re.search(r"\.S\(\s*test\s*\)", x[4])]
        if not c:
            return None
        typ, inst, a, b, pins = rng.choice(c)
        new = re.sub(r"\.S\(\s*test\s*\)", ".S(1'b1)", pins)
        return gate_text[:a] + new + gate_text[b:], f"boundary mux {inst.strip()} select tied to 1"
    if kind == "chain_order":              # two neighbouring scan muxes exchange scan inputs
        c = [x for x in cells if "_scanchain_mux" in x[1]]
        for _ in range(50):
            i = rng.randrange(len(c) - 1)
            (t1, n1, a1, b1, p1), (t2, n2, a2, b2, p2) = sorted([c[i], c[i + 1]], key=lambda x: x[2])
            L = MUX_LEGS[t1][0]
            s1 = dict(PIN_RE.findall(p1)).get(L)
            s2 = dict(PIN_RE.findall(p2)).get(L)
            if s1 and s2 and s1 != s2:
                q1 = re.sub(r"\." + L + r"\(\s*" + re.escape(s1) + r"\s*\)", f".{L}({s2})", p1, count=1)
                q2 = re.sub(r"\." + L + r"\(\s*" + re.escape(s2) + r"\s*\)", f".{L}({s1})", p2, count=1)
                t = gate_text[:a1] + q1 + gate_text[b1:a2] + q2 + gate_text[b2:]
                return t, f"scan inputs of {n1.strip()} and {n2.strip()} exchanged"
        return None
    if kind == "rewire_scan":              # a scan-path net moved to another net
        c = [x for x in cells if "scanchain" in x[1] or "BoundaryScan" in x[4]]
        typ, inst, a, b, pins = rng.choice(c)
        ins = [(p, n) for p, n in PIN_RE.findall(pins) if p not in OUT_PINS]
        p, n = rng.choice(ins)
        others = [x[4] for x in rng.sample(cells, 30)]
        cand = [nn for o in others for pp, nn in PIN_RE.findall(o) if pp in OUT_PINS and nn != n]
        nn = rng.choice(cand)
        new = re.sub(r"\." + p + r"\(\s*" + re.escape(n) + r"\s*\)", f".{p}({nn})", pins, count=1)
        return gate_text[:a] + new + gate_text[b:], f"{inst.strip()}.{p}: {n.strip()} -> {nn.strip()}"
    if kind == "rewire":                   # a random core-cell input moved to another net
        core = [x for x in cells if x[1].startswith("\\__uuf__.")]
        typ, inst, a, b, pins = rng.choice(core)
        pl = PIN_RE.findall(pins)
        ins = [(p, n) for p, n in pl if p not in OUT_PINS]
        if not ins:
            return None
        p, n = rng.choice(ins)
        others = [x[4] for x in rng.sample(core, 20)]
        cand = [nn for o in others for pp, nn in PIN_RE.findall(o) if pp in OUT_PINS and nn != n]
        if not cand:
            return None
        nn = rng.choice(cand)
        new = re.sub(r"\." + p + r"\(\s*" + re.escape(n) + r"\s*\)", f".{p}({nn})", pins, count=1)
        return gate_text[:a] + new + gate_text[b:], f"{inst.strip()}.{p}: {n.strip()} -> {nn.strip()}"
    raise ValueError(kind)


def chain_check(gate_ports, tflops, chain, ties):
    """Test-mode chain integrity: with shift = test = 1 and presetn = 1, every chain cell's D is
    its predecessor's Q (sin for the first), sout is the last cell's Q, every chain cell is
    clocked by tck, and every async set/reset pin is inactive. -> (top module, #compared)."""
    tp = {n: (d, a, b) for d, a, b, n in gate_ports}
    keys = [key(e["cell"]) for e in chain]
    missing = [k for k in keys if k not in tflops]
    assert not missing, f"chain cells not found as flops: {missing[:5]}"
    assert len(set(keys)) == len(keys), "a flop appears twice in the chain"

    def w(a, b):
        return f"[{a}:{b}] " if a is not None else ""
    decl, conn, inputs = [], [], []
    for n, (d, a, b) in tp.items():
        if d == "input":
            if n in ties:
                conn.append(f".{n}({ties[n]})")
            else:
                decl.append(f"  input {w(a, b)}{n};")
                inputs.append(n)
                conn.append(f".{n}({n})")
        else:
            decl.append(f"  wire {w(a, b)}o_{n};")
            conn.append(f".{n}(o_{n})")
    eqs = []
    for k, typ in sorted(tflops.items()):
        nm = ident(k)
        decl.append(f"  input q_{nm};")
        inputs.append(f"q_{nm}")
        conn.append(f".q_{nm}(q_{nm})")
        pins = ptags(typ)
        for tag in pins:
            decl.append(f"  wire {tag}_{nm};")
            conn.append(f".{tag}_{nm}({tag}_{nm})")
    prev = "sin"
    for k in keys:
        nm = ident(k)
        eqs.append(f"(d_{nm} == {prev})")
        eqs.append(f"(clk_{nm} == tck)")
        for tag in ptags(tflops[k])[2:]:          # async reset / set held inactive
            eqs.append(f"({tag}_{nm} == 1'b1)")
        prev = f"q_{nm}"
    eqs.append(f"(o_sout == {prev})")
    top = ("module chk(" + ", ".join(inputs + ["ok"]) + ");\n" + "\n".join(decl)
           + "\n  output ok;\n" + f"  gate t({', '.join(conn)});\n"
           + f"  wire [{len(eqs) - 1}:0] eq;\n"
           + "".join(f"  assign eq[{i}] = {e};\n" for i, e in enumerate(eqs))
           + "  assign ok = &eq;\nendmodule\n")
    return top, len(eqs)


def capture_check(gold_ports, gate_ports, gflops, tflops, chain):
    """Test-mode capture (test = 1, shift = 0, presetn = 1): the core sees the input boundary
    cells, so with the original netlist's inputs driven by those cells' states:
      every core flop's D (and R/S) equals the original's next-state (reset) function,
      every output boundary cell's D equals the original's output bit (it captures the core),
      every input boundary cell's D equals its own Q (it holds).
    -> (top module, #compared)."""
    gp = {n: (d, a, b) for d, a, b, n in gold_ports}
    tp = {n: (d, a, b) for d, a, b, n in gate_ports}
    ties = {"test": "1'b1", "shift": "1'b0", "presetn": "1'b1"}

    def w(a, b):
        return f"[{a}:{b}] " if a is not None else ""
    decl, gconn, tconn, inputs, eqs = [], [], [], [], []
    bsr_in = {}                                   # (port, bit) -> q wire of its boundary cell
    bsr_out = {}
    for e in chain:
        if e["kind"] in ("input", "output"):
            (bsr_in if e["kind"] == "input" else bsr_out)[(e["name"], e.get("bit", 0))] = \
                ident(key(e["cell"]))
    for n, (d, a, b) in tp.items():               # gate side
        if d != "input":
            decl.append(f"  wire {w(a, b)}t_{n};")
            tconn.append(f".{n}(t_{n})")
        elif n in ties:
            tconn.append(f".{n}({ties[n]})")
        else:
            decl.append(f"  input {w(a, b)}{n};")
            inputs.append(n)
            tconn.append(f".{n}({n})")
    for n, (d, a, b) in gp.items():               # gold side: inputs from the boundary cells
        width = abs(a - b) + 1 if a is not None else 1
        if d == "input":
            if n == "presetn":
                gconn.append(f".{n}(1'b1)")
            elif n == "pclk":
                gconn.append(f".{n}(pclk)")
            else:
                bits = [f"q_{bsr_in[(n, i)]}" for i in range(width)]
                gconn.append(f".{n}({{{', '.join(reversed(bits))}}})")
        else:
            decl.append(f"  wire {w(a, b)}g_{n};")
            gconn.append(f".{n}(g_{n})")
            for i in range(width):
                gb = f"g_{n}[{i}]" if a is not None else f"g_{n}"
                eqs.append(f"(t_d_{bsr_out[(n, i)]} == {gb})")
    for k, typ in sorted(tflops.items()):
        nm = ident(k)
        decl.append(f"  input q_{nm};")
        inputs.append(f"q_{nm}")
        tconn.append(f".q_{nm}(q_{nm})")
        pins = ptags(typ)
        for tag in pins:
            decl.append(f"  wire t_{tag}_{nm};")
            tconn.append(f".{tag}_{nm}(t_{tag}_{nm})")
        if k in gflops:
            gconn.append(f".q_{nm}(q_{nm})")
            for tag in pins:
                decl.append(f"  wire g_{tag}_{nm};")
                gconn.append(f".{tag}_{nm}(g_{tag}_{nm})")
                if tag != "clk":                  # test clock differs by design (chain proof)
                    eqs.append(f"(t_{tag}_{nm} == g_{tag}_{nm})")
    for (n, i), nm in bsr_in.items():
        eqs.append(f"(t_d_{nm} == q_{nm})")
    top = ("module cap(" + ", ".join(inputs + ["ok"]) + ");\n" + "\n".join(decl)
           + "\n  output ok;\n" + f"  gold g({', '.join(gconn)});\n  gate t({', '.join(tconn)});\n"
           + f"  wire [{len(eqs) - 1}:0] eq;\n"
           + "".join(f"  assign eq[{i}] = {e};\n" for i, e in enumerate(eqs))
           + "  assign ok = &eq;\nendmodule\n")
    return top, len(eqs)


def prove_chain(workdir, gate_v, top_v, yosys, gold_v=None):
    os.makedirs(workdir, exist_ok=True)
    open(os.path.join(workdir, "gate.v"), "w").write(gate_v)
    open(os.path.join(workdir, "chk.v"), "w").write(top_v)
    wd = workdir.replace("\\", "/")
    top = re.match(r"module (\w+)", top_v).group(1)
    gold = ""
    if gold_v:
        open(os.path.join(workdir, "gold.v"), "w").write(gold_v)
        gold = f" {wd}/gold.v"
    ys = (f"read_liberty -ignore_miss_func {LIB}\n"
          f"read_verilog{gold} {wd}/gate.v {wd}/chk.v\n"
          f"hierarchy -top {top}\nflatten\nopt_clean\nsat -prove ok 1 -show-inputs -verify\n")
    open(os.path.join(workdir, "prove.ys"), "w").write(ys)
    t = time.time()
    r = subprocess.run([yosys, "-q", "-l", f"{wd}/prove.log", "-s", f"{wd}/prove.ys"],
                       capture_output=True, text=True)
    log = open(os.path.join(workdir, "prove.log")).read()
    if "SAT proof finished - no model found: SUCCESS!" in log and r.returncode == 0:
        return "proven", time.time() - t
    if "model found: FAIL!" in log:
        return "counterexample", time.time() - t
    return f"error (rc {r.returncode})", time.time() - t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lib", choices=sorted(LIBS), default="osu035")
    ap.add_argument("--gold", default="syn/apb_fifo_netlist.v")
    ap.add_argument("--gate", default="dft/out/apb_fifo.chained.v")
    ap.add_argument("--chain", default="dft/out/apb_fifo.chain.json",
                    help="chain.json of the gate netlist (test-mode chain integrity)")
    ap.add_argument("--out", default="build/e4/scan_equiv")
    ap.add_argument("--mutants", type=int, default=12, help="random mutants (plus 4 targeted)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--json", help="write a result summary here")
    a = ap.parse_args()
    global LIB
    LIB = LIBS[a.lib]
    yosys = shutil.which("yosys")
    assert yosys, "yosys not on PATH: run `. .\\scripts\\env.ps1` first"
    gold_v, gports, gfl = cut(a.gold, "gold")
    gate_text = open(a.gate).read()
    gate_v, tports, tfl = cut(a.gate, "gate")
    chain = json.load(open(a.chain))["chain"]
    CHAIN_TIES = {"test": "1'b1", "shift": "1'b1", "presetn": "1'b1"}

    def both(gv, tp, tf, tag):
        top, cmp, common, only_gate = miter(gports, tp, gfl, tf, TEST_TIES)
        fv, fs, info = prove(os.path.join(a.out, tag, "func"), gold_v, gv, top, yosys, tag)
        ctop, ncmp = chain_check(tp, tf, chain, CHAIN_TIES)
        cv, cs = prove_chain(os.path.join(a.out, tag, "chain"), gv, ctop, yosys)
        ptop, npc = capture_check(gports, tp, gfl, tf, chain)
        pv, ps = prove_chain(os.path.join(a.out, tag, "capture"), gv, ptop, yosys, gold_v)
        return dict(func=fv, chain=cv, capture=pv, seconds=round(fs + cs + ps, 1),
                    compared=len(cmp), chain_compared=ncmp, capture_compared=npc,
                    common=len(common), scan_only=len(only_gate), info=info)

    missing = sorted(set(gfl) - set(tfl))
    badtype = sorted(k for k in set(gfl) & set(tfl) if gfl[k] != tfl[k])
    assert not missing, f"flops of the original netlist missing after scan insertion: {missing[:5]}"
    assert not badtype, f"flop type changed by scan insertion: {badtype[:5]}"
    r0 = both(gate_v, tports, tfl, "main")
    print(f"gold {a.gold}: {len(gfl)} flops; gate {a.gate}: {len(tfl)} flops "
          f"({r0['common']} corresponding, {r0['scan_only']} scan-only)")
    print(f"functional mode (test=shift=tck=0), {r0['compared']} compared signals: {r0['func']}")
    print(f"test mode shift: chain integrity ({len(chain)} cells, {r0['chain_compared']} compared): "
          f"{r0['chain']}")
    print(f"test mode capture ({r0['capture_compared']} compared): {r0['capture']}   [{r0['seconds']} s]")
    if r0["func"] != "proven":
        print(r0["info"][-3000:])
    res = dict(gold=a.gold, gate=a.gate, flops_gold=len(gfl), flops_gate=len(tfl),
               corresponding=r0["common"], scan_only=r0["scan_only"], compared=r0["compared"],
               chain_cells=len(chain), chain_compared=r0["chain_compared"],
               capture_compared=r0["capture_compared"], func=r0["func"], chain=r0["chain"],
               capture=r0["capture"], seconds=r0["seconds"], mutants=[])
    rng = random.Random(a.seed)
    kinds = (["scan_mux_swap", "clock_source", "boundary_select", "chain_order"]
             + ["rewire", "rewire_scan"] * (a.mutants // 2))
    escaped = 0
    for i, kind in enumerate(kinds):
        mt = None
        for _ in range(20):
            mt = mutate(gate_text, rng, kind)
            if mt:
                break
        if not mt:
            continue
        text, desc = mt
        mp = os.path.join(a.out, f"mut{i}.v")
        open(mp, "w").write(text)
        mv, mports, mf = cut(mp, "gate")
        r = both(mv, mports, mf, f"mut{i}")
        caught = "counterexample" in (r["func"], r["chain"], r["capture"])
        escaped += not caught
        res["mutants"].append(dict(kind=kind, desc=desc, func=r["func"], chain=r["chain"],
                                   capture=r["capture"], caught=caught))
        print(f"  mutant {i:2d} [{kind}] {desc}: functional {r['func']}, shift {r['chain']}, "
              f"capture {r['capture']}"
              f"{'' if caught else '   <-- NOT CAUGHT'}")
    res["escaped"] = escaped
    if a.json:
        json.dump(res, open(a.json, "w"), indent=1)
    ok = r0["func"] == r0["chain"] == r0["capture"] == "proven"
    print(f"{'PASS' if ok else 'FAIL'}: {len(res['mutants']) - escaped}/{len(res['mutants'])} mutants caught")
    sys.exit(0 if ok else 1)


def _ports_of(path):
    return cut(path, "x")[1]


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
