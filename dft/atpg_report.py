"""Stage 8 analysis of Fault's stuck-at ATPG results, independent of Fault's own summary.

Why not just quote Fault: its coverage metadata computes `sa1Uncovered` by filtering on
the *sa0* covered set (Fault Sources/Fault/Simulation.swift, return of simulate()), so the
uncovered lists it writes are wrong for stuck-at-1. Here everything is recomputed from the
per-vector coverage lists in the test-vector JSON.

  * fault universe rebuilt from the cut netlist: every gate pin + every port bit, both
    polarities (checked against the count Fault prints);
  * coverage of the raw (uncompacted) and the compacted vector sets: compaction must not
    lose a single fault;
  * every undetected fault, labelled with what it can reach (nearest flop D inputs or
    primary outputs downstream, RTL names from dft/out/apb_fifo.chain.json) and what
    drives it (nearest flop Q / primary inputs upstream).

    python dft/atpg_report.py [tv.json] [raw_tv.json] [cut.v] [out.md]
"""
import collections
import json
import os
import re
import sys

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
OUT = os.path.join(ROOT, "dft", "out")
CELL_RE = re.compile(r"^\s*([A-Z]\w*)\s+(\\\S+|\w+)\s*\((.*?)\);", re.S | re.M)
PIN_RE = re.compile(r"\.(\w+)\(\s*(\\\S+ |[^\s()]+(?: \[\d+\])?)\s*\)")
OUT_PINS = {"Y", "Q"}
# Ports Fault bypasses (--clock pclk --reset presetn): held at a constant, not fault sites
BYPASS = {"pclk", "presetn"}


def norm(n):
    n = n.strip()
    return n[1:] if n.startswith("\\") else n


def parse_cut(path):
    text = open(path).read()
    ports = {}
    for m in re.finditer(r"^\s*(input|output)\s+(?:\[(\d+):(\d+)\]\s*)?(\\\S+ |\w+)\s*;", text, re.M):
        w = abs(int(m.group(2)) - int(m.group(3))) + 1 if m.group(2) else 1
        ports[norm(m.group(4))] = (m.group(1), w)
    gates = []
    for m in CELL_RE.finditer(text):
        typ, name = m.group(1), norm(m.group(2))
        pins = {p: norm(n).replace(" [", "[") for p, n in PIN_RE.findall(m.group(3))}
        gates.append((typ, name, pins))
    # `assign lhs = rhs;` connects nets (flop Q pseudo-inputs to named wires, D nets to
    # the `.d` pseudo-outputs, port bits); model each as a buffer for the graph walk
    for i, m in enumerate(re.finditer(r"^\s*assign\s+(\\\S+ |[\w\[\]]+)\s*=\s*(\\\S+ |[\w\[\]'.]+)\s*;", text, re.M)):
        gates.append(("ASSIGN", f"__assign{i}", {"A": norm(m.group(2)), "Y": norm(m.group(1))}))
    return ports, gates


def universe(ports, gates):
    sites = []
    for typ, name, pins in gates:
        if typ != "ASSIGN":
            sites += [f"{name}.{p}" for p in pins]
    for p, (_, w) in ports.items():
        if p in BYPASS:
            continue
        sites += [f"{p} [{i}]" for i in range(w)] if w > 1 else [p]
    return sites


def covered(tvj):
    s0, s1 = set(), set()
    for tv in tvj["coverageList"]:
        s0.update(tv["coverage"].get("sa0", []))
        s1.update(tv["coverage"].get("sa1", []))
    return s0, s1


def build_graph(ports, gates):
    drv, loads = {}, collections.defaultdict(list)
    for typ, name, pins in gates:
        for p, n in pins.items():
            if p in OUT_PINS:
                drv[n] = (typ, name)
            else:
                loads[n].append((typ, name, p))
    return drv, loads


def site_net(site, gates_by_name):
    if "." in site and not site.endswith(".d"):
        g, p = site.rsplit(".", 1)
        if g in gates_by_name:
            return gates_by_name[g][2].get(p)
    return site.replace(" [", "[")


