"""Build and run the cocotb regression on RTL, gate or scan netlist (Icarus).

    python gls/run.py --mode rtl  [--test test_05_random_traffic] [--seed 7] [--waves]
    python gls/run.py --mode gate
    python gls/run.py --mode scan
    python gls/run.py --mode rtl --define XPROP_NO_SCRATCH_RST --module test_xprop

Run from the repo junction after `. .\\scripts\\env.ps1` (see docs/env.md).
"""
import argparse
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from cocotb_tools.runner import get_runner

# abspath (never resolve()): keep the apostrophe-free junction path, see docs/env.md
ROOT = Path(os.environ.get("GLS_ROOT") or os.path.abspath(Path(__file__).parent / ".."))
TB = ROOT / "tb"
LIB = ROOT / "lib" / "osu035"
TOP = "apb_fifo"

SOURCES = {
    "rtl":  [ROOT / "rtl" / "apb_fifo.v"],
    "gate": [ROOT / "syn" / "apb_fifo_netlist.v", LIB / "osu035_stdcells.v"],
    "scan": [ROOT / "dft" / "out" / "apb_fifo.chained.v", LIB / "osu035_stdcells.v"],
    # E5: sky130_fd_sc_hd netlist with the SkyWater functional models (zero delay apart
    # from the models' unit delay on flop outputs); lib/sky130 from scripts/fetch_sky130.sh
    "sky130": [ROOT / "syn" / "sky130" / "apb_fifo_netlist.v", ROOT / "lib" / "sky130" / "primitives.v",
               ROOT / "lib" / "sky130" / "sky130_fd_sc_hd.v"],
}
# defines with values that a mode's cell models need
MODE_DEFINES = {"sky130": {"FUNCTIONAL": 1, "UNIT_DELAY": "#1"}}


def prepare_sdf(bdir, sdf):
    """E5: adapt OpenSTA's SDF to Icarus. -> path of the copy in bdir.
      * OpenSTA writes (min::max) triples; Icarus annotates the typ field, which is empty
        ("Chosen value not defined"). typ := max, i.e. the setup (slow) delays.
      * INTERCONNECT entries: Icarus cannot resolve port-to-port nets ("Could not find
        intermodpath"); without layout they are all 0 (checked here), so they are dropped.
      * negative timing-check limits are clamped to 0 (see clamp_negative_checks)."""
    import re
    text = Path(sdf).read_text()
    inter = re.findall(r"^\s*\(INTERCONNECT .*\)\s*$", text, re.M)
    nonzero = [l for l in inter if re.search(r"\(([0-9.]+)::([0-9.]+)\)", l)
               and any(float(v) for v in re.findall(r"[0-9]+\.[0-9]+", l))]
    assert not nonzero, f"non-zero INTERCONNECT delays: {nonzero[:2]}"
    text = re.sub(r"^\s*\(INTERCONNECT .*\)\s*\n", "", text, flags=re.M)
    # the top-level cell held only the INTERCONNECTs; an empty ABSOLUTE block is a syntax error
    text = re.sub(r'\(CELL\s*\(CELLTYPE "apb_fifo"\)\s*\(INSTANCE\)\s*\(DELAY\s*\(ABSOLUTE\s*\)\s*\)\s*\)\s*',
                  "", text)
    # TIMINGCHECK entries carry COND/edge qualifiers that Icarus cannot match to the models'
    # `$setup(... &&& cond)` checks ("Unable to match SETUP D -> CLK"). The models' own specparams
    # (the same library limits) stay in force, so the checks are still made; drop the blocks.
    text, nchk = re.subn(r"\s*\(TIMINGCHECK(?:\s*\((?:[^()]|\([^()]*(?:\([^()]*\))*[^()]*\))*\))*\s*\)", "", text)
    text = re.sub(r"(-?[0-9.]+)::(-?[0-9.]+)", r"\1:\2:\2", text)
    text = re.sub(r"\(-[0-9.]+:-?[0-9.]+:-?[0-9.]+\)", "(0:0:0)", text)
    p = bdir / "annotate.sdf"
    p.write_text(text)
    print(f"sdf: {len(inter)} zero INTERCONNECT entries and {nchk} TIMINGCHECK blocks dropped, "
          f"typ := max -> {p.name}")
    return p


def sdf_wrapper(bdir, sdf):
    """E5: a second root module that back-annotates `sdf` onto the netlist instance."""
    bdir.mkdir(parents=True, exist_ok=True)
    p = bdir / "sdf_annotate.v"
    s = os.path.abspath(prepare_sdf(bdir, sdf)).replace("\\", "/")
    p.write_text("module sdf_annotate;\n"
                 f'  initial $sdf_annotate("{s}", {TOP});\n'
                 "endmodule\n")
    return p


