"""What the records of one bundle and section 3 allow.

`Evidence` reads public files only. It bounds every event time and gives
the set of answers that is not ruled out. One answer left is a proof.
`Twins` proves the opposite: it changes the true world, runs the line
again and keeps the result only if every record of the bundle still
fits and the answer differs. Neither proof means "unproven".
"""
import csv
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from itertools import product
from physics import END, FAR, MIN, NAMES, SEC, World, progress

NEVER = FAR
SEATS = [1, 3, 1, 2]     # cars between station k and the one that must have left
ALWAYS = {"scans": ["calendar", "down", "meaning", "mix", "untracked"],
          "work": ["calendar", "down", "meaning", "mix", "untracked"], "context": []}


def table(folder, name):
    with (folder/(name+".csv")).open(encoding="utf8", newline="") as f:
        rows = csv.reader(f)
        next(rows)
        return list(rows)


class Evidence:
    def __init__(self, folder, bundle):
        self.folder, self.bundle = folder, bundle
        rows = table(folder, "clock")
        # A shift starts on the hour, and the clocks speak at its start.
        first = min(datetime.fromisoformat(r[2]) for r in rows)
        self.zero = datetime.fromtimestamp(round(first.timestamp()/3600)*3600, timezone.utc)
        self.loose = {}
        for clock, status, at in rows:
            t = self.ms(at)
            spans = self.loose.setdefault(clock, [])
            if status == "unsynced":
                spans.append([t, FAR])
            elif spans and spans[-1][1] == FAR:
                spans[-1][1] = t
        self.stops = []
        if bundle == "context":
            self.stops = [(self.ms(a), self.ms(b)) for _, a, b in table(folder, "calendar")]
            self.stops.sort()
            self.read_states()
        self.clock = World(self.stops, [], [], [], [[(0, 1.0)]]*5, [[]]*5)
        self.read_events()

    def ms(self, text):
        return round((datetime.fromisoformat(text)-self.zero).total_seconds()*1000)

    def bound(self, clock, text):
        t = self.ms(text)
        e = 30*SEC if any(a <= t < b for a, b in self.loose[clock]) else SEC
        return t-e, t+e

    # Line events ----------------------------------------------------------
    def read_events(self):
        last = [0]*5
        for s, n in table(self.folder, "scan-totals"):
            last[NAMES.index(s)] = int(n)
        self.size = cars = max(last)//2+2
        # lo, hi [station][event 0 arrive, 1 finish, 2 depart][car], real time.
        self.lo = [[[0]*cars for _ in range(3)] for _ in range(5)]
        self.hi = [[[NEVER]*cars for _ in range(3)] for _ in range(5)]
        for k in range(5):
            for n in range(cars):
                for step, e in ((0, 0), (1, 2)):
                    if 2*n+step >= last[k]:
                        self.lo[k][e][n] = END
        def seen(s, number, clock, text, kind):
            k, n = NAMES.index(s), (int(number)-1)//2
            a, b = self.bound(clock, text)
            e = kind if (int(number)-1) % 2 else 0
            self.lo[k][e][n] = max(self.lo[k][e][n], a)
            self.hi[k][e][n] = min(self.hi[k][e][n], b)
        for _, s, _, t, n in table(self.folder, "scans"):
            seen(s, n, "mes", t, 2)
        if self.bundle != "scans":
            for s, _, _, t, n in table(self.folder, "work"):
                seen(s, n, "plc", t, 1)
            for s, n in table(self.folder, "work-totals"):
                k = NAMES.index(s)
                for m in range(int(n), 2*cars):
                    e = m % 2
                    self.lo[k][e][m//2] = max(self.lo[k][e][m//2], END)
        self.release = [(0, 0)]*cars
        if self.bundle == "context":
            found = [self.bound("mes", r[2]) for r in table(self.folder, "orders")]
            self.release = (found+[(END, NEVER)]*cars)[:cars]
        self.raw = ([[x[:] for x in s] for s in self.lo], [[x[:] for x in s] for s in self.hi])
        for _ in range(4):
            self.narrow()

    def narrow(self):
        """Only rules that hold in every world. Without the calendar a
        hidden stop can stretch a move, so a move has no upper bound."""
        lo, hi, cars = self.lo, self.hi, self.size
        full = self.bundle == "context"
        p, real = self.clock.p, self.clock.real
        plus = (lambda t, d: t if t >= NEVER else real(p(t)+d)) if full else (lambda t, d: t+d)
        def raise_(k, e, n, v):
            if v > lo[k][e][n]:
                lo[k][e][n] = v
        def cap(k, e, n, v):
            if v < hi[k][e][n]:
                hi[k][e][n] = v
        for n in range(cars):
            for k in range(5):
                before = []
                if n:
                    before.append((k, n-1))
                if k:
                    before.append((k-1, n))
                for j, m in before:
                    raise_(k, 0, n, plus(lo[j][2][m], 2000))
                if not k:
                    raise_(0, 0, n, self.release[n][0])
                if full:
                    if k in (1, 3):
                        before = [(k-1, n)]
                    late = [plus(hi[j][2][m], 6000) for j, m in before]
                    if not k:
                        late.append(self.release[n][1])
                    cap(k, 0, n, max(late))
                raise_(k, 1, n, lo[k][0][n])
                raise_(k, 2, n, lo[k][1][n])
                free = 0
                if k < 4 and n >= SEATS[k]:
                    m = n-SEATS[k]
                    if k in (0, 2):
                        raise_(k, 2, n, lo[k+1][2][m])
                        free = hi[k+1][2][m]
                    else:
                        raise_(k, 2, n, lo[k][2][m])
                        if m:
                            raise_(k, 2, n, lo[k+1][2][m-1])
                        free = hi[k+1][0][m]
                cap(k, 2, n, max(hi[k][1][n], free))
                if free < lo[k][2][n]:
                    raise_(k, 1, n, lo[k][2][n])
        minus = (lambda t, d: t if t >= NEVER else self.back(t, d)) if full else (
            lambda t, d: t if t >= NEVER else t-d)
        for n in range(cars-1, -1, -1):
            for k in range(4, -1, -1):
                if n+1 < cars:
                    cap(k, 2, n, minus(hi[k][0][n+1], 2000))
                if k < 4:
                    cap(k, 2, n, minus(hi[k+1][0][n], 2000))
                if k in (1, 3) and n+1 < cars:
                    cap(k, 2, n, hi[k-1][2][n+1])
                cap(k, 1, n, hi[k][2][n])
                cap(k, 0, n, hi[k][1][n])
                if full and lo[k][0][n] < END:
                    early = self.back(lo[k][0][n], 6000)
                    if k in (1, 3):
                        raise_(k-1, 2, n, early)
                    elif k and (not n or plus(hi[k][2][n-1], 6000) < lo[k][0][n]):
                        raise_(k-1, 2, n, early)
                    elif n and (plus(hi[k-1][2][n], 6000) if k else self.release[n][1]) < lo[k][0][n]:
                        raise_(k, 2, n-1, early)

    def back(self, t, d):
        q = self.clock.p(t)-d
        t = self.clock.real(q)
        for a, b in self.stops:
            if t == b:
                return a      # either side of the stop: take the early one
        return t

    # States ---------------------------------------------------------------
    def read_states(self):
        versions = {}
        for v, code, state, at in table(self.folder, "codes"):
            versions.setdefault(self.ms(at), {})[code] = state
        self.versions = sorted(versions.items())
        self.states = [[] for _ in range(5)]
        for s, code, quality, at, n in table(self.folder, "states"):
            a, b = self.bound("plc", at)
            state = "?" if quality == "bad" else self.means(code, (a+b)//2)
            self.states[NAMES.index(s)].append((int(n), a, b, state))
        totals = dict(table(self.folder, "state-totals"))
        for k in range(5):
            self.states[k].sort()
            self.states[k].append((int(totals[NAMES[k]])+1, END, NEVER, "end"))

    def means(self, code, t):
        result = None
        for at, codes in self.versions:
            if at <= t or result is None:
                result = codes.get(code, result)
        return result

    def spoken(self, k, t):
        """States that station k may have been in at t; "?" is any."""
        rows, found = self.states[k], set()
        for (n, a, _, state), (m, _, b, _) in zip(rows, rows[1:]):
            if a <= t < b:
                found.add(state if m == n+1 else "?")
        return found or {"?"}

    # Moments --------------------------------------------------------------
    def moment(self, k, t):
        lo, hi = self.lo[k], self.hi[k]
        found = set()
        for n in range(self.size):
            if lo[0][n] > t:
                if not n:
                    found.add("empty")
                break
            if hi[2][n] <= t:
                if n+1 == self.size or hi[0][n+1] > t:
                    if n+1 == self.size or lo[2][n] <= t:
                        found.add("empty")
                continue
            if lo[2][n] <= t:
                found.add("empty")
            if hi[0][n] > t:
                found.add("empty")
            if hi[1][n] > t:
                found |= {"working", "down"}
            if lo[1][n] <= t and k < 4:
                found.add("waiting-out")
        if self.bundle != "context":
            return found
        spoken = self.spoken(k, t)
        if "Executing" in spoken and len(spoken) == 1:
            return {"working"}
        if "?" not in spoken:
            if "OutOfService" not in spoken:
                found.discard("down")
            if spoken == {"OutOfService"}:
                found.discard("working")
        if "waiting-out" in found and ("working" in found or "down" in found):
            # Work that is seen later, before the car can have left.
            car = [n for n in range(self.size) if hi[0][n] < t < lo[2][n]]
            if car and any(state == "Executing" and a > t and b < lo[2][car[0]]
                           for _, a, b, state in self.states[k]):
                found.discard("waiting-out")
        return found

    # Comparisons ----------------------------------------------------------
    def comparison(self, change, bounds):
        """Codes that this bundle cannot settle. The bundle's worlds are
        every way to give the lost `applied` rows to registered changes."""
        doubt = set(ALWAYS[self.bundle])
        doubt |= self.applied(change, bounds)
        # Section 2: no `applied` row and a number is missing.
        rows = table(self.folder, "changes")
        if (len(rows) < int(table(self.folder, "change-totals")[0][0])
                and (change, "applied") not in {(r[0], r[2]) for r in rows}):
            doubt.add("not-applied")
        if self.bundle == "context" and self.doubt_down(bounds):
            doubt.add("down")
        return sorted(doubt)

    def applied(self, change, bounds):
        rows = {int(r[4]): r for r in table(self.folder, "changes")}
        last = int(table(self.folder, "change-totals")[0][0])
        home, asked, shown = {}, {}, {}
        for n, (c, s, event, at, _) in rows.items():
            home[c] = NAMES.index(s)
            if event == "applied":
                a, b = self.bound("gateway", at)
                shown[c] = a-3*SEC, b
            else:
                asked[c] = n
        lost = [n for n in range(1, last+1) if n not in rows]
        when = {}
        for n in lost:
            a = next((self.bound("gateway", rows[m][3])[0] for m in range(n-1, 0, -1) if m in rows), 0)
            b = next((self.bound("gateway", rows[m][3])[1] for m in range(n+1, last+1) if m in rows), END)
            when[n] = a-3*SEC, b
        cuts = [-FAR]+list(bounds)+[FAR]
        def places(a, b):
            return [i for i in range(5) if a < cuts[i+1] and b >= cuts[i]]
        steps = self.steps(bounds) if self.bundle == "context" else None
        free = [c for c in asked if c not in shown]
        worlds = set()
        def visit(i, taken, at):
            if i == len(lost):
                options = [places(*shown[c]) for c in shown]+[[x] for x in at.values()]
                names = list(shown)+list(at)
                for pick in product(*options):
                    spot = dict(zip(names, pick))
                    extra = 0
                    if steps:
                        used = [[0]*5 for _ in range(5)]
                        for c, x in spot.items():
                            used[home[c]][x] += 1
                        rest = [[steps[k][x]-used[k][x] for x in range(5)] for k in range(5)]
                        if min(min(x) for x in rest) < 0:
                            continue
                        extra = any(rest[k][x] for k in range(5) for x in (1, 2, 3))
                    worlds.add((any(c != change and x in (1, 2, 3) for c, x in spot.items()),
                                spot.get(change) != 2, bool(extra)))
                return
            for c in free:
                if c not in taken and asked[c] < lost[i]:
                    for x in places(*when[lost[i]]):
                        visit(i+1, taken | {c}, {**at, c: x})
        visit(0, frozenset(), {})
        if not worlds:
            raise ValueError("no world fits the change rows")
        return {code for i, code in enumerate(("overlap", "not-applied", "untracked"))
                if len({w[i] for w in worlds}) > 1}

    def steps(self, bounds):
        """Setting operations per station in the five parts of the shift."""
        result = []
        reads = [[] for _ in range(5)]
        for s, count, at in table(self.folder, "settings"):
            reads[NAMES.index(s)].append((self.ms(at), int(count)))
        for rows in reads:
            rows.sort()
            marks = [rows[0][1]]
            for x in bounds:
                before = [c for t, c in rows if t < x][-1]
                after = [c for t, c in rows if t >= x][0]
                if before != after:
                    raise ValueError("a setting moved at a bound")
                marks.append(after)
            marks.append(rows[-1][1])
            result.append([b-a for a, b in zip(marks, marks[1:])])
        return result

    def doubt_down(self, bounds):
        sides = (bounds[0], bounds[1]), (bounds[2], bounds[3])
        sure = maybe = False
        for rows in self.states:
            sums = []
            for x, y in sides:
                least = most = 0
                for (n, a0, a1, state), (m, b0, b1, _) in zip(rows, rows[1:]):
                    if a0 >= y or b1 <= x:
                        continue
                    known = m == n+1 and state != "?"
                    if known and state != "OutOfService":
                        continue
                    most += max(0, min(b1, y)-max(a0, x))
                    if known:
                        least += max(0, min(b0, y)-max(a1, x))
                sums.append((least, most))
            (a, b), (c, d) = sums
            sure |= max(a-d, c-b) > 60*SEC
            maybe |= max(b-c, d-a) > 60*SEC
        return maybe and not sure


class Twins:
    """Other worlds with the same records, built from the true one."""

    def __init__(self, shift, evidence):
        self.shift, self.w, self.e = shift, shift.world, evidence
        w, n = self.w, evidence.size
        lo, hi = evidence.raw
        # Record bounds as p time, for every event of every station.
        def low(t):
            return w.p(t)
        def high(t):
            return FAR if t >= NEVER else w.p(t)
        self.lo = [[[low(t) for t in e] for e in s] for s in lo]
        self.hi = [[[high(t) for t in e] for e in s] for s in hi]
        self.n = n
        self.free = evidence.bundle == "scans"

    def differ(self, k, t):
        """A verified world with another answer at (k, t), or None."""
        w, q = self.w, self.w.p(t)
        truth = w.answer(k, t)
        a, f, d = (x[k] for x in (w.arrive, w.done, w.leave))
        n = bisect_right(a, q)-1
        tries = []
        if truth in ("working", "down"):
            tries.append(lambda: self.flip(k, n, t, truth))
            if self.e.bundle == "context":
                tries += [lambda i=i, end=end: self.slide(k, i, end, t, truth)
                          for i, x in enumerate(w.down_p[k]) if x[1] > q-MIN and x[0] < q+MIN
                          for end in (0, 1)]
        if truth == "waiting-out":
            tries.append(lambda: self.shifted([(k, 1, n, d[n])], +1, k, t))
            tries.append(lambda: self.shifted([(k, 1, n, q+SEC)], +1, k, t))
            if self.e.bundle != "context":
                calm = [x for (s, e), x in zip(w.down_p[k], w.downs[k]) if e <= a[n] or s >= d[n]]
                calm = w.downs[:k]+[calm]+w.downs[k+1:]
                tries.append(lambda: self.shifted([(k, 1, n, d[n])], +1, k, t, calm))
        if truth != "empty":
            tries += [lambda: self.shifted([(k, 0, n, q+SEC)], +1, k, t),
                      lambda: self.shifted([(k, 2, n, q-SEC)], -1, k, t),
                      lambda: self.shifted([(k, 1, n, q-SEC)], -1, k, t)]
        else:
            tries += [lambda: self.shifted([(k, 0, n+1, q-SEC)], -1, k, t)]
            if n >= 0:
                tries += [lambda: self.shifted([(k, 2, n, q+SEC)], +1, k, t)]
        for attempt in tries:
            new = attempt()
            if new:
                return new
        return None

    def hidden(self, k, t):
        """Real time around t in which nothing is said about the state."""
        if self.e.bundle != "context":
            return -FAR, FAR
        rows = self.shift.codes[k]
        seen = [i for i, x in enumerate(rows) if x[3]]
        j = bisect_right([rows[i][0] for i in seen], t)
        i = seen[j-1]
        end = rows[seen[j]] if j < len(seen) else [END, "", "good", True]
        stop = seen[j] if j < len(seen) else len(rows)
        lost = stop-i-1
        # Lost rows can be a cut cable right after the last row that is
        # there. A "bad" row next needs one more lost row before it.
        if rows[i][2] == "bad" and not lost:
            return rows[i][0], end[0]
        if lost >= (2 if end[2] == "bad" else 1):
            return rows[i][0]+lost+1, end[0]-1
        return None

    def flip(self, k, n, t, truth):
        room = self.hidden(k, t)
        if not room or t-SEC <= room[0] or t+SEC >= room[1]:
            return None
        w = self.w
        x, y = w.p(t-SEC), w.p(t+SEC)
        downs = []
        for (a, b), (_, _, what) in zip(w.down_p[k], w.downs[k]):
            if truth == "down" and a <= w.p(t) < b:
                downs += [(a, x-a, what)] if x > a else []
                downs += [(y, b-y, what)] if b > y else []
            else:
                downs.append((a, b-a, what))
        if truth == "working":
            downs.append((x, y-x, "fault"))
            if y >= w.done[k][n]:
                return None
        new = w.downs[:k]+[sorted(downs)]+w.downs[k+1:]
        return self.settle((w.arrive, w.done, w.leave), new, k, t)

    def slide(self, k, i, end, t, truth):
        """The failure starts or ends on the other side of t. Its state row
        moves with it, as far as a loose clock allows."""
        w = self.w
        span = list(w.down_p[k][i])
        old = w.real(span[end])
        new = t+SEC if (old < t) else t-SEC
        if (truth == "down") != (w.down_real(k)[i][0] <= t < w.down_real(k)[i][1]):
            return None
        span[end] = w.p(new)
        if span[0] >= span[1]:
            return None
        rows = [x[:] for x in self.shift.codes[k]]
        at = next((j for j, x in enumerate(rows) if x[0] == old), None)
        if at is None:
            return None
        rows[at][0] = new
        for j in range(at+1, len(rows)):
            rows[j][0] = max(rows[j][0], rows[j-1][0]+1)
        for j in range(at-1, -1, -1):
            rows[j][0] = min(rows[j][0], rows[j+1][0]-1)
        limits = {x[0]: x for x in self.e.states[k]}
        for j, row in enumerate(rows):
            if row[3] and not limits[j+1][1] <= row[0] <= limits[j+1][2]:
                return None
        downs = [(a, b-a, x[2]) for (a, b), x in zip(w.down_p[k], w.downs[k])]
        downs[i] = span[0], span[1]-span[0], downs[i][2]
        codes = self.shift.codes[:k]+[rows]+self.shift.codes[k+1:]
        return self.settle((w.arrive, w.done, w.leave), w.downs[:k]+[downs]+w.downs[k+1:],
                           k, t, codes)

    # Moving events ----------------------------------------------------------
    def shifted(self, wishes, sign, k, t, downs=None):
        w = self.w
        x = {}
        old = w.arrive, w.done, w.leave
        def get(v):
            return x.get(v, old[v[1]][v[0]][v[2]])
        def ends(k, n):
            """What a departure must not come before."""
            r = [(k, 1, n)]
            if k in (0, 2) and n:
                r.append((k+1, 2, n-1))
            if k in (1, 3) and n >= SEATS[k]:
                m = n-SEATS[k]
                r.append((k, 2, m))
                if m:
                    r.append((k+1, 2, m-1))
            return r
        def sources(k, n):
            r = [] if k in (1, 3) else [(k, 2, n-1)] if n else []
            return r+([(k-1, 2, n)] if k else [])
        def near(k, e, n):
            """Rules (upper or lower) that touch this event."""
            rules = [("d", k, n), ("a", k, n)]
            if e == 2:
                rules += [("a", k, n+1), ("a", k+1, n)]
                if k:
                    rules.append(("d", k-1, n+SEATS[k-1]+(k in (2, 4))))
                if k in (1, 3):
                    rules.append(("d", k, n+SEATS[k]))
            return [r for r in rules if r[1] < 5 and r[2] < self.n]
        todo = []
        def put(v, value):
            if sign*(value-get(v)) <= 0:
                return True
            k, e, n = v
            loose = e == 1 and self.free
            if not loose and not self.lo[k][e][n] <= value <= self.hi[k][e][n]:
                return False
            x[v] = value
            todo.append(v)
            return True
        for v in wishes:
            if not put(v[:3], v[3]):
                return None
        steps = 0
        while todo:
            steps += 1
            if steps > 3000:
                return None
            for kind, k1, n1 in near(*todo.pop()):
                if kind == "d":
                    d, a = (k1, 2, n1), (k1, 0, n1)
                    need = ends(k1, n1)
                    f = need[0]
                    if get(f) < get(a)+SEC:
                        if not (put(f, get(a)+SEC) if sign > 0 else put(a, get(f)-SEC)):
                            return None
                    for v in need:
                        if get(v) > get(d):
                            if not (put(d, get(v)) if sign > 0 else put(v, get(d))):
                                return None
                    top = max(get(v) for v in need)
                    if top < get(d):
                        # Finish may be later for free if nothing records it.
                        if self.free or self.lo[k1][1][n1] <= get(d) <= self.hi[k1][1][n1]:
                            if sign > 0:
                                if not put(f, get(d)):
                                    return None
                            elif (k1, 1, n1) in {v[:3] for v in wishes}:
                                if not put(d, top):
                                    return None
                            else:
                                x[f] = get(d)
                        elif sign < 0:
                            if not put(d, top):
                                return None
                        elif not any(put(v, get(d)) for v in need):
                            return None
                else:
                    a = k1, 0, n1
                    need = sources(k1, n1)
                    for v in need:
                        if get(a) < get(v)+2000:
                            if not (put(a, get(v)+2000) if sign > 0 else put(v, get(a)-2000)):
                                return None
                    top = max([get(v)+6000 for v in need]+([w.release[n1]] if not k1 else []))
                    if get(a) > top:
                        if sign < 0:
                            if not put(a, top):
                                return None
                        elif not any(put(v, get(a)-6000) for v in need):
                            return None
                    if not k1 and get(a) < w.release[n1]:
                        return None
        size = max([v[2] for v in x], default=0)+1
        new = tuple([col[:] for col in part] for part in old)
        for (a, e, n), value in x.items():
            new[e][a][n] = value
        assert size <= len(old[0][0])
        return self.settle(new, downs or w.downs, k, t)

    def settle(self, times, downs, k, t, codes=None):
        """Fit work and move times to the wished times, run and check."""
        w = self.w
        arrive, done, leave = times
        draft = World(w.stops, w.release, w.work, w.move, w.rates, downs)
        work = [col[:] for col in w.work]
        move = [col[:] for col in w.move]
        cars = len(w.release)
        for j in range(5):
            same = downs[j] is w.downs[j]
            for n in range(cars):
                if not same or (arrive[j][n], done[j][n]) != (w.arrive[j][n], w.done[j][n]):
                    work[j][n] = progress(draft.lines[j], arrive[j][n], done[j][n])-1e-3
                    if work[j][n] < 500:
                        return None
        if arrive is not w.arrive:
            for j in range(5):
                for n in range(1, cars):
                    source = leave[0][n-1] if not j else leave[j-1][n] if j in (1, 3) else max(
                        leave[j-1][n], leave[j][n-1])
                    m = arrive[j][n]-source
                    if m < 2000 or m > 6000:
                        if j or arrive[j][n] != w.release[n] or m < 2000:
                            return None
                        m = 2000
                    move[j][n] = m
        new = World(w.stops, w.release, work, move, w.rates, downs).run()
        if (new.arrive, new.done, new.leave) != tuple(times):
            return None
        return new if self.fits(new, codes or self.shift.codes) and new.answer(k, t) != w.answer(k, t) else None

    def fits(self, new, codes):
        """Every record of the bundle also describes the new world."""
        for k in range(5):
            for e, part in enumerate((new.arrive, new.done, new.leave)):
                if e == 1 and self.free:
                    continue
                if part[k] is not (self.w.arrive, self.w.done, self.w.leave)[e][k]:
                    for t, a, b in zip(part[k], self.lo[k][e], self.hi[k][e]):
                        if not a <= t <= b:
                            return False
        return self.e.bundle != "context" or speaks(self.shift, new, codes)


def speaks(shift, new, codes):
    """Do the state rows that are there hold in world `new`?"""
    for k, rows in enumerate(codes):
        downs = new.down_real(k)
        starts = [a for a, _ in downs]
        busy = [new.real(a) for a in new.arrive[k]]
        for i, (t, code, quality, kept) in enumerate(rows):
            if not kept or quality == "bad" or t >= END:
                continue
            nxt = rows[i+1] if i+1 < len(rows) else [END, "", "good", True]
            end = nxt[0] if nxt[3] else t+1
            state = shift.meaning[0][1][code]
            for at, names in shift.meaning:
                if at <= t:
                    state = names[code]
            j = bisect_left(starts, end)
            hit = [(a, b) for a, b in downs[max(0, j-2):j] if b > t]
            if state == "OutOfService":
                if not any(a <= t and b >= end for a, b in hit):
                    return False
                continue
            if hit:
                return False
            if state == "Executing":
                n = bisect_right(busy, t)-1
                if n < 0 or new.real(new.done[k][n]) < end and not any(
                        s0 == end for s0, _ in new.stops):
                    return False
    return True


def judge(shift, evidence, twins, k, t):
    """possible_* for one moment."""
    left = evidence.moment(k, t)
    truth = shift.world.answer(k, t)
    if truth not in left:
        raise ValueError(f"the proof lost the truth: {shift.id} {k} {t} {truth} {left}")
    if len(left) == 1:
        return truth
    return "either" if twins.differ(k, t) else "unproven"
