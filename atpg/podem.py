"""PODEM (Goel 1981) on the primitive network, with SCOAP guidance.

Two 3-valued machines (good, faulty; 0/1/X) are kept side by side instead of a 5-valued
D-calculus: a net carries D when both are binary and differ. Decisions are made only on
primary inputs (here: ports and scan-flop pseudo-inputs, i.e. full scan), and implication
is event-driven from the changed input, with an undo trail for backtracking.

  objective   : activate the fault (good value at the site = !stuck), else push the D-frontier
                gate with the best SCOAP observability by setting an X input non-controlling
  backtrace   : walk the objective back to an input, easiest input when one controlling value
                suffices, hardest when all inputs must be set (SCOAP CC0/CC1)
  pruning     : fault site fixed at the stuck value, empty D-frontier, or no X-path from the
                D-frontier to an observation point -> backtrack
  verdict     : detected (test cube) / redundant (the whole decision tree was exhausted, so no
                input assignment can detect the fault) / aborted (backtrack limit hit)
"""
import heapq

X = 2
INF = 10 ** 9


def ev3(op, vs):
    if op == "BUF":
        return vs[0]
    if op == "NOT":
        return X if vs[0] == X else 1 - vs[0]
    if op in ("AND", "NAND"):
        r = 0 if 0 in vs else (X if X in vs else 1)
    elif op in ("OR", "NOR"):
        r = 1 if 1 in vs else (X if X in vs else 0)
    elif op in ("XOR", "XNOR"):
        if X in vs:
            return X
        r = 0
        for v in vs:
            r ^= v
    elif op == "CONST0":
        return 0
    elif op == "CONST1":
        return 1
    else:
        raise ValueError(op)
    if op in ("NAND", "NOR", "XNOR") and r != X:
        r = 1 - r
    return r


INV = {"NOT", "NAND", "NOR", "XNOR"}
NONCTRL = {"AND": 1, "NAND": 1, "OR": 0, "NOR": 0}


def scoap(c):
    N = len(c.names)
    cc0, cc1 = [INF] * N, [INF] * N
    for n in c.order:
        op, fi = c.op[n], c.fanin[n]
        if op == "PI":
            cc0[n] = cc1[n] = 1
        elif op == "CONST0":
            cc0[n] = 0
        elif op == "CONST1":
            cc1[n] = 0
        elif op in ("BUF", "NOT"):
            a0, a1 = cc0[fi[0]], cc1[fi[0]]
            cc0[n], cc1[n] = (a0, a1) if op == "BUF" else (a1 + 1, a0 + 1)
        elif op in ("AND", "NAND", "OR", "NOR"):
            if op in ("AND", "NAND"):
                z = min(cc0[f] for f in fi) + 1          # output 0 of the AND
                o = sum(cc1[f] for f in fi) + 1
            else:
                o = min(cc1[f] for f in fi) + 1          # output 1 of the OR
                z = sum(cc0[f] for f in fi) + 1
            cc0[n], cc1[n] = (z, o) if op in ("AND", "OR") else (o, z)
        else:  # XOR / XNOR, folded pairwise
            a0, a1 = cc0[fi[0]], cc1[fi[0]]
            for f in fi[1:]:
                b0, b1 = cc0[f], cc1[f]
                a0, a1 = min(a0 + b0, a1 + b1), min(a0 + b1, a1 + b0)
            a0, a1 = a0 + 1, a1 + 1
            cc0[n], cc1[n] = (a0, a1) if op == "XOR" else (a1, a0)
        cc0[n], cc1[n] = min(cc0[n], INF), min(cc1[n], INF)
    co = [INF] * N
    for p in c.pos:
        co[p] = 0
    for n in reversed(c.order):
        op, fi = c.op[n], c.fanin[n]
        if co[n] >= INF or not fi:
            continue
        for i, f in enumerate(fi):
            others = fi[:i] + fi[i + 1:]
            if op in ("AND", "NAND"):
                extra = sum(cc1[o] for o in others)
            elif op in ("OR", "NOR"):
                extra = sum(cc0[o] for o in others)
            elif op in ("XOR", "XNOR"):
                extra = sum(min(cc0[o], cc1[o]) for o in others)
            else:
                extra = 0
            co[f] = min(co[f], co[n] + extra + (0 if op == "BUF" else 1))
    return cc0, cc1, co


