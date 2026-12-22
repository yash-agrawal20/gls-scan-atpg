"""Stage 9: scan-chain gate-level simulation of Fault's chained netlist.

Runs on `--mode scan` (dft/out/apb_fifo.chained.v + osu035 cell models, zero-delay).

Scan protocol of the Fault netlist (read from the netlist, see dft/chain_map.py):
  test = 1   core clock becomes `tck` and the core's primary inputs come from the
             input boundary cells instead of the pins
  shift = 1  every chain flop (225 internal + 98 boundary) loads its chain neighbour
  shift = 0  capture: internal flops load their functional D, output boundary cells
             load the core's outputs, input boundary cells hold their value
  presetn    held high (inactive) throughout test mode, as in Fault's ATPG (--reset
             presetn --activeLow)

Chain positions come from dft/out/apb_fifo.chain.json (position 0 is next to `sin`).
After L shift edges the bit shifted in at edge t sits at position L-1-t, and the
bit on `sout` before unload edge t is the one at position L-1-t.

Tests:
  test_scan_01_chain_length  walking one: the chain is exactly L flops long
  test_scan_02_flush         0011 pattern over L+4 edges arrives intact, delayed L
  test_scan_03_atpg_vectors  every Fault test vector: load, one capture, unload,
                             compare all L captured bits against Fault's golden
  test_scan_04_fault_inject  negative control: force a stuck-at fault that Fault
                             says a vector detects (gate outputs only), replay that
                             vector through the chain, and require a mismatch
  test_scan_05_tdf_vectors   E2 transition-delay vectors (SCAN_TDF_JSON, default
                             build/e2/loc.tdf.json): load, launch, capture, unload.
                             LOC: two capture pulses (launch = first functional clock);
                             LOS: one extra shift pulse (launch), then one capture pulse
  test_scan_06_tdf_inject    transition faults on gate outputs, gross-delay model: the
                             output is held at its initial value (the vector's frame-1
                             value) through launch and capture; the vector must fail
"""
import json
import os

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import FallingEdge, ReadOnly, Timer

HERE = os.path.abspath(os.path.dirname(__file__))
OUT = os.path.join(HERE, "..", "dft", "out")
# SCAN_DIR: an E3 variant's directory (chained netlist + chain.json), see dft/e3_scan.py
SCAN_DIR = os.environ.get("SCAN_DIR")
CHAIN_JSON = os.path.join(SCAN_DIR, "chain.json") if SCAN_DIR else os.path.join(OUT, "apb_fifo.chain.json")
TV_JSON = os.environ.get("SCAN_TV_JSON") or os.path.join(OUT, "apb_fifo.tv.json")
MAX_VECTORS = int(os.environ.get("SCAN_MAX_VECTORS", "0"))       # 0 = all
INJECT_N = int(os.environ.get("SCAN_INJECT_N", "40"))            # faults for test 04
# test 04 only picks faults credited to vectors from this index on (e.g. the PODEM top-off
# vectors appended after Fault's own set), and only faults no earlier vector detects
INJECT_FROM = int(os.environ.get("SCAN_INJECT_FROM", "0"))
TDF_JSON = os.environ.get("SCAN_TDF_JSON") or os.path.join(HERE, "..", "build", "e2", "loc.tdf.json")
PERIOD_NS = 10

FUNC_INPUTS = ("psel", "penable", "pwrite", "paddr", "pwdata", "in_valid", "in_data", "out_ready")


def load_chain():
    with open(CHAIN_JSON) as f:
        return json.load(f)["chain"]


async def enter_test_mode(dut):
    """Reset functionally, then switch to test mode with both clocks low."""
    for n in FUNC_INPUTS:
        getattr(dut, n).value = 0
    if hasattr(dut, "test_mode"):       # E3 variants: the pin is 0; in test the core sees
        dut.test_mode.value = 0         # its input boundary cell, which the vector loads
    dut.pclk.value = 0
    dut.tck.value = 0
    dut.test.value = 0
    dut.shift.value = 0
    dut.sin.value = 0
    dut.presetn.value = 0
    await Timer(3 * PERIOD_NS, "ns")
    dut.presetn.value = 1
    await Timer(PERIOD_NS, "ns")
    dut.test.value = 1                  # clocks are both low: no spurious edge
    await Timer(PERIOD_NS, "ns")
    cocotb.start_soon(Clock(dut.tck, PERIOD_NS, "ns").start(start_high=False))
    await FallingEdge(dut.tck)


