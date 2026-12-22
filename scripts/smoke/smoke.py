"""Stage 1 smoke: synthesize counter.v to osu035 with Yosys, then run the same cocotb test
on the RTL and on the netlist with Icarus, through the cocotb Python runner (no Makefile).

Run from the repo root after `. .\\scripts\\env.ps1`:   python scripts/smoke/smoke.py
"""
import os
import subprocess
import sys
from pathlib import Path

from cocotb_tools.runner import get_runner

# abspath, not resolve(): resolve() follows the junction back to the apostrophe path.
ROOT = Path(os.environ.get("GLS_ROOT") or os.path.abspath(Path(__file__).parent / ".." / ".."))
HERE = ROOT / "scripts" / "smoke"
LIB = ROOT / "lib" / "osu035"
BUILD = ROOT / "build" / "smoke"


def rel(p: Path) -> str:
    """Repo-relative POSIX path (tools run with cwd=ROOT, the apostrophe-free junction)."""
    return Path(os.path.abspath(p)).relative_to(ROOT).as_posix()


def synth() -> Path:
    BUILD.mkdir(parents=True, exist_ok=True)
    net = BUILD / "counter_netlist.v"
    lib = rel(LIB / "osu035_stdcells.lib")
    script = "; ".join([
        f"read_verilog {rel(HERE / 'counter.v')}",
        "synth -top counter -flatten",
        f"dfflibmap -liberty {lib}",
        f"abc -liberty {lib}",
        "opt_clean -purge",
        f"stat -liberty {lib}",
        f"write_verilog -noattr {rel(net)}",
    ])
    log = BUILD / "synth.log"
    with open(log, "w") as f:
        subprocess.run(["yosys", "-p", script], check=True, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT)
    cells = [l.strip() for l in log.read_text().splitlines() if "cells" in l.lower() and l.strip()[:1].isdigit()]
    print("synth ok:", net.name, cells[-1] if cells else "")
    return net


def run(mode: str, sources):
    runner = get_runner("icarus")
    bdir = BUILD / mode
    runner.build(sources=sources, hdl_toplevel="counter", build_dir=bdir,
                 timescale=("1ns", "1ps"), always=True)
    results = runner.test(test_module="test_counter", hdl_toplevel="counter",
                          test_dir=HERE, build_dir=bdir, seed=1,
                          results_xml=str(bdir / "results.xml"))
    print(f"{mode}: results in {results}")


if __name__ == "__main__":
    net = synth()
    run("rtl", [HERE / "counter.v"])
    run("gate", [net, LIB / "osu035_stdcells.v"])
    sys.exit(0)