def reach(net, drv, loads, gates_by_name, label, ports, fwd=True, limit=4):
    """Nearest sequential/port boundary from `net` (BFS), as RTL labels."""
    seen, frontier, hits = {net}, [net], []
    depth = 0
    while frontier and depth < 40 and len(hits) < limit:
        nxt = []
        for n in frontier:
            base = n.split("[")[0]
            if fwd:
                if n.endswith(".d") or (base in ports and ports[base][0] == "output" and n != net):
                    hits.append(label(n))
                    continue
                for typ, g, p in loads.get(n, []):
                    y = gates_by_name[g][2].get("Y")
                    if y and y not in seen:
                        seen.add(y)
                        nxt.append(y)
            else:
                if base in ports and ports[base][0] == "input" and n != net:
                    hits.append(label(n))
                    continue
                d = drv.get(n)
                if d is None:
                    continue
                for p, m in gates_by_name[d[1]][2].items():
                    if p not in OUT_PINS and m not in seen:
                        seen.add(m)
                        nxt.append(m)
        frontier, depth = nxt, depth + 1
    return sorted(set(hits))[:limit]


def main():
    tvp = sys.argv[1] if len(sys.argv) > 1 else os.path.join(OUT, "apb_fifo.tv.json")
    rawp = sys.argv[2] if len(sys.argv) > 2 else tvp.replace(".tv.json", ".raw_tv.json")
    cutp = sys.argv[3] if len(sys.argv) > 3 else os.path.join(OUT, "apb_fifo.cut.v")
    outp = sys.argv[4] if len(sys.argv) > 4 else os.path.join(ROOT, "build", "atpg_report.md")
    ports, gates = parse_cut(cutp)
    gates_by_name = {g[1]: g for g in gates}
    sites = universe(ports, gates)
    tvj, raw = json.load(open(tvp)), json.load(open(rawp))
    c0, c1 = covered(tvj)
    r0, r1 = covered(raw)
    U = set(sites)
    stray = (c0 | c1) - U
    n = len(U)
    cov = (len(c0 & U) + len(c1 & U)) / (2 * n)
    rcov = (len(r0 & U) + len(r1 & U)) / (2 * n)
    lost = (r0 - c0) | (r1 - c1)

    chain = json.load(open(os.path.join(OUT, "apb_fifo.chain.json")))["chain"]
    flab = {e["name"]: e["label"] for e in chain if e["kind"] == "dff"}

    def label(net):
        b = net[:-2] if net.endswith(".d") else net
        return flab.get(b, b) + ("(D)" if net.endswith(".d") else "")

    drv, loads = build_graph(ports, gates)
    # flop Q pseudo-inputs are ports of the cut netlist named like the flop: label them too
    und = [(s, 0) for s in sites if s not in c0] + [(s, 1) for s in sites if s not in c1]
    rows = []
    by_obs = collections.Counter()
    for s, v in und:
        net = site_net(s, gates_by_name)
        g = s.rsplit(".", 1)[0] if "." in s else None
        typ = gates_by_name[g][0] if g in gates_by_name else ("port" if s.split(" ")[0] in ports else "?")
        obs = reach(net, drv, loads, gates_by_name, label, ports, True)
        src = reach(net, drv, loads, gates_by_name, label, ports, False)
        rows.append((s, v, typ, net, obs, src))
        for o in obs or ["(none)"]:
            by_obs[re.sub(r"\[\d+\]", "[*]", o)] += 1

    L = ["# Stage 8: ATPG analysis (recomputed from the vector JSON)", "",
         f"- fault sites: **{n}** (gate pins + port bits of the cut netlist, clock/reset bypassed), {2*n} stuck-at faults",
         f"- raw vectors: {len(raw['coverageList'])}, coverage {rcov*100:.2f} %",
         f"- compacted vectors: {len(tvj['coverageList'])}, coverage **{cov*100:.2f} %** "
         f"(sa0 {len(c0 & U)}/{n}, sa1 {len(c1 & U)}/{n})",
         f"- faults lost by compaction: {len(lost)}" + (f" {sorted(lost)[:5]}" if lost else ""),
         f"- coverage entries not in the rebuilt universe: {len(stray)}" + (f" {sorted(stray)[:5]}" if stray else ""),
         f"- undetected faults: **{len(und)}**", "",
         "## Undetected faults by where they would be observed", "",
         "| Observation point (nearest flop D / PO downstream) | Undetected faults |", "|---|---|"]
    L += [f"| {k} | {v} |" for k, v in by_obs.most_common(25)]
    L += ["", "## All undetected faults", "",
          "| Site | SA | Cell | Net | Reaches (flop D / PO) | Driven from (flop Q / PI) |", "|---|---|---|---|---|---|"]
    L += [f"| `{s}` | {v} | {t} | `{net}` | {', '.join(o)} | {', '.join(sr)} |" for s, v, t, net, o, sr in rows]
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    open(outp, "w").write("\n".join(L) + "\n")
    print("\n".join(L[:12]))
    print(f"... full table in {outp}")


if __name__ == "__main__":
    main()
