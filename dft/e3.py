"""E3 driver: synthesize design variants, run the DRC, and measure the test-mode fixes.

  python dft/e3.py            (from the repo root, after `. .\\scripts\\env.ps1`)

Variants come from `ifdef`s in rtl/apb_fifo.v:
  * seeded DFT violations (DRC_BUG_*, XPROP_*): each must trip exactly its own rule, and the
    unmodified design must be clean (the checker's false-positive / false-negative test);
  * test-mode fixes (DFT_TM + DFT_OBS_RDATA / DFT_LAUNCH_*): for each, area, LEC of
    functional mode against the baseline RTL, stuck-at coverage (E1 engine) and LOC-hold
    transition coverage (E2 engine), all on the full-scan cut with test_mode = 1.

Writes docs/e3_dft_results.md and build/e3/<variant>/.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from atpg import cutnl, faultsim as F, podem, run_e1, tdf as T, unroll as U   # noqa: E402
from dft import drc                                                               # noqa: E402

LIB = "lib/osu035/osu035_stdcells.lib"
BUILD = os.path.join("build", "e3")

# name: (defines, expected DRC rules (set), kind)
BUGS = {
    "base":           ([], set()),
    "bug_gated_clk":  (["DRC_BUG_GATED_CLK"], {"CLK"}),
    "bug_logic_rst":  (["DRC_BUG_LOGIC_RESET"], {"RST"}),
    "bug_latch":      (["DRC_BUG_LATCH"], {"SEQ"}),
    "bug_comb_loop":  (["DRC_BUG_COMB_LOOP"], {"LOOP"}),
    "bug_xprop_out":  (["XPROP_UNGATED_OUT_DATA"], {"XSAFE"}),
    "bug_xprop_scr":  (["XPROP_NO_SCRATCH_RST"], {"XSAFE"}),
}
TM = ["DFT_TM"]
FIXES = {
    "base":          [],
    "obs":           TM + ["DFT_OBS_RDATA"],
    "ctrl":          TM + ["DFT_LAUNCH_CTRL"],
    "ctrl_addr":     TM + ["DFT_LAUNCH_CTRL", "DFT_LAUNCH_ADDR"],
    "launch":        TM + ["DFT_LAUNCH_CTRL", "DFT_LAUNCH_ADDR", "DFT_LAUNCH_DATA"],
    "full":          TM + ["DFT_OBS_RDATA", "DFT_LAUNCH_CTRL", "DFT_LAUNCH_ADDR", "DFT_LAUNCH_DATA"],
}


def synth(name, defines, yosys="yosys"):
    d = os.path.join(BUILD, name).replace("\\", "/")
    os.makedirs(d, exist_ok=True)
    src = open("syn/synth.ys").read()
    dflags = " ".join(f"-D{x}" for x in defines)
    src = src.replace("read_verilog rtl/apb_fifo.v", f"read_verilog {dflags} rtl/apb_fifo.v")
    src = src.replace("syn/reports/", f"{d}/").replace("syn/apb_fifo_netlist", f"{d}/netlist")
    # `check -assert` would stop at a combinational loop; the DRC is what must find it
    src = src.replace("check -assert", "check")
    ys = os.path.join(d, "synth.ys")
    open(ys, "w").write(src)
    r = subprocess.run([yosys, "-q", "-l", f"{d}/synth.log", "-s", ys], capture_output=True, text=True)
    assert r.returncode == 0, f"{name}: yosys failed\n{r.stdout[-2000:]}{r.stderr[-2000:]}"
    stat = open(f"{d}/stat.txt").read()
    area = float(re.search(r"Chip area for (?:module|top module) '\S+': ([\d.]+)", stat).group(1))
    cells = int(re.search(r"^\s*(\d+)\s+[\d.]+\s+cells", stat, re.M).group(1))
    flops = sum(int(m.group(1)) for m in re.finditer(r"^\s*(\d+)\s+[\d.]*\s*(?:DFFSR|DFFPOSX1|DFFNEGX1)\s*$",
                                                     stat, re.M))
    if not flops:   # older stat layout: "  DFFSR   97"
        flops = sum(int(m.group(1)) for m in re.finditer(r"(?:DFFSR|DFFPOSX1|DFFNEGX1)\s+(\d+)", stat))
    check = open(f"{d}/check.txt").read()
    return dict(dir=d, area=area, cells=cells, flops=flops,
                yosys_check_warnings=len(re.findall(r"^Warning", check, re.M)))


def lec(name, defines, yosys="yosys"):
    """Functional mode of the variant netlist (test_mode tied 0) vs the baseline RTL."""
    d = os.path.join(BUILD, name).replace("\\", "/")
    src = open("lec/equiv.ys").read()
    # tie test_mode low, then fold the constant (no -purge: equiv_make matches by wire name)
    tie = ("delete -port apb_fifo/test_mode\nconnect -set test_mode 1'b0\nopt_expr\nopt_clean\n"
           if "DFT_TM" in defines else "")
    src = src.replace("read_verilog syn/apb_fifo_netlist.v\nhierarchy -top apb_fifo\nflatten\n",
                      f"read_verilog {d}/netlist.v\nhierarchy -top apb_fifo\nflatten\n{tie}")
    src = src.replace("lec/reports/", f"{d}/lec_")
    assert f"{d}/netlist.v" in src
    ys = os.path.join(d, "lec.ys")
    open(ys, "w").write(src)
    r = subprocess.run([yosys, "-q", "-l", f"{d}/lec.log", "-s", ys], capture_output=True, text=True)
    st = open(f"{d}/lec_equiv_status.txt").read() if os.path.exists(f"{d}/lec_equiv_status.txt") else ""
    m = re.search(r"Found (\d+) \$equiv cells.*?\n.*?Of those cells (\d+) are proven and (\d+) are unproven",
                  st, re.S)
    if not m:
        m2 = re.search(r"Found (\d+) \$equiv cells", st)
        return dict(ok=r.returncode == 0, equiv=int(m2.group(1)) if m2 else None,
                    proven=int(m2.group(1)) if m2 and r.returncode == 0 else None, unproven=0)
    return dict(ok=r.returncode == 0, equiv=int(m.group(1)), proven=int(m.group(2)),
                unproven=int(m.group(3)))


def _coverage(c, seed, limit):
    """-> (stuck-at dict, TDF dict) with detected/untestable fault-name sets."""
    t0 = time.time()
    pod = podem.Podem(c)
    faults = F.fault_list(c, "pin")
    fl = run_e1.run_flow(c, pod, faults, seed, limit)
    det = run_e1.detected_set(c, fl["final"], "pin")
    sa = dict(faults=sorted(f"{f[0]}|{f[2]}" for f in faults),
              detected=sorted(f"{f[0]}|{f[2]}" for f in det),
              untestable=sorted(f"{f[0]}|{f[2]}" for f, v in fl["verdict"].items()
                                if v[0] == "redundant" and f not in det),
              vectors=len(fl["final"]), seconds=time.time() - t0)
    t1 = time.time()
    c2 = U.unroll(c, scheme="LOC", hold=True)
    tf = U.tdf_list(c2)
    r = T.run_flow(c2, tf, seed=seed, limit=limit)
    _, dm = T.simulate(c2, r["final"], tf)
    detected = {f for f, m in dm.items() if m}
    td = dict(faults=sorted(f"{f[0]}|{f[3]}" for f in tf),
              detected=sorted(f"{f[0]}|{f[3]}" for f in detected),
              untestable=sorted(f"{f[0]}|{f[3]}" for f in tf if f not in detected and
                                r["verdict"].get(f, ("",))[0] == "redundant"),
              vectors=len(r["final"]), seconds=time.time() - t1)
    return sa, td


def measure(args):
    """Stuck-at and LOC-hold TDF coverage of one variant (runs in a worker process).
    DFT_TM variants are measured with test_mode = 1 and = 0 (two pattern sets on the same
    netlist: same fault universe, so the detected sets can be united)."""
    name, defines, seed, limit, tm = args
    d = os.path.join(BUILD, name)
    key = "v2|" + hashlib.md5(open(os.path.join(d, "netlist.v"), "rb").read()).hexdigest() + \
        f"|{seed}|{limit}|{tm}"
    cp = os.path.join(d, f"coverage_tm{tm}.json")
    if os.path.exists(cp):
        old = json.load(open(cp))
        if old.get("key") == key:
            return name, tm, old["stuck_at"], old["tdf"]
    consts = {"test_mode": tm} if "DFT_TM" in defines else {}
    c = cutnl.parse_yosys(os.path.join(d, "netlist.v"), LIB, consts=consts)
    sa, td = _coverage(c, seed, limit)
    json.dump(dict(key=key, stuck_at=sa, tdf=td), open(cp, "w"))
    return name, tm, sa, td


def combine(runs):
    """[(sa, td)] for one variant -> per model: faults, detected (union), untestable (in all)."""
    out = {}
    for k, m in (("sa", 0), ("tdf", 1)):
        fs = set(runs[0][m]["faults"])
        det = set().union(*(set(r[m]["detected"]) for r in runs))
        unt = set.intersection(*(set(r[m]["untestable"]) for r in runs)) - det
        out[k] = dict(faults=len(fs), detected=len(det & fs), untestable=len(unt),
                      vectors=sum(r[m]["vectors"] for r in runs))
    return out


def classify(name, defines, runs):
    """Group the transition faults untestable in every pattern set of a variant by structure:
    the registers in the site's input cone (`from`) and those that observe it (`to`)."""
    import collections
    d = os.path.join(BUILD, name)
    consts = {"test_mode": 1} if "DFT_TM" in defines else {}
    c = cutnl.parse_yosys(os.path.join(d, "netlist.v"), LIB, consts=consts)

    def reg(x):
        x = re.sub(r"\[\d+\]$", "", x)
        return "mem" if x.startswith("mem[") else x
    lab = {nm: reg(pins.get("Q", nm)) for _, nm, pins in c.flops}
    ppi = {c.index[nm]: lab[nm] for nm in lab}
    pon = {p: c.po_names[i] for i, p in enumerate(c.pos)}

    def walk(n, nxt, stop):
        seen, st, out = {n}, [n], set()
        while st:
            m = st.pop()
            hit = stop(m)
            if hit:
                out.add(hit)
                continue
            for h in nxt[m]:
                if h not in seen:
                    seen.add(h)
                    st.append(h)
        return out

    def at_po(m):
        if m not in pon:
            return None
        nm = pon[m]
        return lab.get(nm[:-2], reg(nm)) if nm.endswith(".d") else reg(nm)
    unt = set.intersection(*(set(r[1]["untestable"]) for r in runs)) - \
        set().union(*(set(r[1]["detected"]) for r in runs))
    grp = collections.Counter()
    for f in unt:
        n = c.sites[f.rsplit("|", 1)[0]]
        s_ = walk(n, c.fanin, lambda m: ppi.get(m))
        o_ = walk(n, c.fanout, at_po)
        grp[(", ".join(sorted(s_)) or "(primary inputs only)", ", ".join(sorted(o_)))] += 1
    return len(unt), grp


