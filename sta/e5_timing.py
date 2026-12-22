"""E5: static timing (OpenSTA) for both libraries, and the SDF-annotated GLS period sweep.

    python sta/e5_timing.py sta            # OpenSTA: osu035 + sky130 tt/ss/ff -> build/e5/sta/
    python sta/e5_timing.py sweep          # osu035 SDF GLS at periods around the STA minimum

STA runs in the gls-opensta container through WSL (sta/run_sta.sh); the sweep runs natively
(Icarus, gls/run.py --sdf). Constraints are the testbench's: inputs driven and outputs sampled on
the falling edge (half-period I/O budget), see sta/run_sta.tcl.

Minimum period per path group, from the worst setup slack s at the analysed period P:
    pclk (reg2reg): P - s       in2reg / reg2out / reset (recovery): P - 2s, they get P/2
"""
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_WSL_ROOT = None
OUT = os.path.join(ROOT, "build", "e5", "sta")
P0 = 20.0             # analysis period (ns); every slack is converted to a minimum period
RUNS = {
    "osu035":    ("lib/osu035/osu035_stdcells.lib", "syn/apb_fifo_netlist.v"),
    "sky130_tt": ("lib/sky130/sky130_fd_sc_hd__tt_025C_1v80.lib", "syn/sky130/apb_fifo_netlist.v"),
    "sky130_ss": ("lib/sky130/sky130_fd_sc_hd__ss_100C_1v60.lib", "syn/sky130/apb_fifo_netlist.v"),
    "sky130_ff": ("lib/sky130/sky130_fd_sc_hd__ff_n40C_1v95.lib", "syn/sky130/apb_fifo_netlist.v"),
}
HALF = {"in2reg", "reg2out", "reset"}


def wsl_root():
    """Repo path inside WSL: $GLS_WSL_ROOT, else wslpath of the real (not junction) path."""
    global _WSL_ROOT
    if _WSL_ROOT is None:
        _WSL_ROOT = os.environ.get("GLS_WSL_ROOT") or subprocess.run(
            ["wsl", "-d", "Ubuntu", "-e", "wslpath", "-a", os.path.realpath(ROOT)],
            capture_output=True, text=True, check=True).stdout.strip()
    return _WSL_ROOT


def run_sta():
    os.makedirs(OUT, exist_ok=True)
    for tag, (lib, net) in RUNS.items():
        t = time.time()
        r = subprocess.run(["wsl", "-d", "Ubuntu", "-e", "bash", f"{wsl_root()}/sta/run_sta.sh",
                            wsl_root(), lib, net, str(P0), tag], capture_output=True, text=True)
        out = (r.stdout + r.stderr).replace("\0", "")
        open(os.path.join(OUT, f"{tag}_sta.log"), "w").write(out)
        print(f"{tag}: rc {r.returncode}, {time.time() - t:.0f} s")
        if r.returncode:
            print(out[-2000:])
            sys.exit(1)


def slacks(tag):
    """-> {(group, max|min): (slack, start, end)}"""
    res = {}
    for line in open(os.path.join(OUT, f"{tag}_slack.txt")):
        f = line.split()
        if len(f) >= 3 and f[2] != "none":
            res[(f[0], f[1])] = (float(f[2]), f[3] if len(f) > 3 else "", f[4] if len(f) > 4 else "")
    return res


def tmin(tag):
    """-> (overall minimum period, {group: (tmin, slack, start, end)}, hold {group: slack})"""
    s = slacks(tag)
    per, hold = {}, {}
    for (g, d), (sl, a, b) in s.items():
        if d == "max":
            per[g] = (P0 - 2 * sl if g in HALF else P0 - sl, sl, a, b)
        else:
            hold[g] = (sl, a, b)
    return max(v[0] for v in per.values()), per, hold


def sim(period, sdf, tag):
    cmd = [sys.executable, os.path.join(ROOT, "gls", "run.py"), "--mode", "gate", "--seed", "1",
           "--clk-ns", f"{period:g}", "--tag", tag]
    if sdf:
        cmd += ["--sdf", sdf]
    t = time.time()
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    lines = [l for l in r.stdout.splitlines() if l.startswith(("PASS", "FAIL"))]
    npass = sum(l.startswith("PASS") for l in lines)
    first = next((l for l in lines if l.startswith("FAIL")), "")
    # timing-check violations reported by the cell models, by type; the 1 ps clock pulses at
    # test boundaries (cocotb restarts the clock in every test) are counted apart
    viol, restart, sdf_err = {}, 0, 0
    log = os.path.join(ROOT, "build", "sim", tag, "sim_test_apb_fifo_s1.log")
    if os.path.exists(log):
        for l in open(log, errors="replace"):
            m = re.search(r"Timing violation: (\$\w+)", l)
            if m:
                w = re.search(r"width=([0-9.]+)", l)
                # a $width line counts only with a parsed width above the 1 ps restart pulse
                # (cocotb's log output can interleave with, and cut, the simulator's line)
                if m.group(1) == "$width" and (not w or float(w.group(1)) <= 0.0011):
                    restart += 1
                else:
                    viol[m.group(1)] = viol.get(m.group(1), 0) + 1
            sdf_err += "SDF ERROR" in l
    fails = {}
    for l in lines:
        m = re.match(r"FAIL\s+(\w+)\s+(\d+) checker error.*?first: (\w+):", l)
        if m:
            fails[m.group(1)] = (int(m.group(2)), m.group(3))
    return dict(period=period, sdf=bool(sdf), passed=npass, total=len(lines),
                first_fail=first[:300], fails=fails, violations=viol, restart_pulses=restart,
                sdf_errors=sdf_err, seconds=round(time.time() - t, 1), rc=r.returncode)


def sweep():
    t_osu, _, _ = tmin("osu035")
    sdf = os.path.join(OUT, "osu035.sdf")
    # periods relative to the STA minimum, plus the default 10 ns
    factors = [1.5, 1.2, 1.05, 1.0, 0.95, 0.9, 0.8, 0.7, 0.5, 0.4, 0.3]
    periods = sorted({round(t_osu * f, 2) for f in factors} | {10.0}, reverse=True)
    rows = []
    # zero-delay control at the shortest period: the same netlist without SDF must still pass
    plan = [(p, True) for p in periods] + [(min(periods), False)]
    for p, use_sdf in plan:
        r = sim(p, sdf if use_sdf else None, f"e5-sdf-{p:g}" if use_sdf else f"e5-zd-{p:g}")
        rows.append(r)
        print(f"P = {p:6.2f} ns  {'SDF ' if use_sdf else 'zero'}: {r['passed']}/{r['total']}"
              f"  fails {r['fails']}  violations {r['violations']}  sdf errors {r['sdf_errors']}",
              flush=True)
    json.dump(dict(tmin=t_osu, rows=rows), open(os.path.join(OUT, "sweep.json"), "w"), indent=1)


def main():
    os.chdir(ROOT)
    step = sys.argv[1] if len(sys.argv) > 1 else "all"
    if step in ("sta", "all"):
        run_sta()
        for tag in RUNS:
            t, per, hold = tmin(tag)
            print(f"{tag}: Tmin {t:.3f} ns  " + "  ".join(f"{g} {v[0]:.3f}" for g, v in per.items())
                  + "  | hold slack " + " ".join(f"{g} {v[0]:.3f}" for g, v in hold.items()))
    if step in ("sweep", "all"):
        sweep()


if __name__ == "__main__":
    main()