@cocotb.test(timeout_time=2000, timeout_unit="us")
async def test_scan_01_chain_length(dut):
    """Shift a single 1 into an all-zero chain; it must appear on sout after exactly L edges."""
    chain = load_chain()
    L = len(chain)
    await enter_test_mode(dut)
    dut.shift.value = 1
    seen = None
    for t in range(L + 2 * L):
        dut.sin.value = 0
        await FallingEdge(dut.tck)              # flush to zeros first (2L edges)
    for t in range(2 * L):
        dut.sin.value = 1 if t == 0 else 0
        await ReadOnly()
        if dut.sout.value.is_resolvable and int(dut.sout.value) == 1 and seen is None:
            seen = t
        await FallingEdge(dut.tck)
    assert seen == L, f"walking one appeared on sout after {seen} shift edges, chain is {L} flops"
    dut._log.info(f"chain length measured by walking one: {seen} (expected {L}: "
                  f"{sum(e['kind']=='input' for e in chain)} in-boundary + "
                  f"{sum(e['kind']=='dff' for e in chain)} internal + "
                  f"{sum(e['kind']=='output' for e in chain)} out-boundary)")


@cocotb.test(timeout_time=2000, timeout_unit="us")
async def test_scan_02_flush(dut):
    """0011 repeated over L+4 edges (and a second pass of its inverse): sout(t) == sin(t-L)."""
    L = len(load_chain())
    await enter_test_mode(dut)
    dut.shift.value = 1
    for name, pat in (("0011", [0, 0, 1, 1]), ("1100", [1, 1, 0, 0])):
        n = 2 * L + 4
        sent, got = [], []
        for t in range(n):
            b = pat[t % 4]
            dut.sin.value = b
            sent.append(b)
            await ReadOnly()
            v = dut.sout.value
            got.append(int(v) if v.is_resolvable else None)
            await FallingEdge(dut.tck)
        # the chain is fully loaded with the pattern after L edges; check the last L+4
        errs = [t for t in range(L, n) if got[t] != sent[t - L]]
        assert not errs, f"{name}: {len(errs)} mismatches, first at edge {errs[0]}"
        dut._log.info(f"flush {name}: {n - L} bits out of sout match sin delayed by {L}")


def decode_tv(tvjson, chain):
    """-> list of (load[L], expect[L]) bit lists in chain order (position 0 next to sin)."""
    ins, outs = tvjson["inputs"], tvjson["outputs"]

    def width(p):
        return abs(int(p.get("to", 0)) - int(p.get("from", 0))) + 1

    in_idx = {p["name"].lstrip("\\"): i for i, p in enumerate(ins)}
    out_off, off = {}, 0
    for p in outs:
        name = p["name"].lstrip("\\")
        name = name[:-2] if name.endswith(".d") else name
        out_off[name] = (off, width(p))
        off += width(p)
    vecs = []
    for tv in tvjson["coverageList"]:
        vals = [int(v[1]) if isinstance(v, list) else int(v) for v in tv["vector"]]
        gold = int(tv["goldenOutput"], 16)
        load, exp = [], []
        for e in chain:
            bit = e.get("bit", 0)
            if e["kind"] == "output":
                load.append(0)
                o, w = out_off[e["name"]]
                exp.append((gold >> (o + bit)) & 1)
            else:
                v = (vals[in_idx[e["name"]]] >> bit) & 1
                load.append(v)
                if e["kind"] == "dff":
                    o, w = out_off[e["name"]]
                    exp.append((gold >> o) & 1)
                else:
                    exp.append(v)           # input boundary cell holds during capture
        vecs.append((load, exp))
    return vecs


