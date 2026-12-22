"""Run the SymbiYosys tasks of formal/apb_fifo.sby and print one line per task.

    python formal/run_all.py                 # bmc cover prove bmc_abort prove_abort
    python formal/run_all.py pdr             # any subset (pdr takes ~3 min)
    python formal/run_all.py xsafe_pdr xsafe_bug_out xsafe_bug_scr   # E4 X-safety (xsafe.sby)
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
    # xsafe_<task>: formal/xsafe.sby (E4 X-safety); its bug_* tasks are negative controls
    sbyf, task = ("formal/xsafe.sby", t[6:]) if t.startswith("xsafe_") else ("formal/apb_fifo.sby", t)
    p = subprocess.run(["sby", "-f", "-d", f"build/formal/{t}", sbyf, task],
                       cwd=ROOT, capture_output=True, text=True)
    out = p.stdout + p.stderr
    m = re.search(r"DONE \((\w+), rc=(\d+)\)", out)
    status = m.group(1) if m else "ERROR"
    want = "FAIL" if task.startswith("bug_") else "PASS"
    ok &= status == want
    if want == "FAIL":
        m2 = re.search(r"failed assertion .*? at (\S+) step (\d+)", out)
        status += f" (expected: counterexample at step {m2.group(2)}, {m2.group(1)})" if m2 else " (expected)"
    extra = ""
    if t == "cover":
        # sby lists a few traces and summarises the rest as "and N further traces";
        # in cover mode any unreached cover makes the task FAIL
        n = len(re.findall(r"reached cover statement", out))
        m2 = re.search(r"and (\d+) further traces", out)
        extra = f" ({n + (int(m2.group(1)) if m2 else 0)} covers reached)"
    print(f"{t:12} {status}{extra}  {time.time() - t0:.0f} s", flush=True)
sys.exit(0 if ok else 1)
