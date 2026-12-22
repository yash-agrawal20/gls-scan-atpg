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
}


def build(mode, defines=(), waves=False, sources=None, tag=None):
    srcs = sources or SOURCES[mode]
    for s in srcs:
        if not Path(s).exists():
            raise FileNotFoundError(f"{mode}: missing source {s}")
    name = tag or "-".join([mode, *defines]) + ("-waves" if waves else "")
    bdir = ROOT / "build" / "sim" / name
    runner = get_runner("icarus")
    runner.build(sources=srcs, hdl_toplevel=TOP, build_dir=bdir, always=True,
                 defines={d: 1 for d in defines}, timescale=("1ns", "1ps"), waves=waves)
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
    a = ap.parse_args()
    srcs, knobs = None, {}
    if a.netlist:
        assert a.mode in ("gate", "scan"), "--netlist needs --mode gate or scan"
        srcs = [Path(a.netlist).resolve(), LIB / "osu035_stdcells.v"]
        if a.mode == "scan":
            knobs["SCAN_DIR"] = str(Path(a.netlist).resolve().parent)
    runner, bdir = build(a.mode, a.define, a.waves, sources=srcs, tag=a.tag)
    # test knobs the simulator process must see (it does not inherit this environment)
    knobs.update({k: v for k, v in os.environ.items() if k.startswith("SCAN_") or k == "RANDOM_TXNS"})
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