@cocotb.test(timeout_time=200000, timeout_unit="us")
async def test_scan_03_atpg_vectors(dut):
    """Replay Fault's compacted ATPG vectors through the chain: load (overlapped with the
    previous unload), one capture edge, compare every captured bit."""
    chain = load_chain()
    L = len(chain)
    with open(TV_JSON) as f:
        tvj = json.load(f)
    vecs = decode_tv(tvj, chain)
    if MAX_VECTORS:
        vecs = vecs[:MAX_VECTORS]
    assert len(vecs) >= 10, f"only {len(vecs)} vectors in {TV_JSON}"
    await enter_test_mode(dut)

    fails, kinds = [], {"input": 0, "dff": 0, "output": 0}
    prev_exp = None
    for k in range(len(vecs) + 1):
        load = vecs[k][0] if k < len(vecs) else [0] * L
        dut.shift.value = 1
        got = [None] * L
        for t in range(L):
            dut.sin.value = load[L - 1 - t]
            await ReadOnly()
            v = dut.sout.value
            got[L - 1 - t] = int(v) if v.is_resolvable else None
            await FallingEdge(dut.tck)
        if prev_exp is not None:
            bad = [p for p in range(L) if got[p] != prev_exp[p]]
            for p in bad:
                kinds[chain[p]["kind"]] += 1
            if bad:
                fails.append((k - 1, [(chain[p]["label"], prev_exp[p], got[p]) for p in bad[:6]], len(bad)))
        if k == len(vecs):
            break
        dut.shift.value = 0                 # capture edge
        await FallingEdge(dut.tck)
        prev_exp = vecs[k][1]
    for idx, sample, n in fails[:10]:
        dut._log.error(f"vector {idx}: {n} bits differ, e.g. (bit, expected, got) {sample}")
    assert not fails, (f"{len(fails)}/{len(vecs)} vectors failed; mismatching bits by cell kind {kinds}")
    dut._log.info(f"{len(vecs)} ATPG vectors x {L} captured bits matched the golden responses "
                  f"({len(vecs) * L} bit compares; tv file {os.path.basename(TV_JSON)})")


async def apply_one(dut, load):
    """Load one vector, capture once, unload; -> captured bits in chain order."""
    L = len(load)
    dut.shift.value = 1
    for t in range(L):
        dut.sin.value = load[L - 1 - t]
        await FallingEdge(dut.tck)
    dut.shift.value = 0
    await FallingEdge(dut.tck)
    dut.shift.value = 1
    got = [None] * L
    for t in range(L):
        dut.sin.value = 0
        await ReadOnly()
        v = dut.sout.value
        got[L - 1 - t] = int(v) if v.is_resolvable else None
        await FallingEdge(dut.tck)
    return got


