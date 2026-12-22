"""E1: own stuck-at ATPG (PODEM + PPSFP fault simulation) on Fault's cut netlist.

  A. validate the fault simulator against Fault: golden responses and per-vector detected
     lists of all of Fault's compacted vectors must be identical (Fault-compatible model)
  B. classify every fault Fault's vectors miss (PODEM: detected / redundant / aborted) and
     top the vector set off to full coverage
  C. a complete flow of its own (pseudo-random phase -> PODEM phase -> compaction), compared
     with Fault on vector count, coverage and runtime
  D. write Fault-format vector files for the Icarus scan-chain replay (tb/test_scan.py)

Two fault models are reported side by side:
  pin   - a cell input-pin fault affects that pin only (the standard model)
  fault - Fault 0.10's effective model (see faultsim.fault_list): a pin on a scalar net is
          forced as the whole net

    python atpg/run_e1.py [--seed N] [--limit N]
"""
import argparse
import json
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from atpg import collapse as K          # noqa: E402
from atpg import faultsim as F          # noqa: E402
from atpg import netlist as N           # noqa: E402
from atpg import tvjson as T            # noqa: E402
from atpg.podem import Podem            # noqa: E402

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
OUT = os.path.join(ROOT, "dft", "out")
BUILD = os.path.join(ROOT, "build", "e1")
LIB = os.path.join(ROOT, "lib", "osu035", "osu035_stdcells.lib")
MODELS = ("pin", "fault")


def pct(a, b):
    return f"{100.0 * a / b:.2f} %"


def masks_to_lists(det, npat):
    """{(site, net, v): mask} -> per pattern (sa0 set, sa1 set)."""
    out = [(set(), set()) for _ in range(npat)]
    for (s, _, v), m in det.items():
        p = 0
        while m:
            if m & 1:
                out[p][v].add(s)
            m >>= 1
            p += 1
    return out


def detected_set(c, pats, model):
    if not pats:
        return set()
    _, det = F.fault_simulate(c, pats, F.fault_list(c, model))
    return {f for f, m in det.items() if m}


# ------------------------------------------------------------------ cube handling
def merge_cubes(cubes):
    """Greedy static compaction of test cubes: put each cube into the first compatible
    bucket (no input specified to opposite values). Largest cubes first."""
    buckets = []
    for cube in sorted(cubes, key=len, reverse=True):
        for b in buckets:
            if all(b.get(k, v) == v for k, v in cube.items()):
                b.update(cube)
                break
        else:
            buckets.append(dict(cube))
    return buckets


def fill(cube, npi, rnd):
    return [cube[i] if i in cube else rnd.getrandbits(1) for i in range(npi)]


def reverse_order_compact(c, pats, faults):
    """Keep a pattern only if, simulated last-to-first with fault dropping, it detects a
    fault no later pattern detects."""
    _, det = F.fault_simulate(c, pats, faults)
    keep, done = [], set()
    for p in reversed(range(len(pats))):
        new = {f for f, m in det.items() if (m >> p) & 1 and f not in done}
        if new:
            keep.append(p)
            done |= new
    return [pats[p] for p in sorted(keep)]


def setcover_compact(c, pats, faults):
    """Greedy set cover on the full detection matrix (pick the pattern that detects the most
    still-uncovered faults, repeat), then a reverse-order pass to drop patterns the later
    picks made unnecessary. Each pattern's fault set is one big int over fault indices."""
    _, det = F.fault_simulate(c, pats, faults)
    fl = [f for f in faults if det[f]]
    rows = [0] * len(pats)
    for k, f in enumerate(fl):
        m = det[f]
        p = 0
        while m:
            if m & 1:
                rows[p] |= 1 << k
            m >>= 1
            p += 1
    target = (1 << len(fl)) - 1
    covered, pick = 0, []
    while covered != target:
        best = max(range(len(pats)), key=lambda p: (rows[p] & ~covered).bit_count())
        pick.append(best)
        covered |= rows[best]
    # reverse-order pass over the picks (latest picks are the narrow ones)
    keep, cov = [], 0
    for p in reversed(pick):
        if rows[p] & ~cov:
            keep.append(p)
            cov |= rows[p]
    assert cov == target
    return [pats[p] for p in keep[::-1]]


