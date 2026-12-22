"""Gate-level netlist -> primitive network, for the E1 ATPG engine.

Every library cell is expanded into primitive nodes (BUF, NOT, AND, OR, NAND, NOR, XOR, XNOR)
taken from the cell's own liberty `function` string, so the cell library is the single source
of truth for what each cell computes; nothing is hand-coded per cell.

The fault model then becomes uniform. Each cell *input pin* gets its own buffer node
("<cell>.<pin>"), so a pin fault touches only that cell even when the driving net fans out:
the classic stem/branch distinction turns into "every fault is a stuck-at on one net".

  * cell input pin  `g.A`  -> the pin buffer net `g.A`
  * cell output pin `g.Y`  -> the net the pin drives (stem)
  * input port bit         -> the port net (stem)
  * output port bit        -> an observation buffer `PO:<name>` (only the observation is
                              faulty; the detection condition is the same as a stem fault on
                              a net that is itself observed)

Fault site names follow Fault's spelling (`_1518_.Y`, `prdata [14]`, `_1886_.d`), so its
coverage lists can be compared one-to-one.
"""
import collections
import re

PRIMS = ("BUF", "NOT", "AND", "OR", "NAND", "NOR", "XOR", "XNOR", "CONST0", "CONST1", "PI")


# ---------------------------------------------------------------- liberty functions
def _group_end(text, i, braces):
    """Index just past the `}` closing the group whose body starts at i (after its `{`)."""
    depth = 1
    for m in braces.finditer(text, i):
        depth += 1 if m.group() == "{" else -1
        if depth == 0:
            return m.end()
    return len(text)


def _top_level(body, braces):
    """The group body with every nested group removed (its own attributes only)."""
    out, pos = [], 0
    for m in re.finditer(r"\{", body):
        if m.start() < pos:
            continue
        out.append(body[pos:m.start()])
        pos = _group_end(body, m.end(), braces)
    out.append(body[pos:])
    return "".join(out)


def parse_liberty_functions(path):
    """-> {cell: {out_pin: ast}}, ast = ('VAR', pin) | ('NOT', a) | ('AND'|'OR'|'XOR', [..]).
    Handles both plain (osu035: `cell (AND2X1)`) and quoted (sky130: `cell ("...")`) names, and
    pins whose `function` follows nested timing/power groups."""
    text = open(path).read()
    braces = re.compile(r"[{}]")
    cells = {}
    for m in re.finditer(r'\bcell\s*\(\s*"?(\w+)"?\s*\)\s*\{', text):
        name = m.group(1)
        body = text[m.end():_group_end(text, m.end(), braces) - 1]
        # sequential cells (ff/latch groups) are cut by the scan flow, never expanded here
        if re.search(r"\b(ff|latch|statetable)\s*\(", body):
            continue
        outs = {}
        for pm in re.finditer(r'\bpin\s*\(\s*"?(\w+)"?\s*\)\s*\{', body):
            pbody = body[pm.end():_group_end(body, pm.end(), braces) - 1]
            seg = _top_level(pbody, braces)
            if re.search(r'direction\s*:\s*"?output"?', seg):
                fm = re.search(r'function\s*:\s*"([^"]*)"', seg)
                if fm:
                    outs[pm.group(1)] = parse_bool(fm.group(1))
        if outs:
            cells[name] = outs
    return cells


def parse_bool(s):
    """Liberty boolean: ! prefix not, ' postfix not, juxtaposition/&/* = and, +/| = or, ^ = xor."""
    toks = re.findall(r"[A-Za-z_]\w*|[()!'+|&*^]|[01]", s)
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        pos[0] += 1
        return toks[pos[0] - 1]

    def p_or():
        xs = [p_xor()]
        while peek() in ("+", "|"):
            take()
            xs.append(p_xor())
        return xs[0] if len(xs) == 1 else ("OR", xs)

    def p_xor():
        xs = [p_and()]
        while peek() == "^":
            take()
            xs.append(p_and())
        return xs[0] if len(xs) == 1 else ("XOR", xs)

    def p_and():
        xs = [p_un()]
        while peek() is not None and peek() not in ("+", "|", "^", ")"):
            if peek() in ("&", "*"):
                take()
            xs.append(p_un())
        return xs[0] if len(xs) == 1 else ("AND", xs)

    def p_un():
        t = take()
        if t == "!":
            e = ("NOT", p_un())
        elif t == "(":
            e = p_or()
            assert take() == ")", s
        elif t in ("0", "1"):
            e = ("CONST", int(t))
        else:
            e = ("VAR", t)
        while peek() == "'":
            take()
            e = ("NOT", e)
        return e

    e = p_or()
    assert pos[0] == len(toks), f"trailing tokens in {s!r}"
    return e


def eval_ast(ast, env):
    k = ast[0]
    if k == "VAR":
        return env[ast[1]]
    if k == "CONST":
        return ast[1]
    if k == "NOT":
        return 1 - eval_ast(ast[1], env)
    vs = [eval_ast(a, env) for a in ast[1]]
    if k == "AND":
        return int(all(vs))
    if k == "OR":
        return int(any(vs))
    r = 0
    for v in vs:
        r ^= v
    return r