@cocotb.test(timeout_time=200000, timeout_unit="us")
async def test_scan_04_fault_inject(dut):
    """Every injected fault must be caught by the vector Fault credits with detecting it."""
    chain = load_chain()
    with open(TV_JSON) as f:
        tvj = json.load(f)
    vecs = decode_tv(tvj, chain)
    # (vector index, cell, stuck value) for gate-output faults, spread over the vector set
    cands, before = [], set()
    for i, tv in enumerate(tvj["coverageList"]):
        for sa, val in (("sa0", 0), ("sa1", 1)):
            for site in tv["coverage"].get(sa, []):
                if i < INJECT_FROM:
                    before.add((site, val))
                elif site.endswith(".Y") and (site, val) not in before:
                    before.add((site, val))          # each fault once, first vector credited
                    cands.append((i, site[:-2].lstrip("\\"), val))
    step = max(1, len(cands) // INJECT_N)
    picks = cands[::step][:INJECT_N]
    assert picks, "no gate-output fault sites in the coverage lists"
    await enter_test_mode(dut)
    # Core cells are flat instances whose escaped names contain a '.', e.g.
    # \__uuf__._1518_ ; a by-name VPI lookup would read the dot as a hierarchy
    # separator, so iterate the top once to populate cocotb's child cache.
    for _ in dut:
        pass
    missed = []
    unmapped = []
    for i, cell, val in picks:
        try:
            ch = dut._id(f"__uuf__.{cell}", extended=False)
            for _ in ch:          # same dotted-name issue one level down
                pass
            y = ch._id("Y", extended=False)
        except (AttributeError, KeyError) as e:
            dut._log.warning(f"fault site {cell}: {e}")
            unmapped.append(cell)
            continue
        y.value = Force(val)
        got = await apply_one(dut, vecs[i][0])
        y.value = Release()
        diff = [chain[p]["label"] for p in range(len(got)) if got[p] != vecs[i][1][p]]
        if not diff:
            missed.append(f"{cell}.Y/sa{val} (vector {i})")
        else:
            dut._log.info(f"{cell}.Y stuck-at-{val}: vector {i} sees {len(diff)} wrong bit(s), e.g. {diff[:3]}")
    # sanity: with everything released the last vector is clean again
    i = picks[-1][0]
    got = await apply_one(dut, vecs[i][0])
    assert got == vecs[i][1], "fault-free replay after Release() does not match the golden response"
    if unmapped:
        dut._log.warning(f"{len(unmapped)} fault sites not found in the chained netlist: {unmapped[:10]}")
    assert len(unmapped) < len(picks) // 2, "most fault sites could not be located"
    assert not missed, f"{len(missed)}/{len(picks)} injected faults escaped: {missed[:8]}"
    n = len(picks) - len(unmapped)
    dut._log.info(f"{n}/{n} injected stuck-at faults detected through the scan chain")


async def apply_tdf(dut, load, scheme, sin_launch):
    """Load, launch, capture, unload one two-pattern test; -> captured bits in chain order."""
    L = len(load)
    dut.shift.value = 1
    for t in range(L):
        dut.sin.value = load[L - 1 - t]
        await FallingEdge(dut.tck)
    if scheme == "SA":                      # stuck-at: one capture clock
        dut.shift.value = 0
        await FallingEdge(dut.tck)
    elif scheme == "LOS":
        dut.sin.value = sin_launch          # launch: the last shift edge
        await FallingEdge(dut.tck)
        dut.shift.value = 0                 # capture
        await FallingEdge(dut.tck)
    else:
        dut.shift.value = 0
        await FallingEdge(dut.tck)          # launch: first functional clock
        await FallingEdge(dut.tck)          # capture
    dut.shift.value = 1
    got = [None] * L
    for t in range(L):
        dut.sin.value = 0
        await ReadOnly()
        v = dut.sout.value
        got[L - 1 - t] = int(v) if v.is_resolvable else None
        await FallingEdge(dut.tck)
    return got


def load_tdf():
    with open(TDF_JSON) as f:
        return json.load(f)


@cocotb.test(timeout_time=400000, timeout_unit="us", skip=not os.path.exists(TDF_JSON))
async def test_scan_05_tdf_vectors(dut):
    """Every E2 transition vector, replayed with its launch scheme: all captured bits match."""
    chain = load_chain()
    js = load_tdf()
    assert js["chain_length"] == len(chain)
    vecs = js["vectors"][:MAX_VECTORS] if MAX_VECTORS else js["vectors"]
    await enter_test_mode(dut)
    fails = []
    for k, vec in enumerate(vecs):
        got = await apply_tdf(dut, vec["load"], js["scheme"], vec["sin_launch"])
        bad = [p for p in range(len(chain)) if got[p] != vec["expect"][p]]
        if bad:
            fails.append((k, [(chain[p]["label"], vec["expect"][p], got[p]) for p in bad[:6]], len(bad)))
    for idx, sample, n in fails[:10]:
        dut._log.error(f"vector {idx}: {n} bits differ, e.g. (bit, expected, got) {sample}")
    assert not fails, f"{len(fails)}/{len(vecs)} {js['scheme']} vectors failed"
    kind = "stuck-at" if js["scheme"] == "SA" else f"{js['scheme']} transition"
    dut._log.info(f"{len(vecs)} {kind} vectors x {len(chain)} captured bits matched "
                  f"({len(vecs) * len(chain)} bit compares; {os.path.basename(TDF_JSON)})")


@cocotb.test(timeout_time=400000, timeout_unit="us", skip=not os.path.exists(TDF_JSON))
async def test_scan_06_tdf_inject(dut):
    """Gross-delay transition faults on gate outputs: hold Y at the initial value through
    launch and capture (the vector's frame-1 value of Y is that value by construction, so the
    force changes only frame 2); the detecting vector must see a wrong bit."""
    chain = load_chain()
    js = load_tdf()
    cands = js["inject"]
    step = max(1, len(cands) // INJECT_N)
    picks = cands[::step][:INJECT_N]
    assert picks
    await enter_test_mode(dut)
    for _ in dut:
        pass
    missed, unmapped = [], []
    for pk in picks:
        cell, v, i = pk["cell"], pk["v"], pk["vector"]
        try:
            ch = dut._id(f"__uuf__.{cell}", extended=False)
            for _ in ch:
                pass
            y = ch._id("Y", extended=False)
        except (AttributeError, KeyError):
            unmapped.append(cell)
            continue
        vec = js["vectors"][i]
        y.value = Force(v)
        got = await apply_tdf(dut, vec["load"], js["scheme"], vec["sin_launch"])
        y.value = Release()
        if got == vec["expect"]:
            missed.append(f"{cell}.Y slow-to-{'fall' if v else 'rise'} (vector {i})")
    vec = js["vectors"][picks[-1]["vector"]]
    got = await apply_tdf(dut, vec["load"], js["scheme"], vec["sin_launch"])
    assert got == vec["expect"], "fault-free replay after Release() does not match"
    assert len(unmapped) < len(picks) // 2, f"fault sites not found: {unmapped[:10]}"
    assert not missed, f"{len(missed)}/{len(picks)} transition faults escaped: {missed[:8]}"
    n = len(picks) - len(unmapped)
    kind = "stuck-at" if js["scheme"] == "SA" else f"{js['scheme']} transition"
    dut._log.info(f"{n}/{n} injected {kind} faults detected through the scan chain")