class Podem:
    def __init__(self, c):
        self.c = c
        self.constraints = []
        self.cc0, self.cc1, self.co = scoap(c)
        self.is_pi = [op == "PI" for op in c.op]
        self.pi_pos = {n: i for i, n in enumerate(c.pis)}
        N = len(c.names)
        # values with every input at X (constants resolved), reused as the start of each run
        g = [X] * N
        for n in c.order:
            if c.op[n] != "PI":
                g[n] = ev3(c.op[n], [g[f] for f in c.fanin[n]])
        self.base = g

    # ------------------------------------------------------------ implication
    def _set_pi(self, pi, v):
        gv, fv, c = self.gv, self.fv, self.c
        self.trail.append((pi, gv[pi], fv[pi]))
        gv[pi] = v
        if pi != self.fnet:
            fv[pi] = v
        heap, queued = [], set()
        for h in c.fanout[pi]:
            queued.add(h)
            heapq.heappush(heap, (c.level[h], h))
        op, fanin, fanout, level = c.op, c.fanin, c.fanout, c.level
        while heap:
            _, n = heapq.heappop(heap)
            fi = fanin[n]
            g = ev3(op[n], [gv[f] for f in fi])
            f = self.stuck if n == self.fnet else ev3(op[n], [fv[k] for k in fi])
            if g == gv[n] and f == fv[n]:
                continue
            self.trail.append((n, gv[n], fv[n]))
            gv[n], fv[n] = g, f
            for h in fanout[n]:
                if h not in queued:
                    queued.add(h)
                    heapq.heappush(heap, (level[h], h))
        self.implications += 1

    def _undo(self, mark):
        gv, fv, t = self.gv, self.fv, self.trail
        while len(t) > mark:
            n, g, f = t.pop()
            gv[n], fv[n] = g, f

    # ------------------------------------------------------------ search state
    def _is_d(self, n):
        g, f = self.gv[n], self.fv[n]
        return g != X and f != X and g != f

    def _detected(self):
        return any(self._is_d(p) for p in self.c.pos)

    def _xpath(self, n, memo):
        """Is there a path of nets still X (in either machine) from n to an observation point?"""
        stack = [n]
        seen = []
        while stack:
            m = stack.pop()
            r = memo.get(m)
            if r is not None:
                if r:
                    for s in seen:
                        memo[s] = True
                    return True
                continue
            memo[m] = False                       # provisional; becomes True on success
            seen.append(m)
            if self.c.is_po[m]:
                for s in seen:
                    memo[s] = True
                return True
            for h in self.c.fanout[m]:
                if (self.gv[h] == X or self.fv[h] == X) and memo.get(h) is not False:
                    stack.append(h)
        return False

    def _d_frontier(self):
        c, seen, front = self.c, {self.fnet}, []
        stack = [self.fnet]
        while stack:
            n = stack.pop()
            for g in c.fanout[n]:
                if g in seen:
                    continue
                seen.add(g)
                if self._is_d(g):
                    stack.append(g)
                elif self.gv[g] == X or self.fv[g] == X:
                    front.append(g)
        return front

    def _constraints_met(self):
        return all(self.gv[n] == v for n, v in self.constraints)

    def _objective(self):
        """-> (net, value) or None when this branch cannot detect the fault."""
        # side constraints first (e.g. a transition fault's frame-1 initial value)
        for n, v in self.constraints:
            g = self.gv[n]
            if g == 1 - v:
                return None
            if g == X:
                return (n, v)
        f, s = self.fnet, self.stuck
        g = self.gv[f]
        if g == s:
            return None                                   # site fixed at the stuck value
        if g == X:
            memo = {}
            if not self._xpath(f, memo) and not self.c.is_po[f]:
                return None
            return (f, 1 - s)
        front = self._d_frontier()
        memo = {}
        front = [n for n in front if self._xpath(n, memo)]
        if not front:
            return None
        gate = min(front, key=lambda n: self.co[n])
        op, fi = self.c.op[gate], self.c.fanin[gate]
        xs = [i for i in fi if self.gv[i] == X]
        if not xs:                                        # only the faulty machine is X here
            xs = [i for i in fi if self.fv[i] == X]
            if not xs:
                return None
        if op in NONCTRL:
            v = NONCTRL[op]
            i = min(xs, key=lambda i: self.cc1[i] if v else self.cc0[i])
            return (i, v)
        i = min(xs, key=lambda i: min(self.cc0[i], self.cc1[i]))   # XOR: either value
        return (i, 0 if self.cc0[i] <= self.cc1[i] else 1)

    def _backtrace(self, n, v):
        c, gv, fv = self.c, self.gv, self.fv
        while not self.is_pi[n]:
            op, fi = c.op[n], c.fanin[n]
            if op in INV:
                v = 1 - v
            xs = [i for i in fi if gv[i] == X] or [i for i in fi if fv[i] == X]
            if not xs:
                return None
            if op in ("BUF", "NOT"):
                n = xs[0]
                continue
            if op in NONCTRL:
                ctrl = 1 - NONCTRL[op]
                cost = self.cc0 if v == 0 else self.cc1
                if v == ctrl:                     # one input at the controlling value is enough
                    n = min(xs, key=lambda i: cost[i])
                else:                             # all inputs needed: start with the hardest
                    n = max(xs, key=lambda i: cost[i])
                continue
            # XOR/XNOR: parity of the known inputs decides what the chosen X input must be
            par = 0
            for i in fi:
                if gv[i] != X:
                    par ^= gv[i]
            n = min(xs, key=lambda i: min(self.cc0[i], self.cc1[i]))
            v = v ^ par
        return (n, v)

    # ------------------------------------------------------------ driver
    def run(self, fnet, stuck, limit=10000, constraints=()):
        """-> (verdict, cube, stats); cube = {pi index: value} for 'detected'.
        constraints: [(net, value)] the good machine must also satisfy (all of them), e.g. the
        frame-1 initial value of a transition fault. "redundant" then means: no input
        assignment detects the fault while meeting the constraints."""
        c = self.c
        self.fnet, self.stuck = fnet, stuck
        self.constraints = list(constraints)
        self.gv = list(self.base)
        self.fv = list(self.base)
        self.trail, self.implications = [], 0
        # inject: faulty machine pinned at the stuck value, propagated from the site
        self.fv[fnet] = stuck
        heap, queued = [], set()
        for h in c.fanout[fnet]:
            queued.add(h)
            heapq.heappush(heap, (c.level[h], h))
        while heap:
            _, n = heapq.heappop(heap)
            f = ev3(c.op[n], [self.fv[k] for k in c.fanin[n]])
            if f == self.fv[n]:
                continue
            self.fv[n] = f
            for h in c.fanout[n]:
                if h not in queued:
                    queued.add(h)
                    heapq.heappush(heap, (c.level[h], h))
        self.trail = []
        stack, backtracks = [], 0
        while True:
            if self._detected() and self._constraints_met():
                cube = {self.pi_pos[p]: self.gv[p] for p in c.pis if self.gv[p] != X}
                return "detected", cube, dict(backtracks=backtracks, decisions=len(stack),
                                              implications=self.implications)
            obj = self._objective()
            tgt = self._backtrace(*obj) if obj else None
            if obj and tgt is None:
                # the objective sits behind nets that are only X in the faulty machine; to stay
                # complete (a "redundant" verdict must mean exhausted), branch on any free input
                free = [p for p in c.pis if self.gv[p] == X]
                tgt = (free[0], 0) if free else None
            if tgt is not None and self.gv[tgt[0]] == X:
                mark = len(self.trail)
                self._set_pi(*tgt)
                stack.append((tgt[0], tgt[1], False, mark))
                continue
            # conflict: flip the most recent decision not yet tried both ways
            while stack:
                pi, v, flipped, mark = stack.pop()
                self._undo(mark)
                if not flipped:
                    backtracks += 1
                    if backtracks > limit:
                        return "aborted", None, dict(backtracks=backtracks,
                                                     implications=self.implications)
                    self._set_pi(pi, 1 - v)
                    stack.append((pi, 1 - v, True, mark))
                    break
            else:
                return "redundant", None, dict(backtracks=backtracks,
                                               implications=self.implications)