def ast_vars(ast, acc=None):
    acc = set() if acc is None else acc
    if ast[0] == "VAR":
        acc.add(ast[1])
    elif ast[0] == "NOT":
        ast_vars(ast[1], acc)
    elif ast[0] in ("AND", "OR", "XOR"):
        for a in ast[1]:
            ast_vars(a, acc)
    return acc


# ---------------------------------------------------------------- primitive circuit
class Circuit:
    """Primitive network. Nets are integers; node[n] = (op, fanin net list) drives net n."""

    def __init__(self):
        self.names = []           # net -> name
        self.index = {}           # name -> net
        self.op = []              # net -> op
        self.fanin = []           # net -> [nets]
        self.pis = []             # nets, in vector order
        self.pos = []             # observation nets, in response order
        self.po_names = []
        self.pi_names = []
        self.sites = {}           # Fault site name -> net
        self.cell_of = {}         # net -> (cell type, cell name) for nets created by a cell
        self.pin_vecbit = set()   # pin sites whose net is one bit of a vector (see fault_list)
        self.in_pins = set()      # cell input-pin sites

    def net(self, name):
        if name not in self.index:
            self.index[name] = len(self.names)
            self.names.append(name)
            self.op.append(None)
            self.fanin.append([])
        return self.index[name]

    def drive(self, n, op, fanin):
        assert self.op[n] is None, f"net {self.names[n]} has two drivers"
        self.op[n] = op
        self.fanin[n] = list(fanin)

    def finish(self):
        """Levelize; build fanout lists. Undriven nets are an error (no floating inputs)."""
        N = len(self.names)
        und = [self.names[n] for n in range(N) if self.op[n] is None]
        assert not und, f"undriven nets: {und[:10]}"
        self.fanout = [[] for _ in range(N)]
        for n in range(N):
            for f in self.fanin[n]:
                self.fanout[f].append(n)
        self.level = [-1] * N
        indeg = [len(self.fanin[n]) for n in range(N)]
        order = [n for n in range(N) if indeg[n] == 0]
        for n in order:
            self.level[n] = 0
        i = 0
        while i < len(order):
            n = order[i]
            i += 1
            for g in self.fanout[n]:
                self.level[g] = max(self.level[g], self.level[n] + 1)
                indeg[g] -= 1
                if indeg[g] == 0:
                    order.append(g)
        assert len(order) == N, "combinational loop in the netlist"
        self.order = order
        self.is_po = [False] * N
        for p in self.pos:
            self.is_po[p] = True
        return self

    def stats(self):
        c = collections.Counter(self.op)
        return dict(nets=len(self.names), pis=len(self.pis), pos=len(self.pos),
                    sites=len(self.sites), depth=max(self.level), ops=dict(c))


def expand(c, ast, pin_net, tag, counter):
    """Build primitive nodes for `ast`; returns the net carrying its value."""
    k = ast[0]
    if k == "VAR":
        return pin_net[ast[1]]
    if k == "CONST":
        n = c.net(f"{tag}#c{counter[0]}")
        counter[0] += 1
        c.drive(n, "CONST1" if ast[1] else "CONST0", [])
        return n
    if k == "NOT":
        sub = ast[1]
        # fold !(and|or|xor) into one inverting primitive
        if sub[0] in ("AND", "OR", "XOR"):
            ins = [expand(c, a, pin_net, tag, counter) for a in sub[1]]
            op = {"AND": "NAND", "OR": "NOR", "XOR": "XNOR"}[sub[0]]
        else:
            ins = [expand(c, sub, pin_net, tag, counter)]
            op = "NOT"
    else:
        ins = [expand(c, a, pin_net, tag, counter) for a in ast[1]]
        op = k
    n = c.net(f"{tag}#{counter[0]}")
    counter[0] += 1
    c.drive(n, op, ins)
    return n


