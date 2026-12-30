"""The line, and the same day run again. Times are integer milliseconds.

"p" time is production time: real time with the planned stops cut out.
Everything halts in a planned stop, so the line is simulated in p time.
"""
from bisect import bisect_left, bisect_right
from math import ceil

SEC, MIN = 1000, 60000
END = 360*MIN
WINDOW = 20*MIN
MOVE = 2000, 6000
FAR = 10**12
NAMES = ["S1", "S2", "S3", "S4", "S5"]
BUFFER = [0, 0, 3, 0, 2]
SPEEDS = (0.95, 30*SEC), (0.90, 60*SEC)
HORIZONS = 5, 15, 30


def finish(line, a, work):
    starts, rates = line
    i = bisect_right(starts, a)-1
    while True:
        r = rates[i]
        end = starts[i+1] if i+1 < len(starts) else FAR
        if r and a+work/r <= end:
            return ceil(a+work/r-1e-6)
        work -= (end-a)*r
        a = end
        i += 1


def progress(line, a, b):
    """Work done between a and b."""
    starts, rates = line
    i = bisect_right(starts, a)-1
    total = 0.0
    while a < b:
        end = starts[i+1] if i+1 < len(starts) else FAR
        total += (min(end, b)-a)*rates[i]
        a = end
        i += 1
    return total


def pace(rates, downs, fast=None):
    """Work rate over time for one station. fast = (from, to, factor)."""
    ends = []
    for a, repair, _ in downs:
        line = [0], [1.0]
        if fast:
            line = [0, fast[0], fast[1]], [1.0, 1/fast[2], 1.0]
        ends.append((a, finish(line, a, repair)))
    cuts = {0} | {a for a, _ in rates} | {x for e in ends for x in e}
    if fast:
        cuts |= {fast[0], fast[1]}
    starts, speed, j = sorted(cuts), [], 0
    times = [a for a, _ in rates]
    for c in starts:
        while j < len(ends) and ends[j][1] <= c:
            j += 1
        if j < len(ends) and ends[j][0] <= c:
            speed.append(0)
            continue
        r = rates[bisect_right(times, c)-1][1]
        speed.append(r/fast[2] if fast and fast[0] <= c < fast[1] else r)
    return (starts, speed), ends


class World:
    """stops: real (from, to). release: p. work, move: [station][car].
    rates: [station][(p, rate)]. downs: [station][(p, repair time, kind)]."""

    def __init__(self, stops, release, work, move, rates, downs):
        self.stops, self.release = stops, release
        self.work, self.move, self.rates, self.downs = work, move, rates, downs
        self.lines, self.down_p = [], []
        for k in range(5):
            line, ends = pace(rates[k], downs[k])
            self.lines.append(line)
            self.down_p.append(ends)

    def p(self, real):
        cut = 0
        for a, b in self.stops:
            if real >= b:
                cut += b-a
            elif real > a:
                return a-cut
        return real-cut

    def real(self, p):
        for a, b in self.stops:
            if p < a:
                break
            p += b-a
        return p

    def run(self):
        table = [[] for _ in range(5)], [[] for _ in range(5)], [[] for _ in range(5)]
        advance(self, self.lines, table, 0, FAR)
        self.arrive, self.done, self.leave = table
        return self

    def down_real(self, k):
        return [(self.real(a), self.real(b)) for a, b in self.down_p[k]]

    def answer(self, k, t):
        """What station k really does at real time t."""
        q = self.p(t)
        n = bisect_right(self.arrive[k], q)-1
        if n < 0 or self.leave[k][n] <= q:
            return "empty"
        if self.done[k][n] <= q:
            return "waiting-out"
        if any(a <= q < b for a, b in self.down_p[k]):
            return "down"
        return "working"