def pct(a, b):
    return f"{100.0 * a / b:.2f} %" if b else "n/a"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--jobs", type=int, default=min(6, os.cpu_count() or 4))
    ap.add_argument("--cycles", type=int, default=2000, help="XSAFE simulation cycles")
    ap.add_argument("--only", help="comma-separated fix variants to measure")
    a = ap.parse_args()
    yosys = shutil.which("yosys")
    assert yosys, "yosys not on PATH: run `. .\\scripts\\env.ps1` first"
    os.makedirs(BUILD, exist_ok=True)
    t_all = time.time()

    # ---------------------------------------------------------------- 1. DRC validation
    syn, drcres = {}, {}
    for name, (defs, expect) in BUGS.items():
        syn[name] = synth(name, defs, yosys)
        d = syn[name]["dir"]
        t = time.time()
        res = drc.run(f"{d}/netlist.json", f"{d}/netlist.v", True, cycles=a.cycles)
        drcres[name] = (res, time.time() - t)
        print(f"[drc] {name}: {drc.summary(res['viol'])}", flush=True)
    fixes = FIXES if not a.only else {k: FIXES[k] for k in a.only.split(",")}
    for name, defs in fixes.items():
        if name not in syn:
            syn[name] = synth(name, defs, yosys)
            d = syn[name]["dir"]
            t = time.time()
            res = drc.run(f"{d}/netlist.json", f"{d}/netlist.v", True, cycles=a.cycles)
            drcres[name] = (res, time.time() - t)
            print(f"[drc] {name}: {drc.summary(res['viol'])}", flush=True)
    lecres = {}
    for name, defs in fixes.items():
        lecres[name] = lec(name, defs, yosys)
        print(f"[lec] {name}: {lecres[name]}", flush=True)

    # ---------------------------------------------------------------- 2. coverage
    jobs = [(n, d, a.seed, a.limit, tm) for n, d in fixes.items()
            for tm in ((1, 0) if "DFT_TM" in d else (0,))]
    raw = {}
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for name, tm, sa, td in ex.map(measure, jobs):
            raw[(name, tm)] = (sa, td)
            print(f"[cov] {name} tm={tm}: SA {pct(len(sa['detected']), len(sa['faults']))}  "
                  f"TDF {pct(len(td['detected']), len(td['faults']))} "
                  f"({len(td['untestable'])} untestable)", flush=True)
    cov = {}
    for name, d in fixes.items():
        tms = (1, 0) if "DFT_TM" in d else (0,)
        cov[name] = {f"tm{tm}": combine([raw[(name, tm)]]) for tm in tms}
        cov[name]["both"] = combine([raw[(name, tm)] for tm in tms])

    groups = {}
    for name in ("base", "full"):
        if name in fixes:
            d = fixes[name]
            tms = (1, 0) if "DFT_TM" in d else (0,)
            groups[name] = classify(name, d, [raw[(name, tm)] for tm in tms])

    # ---------------------------------------------------------------- 3. report
    L = ["# E3: DFT rule checks and test-mode fixes, results", "",
         "_Generated by `dft/e3.py` (`make -C gls e3`); do not edit by hand._", "",
         "## 1. DRC on seeded violations", "",
         "Each row is a separate synthesis of `rtl/apb_fifo.v` with one `ifdef` set. "
         "A row passes when the checker reports errors for exactly the expected rule(s).", "",
         "| Variant | Define | Expected | Reported (errors / warnings) | Result | DRC time |",
         "|---|---|---|---|---|---|"]
    allpass = True
    for name, (defs, expect) in BUGS.items():
        res, sec = drcres[name]
        s = drc.summary(res["viol"])
        got = {r for r, (e, w) in s.items() if e}
        ok = got == expect
        allpass &= ok
        rep = ", ".join(f"{r} {e}/{w}" for r, (e, w) in sorted(s.items())) or "clean"
        L.append(f"| {name} | {' '.join(defs) or '-'} | {', '.join(sorted(expect)) or 'clean'} | "
                 f"{rep} | {'pass' if ok else '**FAIL**'} | {sec:.1f} s |")
    L += ["", f"**{'All variants classified correctly.' if allpass else 'MISCLASSIFIED VARIANTS.'}**", "",
          "First message per rule:", ""]
    for name in BUGS:
        res, _ = drcres[name]
        seen = set()
        for rule, sev, msg in res["viol"]:
            if (rule, sev) in seen:
                continue
            seen.add((rule, sev))
            L.append(f"- `{name}` {sev} {rule}: {msg}")
    L.append("")

    L += ["## 2. Test-mode fixes", "",
          "Coverage is on the full-scan cut of each variant's netlist (`atpg/cutnl.py`), pin fault "
          "model, own engines (E1 PODEM flow for stuck-at; E2 LOC flow with the scan wrapper holding "
          "the primary inputs for transition faults). `Untestable` = PODEM's redundancy proof "
          "(E2 found 0 disagreements with SAT on the baseline). Test-mode variants are run twice on "
          "the same netlist: with test_mode = 1 (launch registers and observe point active) and with "
          "test_mode = 0 (the functional paths, as the baseline). `both` unites the detected sets of "
          "the two pattern sets; a fault is untestable in `both` only if it is untestable in each.", "",
          "### 2a. Cost and checks", "",
          "| Variant | Defines | Flops | Cells | Area (um^2) | Area vs base | DRC | LEC, functional mode vs baseline RTL |",
          "|---|---|---|---|---|---|---|---|"]
    base_area = syn["base"]["area"]
    for name, defs in fixes.items():
        s = syn[name]
        res, _ = drcres[name]
        errs = sum(1 for _, sev, _ in res["viol"] if sev == "error")
        lr = lecres[name]
        lt = (f"{lr['proven']}/{lr['equiv']} proven" if lr["ok"] else
              f"**FAIL** ({lr['unproven']} unproven)")
        L.append(f"| {name} | {' '.join(x.replace('DFT_', '') for x in defs) or '-'} | {s['flops']} | "
                 f"{s['cells']} | {s['area']:.0f} | {100.0 * (s['area'] - base_area) / base_area:+.1f} % | "
                 f"{'clean' if not errs else f'{errs} errors'} | {lt} |")
    for model, title in (("tdf", "Transition-delay (LOC, inputs held)"), ("sa", "Stuck-at")):
        L += ["", f"### 2{'b' if model == 'tdf' else 'c'}. {title} coverage", "",
              "| Variant | Pattern set | Faults | Detected | Fault coverage | Untestable | Test coverage | Vectors |",
              "|---|---|---|---|---|---|---|---|"]
        for name in fixes:
            for ps in ("tm1", "tm0", "both"):
                if ps not in cov[name] or (ps == "both" and len(cov[name]) == 2):
                    continue
                x = cov[name][ps][model]
                lbl = {"tm1": "test_mode=1", "tm0": "test_mode=0" if len(cov[name]) > 2 else "-",
                       "both": "**both**"}[ps]
                L.append(f"| {name} | {lbl} | {x['faults']} | {x['detected']} | "
                         f"{pct(x['detected'], x['faults'])} | {x['untestable']} | "
                         f"{pct(x['detected'], x['faults'] - x['untestable'])} | {x['vectors']} |")
    for name, (n, grp) in groups.items():
        L += ["", f"### 2d. Untestable transition faults left in `{name}` "
              f"({'both pattern sets' if name != 'base' else 'LOC-hold'}): {n}", "",
              "Grouped by the registers in the fault site's input cone (`from`) and the registers or "
              "outputs that observe it (`to`); `mem` = the 128 storage flops.", "",
              "| From | To | Faults |", "|---|---|---|"]
        for (sr, ob), k in grp.most_common(12):
            L.append(f"| {sr[:90]} | {ob[:90]} | {k} |")
        rest = sum(k for _, k in grp.most_common()[12:])
        if rest:
            L.append(f"| (other {len(grp) - 12} groups) | | {rest} |")
    L += ["", f"Total runtime {time.time() - t_all:.0f} s.", ""]
    os.makedirs("docs", exist_ok=True)
    open("docs/e3_dft_results.md", "w", encoding="utf-8").write("\n".join(L))
    json.dump({n: dict(syn=syn[n], lec=lecres.get(n), cov=cov.get(n)) for n in syn},
              open(os.path.join(BUILD, "summary.json"), "w"), indent=1, default=str)
    print("\n".join(L))


if __name__ == "__main__":
    main()
