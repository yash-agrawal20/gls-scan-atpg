"""Mutation check of the FORMAL property set: the same RTL mutants as gls/mutants.py,
each run through `sby bmc` (depth 30). A mutant is killed when an assertion fails.
Survivors show which behaviour the properties do not constrain (expected for some:
the property set is not a complete specification).

    python formal/mutants.py            -> docs/mutation_formal.md
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("GLS_ROOT") or os.path.abspath(Path(__file__).parent / ".."))
sys.path.insert(0, str(ROOT / "gls"))
from mutants import MUTANTS  # noqa: E402

WORK = ROOT / "build" / "formal_mut"


def run_one(mid, old, new, task="bmc"):
    d = WORK / f"{mid}_{task}"
    shutil.rmtree(d, ignore_errors=True)
    (d / "rtl").mkdir(parents=True)
    (d / "sva").mkdir()
    src = (ROOT / "rtl" / "apb_fifo.v").read_text()
    if src.count(old) != 1:
        return "PATTERN?", ""
    (d / "rtl" / "apb_fifo.v").write_text(src.replace(old, new))
    shutil.copy(ROOT / "sva" / "apb_fifo_props.svh", d / "sva")
    sby = (ROOT / "formal" / "apb_fifo.sby").read_text()
    (d / "apb_fifo.sby").write_text(sby)
    p = subprocess.run(["sby", "-f", "apb_fifo.sby", task], cwd=d, capture_output=True, text=True)
    out = p.stdout + p.stderr
    m = re.search(r"failed assertion .* at apb_fifo_props\.svh:(\d+)", out)
    if "DONE (FAIL" in out:
        line = int(m.group(1)) if m else None
        name = ""
        if line:
            lines = (ROOT / "sva" / "apb_fifo_props.svh").read_text().splitlines()
            name = f"line {line}"
            for txt in lines[line - 1:line + 4]:     # name tag sits on the assertion's last line
                k = re.search(r"//\s*([A-Z][A-Z0-9_]+)\s*$", txt)
                if k:
                    name = k.group(1)
                    break
        return "KILLED", name
    if "DONE (PASS" in out:
        return "SURVIVED", ""
    return "ERROR", out[-300:]


def main():
    rows = []
    for mid, desc, old, new in MUTANTS:
        env = "strict"
        status, prop = run_one(mid, old, new, "bmc")
        if status == "SURVIVED":            # try the abort-tolerant environment
            status, prop = run_one(mid, old, new, "bmc_abort")
            env = "abort"
        rows.append((mid, desc, status, prop, env))
        print(f"{mid} {status:8} {env:6} {prop:28} {desc}", flush=True)
    k = sum(r[2] == "KILLED" for r in rows)
    md = ["# Mutation check of the formal property set", "",
          "Same mutants as the simulation check (`gls/mutants.py`), each through `sby bmc` depth 30 with",
          "the strict APB master environment; survivors are retried with the abort-tolerant",
          "environment (`bmc_abort`, master may drop PSEL after SETUP).",
          f"**{k}/{len(rows)} killed by the properties alone.**", "",
          "| ID | Injected bug | Result | Environment | First failing property |", "|---|---|---|---|---|"]
    md += [f"| {m} | {d} | {s} | {e} | {p} |" for m, d, s, p, e in rows]
    (ROOT / "docs" / "mutation_formal.md").write_text("\n".join(md) + "\n")
    print(f"{k}/{len(rows)} killed")


if __name__ == "__main__":
    main()