def advance(w, lines, table, n, until):
    """Append cars from n on, until one leaves the line at `until` or later."""
    (a0, a1, a2, a3, a4), (f0, f1, f2, f3, f4), (d0, d1, d2, d3, d4) = table
    m0, m1, m2, m3, m4 = w.move
    w0, w1, w2, w3, w4 = w.work
    l0, l1, l2, l3, l4 = lines
    for n in range(n, len(w.release)):
        a = max(d0[-1]+m0[n], w.release[n]) if n else w.release[0]
        f = finish(l0, a, w0[n])
        d = max(f, d1[-1]) if n else f
        a0.append(a); f0.append(f); d0.append(d)
        a = d+m1[n]
        f = finish(l1, a, w1[n])
        # The seat of car n-3 is free once that car starts to move to S3.
        d = f if n < 3 else max(f, d1[n-3], d2[n-4] if n > 3 else 0)
        a1.append(a); f1.append(f); d1.append(d)
        a = (max(d, d2[-1]) if n else d)+m2[n]
        f = finish(l2, a, w2[n])
        d = max(f, d3[-1]) if n else f
        a2.append(a); f2.append(f); d2.append(d)
        a = d+m3[n]
        f = finish(l3, a, w3[n])
        d = f if n < 2 else max(f, d3[n-2], d4[n-3] if n > 2 else 0)
        a3.append(a); f3.append(f); d3.append(d)
        a = (max(d, d4[-1]) if n else d)+m4[n]
        f = finish(l4, a, w4[n])
        a4.append(a); f4.append(f); d4.append(f)
        if f >= until:
            break


def gains(w, start, stop, k, factor):
    """Car-ms that later cars get when station k is faster in [start, stop)."""
    a, b = w.p(start), w.p(stop)
    limits = [w.p(stop+h*MIN) for h in HORIZONS]
    line, _ = pace(w.rates[k], w.downs[k], (a, b, factor))
    lines = w.lines[:k]+[line]+w.lines[k+1:]
    out = w.leave[4]
    first = bisect_left(out, a)
    table = tuple([col[max(0, first-6):first] for col in part]
                  for part in (w.arrive, w.done, w.leave))
    # Keep car numbers: pad what is not needed.
    pad = max(0, first-6)
    table = tuple([[0]*pad+col for col in part] for part in table)
    advance(w, lines, table, first, limits[-1])
    total = [0]*len(limits)
    new = table[2][4]
    for n in range(first, len(new)):
        own = w.done[k][n]-finish(line, w.arrive[k][n], w.work[k][n])
        for i, h in enumerate(limits):
            total[i] += max(0, min(out[n], h)-min(new[n], h)-own)
    return total


def label(values, limit):
    order = sorted(range(5), key=lambda k: -values[k])
    top, second = values[order[0]], values[order[1]]
    if top <= limit:
        return "none"
    return NAMES[order[0]] if 2*second < top else "shared"


def window_truth(w, start):
    """{horizon: label or None when the two speeds disagree}, gains at 15 min."""
    stop = start+WINDOW
    found = {h: [] for h in HORIZONS}
    kept = []
    for factor, limit in SPEEDS:
        table = [gains(w, start, stop, k, factor) for k in range(5)]
        for i, h in enumerate(HORIZONS):
            found[h].append(label([g[i] for g in table], limit))
        kept.append([g[1] for g in table])
    return {h: v[0] if v[0] == v[1] else None for h, v in found.items()}, kept


def stopped(w, start, minutes=15):
    return any(a < start+WINDOW+minutes*MIN and b > start for a, b in w.stops)


def shift_truth(windows):
    """windows: [(start, label or None)] in time order; None is left out."""
    asked = [(t, x) for t, x in windows if x]
    seen = [(t, x) for t, x in asked if x != "shared"]
    runs = []
    for t, x in seen:
        if runs and runs[-1][0] == x:
            runs[-1][1].append(t)
        else:
            runs.append((x, [t]))
    long = [r for r in runs if len(r[1]) >= 3 and r[0] != "none"]
    moves = [(x, y) for x, y in zip(long, long[1:]) if x[0] != y[0]]
    if len(moves) == 1:
        x, y = moves[0]
        return dict(truth="moved", **{"from": x[0], "to": y[0]},
                    after=x[1][-1], before=y[1][0]+WINDOW)
    if not moves and asked:
        for s in NAMES:
            if (4*sum(x == s for _, x in asked) >= 3*len(asked)
                    and all(r[0] == s for r in long)):
                return dict(truth="stayed")
    return None