def describe_cube(c, cube, flab):
    """Specified inputs with RTL names (scan flops by their register bit); a fully specified
    bus is folded into one hex value."""
    named = {}
    for i, v in cube.items():
        n = c.pi_names[i]
        named[flab.get(n, n)] = v
    buses = {}
    for n, v in named.items():
        if "[" in n:
            b, k = n[:-1].rsplit("[", 1)
            if k.isdigit():
                buses.setdefault(b, {})[int(k)] = v
    out = []
    for b, bits in sorted(buses.items()):
        w = {"paddr": 8, "pwdata": 32, "in_data": 8}.get(b)
        if w and len(bits) == w:
            out.append(f"{b}=0x{sum(v << k for k, v in bits.items()):0{(w + 3) // 4}x}")
            for k in bits:
                named.pop(f"{b}[{k}]")
    out += [f"{n}={v}" for n, v in sorted(named.items())]
    return ", ".join(out)


def podem_targets(c, pod, targets, limit, log):
    """-> {fault: (verdict, cube, stats)}"""
    res = {}
    for f in targets:
        res[f] = pod.run(f[1], f[2], limit=limit)
    return res


def run_flow(c, pod, faults, seed, limit, rand_block=64, max_empty=2, max_rand=4096, batch_n=32):
    """Own ATPG: random phase with fault dropping, PODEM phase, compaction."""
    rnd = random.Random(seed)
    npi = len(c.pis)
    t0 = time.time()
    remaining = set(faults)
    kept, every, curve = [], [], []
    empty, total = 0, 0
    while remaining and empty < max_empty and total < max_rand:
        block = [[rnd.getrandbits(1) for _ in range(npi)] for _ in range(rand_block)]
        total += rand_block
        every += block
        _, det = F.fault_simulate(c, block, list(remaining))
        hit = {f for f, m in det.items() if m}
        if not hit:
            empty += 1
        else:
            empty = 0
            done = set()
            for p in range(rand_block):
                new = {f for f in hit if (det[f] >> p) & 1 and f not in done}
                if new:
                    kept.append(block[p])
                    done |= new
            remaining -= hit
        curve.append((total, len(faults) - len(remaining), len(kept)))
    t_rand = time.time() - t0
    rand_kept = len(kept)

    # deterministic phase: hardest first (SCOAP). Every 32 cubes are merged, filled and
    # fault-simulated; those exact patterns are kept, and what they detect is dropped.
    t1 = time.time()
    order = sorted(remaining, key=lambda f: (-(pod.co[f[1]] + (pod.cc1 if f[2] == 0 else pod.cc0)[f[1]]), f))
    verdict, det_pats, ncubes, nmerged = {}, [], 0, 0
    pending = set(remaining)
    batch = []

    def flush():
        nonlocal nmerged
        merged = merge_cubes(batch)
        nmerged += len(merged)
        pats = [fill(b, npi, rnd) for b in merged]
        _, det = F.fault_simulate(c, pats, list(pending))
        pending.difference_update(g for g, m in det.items() if m)
        det_pats.extend(pats)
        batch.clear()

    for f in order:
        if f not in pending:
            continue
        v, cube, st = pod.run(f[1], f[2], limit=limit)
        verdict[f] = (v, st)
        if v != "detected":
            pending.discard(f)
            continue
        ncubes += 1
        batch.append(cube)
        if len(batch) == batch_n:
            flush()
    if batch:
        flush()
    t_det = time.time() - t1

    # compaction: greedy set cover over every pattern generated (random + deterministic)
    t2 = time.time()
    comp_ro = reverse_order_compact(c, kept + det_pats, faults)
    comp = setcover_compact(c, every + det_pats, faults)
    t_comp = time.time() - t2
    return dict(curve=curve, rand_generated=total, rand_kept=rand_kept, cubes=ncubes,
                merged=nmerged, verdict=verdict, final=comp, reverse_only=len(comp_ro),
                t_rand=t_rand, t_det=t_det, t_comp=t_comp, total_before=len(every) + len(det_pats))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--limit", type=int, default=100000, help="PODEM backtrack limit")
    ap.add_argument("--tv", default=os.path.join(OUT, "apb_fifo.tv.json"))
    ap.add_argument("--cut", default=os.path.join(OUT, "apb_fifo.cut.v"))
    ap.add_argument("--rand-max", type=int, default=0, help="pseudo-random phase length cap")
    ap.add_argument("--batch", type=int, default=256, help="PODEM cubes merged per fault-sim batch")
    a = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    L = []

    t = time.time()
    c = N.parse_cut(a.cut, LIB)
    st = c.stats()
    L += ["# E1: own PODEM ATPG and fault simulator, results", "",
          f"Netlist `dft/out/apb_fifo.cut.v` -> {st['nets']} primitive nets, {st['pis']} inputs "
          f"(ports + scan-flop pseudo-inputs), {st['pos']} observation points, depth {st['depth']}, "
          f"**{st['sites']} fault sites = {2 * st['sites']} stuck-at faults** "
          f"(parse + expand {time.time() - t:.2f} s).", ""]

    # ---------------------------------------------------------------- A. validation
    tvj = json.load(open(a.tv))
    pats, golds = T.decode(c, tvj)
    np_ = len(pats)
    t = time.time()
    good, det_f = F.fault_simulate(c, pats, F.fault_list(c, "fault"))
    t_fs = time.time() - t
    resp = F.responses(c, good, np_)
    gold_bad = sum(1 for k in range(np_) if resp[k] != golds[k])
    mine = masks_to_lists(det_f, np_)
    lst_bad = 0
    for k, tv in enumerate(tvj["coverageList"]):
        f0, f1 = set(tv["coverage"].get("sa0", [])), set(tv["coverage"].get("sa1", []))
        lst_bad += (f0 != mine[k][0]) + (f1 != mine[k][1])
    cov = {m: detected_set(c, pats, m) for m in MODELS}
    nf = 2 * st["sites"]
    L += ["## A. Fault simulator validated against Fault", "",
          f"Fault's {np_} compacted vectors, simulated here in {t_fs:.2f} s:", "",
          f"- golden responses: **{np_ - gold_bad}/{np_} identical** (all {len(c.pos)} observation bits)",
          f"- per-vector detected-fault lists, Fault-compatible model: **{2 * np_ - lst_bad}/{2 * np_} "
          f"lists identical** (sa0 and sa1 per vector)",
          f"- coverage, Fault-compatible model: {len(cov['fault'])}/{nf} = **{pct(len(cov['fault']), nf)}** "
          f"(Fault reports the same)",
          f"- coverage, pin-fault model: {len(cov['pin'])}/{nf} = **{pct(len(cov['pin']), nf)}**", ""]
    print("\n".join(L))
    assert gold_bad == 0 and lst_bad == 0, "fault simulator disagrees with Fault"

    # equivalence collapsing (pin model), with an empirical check of every class
    pin = F.fault_list(c, "pin")
    groups = K.collapse(c, pin)
    rnd0 = random.Random(12345)
    chk = pats + [[rnd0.getrandbits(1) for _ in range(len(c.pis))] for _ in range(2048)]
    _, dchk = F.fault_simulate(c, chk, pin)
    split = sum(1 for m in groups.values() if len({dchk[f] for f in m}) > 1)
    reps = list(groups)
    rcov = sum(1 for r in reps if r in cov["pin"])
    L += ["### Fault collapsing", "",
          f"- {len(pin)} pin-model faults -> **{len(groups)} equivalence classes** "
          f"({100.0 * len(groups) / len(pin):.1f} %; structural rules, see `atpg/collapse.py`)",
          f"- every class re-checked on {len(chk)} patterns (Fault's {np_} + 2048 random): "
          f"**{split} classes** whose members are detected by different patterns",
          f"- Fault's vectors on the collapsed list: {rcov}/{len(reps)} = {pct(rcov, len(reps))} "
          f"(collapsed coverage differs from uncollapsed coverage because classes have different sizes)",
          "- same rules give the textbook counts on the unit-test circuits: c17 -> 22, s27 (full scan) -> 32", ""]
    assert split == 0, "collapsing merged faults with different detection sets"

    # ---------------------------------------------------------------- B. classify + top-off
    pod = Podem(c)
    L += ["## B. What Fault's vectors miss: PODEM verdicts", "",
          "| Model | Undetected by Fault's vectors | PODEM detected | Redundant | Aborted | Max backtracks | Mean inputs specified | Time |",
          "|---|---|---|---|---|---|---|---|"]
    cubes_by_model, verd_rows = {}, {}
    for m in MODELS:
        und = [f for f in F.fault_list(c, m) if f not in cov[m]]
        t = time.time()
        res = podem_targets(c, pod, und, a.limit, L)
        dt = time.time() - t
        cnt = {k: sum(1 for v in res.values() if v[0] == k) for k in ("detected", "redundant", "aborted")}
        bt = max((v[2]["backtracks"] for v in res.values()), default=0)
        spec = [len(v[1]) for v in res.values() if v[1]]
        L.append(f"| {m} | {len(und)} | {cnt['detected']} | {cnt['redundant']} | {cnt['aborted']} | {bt} | "
                 f"{sum(spec) / max(1, len(spec)):.1f} of {len(c.pis)} | {dt:.2f} s |")
        cubes_by_model[m] = [v[1] for v in res.values() if v[0] == "detected"]
        verd_rows[m] = res
    L.append("")
    rnd = random.Random(a.seed)
    cubes = cubes_by_model["pin"] + cubes_by_model["fault"]
    merged = merge_cubes(cubes)
    top = [fill(b, len(c.pis), rnd) for b in merged]
    allp = pats + top
    # keep the original vectors, drop top-off vectors that add nothing
    both = F.fault_list(c, "pin") + [f for f in F.fault_list(c, "fault") if f[1] != c.sites[f[0]]]
    keep_top = []
    base_det = cov["pin"] | cov["fault"]
    _, dtop = F.fault_simulate(c, top, both)
    done = set()
    for p in range(len(top)):
        new = {f for f, mk in dtop.items() if (mk >> p) & 1 and f not in base_det and f not in done}
        if new:
            keep_top.append(top[p])
            done |= new
    topoff = pats + keep_top
    cov2 = {m: detected_set(c, topoff, m) for m in MODELS}
    L += [f"Top-off: {len(cubes)} cubes -> {len(merged)} after merging compatible cubes -> "
          f"{len(keep_top)} new vectors. Fault's {np_} + {len(keep_top)} = **{len(topoff)} vectors**: "
          f"pin model {pct(len(cov2['pin']), nf)}, Fault-compatible model {pct(len(cov2['fault']), nf)}.", ""]

    # the hardest faults Fault missed, described
    L += ["Every fault Fault's vectors miss (Fault-compatible model), with the PODEM test cube size:", "",
          "| Fault | SA | Inputs the cube specifies | Backtracks |", "|---|---|---|---|"]
    chain = json.load(open(os.path.join(OUT, "apb_fifo.chain.json")))["chain"]
    flab = {e["name"]: e["label"] for e in chain if e["kind"] == "dff"}
    for f, (v, cube, stt) in sorted(verd_rows["fault"].items()):
        L.append(f"| `{f[0]}` | {f[2]} | {describe_cube(c, cube, flab) if cube else v} | {stt['backtracks']} |")
    L.append("")

    # ---------------------------------------------------------------- C. own flow
    faults = F.fault_list(c, "pin")
    fault_rt, fault_tries = 0.0, 0
    logp = os.path.join(OUT, "apb_fifo.atpg.log")
    if os.path.exists(logp):
        for line in open(logp, encoding="utf-8", errors="replace"):
            m = re.match(r"real\s+(\d+)m([\d.]+)s", line)
            if m:
                fault_rt += int(m.group(1)) * 60 + float(m.group(2))
                fault_tries += 1
    t = time.time()
    fl = run_flow(c, pod, faults, a.seed, a.limit, max_rand=a.rand_max, batch_n=a.batch)
    t_flow = time.time() - t
    final = fl["final"]
    covf = {m: detected_set(c, final, m) for m in MODELS}
    vc = {k: sum(1 for v in fl["verdict"].values() if v[0] == k) for k in ("detected", "redundant", "aborted")}
    red = vc["redundant"]
    mb = max((v[1]["backtracks"] for v in fl["verdict"].values()), default=0)
    L += ["## C. Complete flow of its own vs. Fault", "",
          f"Pin-fault model, seed {a.seed}, PODEM backtrack limit {a.limit}, random phase up to "
          f"{a.rand_max} vectors, PODEM cubes merged {a.batch} at a time.", "",
          "| | Fault 0.10 | E1 engine |", "|---|---|---|",
          f"| pseudo-random vectors generated | 1,536 (6 chunks to the 99 % target) | {fl['rand_generated']} |",
          f"| faults targeted by deterministic ATPG | none (random only) | {len(fl['verdict'])} by PODEM "
          f"({vc['detected']} detected, {red} redundant, {vc['aborted']} aborted, max {mb} backtracks); "
          f"the rest dropped by fault simulation of earlier vectors |",
          f"| PODEM cubes -> vectors after merging | n/a | {fl['cubes']} -> {fl['merged']} |",
          f"| vectors before / after compaction | 1,536 / **90** | {fl['total_before']} / **{len(final)}** "
          f"(greedy set cover, then reverse order) |",
          f"| coverage, pin model | {pct(len(cov['pin']), nf)} | **{pct(len(covf['pin']), nf)}** |",
          f"| coverage, Fault-compatible model | {pct(len(cov['fault']), nf)} | **{pct(len(covf['fault']), nf)}** |",
          f"| fault efficiency (detected / (all - redundant)) | n/a | {pct(len(covf['pin']), nf - red)} |",
          f"| runtime | {fault_rt / 60:.1f} min in WSL ({fault_tries} `fault atpg` runs incl. 2 crash retries; "
          f"Icarus per fault batch) | {t_flow:.1f} s native Python (random {fl['t_rand']:.1f} s, "
          f"PODEM {fl['t_det']:.1f} s, compaction {fl['t_comp']:.1f} s) |", ""]

    # trade-off: how much pseudo-random work before PODEM, and how many cubes to merge at once
    L += ["### Random vs. deterministic trade-off", "",
          "Same engine, different settings; 100 % pin-model coverage in every row (checked).", "",
          "| Random phase (max vectors) | Cubes merged at once | Seed | Random generated | PODEM targets | Cubes -> merged | Final vectors | Time |",
          "|---|---|---|---|---|---|---|---|"]
    sweep = []
    for mr in (0, 64, 256, 1024, 4096):
        for bn in (32, 256):
            for sd in (1, 2, 3):
                t = time.time()
                r = run_flow(c, pod, faults, sd, a.limit, max_rand=mr, batch_n=bn)
                dt = time.time() - t
                cv = len(detected_set(c, r["final"], "pin"))
                assert cv == nf, f"sweep row lost coverage: {mr} {bn} {sd}"
                sweep.append((mr, bn, len(r["final"])))
                L.append(f"| {mr} | {bn} | {sd} | {r['rand_generated']} | {len(r['verdict'])} | "
                         f"{r['cubes']} -> {r['merged']} | {len(r['final'])} | {dt:.1f} s |")
    L.append("")
    if fl["curve"]:
        L += ["Random-phase coverage curve of the main run (pin model):", "",
              "| Random vectors | Faults detected | Coverage | Kept |", "|---|---|---|---|"]
        for tot, d, k in fl["curve"]:
            L.append(f"| {tot} | {d} | {pct(d, nf)} | {k} |")
        L.append("")

    # ---------------------------------------------------------------- D. vector files
    def write_tv(path, ps):
        _, det = F.fault_simulate(c, ps, F.fault_list(c, "pin"))
        good = F.simulate(c, [sum(p[i] << k for k, p in enumerate(ps)) for i in range(len(c.pis))], len(ps))
        js = T.encode(c, tvj, ps, F.responses(c, good, len(ps)), masks_to_lists(det, len(ps)))
        with open(path, "w") as fh:
            json.dump(js, fh)
        # round trip: what we wrote decodes to the same patterns and responses
        p2, g2 = T.decode(c, json.load(open(path)))
        assert p2 == ps and g2 == F.responses(c, good, len(ps))
        return path

    p1 = write_tv(os.path.join(BUILD, "topoff.tv.json"), topoff)
    p2 = write_tv(os.path.join(BUILD, "e1.tv.json"), final)
    L += ["## D. Vector files", "",
          f"- `build/e1/topoff.tv.json`: Fault's {np_} vectors + {len(keep_top)} PODEM top-off vectors",
          f"- `build/e1/e1.tv.json`: the E1 flow's own {len(final)} vectors",
          "- both in Fault's JSON format (round-trip checked), coverage lists in the pin model; "
          "replayed on the scan-inserted netlist by `tb/test_scan.py` (`SCAN_TV_JSON=...`)", ""]
    rep = os.path.join(ROOT, "docs", "e1_atpg_results.md")
    L.insert(1, "\n_Generated by `atpg/run_e1.py` (`make -C gls e1`); do not edit by hand._")
    open(rep, "w").write("\n".join(L) + "\n")
    print("\n".join(L[L.index("## B. What Fault's vectors miss: PODEM verdicts"):]))
    print(f"report: {rep}")


if __name__ == "__main__":
    main()