def clamp_negative_checks(bdir, cells):
    """E5: Icarus (-gspecify) rejects negative timing-check limits ("$hold limit must be a finite
    nonnegative constant"); osu035 has negative hold (-0.094 ns) and recovery limits. Write a copy
    of the cell models with those clamped to 0, the usual treatment in simulators without
    negative-timing-check support. Delays are untouched; Icarus does not enforce the checks."""
    import re
    bdir.mkdir(parents=True, exist_ok=True)
    text = Path(cells).read_text()
    out, n = re.subn(r"(t(?:hold|rec|rem|setup)\w*\$\w+\$\w+\s*=\s*)-[0-9.]+:-[0-9.]+:-[0-9.]+",
                     r"\g<1>0:0:0", text)
    p = bdir / "osu035_stdcells_sdf.v"
    p.write_text(out)
    print(f"sdf: clamped {n} negative timing-check limits -> {p.name}")
    return p


def build(mode, defines=(), waves=False, sources=None, tag=None, sdf=None):
    srcs = list(sources or SOURCES[mode])
    for s in srcs:
        if not Path(s).exists():
            raise FileNotFoundError(f"{mode}: missing source {s}")
    name = tag or "-".join([mode, *defines]) + ("-waves" if waves else "")
    bdir = ROOT / "build" / "sim" / name
    runner = get_runner("icarus")
    args = []
    if sdf:    # specify-block delays on, and the annotation module as an extra root
        srcs = [clamp_negative_checks(bdir, x) if Path(x).name == "osu035_stdcells.v" else x
                for x in srcs]
        srcs.append(sdf_wrapper(bdir, sdf))
        args = ["-gspecify", "-s", "sdf_annotate"]
    runner.build(sources=srcs, hdl_toplevel=TOP, build_dir=bdir, always=True,
                 defines={**MODE_DEFINES.get(mode, {}), **{d: 1 for d in defines}},
                 timescale=("1ns", "1ps"), waves=waves, build_args=args)
    return runner, bdir


def run(runner, bdir, mode, seed=None, testcase=None, module="test_apb_fifo",
        waves=False, cov_dir=None, extra_env=None):
    env = {"SIM_MODE": mode}
    if cov_dir:
        env["COV_DIR"] = str(cov_dir)
    env.update(extra_env or {})
    tag = f"{module}_s{seed}" if seed is not None else module
    xml = bdir / f"results_{tag}.xml"
    runner.test(test_module=module, hdl_toplevel=TOP, test_dir=TB, build_dir=bdir,
                testcase=testcase, seed=seed, waves=waves, extra_env=env,
                results_xml=str(xml), log_file=str(bdir / f"sim_{tag}.log"))
    return parse_results(xml)


def parse_results(xml):
    """-> list of (testname, passed, message)"""
    out = []
    for tc in ET.parse(xml).getroot().iter("testcase"):
        fail = tc.find("failure")
        if fail is None:
            fail = tc.find("error")
        out.append((tc.get("name"), fail is None, "" if fail is None else (fail.get("message") or "")))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=SOURCES, default="rtl")
    ap.add_argument("--test", action="append", help="testcase name (repeatable)")
    ap.add_argument("--module", default="test_apb_fifo")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--define", action="append", default=[])
    ap.add_argument("--waves", action="store_true")
    ap.add_argument("--cov-dir")
    ap.add_argument("--tv", help="scan tests: test-vector JSON to replay (sets SCAN_TV_JSON)")
    ap.add_argument("--tdf", help="scan tests: E2 transition-vector JSON (sets SCAN_TDF_JSON)")
    ap.add_argument("--netlist", help="gate/scan: simulate this netlist instead of the default "
                    "(e.g. an E3 variant); scan mode also reads <dir>/chain.json (SCAN_DIR)")
    ap.add_argument("--tag", help="build directory name under build/sim")
    ap.add_argument("--sdf", help="gate mode: back-annotate this SDF (E5 timing GLS)")
    ap.add_argument("--clk-ns", type=float, help="clock period in ns (default 10)")
    a = ap.parse_args()
    srcs, knobs = None, {}
    if a.netlist:
        assert a.mode in ("gate", "scan"), "--netlist needs --mode gate or scan"
        srcs = [Path(a.netlist).resolve(), LIB / "osu035_stdcells.v"]
        if a.mode == "scan":
            knobs["SCAN_DIR"] = str(Path(a.netlist).resolve().parent)
    if a.sdf:
        assert a.mode == "gate", "--sdf needs --mode gate"
    runner, bdir = build(a.mode, a.define, a.waves, sources=srcs, tag=a.tag, sdf=a.sdf)
    # test knobs the simulator process must see (it does not inherit this environment)
    knobs.update({k: v for k, v in os.environ.items() if k.startswith(("SCAN_", "TIMING_")) or k == "RANDOM_TXNS"})
    if a.clk_ns:
        knobs["CLK_NS"] = str(a.clk_ns)
    if a.tv:
        knobs["SCAN_TV_JSON"] = os.path.abspath(a.tv)
    if a.tdf:
        knobs["SCAN_TDF_JSON"] = os.path.abspath(a.tdf)
    res = run(runner, bdir, a.mode, a.seed, a.test, a.module, a.waves, a.cov_dir, knobs)
    for name, ok, msg in res:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {msg[:200]}")
    print(f"{sum(ok for _, ok, _ in res)}/{len(res)} passed ({a.mode})")
    sys.exit(0 if res and all(ok for _, ok, _ in res) else 1)


if __name__ == "__main__":
    main()
