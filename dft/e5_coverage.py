"""E5: stuck-at and LOC-hold transition coverage of the same RTL in two libraries.

  python dft/e5_coverage.py        (after syn/synth.ys and syn/synth_sky130.ys)

Same engines and settings as E3 (atpg/cutnl.py full-scan cut, E1 PODEM flow, E2 LOC flow with
held primary inputs, pin fault model, backtrack limit 2000). Writes build/e5/coverage.json.
"""
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from atpg import cutnl            # noqa: E402
from dft import e3                # noqa: E402

LIBS = {
    "osu035": ("syn/apb_fifo_netlist.v", "lib/osu035/osu035_stdcells.lib"),
    "sky130": ("syn/sky130/apb_fifo_netlist.v", "lib/sky130/sky130_fd_sc_hd__tt_025C_1v80.lib"),
}


def one(name):
    net, lib = LIBS[name]
    t = time.time()
    c = cutnl.parse_yosys(net, lib)
    st = c.stats()
    sa, td = e3._coverage(c, 1, 2000)
    cells = {}
    for typ, _, _ in c.flops:
        cells[typ] = cells.get(typ, 0) + 1
    out = dict(sites=st["sites"], depth=st["depth"], flops=len(c.flops), flop_types=cells,
               seconds=round(time.time() - t, 1))
    for k, r in (("sa", sa), ("tdf", td)):
        und = sorted(set(r["faults"]) - set(r["detected"]))
        out[k] = dict(faults=len(r["faults"]), detected=len(r["detected"]),
                      untestable=len(r["untestable"]), vectors=r["vectors"],
                      aborted=sorted(set(und) - set(r["untestable"])),
                      untestable_list=r["untestable"] if len(r["untestable"]) <= 50 else None)
    return name, out


def main():
    os.chdir(ROOT)
    os.makedirs("build/e5", exist_ok=True)
    res = {}
    with ProcessPoolExecutor(max_workers=2) as ex:
        for name, out in ex.map(one, LIBS):
            res[name] = out
            print(name, json.dumps(out), flush=True)
    json.dump(res, open("build/e5/coverage.json", "w"), indent=1)


if __name__ == "__main__":
    main()