def build(cells_lib, ports, instances, assigns, bypass=(), consts=None):
    """ports: [(name, 'input'|'output', width)], instances: [(type, name, {pin: net})],
    assigns: [(lhs net, rhs net)], net names already bit-blasted ('bus[3]').
    Bypassed inputs (clock/reset held by the scan protocol) are not PIs or fault sites;
    `consts` gives their value if any logic reads them."""
    c = Circuit()
    consts = consts or {}

    def bit_names(name, w):
        return [name] if w == 1 else [f"{name}[{i}]" for i in range(w)]

    def site_name(name, w, i):
        return name if w == 1 else f"{name} [{i}]"

    outs_later = []
    for name, d, w in ports:
        for i, b in enumerate(bit_names(name, w)):
            if d == "input":
                n = c.net(b)
                if name in bypass:
                    c.drive(n, "CONST1" if consts.get(name, 0) else "CONST0", [])
                    continue
                c.drive(n, "PI", [])
                c.pis.append(n)
                c.pi_names.append(b)
                c.sites[site_name(name, w, i)] = n
            else:
                outs_later.append((b, site_name(name, w, i)))
    for typ, inst, pins in instances:
        fn = cells_lib[typ]
        pin_net = {}
        for p, netname in pins.items():
            if p in fn:
                continue
            pb = c.net(f"{inst}.{p}")
            c.drive(pb, "BUF", [c.net(netname)])
            pin_net[p] = pb
            c.sites[f"{inst}.{p}"] = pb
            c.cell_of[pb] = (typ, inst)
            c.in_pins.add(f"{inst}.{p}")
            if re.search(r"\[\d+\]$", netname):
                c.pin_vecbit.add(f"{inst}.{p}")
        for opin, ast in fn.items():
            if opin not in pins:
                continue
            missing = ast_vars(ast) - set(pin_net)
            assert not missing, f"{inst}: unconnected pins {missing}"
            counter = [0]
            v = expand(c, ast, pin_net, f"{inst}.{opin}", counter)
            y = c.net(pins[opin])
            # the output net is a BUF of the expansion root, so it is a distinct stem
            c.drive(y, "BUF", [v])
            c.sites[f"{inst}.{opin}"] = y
            c.cell_of[y] = (typ, inst)
    for lhs, rhs in assigns:
        c.drive(c.net(lhs), "BUF", [c.net(rhs)])
    for b, sname in outs_later:
        o = c.net(f"PO:{b}")
        c.drive(o, "BUF", [c.net(b)])
        c.pos.append(o)
        c.po_names.append(b)
        c.sites[sname] = o
    return c.finish()


# ---------------------------------------------------------------- Fault cut netlist
# a cell instance: `TYPE name ( .pin(net), ... );` (osu035 NAND2X1, sky130_fd_sc_hd__nand2_1)
CELL_RE = re.compile(r"^\s*(?!(?:module|input|output|inout|wire|reg|assign)\b)([A-Za-z]\w*)\s+(\\\S+|\w+)\s*\((.*?)\);",
                     re.S | re.M)
PIN_RE = re.compile(r"\.(\w+)\(\s*(\\\S+ (?:\[\d+\])?|[^\s()]+(?: \[\d+\])?)\s*\)")


def _norm(n):
    n = n.strip()
    if n.startswith("\\"):
        n = n[1:]
    return re.sub(r"\s+\[", "[", n).replace(" ", "")


def _blast(expr, widths):
    """'{ a, b }' / 'bus[2:1]' / 'bus' / 'x[3]' -> list of bit names MSB first."""
    expr = expr.strip()
    if expr.startswith("{"):
        out = []
        for part in _split_concat(expr[1:-1]):
            out += _blast(part, widths)
        return out
    m = re.match(r"^(\\\S+|[\w$]+)\s*(?:\[(\d+)(?::(\d+))?\])?$", expr)
    assert m, f"cannot parse net expression {expr!r}"
    base = _norm(m.group(1))
    if m.group(2) is None:
        w = widths.get(base, 1)
        return [base] if w == 1 else [f"{base}[{i}]" for i in range(w - 1, -1, -1)]
    hi = int(m.group(2))
    lo = int(m.group(3)) if m.group(3) is not None else hi
    return [f"{base}[{i}]" for i in range(hi, lo - 1, -1)]


def _split_concat(s):
    return [p for p in (x.strip() for x in s.split(",")) if p]


def parse_cut(path, lib_path, bypass=("pclk", "presetn"), consts=None):
    text = open(path).read()
    ports, widths = [], {}
    for m in re.finditer(r"^\s*(input|output)\s+(?:\[(\d+):(\d+)\]\s*)?(\\\S+ |\w+)\s*;", text, re.M):
        w = abs(int(m.group(2)) - int(m.group(3))) + 1 if m.group(2) else 1
        ports.append((_norm(m.group(4)), m.group(1), w))
    for m in re.finditer(r"^\s*(?:wire|input|output)\s+\[(\d+):(\d+)\]\s*(\\\S+ |\w+)\s*;", text, re.M):
        widths[_norm(m.group(3))] = abs(int(m.group(1)) - int(m.group(2))) + 1
    lib = parse_liberty_functions(lib_path)
    insts = []
    for m in CELL_RE.finditer(text):
        typ, name = m.group(1), _norm(m.group(2))
        if typ not in lib:
            continue
        pins = {p: _norm(n) for p, n in PIN_RE.findall(m.group(3))}
        insts.append((typ, name, pins))
    assigns = []
    for m in re.finditer(r"^\s*assign\s+(.+?)\s*=\s*(.+?)\s*;", text, re.M):
        lhs, rhs = _blast(m.group(1), widths), _blast(m.group(2), widths)
        assert len(lhs) == len(rhs), m.group(0)
        assigns += list(zip(lhs, rhs))
    c = build(lib, ports, insts, assigns, bypass=bypass, consts=consts)
    c.ports = ports                 # [(name, dir, width)] in declaration order
    c.source = path
    return c
