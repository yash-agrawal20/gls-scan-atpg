"""Test-set compaction helpers shared by the stuck-at and transition flows.

Detection data is a dict {fault: mask}, bit p of the mask set when pattern p detects it.
"""


def merge_cubes(cubes):
    """Greedy static compaction of test cubes: each cube goes into the first compatible bucket
    (no input specified to opposite values); largest cubes first."""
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
    """Random fill of a cube's unspecified inputs."""
    return [cube[i] if i in cube else rnd.getrandbits(1) for i in range(npi)]


def setcover(det, npat):
    """Greedy set cover over the detection matrix, then a reverse-order pass that drops
    patterns the later picks made unnecessary. -> sorted pattern indices to keep."""
    fl = [f for f, m in det.items() if m]
    rows = [0] * npat
    for k, f in enumerate(fl):
        m, p = det[f], 0
        while m:
            if m & 1:
                rows[p] |= 1 << k
            m >>= 1
            p += 1
    target = (1 << len(fl)) - 1
    covered, pick = 0, []
    while covered != target:
        best = max(range(npat), key=lambda p: (rows[p] & ~covered).bit_count())
        pick.append(best)
        covered |= rows[best]
    keep, cov = [], 0
    for p in reversed(pick):
        if rows[p] & ~cov:
            keep.append(p)
            cov |= rows[p]
    assert cov == target
    return sorted(keep)
