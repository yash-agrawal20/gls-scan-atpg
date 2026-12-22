"""Run the SymbiYosys tasks of formal/apb_fifo.sby and print one line per task.

    python formal/run_all.py                 # bmc cover prove bmc_abort prove_abort
    python formal/run_all.py pdr             # any subset (pdr takes ~3 min)
"""
import os
import re
import subprocess
import sys
import time

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
TASKS = sys.argv[1:] or ["bmc", "cover", "prove", "bmc_abort", "prove_abort"]

ok = True
for t in TASKS:
    t0 = time.time()
    p = subprocess.run(["sby", "-f", "-d", f"build/formal/{t}", "formal/apb_fifo.sby", t],
                       cwd=ROOT, capture_output=True, text=True)
    out = p.stdout + p.stderr
    m = re.search(r"DONE \((\w+), rc=(\d+)\)", out)
    status = m.group(1) if m else "ERROR"
    ok &= status == "PASS"
    extra = ""
    if t == "cover":
        # sby lists a few traces and summarises the rest as "and N further traces";
        # in cover mode any unreached cover makes the task FAIL
        n = len(re.findall(r"reached cover statement", out))
        m2 = re.search(r"and (\d+) further traces", out)
        extra = f" ({n + (int(m2.group(1)) if m2 else 0)} covers reached)"
    print(f"{t:12} {status}{extra}  {time.time() - t0:.0f} s", flush=True)
sys.exit(0 if ok else 1)
