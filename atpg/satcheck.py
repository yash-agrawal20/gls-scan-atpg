"""Independent check of transition-fault verdicts with a Yosys SAT miter.

Nothing from the E1/E2 engine is reused except the fault's name: the miter is written from
the original cut netlist text (`dft/out/apb_fifo.cut.v`), the cells get their behaviour from
Yosys `read_liberty`, and the search is Yosys' `sat` (MiniSat). For one fault:

    m_obs  (frame 1) = the cut netlist + an output `tdf_site` exposing the fault site's net
    m_good (frame 2) = the cut netlist
    m_flt  (frame 2) = the cut netlist with the fault edited into the text:
                       cell input pin  -> the pin connected to 1'b<v>
                       cell output pin -> the output disconnected, its net assigned 1'b<v>
                       port bit        -> the constant applied in the miter instead
    miter: frame-2 inputs built per launch scheme from frame 1 (flop D -> flop Q; primary
           inputs held for LOC-hold, the chain predecessor for LOS);
           bad = (tdf_site == v in frame 1) && (some frame-2 output of m_good != m_flt)

`sat -prove bad 0` succeeding proves the fault untestable for that scheme; a model is a test.
"""
import os
import re
import subprocess
import tempfile

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
LIB = os.path.join(ROOT, "lib", "osu035", "osu035_stdcells.lib")
BYPASS = {"pclk": "1'b0", "presetn": "1'b1"}


def vname(n):
    return n if re.fullmatch(r"[A-Za-z_][\w$]*", n) else f"\\{n} "


def san(n):
    return re.sub(r"\W", "_", n)


def _module(text, new_name, extra_port=None, extra_body=""):
    m = re.search(r"\bmodule\s+(\w+)\s*\(", text)
    head = f"module {new_name}\n(" + (f"\n  {extra_port}," if extra_port else "")
    t = text[:m.start()] + head + text[m.end():]
    if extra_body:
        i = t.rindex("endmodule")
        t = t[:i] + extra_body + "\n" + t[i:]
    return t


def _find_inst(text, inst):
    m = re.search(r"\n\s*[A-Z]\w*\s+" + re.escape(vname(inst).strip()) + r"\s*\((.*?)\);", text, re.S)
    assert m, f"instance {inst} not found"
    return m


def _pin_expr(body, pin):
    m = re.search(r"\." + pin + r"\(\s*(.*?)\s*\)\s*(,|$)", body, re.S)
    assert m, f"pin {pin} not found"
    return m


def build_miter(c, text, site, v, scheme="LOC", hold=True, chain=None):
    """-> Verilog source of the four modules for fault (site, v)."""
    ports = c.ports
    dirs = {n: (d, w) for n, d, w in ports}
    # ---------------- where is the site?
    port_site = None
    m = re.fullmatch(r"(.+?) \[(\d+)\]", site)
    base, bit = (m.group(1), int(m.group(2))) if m else (site, None)
    if base in dirs:
        port_site = (base, bit or 0)
        d, w = dirs[base]
        site_expr = vname(base) + (f"[{bit}]" if w > 1 else "")
        flt_text = text
    else:
        inst, pin = site.rsplit(".", 1)
        mi = _find_inst(text, inst)
        body = mi.group(1)
        pm = _pin_expr(body, pin)
        site_expr = pm.group(1)
        if pin in ("Y", "Q", "YC", "YS"):
            nb = body[:pm.start(1)] + "tdf_dangle" + body[pm.end(1):]
            extra = f"  wire tdf_dangle;\n  assign {site_expr} = 1'b{v};\n"
        else:
            nb = body[:pm.start(1)] + f"1'b{v}" + body[pm.end(1):]
            extra = ""
        flt_text = text[:mi.start(1)] + nb + text[mi.end(1):]
        if extra:
            i = flt_text.rindex("endmodule")
            flt_text = flt_text[:i] + extra + flt_text[i:]
    mods = [
        _module(text, "m_good"),
        _module(text, "m_obs", "tdf_site", f"  output tdf_site;\n  assign tdf_site = {site_expr};\n"),
        _module(flt_text, "m_flt"),
    ]

    # ---------------- miter
    pairs = {n[:-2] for n, d, w in ports if d == "output" and n.endswith(".d")}
    ins = [(n, w) for n, d, w in ports if d == "input" and n not in BYPASS]
    outs = [(n, w) for n, d, w in ports if d == "output"]
    decl, inputs = [], []          # every free value is a miter input, so a model names it
    # frame-1 input bits: free variables
    f1 = {}
    for n, w in ins:
        decl.append(f"  input [{w - 1}:0] i1_{san(n)};" if w > 1 else f"  input i1_{san(n)};")
        inputs.append(f"i1_{san(n)}")
        for b in range(w):
            f1[(n, b)] = f"i1_{san(n)}" + (f"[{b}]" if w > 1 else "")
    for n, w in outs:
        for tag in ("o1", "o2", "o3"):
            decl.append(f"  wire [{w - 1}:0] {tag}_{san(n)};" if w > 1 else f"  wire {tag}_{san(n)};")
    # frame-2 input bits
    f2 = {}
    if scheme == "LOC":
        for n, w in ins:
            for b in range(w):
                if n in pairs:
                    f2[(n, b)] = f"o1_{san(n + '.d')}"
                elif hold:
                    f2[(n, b)] = f1[(n, b)]
                else:
                    decl.append(f"  input i2_{san(n)}_{b};")
                    inputs.append(f"i2_{san(n)}_{b}")
                    f2[(n, b)] = f"i2_{san(n)}_{b}"
    else:
        decl.append("  input sin_launch;")
        inputs.append("sin_launch")
        prev = "sin_launch"
        for e in chain:
            if e["kind"] == "output":
                prev = None
                continue
            key = (e["name"], e.get("bit", 0))
            assert prev is not None
            f2[key] = prev
            prev = f1[key]
    decl.append("  wire tdf_s1;")
    L = [f"module miter({', '.join(inputs)}, bad);", "  output bad;"] + decl

    def conn(inst_tag, frame, fault=False):
        cs = [f".{vname(p)}({val})" for p, val in BYPASS.items() if p in dirs]
        for n, w in ins:
            bits = []
            for b in range(w - 1, -1, -1):
                x = frame[(n, b)]
                if fault and port_site == (n, b):
                    x = f"1'b{v}"
                bits.append(x)
            cs.append(f".{vname(n)}({{{', '.join(bits)}}})" if w > 1 else f".{vname(n)}({bits[0]})")
        for n, w in outs:
            cs.append(f".{vname(n)}({inst_tag}_{san(n)})")
        return cs

    L.append("  m_obs u1(" + ", ".join(conn("o1", f1) + [".tdf_site(tdf_s1)"]) + ");")
    L.append("  m_good u2(" + ", ".join(conn("o2", f2)) + ");")
    L.append("  m_flt u3(" + ", ".join(conn("o3", f2, fault=True)) + ");")
    good_bits, flt_bits = [], []
    for n, w in outs:
        for b in range(w):
            sel = f"[{b}]" if w > 1 else ""
            good_bits.append(f"o2_{san(n)}{sel}")
            fb = f"o3_{san(n)}{sel}"
            if port_site == (n, b) and dirs[n][0] == "output":
                fb = f"1'b{v}"
            flt_bits.append(fb)
    L.append(f"  assign bad = (tdf_s1 == 1'b{v}) && ({{{', '.join(good_bits)}}} != {{{', '.join(flt_bits)}}});")
    L.append("endmodule")
    return "\n".join(mods) + "\n" + "\n".join(L) + "\n"


