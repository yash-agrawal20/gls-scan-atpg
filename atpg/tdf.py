"""Transition-delay fault (TDF) simulation and ATPG on a two-frame expansion (atpg/unroll.py).

A TDF is (site, frame-1 net, frame-2 net, v): v=0 slow-to-rise, v=1 slow-to-fall. Pattern p
detects it iff the frame-1 good value of the site is v and "site stuck-at-v in frame 2" is
detected at a frame-2 observation point. Both parts come from one bit-parallel simulation of
the two-frame circuit, so the stuck-at PPSFP engine is reused unchanged.

PODEM is the E1 engine with one side constraint: (frame-1 net = v).
"""
import random
import time

from atpg import faultsim as F
from atpg.compact import fill, merge_cubes, setcover
from atpg.podem import Podem


def words(pats, n):
    w = [0] * n
    for p, pat in enumerate(pats):
        for i, b in enumerate(pat):
            if b:
                w[i] |= 1 << p
    return w


def simulate(c2, pats, faults):
    """-> (good per-net words, {tdf: detection mask})"""
    npat = len(pats)
    M = (1 << npat) - 1
    good = F.simulate(c2, words(pats, len(c2.pis)), npat)
    det = {}
    for f in faults:
        _, n1, n2, v = f
        init = good[n1] if v else ~good[n1] & M
        if not init:
            det[f] = 0
            continue
        det[f] = F.fault_detect_mask(c2, good, n2, v, M) & init
    return good, det


def podem_tdf(pod, f, limit):
    _, n1, n2, v = f
    return pod.run(n2, v, limit=limit, constraints=[(n1, v)])


def run_flow(c2, faults, seed=1, limit=10000, batch_n=256, rand_max=0, rand_block=64, pod=None):
    """Deterministic-first TDF ATPG with fault dropping, then set-cover compaction.
    -> dict(final patterns, verdict per targeted fault, timings, counts)"""
    rnd = random.Random(seed)
    npi = len(c2.pis)
    pod = pod or Podem(c2)
    t0 = time.time()
    remaining = set(faults)
    every = []
    total = 0
    while remaining and total < rand_max:
        block = [[rnd.getrandbits(1) for _ in range(npi)] for _ in range(rand_block)]
        total += rand_block
        every += block
        _, det = simulate(c2, block, list(remaining))
        remaining -= {f for f, m in det.items() if m}
    t_rand = time.time() - t0

    t1 = time.time()
    # hardest first by SCOAP: observability of the frame-2 site + controllability to the
    # launched value in frame 2 + controllability of the initial value in frame 1
    def cost(f):
        _, n1, n2, v = f
        cc2 = pod.cc1 if v == 0 else pod.cc0
        cc1 = pod.cc0 if v == 0 else pod.cc1
        return (-(pod.co[n2] + cc2[n2] + cc1[n1]), f)
    order = sorted(remaining, key=cost)
    verdict, pats, ncubes, nmerged = {}, [], 0, 0
    pending = set(remaining)
    batch = []

    def flush():
        nonlocal nmerged
        merged = merge_cubes(batch)
        nmerged += len(merged)
        ps = [fill(b, npi, rnd) for b in merged]
        _, det = simulate(c2, ps, list(pending))
        pending.difference_update(g for g, m in det.items() if m)
        pats.extend(ps)
        batch.clear()

    for f in order:
        if f not in pending:
            continue
        v, cube, st = podem_tdf(pod, f, limit)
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

    t2 = time.time()
    allp = every + pats
    final = []
    if allp:
        _, det = simulate(c2, allp, faults)
        final = [allp[p] for p in setcover(det, len(allp))]
    t_comp = time.time() - t2
    return dict(final=final, verdict=verdict, cubes=ncubes, merged=nmerged, rand=total,
                before=len(allp), t_rand=t_rand, t_det=t_det, t_comp=t_comp)
