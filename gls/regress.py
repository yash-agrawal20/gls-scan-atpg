"""Seeded regression: every test x N seeds, merged functional coverage.

    python gls/regress.py --mode rtl --seeds 20          # seeds 1..20
    python gls/regress.py --mode gate --seeds 20

Writes docs/regression_<mode>.md and (rtl) docs/coverage.md. Exit code 1 on any
failure or on any coverage bin with 0 hits.
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.abspath(Path(__file__).parent))
sys.path.insert(0, os.path.abspath(Path(__file__).parent / ".." / "tb"))
from run import ROOT, build, run  # noqa: E402
from coverage import Coverage  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="rtl", choices=["rtl", "gate", "scan"])
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--first-seed", type=int, default=1)
    a = ap.parse_args()

    cov_dir = ROOT / "build" / "cov" / a.mode
    shutil.rmtree(cov_dir, ignore_errors=True)
    runner, bdir = build(a.mode)
    rows, t0 = [], time.time()
    for seed in range(a.first_seed, a.first_seed + a.seeds):
        res = run(runner, bdir, a.mode, seed=seed, cov_dir=cov_dir)
        for name, ok, msg in res:
            rows.append((seed, name, ok, msg))
        npass = sum(ok for _, ok, _ in res)
        print(f"seed {seed:3}: {npass}/{len(res)} passed", flush=True)
    elapsed = time.time() - t0

    # Per-run stats from the coverage JSON meta
    metas = [json.loads(p.read_text())["meta"] for p in sorted(cov_dir.glob("*.json"))]
    tot = lambda k: sum(int(m.get(k, 0)) for m in metas)
    passed = sum(r[2] for r in rows)
    lines = [f"# Regression ({a.mode})", "",
             f"Seeds {a.first_seed}..{a.first_seed + a.seeds - 1}, {len(rows)} test runs, "
             f"**{passed}/{len(rows)} passed**, {elapsed:.0f} s wall time.", "",
             "| Metric | Total |", "|---|---|",
             f"| Simulated cycles | {tot('cycles')} |",
             f"| Cycle-accurate output checks | {tot('cycle_checks')} |",
             f"| Stream beats (push + pop) | {tot('pushes') + tot('pops')} |",
             f"| Pops checked against scoreboard | {tot('pops_checked')} |",
             f"| Register reads checked (scoreboard) | {tot('reads_checked')} |",
             f"| APB writes | {tot('writes')} |",
             f"| Flushes | {tot('flushes')} |", "",
             "| Test | Passed | Failed seeds |", "|---|---|---|"]
    for name in sorted({r[1] for r in rows}):
        rs = [r for r in rows if r[1] == name]
        bad = [str(r[0]) for r in rs if not r[2]]
        lines.append(f"| {name} | {len(rs) - len(bad)}/{len(rs)} | {', '.join(bad) or '-'} |")
    fails = [r for r in rows if not r[2]]
    if fails:
        lines += ["", "## Failures", ""] + [f"- seed {s} `{n}`: {m[:300]}" for s, n, _, m in fails]
    out = ROOT / "docs" / f"regression_{a.mode}.md"
    out.write_text("\n".join(lines) + "\n")

    bins = Coverage.merge(sorted(cov_dir.glob("*.json")))
    hit = sum(1 for v in bins.values() if v)
    cov_lines = [f"# Functional coverage ({a.mode}, seeds {a.first_seed}..{a.first_seed + a.seeds - 1})", "",
                 f"**{hit}/{len(bins)} bins hit** ({100.0 * hit / len(bins):.1f} %).", "",
                 "| Bin | Hits |", "|---|---|"]
    cov_lines += [f"| {k} | {v if v else '**0**'} |" for k, v in bins.items()]
    (ROOT / "docs" / f"coverage_{a.mode}.md").write_text("\n".join(cov_lines) + "\n")
    print(f"{passed}/{len(rows)} passed; coverage {hit}/{len(bins)} bins -> {out}")
    sys.exit(0 if passed == len(rows) and hit == len(bins) else 1)


if __name__ == "__main__":
    main()