def parse_model(out, ports):
    """Yosys `sat -show-inputs` table -> {core input bit name (frame 1) or extra name: 0/1}.
    Frame-1 port bits come back as 'paddr[3]' / 'psel' / '_1741_'; LOC-free frame-2 bits as
    '2:<bit name>'; LOS's launch bit as 'sin_launch'."""
    widths = {san(n): (n, w) for n, d, w in ports if d == "input"}
    model = {}
    for line in out.splitlines():
        m = re.match(r"\s*\\(\S+)\s+\S+\s+\S+\s+([01xX]+)\s*$", line)
        if not m:
            continue
        sig, bits = m.group(1), m.group(2).lower().replace("x", "0")
        if sig.startswith("i1_") and sig[3:] in widths:
            n, w = widths[sig[3:]]
            for b in range(w):
                model[n if w == 1 else f"{n}[{b}]"] = int(bits[len(bits) - 1 - b])
        elif sig.startswith("i2_"):
            base, b = sig[3:].rsplit("_", 1)
            n, w = widths[base]
            model["2:" + (n if w == 1 else f"{n}[{b}]")] = int(bits)
        elif sig == "sin_launch":
            model["sin_launch"] = int(bits)
    return model


def check(c, text, site, v, workdir, scheme="LOC", hold=True, chain=None, yosys="yosys", timeout=600,
          want_model=False):
    """-> 'untestable' (proof), 'testable' (model found) or 'error: ...';
    with want_model: (verdict, {input bit: value} or None)."""
    os.makedirs(workdir, exist_ok=True)
    tag = san(f"{site}_{v}")
    src = os.path.join(workdir, f"{tag}.v")
    with open(src, "w") as f:
        f.write(build_miter(c, text, site, v, scheme, hold, chain))
    ys = os.path.join(workdir, f"{tag}.ys")
    with open(ys, "w") as f:
        f.write(f"read_liberty -ignore_miss_func {LIB.replace(os.sep, '/')}\n"
                f"read_verilog {src.replace(os.sep, '/')}\n"
                "hierarchy -top miter\nflatten\nopt_clean\n"
                "sat -prove bad 0" + (" -show-inputs" if want_model else "") + "\n")
    try:
        r = subprocess.run([yosys, "-s", ys], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return ("error: timeout", None) if want_model else "error: timeout"
    out = r.stdout + r.stderr
    verdict, model = None, None
    if "no model found: SUCCESS!" in out:
        verdict = "untestable"
    elif "model found: FAIL!" in out:
        verdict = "testable"
        if want_model:
            model = parse_model(out, c.ports)
    if verdict:
        os.remove(src)
        os.remove(ys)
    else:
        verdict = "error: " + (out.strip().splitlines() or ["no output"])[-1][:200]
    return (verdict, model) if want_model else verdict
