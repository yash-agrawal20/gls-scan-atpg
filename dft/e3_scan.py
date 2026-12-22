"""E3: scan-chain vectors for a test-mode variant, for the Icarus replay (tb/test_scan.py).

  python dft/e3_scan.py [variant]          (default: launch)

Needs build/e3/<variant>/{netlist.v, chain.json}: run dft/e3.py, then Fault's cut + chain in WSL
(NETLIST=build/e3/<v>/netlist.v OUTDIR=build/e3/<v> dft/run_fault.sh <repo> cut chain), then
dft/chain_map.py build/e3/<v>/apb_fifo.chained.v build/e3/<v>/chain.json.

For test_mode = 1 and 0 it regenerates the stuck-at (E1 flow) and LOC-hold transition (E2 flow)
pattern sets on the full-scan cut and writes them in chain order, with the test_mode input
boundary cell loaded with that value (the scan wrapper holds it through capture):
  build/e3/<v>/{sa,loc}_tm{1,0}.json   {scheme: SA|LOC, chain_length, vectors:[{load, expect}],
                                         inject:[{vector, cell, v}]}
`inject` lists output-pin faults (`<cell>.Y`) with the first vector that detects them; the
replay forces Y to v (stuck-at value, or the initial value of a transition) and must see a
mismatch.
"""
import collections
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from atpg import cutnl, faultsim as F, podem, run_e1, tdf as T, unroll as U   # noqa: E402

LIB = "lib/osu035/osu035_stdcells.lib"


def chain_vectors(c, chain, final, good, f2=None, pos=None, consts=None):
    """Patterns over c.pis -> chain-order load/expect lists."""
    pin = {nm: c.pis[i] for i, nm in enumerate(c.pi_names)}
    widths = collections.Counter(e["name"] for e in chain if e["kind"] == "input")
    owidth = collections.Counter(e["name"] for e in chain if e["kind"] == "output")
    f2 = f2 or (lambda n: n)
    vecs = []
    for p, pat in enumerate(final):
        load, exp = [], []
        for e in chain:
            if e["kind"] == "input":
                nm = e["name"] if widths[e["name"]] == 1 else f"{e['name']}[{e['bit']}]"
                if nm in consts:                      # test_mode: held constant
                    load.append(consts[nm])
                    exp.append(consts[nm])
                    continue
                load.append(pat[c.pis.index(pin[nm])])
                exp.append((good[f2(pin[nm])] >> p) & 1)
            elif e["kind"] == "dff":
                load.append(pat[c.pis.index(pin[e["name"]])])
                exp.append((good[pos[e["name"] + ".d"]] >> p) & 1)
            else:
                nm = e["name"] if owidth[e["name"]] == 1 else f"{e['name']}[{e['bit']}]"
                load.append(0)
                exp.append((good[pos[nm]] >> p) & 1)
        vecs.append({"load": load, "expect": exp, "sin_launch": 0})
    return vecs


def inject_list(det, vidx):
    out = []
    for f, m in sorted(det.items()):
        if m and f[0].endswith(".Y"):
            out.append({"vector": (m & -m).bit_length() - 1, "cell": f[0][:-2], "v": vidx(f)})
    return out


def main():
    v = sys.argv[1] if len(sys.argv) > 1 else "launch"
    d = os.path.join("build", "e3", v)
    chain = json.load(open(os.path.join(d, "chain.json")))["chain"]
    for tm in (1, 0):
        consts = {"test_mode": tm}
        c = cutnl.parse_yosys(os.path.join(d, "netlist.v"), LIB, consts=consts)
        # stuck-at
        pod = podem.Podem(c)
        faults = F.fault_list(c, "pin")
        fl = run_e1.run_flow(c, pod, faults, 1, 2000)
        final = fl["final"]
        good = F.simulate(c, T.words(final, len(c.pis)), len(final))
        pos = {nm: c.pos[i] for i, nm in enumerate(c.po_names)}
        _, det = F.fault_simulate(c, final, faults)
        js = {"scheme": "SA", "chain_length": len(chain),
              "vectors": chain_vectors(c, chain, final, good, pos=pos, consts=consts),
              "inject": inject_list(det, lambda f: f[2])}
        json.dump(js, open(os.path.join(d, f"sa_tm{tm}.json"), "w"))
        cov = sum(1 for m in det.values() if m)
        print(f"[{v} tm={tm}] SA: {len(final)} vectors, {cov}/{len(faults)} detected, "
              f"{len(js['inject'])} injectable", flush=True)
        # LOC-hold transition
        c2 = U.unroll(c, scheme="LOC", hold=True)
        tf = U.tdf_list(c2)
        r = T.run_flow(c2, tf, seed=1, limit=2000)
        final = r["final"]
        good = F.simulate(c2, T.words(final, len(c2.pis)), len(final))
        pos2 = {nm: c2.pos[i] for i, nm in enumerate(c2.po_names)}
        _, det = T.simulate(c2, final, tf)
        js = {"scheme": "LOC", "chain_length": len(chain),
              "vectors": chain_vectors(c, chain, final, good, f2=lambda n: c2.f2[n], pos=pos2,
                                       consts=consts),
              "inject": inject_list(det, lambda f: f[3])}
        json.dump(js, open(os.path.join(d, f"loc_tm{tm}.json"), "w"))
        cov = sum(1 for m in det.values() if m)
        print(f"[{v} tm={tm}] LOC: {len(final)} vectors, {cov}/{len(tf)} detected, "
              f"{len(js['inject'])} injectable", flush=True)


if __name__ == "__main__":
    main()
