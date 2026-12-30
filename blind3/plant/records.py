"""What the plant writes down, with the guarantees of section 3."""
import csv
import io
import random
from bisect import bisect_left, bisect_right
from datetime import timedelta
from physics import END, MIN, NAMES, BUFFER, SEC

BUNDLES = ["scans", "work", "context"]
FILES = {
    "scans": {
        "line": "station,position,bufferBefore",
        "scans": "unit,station,step,scannedAt,scanNumber",
        "scan-totals": "station,last",
        "changes": "changeId,station,event,at,changeNumber",
        "change-totals": "last",
        "clock": "clock,status,at",
        "moments": "momentId,station,at",
        "windows": "windowId,from,to",
        "shifts": "shiftId",
        "comparisons": "comparisonId,changeId,beforeFrom,beforeTo,afterFrom,afterTo"},
    "work": {
        "work": "station,unit,step,at,workNumber",
        "work-totals": "station,last"},
    "context": {
        "states": "station,code,quality,at,stateNumber",
        "state-totals": "station,last",
        "codes": "version,code,state,from",
        "calendar": "kind,from,to",
        "orders": "unit,model,releasedAt",
        "settings": "station,count,at"}}
SAFE = 185*SEC
OUT, RUN, IDLE, OFF = "OutOfService", "Executing", "NotExecuting", "NotAvailable"


class Epoch:
    def __init__(self, start):
        self.start = start

    def text(self, t):
        return (self.start+timedelta(milliseconds=t)).isoformat(timespec="milliseconds")[:-6]+"Z"


class Clock:
    def __init__(self, rng, holes):
        self.loose = holes
        self.steps, t = [], -MIN
        while t < END+10*MIN:
            self.steps.append((t, rng.randrange(-900, 901)))
            t += rng.randrange(8*MIN, 40*MIN)
        self.wild = []
        for u, v in holes:
            t = u+31*SEC
            while t < v-31*SEC:
                self.wild.append((t, v-31*SEC, rng.choice([-1, 1])*rng.randrange(3*SEC, 29*SEC)))
                t += rng.randrange(1*MIN, 6*MIN)

    def read(self, t):
        for a, b, off in reversed(self.wild):
            if a <= t < b:
                return t+off
        return t+self.steps[bisect_right(self.steps, (t, 10**9))-1][1]

    def rows(self, name):
        rows = [(name, "synced", self.read(0))]
        for u, v in self.loose:
            rows += [(name, "unsynced", self.read(u)), (name, "synced", self.read(v))]
        return rows


def pieces(w, k):
    """(from, to) in real time where work goes on, per car."""
    line, rate = w.lines[k]
    result = []
    cuts = [a for a, _ in w.stops]
    for a, f in zip(w.arrive[k], w.done[k]):
        edges = [a]+line[bisect_right(line, a):bisect_left(line, f)]+[f]
        edges = sorted(set(edges) | {w.p(c) for c in cuts if a < w.p(c) < f})
        run = []
        for x, y in zip(edges, edges[1:]):
            if rate[bisect_right(line, x)-1]:
                rx = w.real(x)
                ry = w.real(y)
                for s0, s1 in w.stops:
                    if ry == s1:
                        ry = s0
                run.append((rx, ry))
        joined = []
        for x, y in run:
            if joined and joined[-1][1] == x:
                joined[-1] = joined[-1][0], y
            else:
                joined.append((x, y))
        result.append(joined)
    return result


class Shift:
    def __init__(self, plan, seed, index, ident, start):
        self.plan, self.world, self.id = plan, plan.world, ident
        self.epoch = Epoch(start)
        self.key = f"{seed}|records|{index}"
        for attempt in range(60):
            self.rng = random.Random(f"{self.key}|{attempt}")
            try:
                self.observe()
                return
            except LookupError:
                pass
        raise RuntimeError("cannot observe "+ident)

    # Helpers --------------------------------------------------------------
    def inside(self, a, b):
        return any(x < b and a < y for x, y in self.plan.spans)

    def near(self, *times):
        return any(abs(t-x) <= SAFE for t in times for x in self.plan.bounds)

    def name(self, letter, size=8):
        return letter+"".join(self.rng.choices("0123456789abcdef", k=size))

    def cut(self, times, kept, longest, want=False):
        """Drop one run of rows. want=True asks for a run inside an interval."""
        n = len(times)
        for _ in range(400):
            size = self.rng.randrange(1, longest+1)
            i = self.rng.randrange(1, max(2, n-size+1))
            j = i+size
            if j > n or not all(kept[i-1:j+1]):
                continue
            around = (times+[END])[i-1:j+1]
            if self.near(*around) or self.inside(around[0], around[-1]) != want:
                continue
            if want and not self.want[0] < times[i] < self.want[1]:
                continue
            if want and not times[j-1] < self.want[1]:
                continue
            kept[i:j] = [False]*size
            return True
        return False

    def holes(self):
        """Loose clock time, away from every comparison."""
        r, result = self.rng, []
        free = [(3*MIN, self.plan.comps[0]["bounds"][0])]
        for a, b in zip(self.plan.comps, self.plan.comps[1:]):
            free.append((a["bounds"][3], b["bounds"][0]))
        free.append((self.plan.comps[-1]["bounds"][3], END-2*MIN))
        for a, b in free:
            a, b = a+MIN, b-MIN
            if b-a > 5*MIN and r.random() < .3:
                d = r.randrange(5*MIN, min(b-a, 25*MIN)+1)
                u = r.randrange(a, b-d+1)
                result.append((u, u+d))
        return result

    # Records --------------------------------------------------------------
    def observe(self):
        r, w = self.rng, self.world
        self.clocks = {c: Clock(r, self.holes()) for c in ("mes", "plc", "gateway")}
        mes, plc, gate = (self.clocks[c].read for c in ("mes", "plc", "gateway"))
        cars = bisect_left([w.real(x) for x in w.release], END)
        self.units = []
        while len(self.units) < len(w.release):
            u = self.name("U").upper()
            if u not in self.units:
                self.units.append(u)
        self.rows = {name: [] for g in FILES.values() for name in g}
        out = self.rows
        for k in range(5):
            out["line"].append((NAMES[k], k+1, BUFFER[k]))
        for n in range(cars):
            out["orders"].append((self.units[n], self.plan.models[n], ("t", mes(w.real(w.release[n])))))

        # Scans and work: events by station, in true order.
        self.scan, self.job = [], []
        gaps = [c for c in self.plan.comps if "gaps" in c["wish"]]
        for k in range(5):
            events = []
            for n, (a, d) in enumerate(zip(w.arrive[k], w.leave[k])):
                events += [(w.real(a), n, "arrive"), (w.real(d), n, "depart")]
            self.scan.append([[e, True] for e in events if e[0] < END])
            events = []
            for n, (a, f) in enumerate(zip(w.arrive[k], w.done[k])):
                events += [(w.real(a), n, "start"), (w.real(f), n, "finish")]
            self.job.append([[e, True] for e in events if e[0] < END])
        flags = [[True]*len(x) for x in self.scan]
        times = [[e[0] for e, _ in x] for x in self.scan]
        for c in gaps:
            b0, b1, a0, a1 = c["bounds"]
            for i in range(r.randrange(1, 3)):
                self.want = r.choice([(b0, b1), (a0, a1)])
                k = r.randrange(5)
                if not self.cut(times[k], flags[k], 3, True) and not i:
                    raise LookupError
        for _ in range(r.randrange(8, 20)):
            k = r.randrange(5)
            self.cut(times[k], flags[k], 3)
        for k in range(5):
            for i, ((t, n, step), _) in enumerate(self.scan[k]):
                self.scan[k][i][1] = flags[k][i]
                if flags[k][i]:
                    out["scans"].append((self.units[n], NAMES[k], step, ("t", mes(t)), i+1))
            out["scan-totals"].append((NAMES[k], len(self.scan[k])))
            size = len(self.job[k])
            for _ in range(r.randrange(2, 8)):
                i = r.randrange(1, size)
                for j in range(i, min(size, i+r.choice([1, 1, 2, 3, 4]))):
                    self.job[k][j][1] = False
            for i, ((t, n, step), kept) in enumerate(self.job[k]):
                if kept:
                    out["work"].append((NAMES[k], self.units[n], step, ("t", plc(t)), i+1))
            out["work-totals"].append((NAMES[k], size))

        # Changes and settings.
        rows = self.plan.log
        where = {c["id"]: c["station"] for c in self.plan.changes}
        for i, (t, c, event, kept) in enumerate(rows):
            if kept:
                out["changes"].append((c, NAMES[where[c]], event, ("t", gate(t)), i+1))
        out["change-totals"].append((len(rows),))
        for k in range(5):
            steps = sorted([c["applied"] for c in self.plan.changes if c["station"] == k and c["applied"]]
                           + [a["at"] for a in self.plan.adjust if a["station"] == k and a["counted"]])
            first = r.randrange(3, 900)
            times = list(range(r.randrange(1, MIN), END, MIN))
            kept = [True]*len(times)
            for _ in range(r.randrange(2, 7)):
                self.cut(times, kept, 6)
            for t, keep in zip(times, kept):
                if keep:
                    out["settings"].append((NAMES[k], first+bisect_right(steps, t), ("t", plc(t))))

        for c in ("mes", "plc", "gateway"):
            out["clock"] += [(n, s, ("t", t)) for n, s, t in self.clocks[c].rows(c)]
        for a, b in w.stops:
            out["calendar"].append((r.choice(["break", "planned-maintenance"]), ("t", a), ("t", b)))
        self.states(plc)

    def states(self, plc):
        r, w, out = self.rng, self.world, self.rows
        codes = r.sample(range(100, 1000), 9)
        first = dict(zip(codes, [RUN, RUN, IDLE, IDLE, IDLE, OUT, OUT, OUT, OFF]))
        self.meaning = [(0, first)]
        odd = None
        for t, real in self.plan.versions:
            new = dict(first)
            if real:
                odd = r.choice([codes[1], codes[4], codes[7]])
                new[odd] = r.choice([s for s in (RUN, IDLE, OUT) if s != first[odd]])
            self.meaning.append((t, new))
        for v, (t, table) in enumerate(self.meaning):
            for c in sorted(table):
                out["codes"].append((v+1, c, table[c], ("t", t)))
        turn = self.meaning[1][0] if len(self.meaning) > 1 else None

        def pick(state, a, b, last):
            table = self.meaning[-1][1] if turn is not None and a >= turn else first
            avoid = {last}
            if turn is not None and a < turn+MIN and b > turn-MIN:
                avoid.add(odd)
            return r.choice([c for c in sorted(table) if table[c] == state and c not in avoid])

        self.hands = [r.random() < .3 for _ in range(5)]
        self.codes = []
        for k in range(5):
            spans = []
            down = [d for d in w.down_real(k) if d[0] < END]
            spans += [(a, b, OUT) for a, b in down]
            for a, b in w.stops:
                for x, y in down:
                    if x < b and y > a:
                        a = max(a, y) if x <= a else a
                        b = min(b, x) if x > a else b
                if a < b:
                    spans.append((a, b, OFF))
            if not self.hands[k]:
                for run in pieces(w, k):
                    for i, (a, b) in enumerate(run):
                        x = a+r.randrange(200, 2500)
                        y = b if r.random() < .8 else a+int((b-a)*r.uniform(.4, .9))
                        if y-x > 1500 and x < END:
                            spans.append((x, y, RUN))
            spans.sort()
            rows, t, last = [], 0, None
            for a, b, state in spans+[(END, END, IDLE)]:
                if a > t:
                    last = pick(IDLE, t, a, last)
                    rows.append([t, last, "good", True])
                if b > a and a < END:
                    last = pick(state, a, b, last)
                    rows.append([a, last, "good", True])
                t = b
            rows = [x for x in rows if x[0] < END]
            self.codes.append(rows)
        for c in self.plan.comps:
            if c["veil"] == "bad":
                b0, b1, a0, a1 = c["bounds"]
                lo, hi = r.choice([(b0, b1), (a0, a1)])
                self.cable(r.randrange(5), lo+SAFE, hi-SAFE, r.randrange(130*SEC, 230*SEC), True)
        for _ in range(r.randrange(1, 4)):
            self.cable(r.randrange(5), 3*MIN, END-3*MIN, r.randrange(40*SEC, 400*SEC), False)
        for k, rows in enumerate(self.codes):
            times = [x[0] for x in rows]
            kept = [True]*len(rows)
            for _ in range(r.randrange(2, 8)):
                self.cut(times, kept, 4)
            if r.random() < .3:
                self.sliver(times, kept, rows)
            for i, (t, code, quality, _) in enumerate(rows):
                rows[i][3] = kept[i]
                if kept[i]:
                    out["states"].append((NAMES[k], code, quality, ("t", plc(t)), i+1))
            out["state-totals"].append((NAMES[k], len(rows)))

    def sliver(self, times, kept, rows):
        """One lost row inside an interval that can hide only seconds."""
        fits = [i for i in range(1, len(times)-1) if times[i+1]-times[i-1] < 25*SEC
                and self.inside(times[i-1], times[i+1]) and not self.near(*times[i-1:i+2])
                and all(kept[i-1:i+2]) and all(x[2] == "good" for x in rows[i-1:i+2])]
        if fits:
            kept[self.rng.choice(fits)] = False

    def cable(self, k, lo, hi, width, want):
        """The connection to a station is lost for a while."""
        for _ in range(300):
            if hi-width <= lo:
                break
            a = self.rng.randrange(lo, hi-width)
            b = a+width
            if self.near(a, b) or self.inside(a, b) != want:
                continue
            rows = self.codes[k]
            i, j = bisect_left(rows, [a]), bisect_left(rows, [b])
            around = [x[0] for x in rows[max(0, i-1):i+1]+rows[j-1:j+1]]
            if any(abs(t-a) < SEC or abs(t-b) < SEC for t in around):
                continue
            if any(x[2] == "bad" for x in rows[max(0, i-1):j+1]):
                continue
            rows[i:j] = [[a, "", "bad", True], [b, rows[j-1][1], "good", True]]
            return
        if want:
            raise LookupError

    # Files ----------------------------------------------------------------
    def write(self, root):
        done = {}
        for g in BUNDLES:
            for name, head in FILES[g].items():
                text = io.StringIO(newline="")
                out = csv.writer(text, lineterminator="\n")
                out.writerow(head.split(","))
                out.writerows([self.epoch.text(x[1]) if isinstance(x, tuple) else x for x in row]
                              for row in self.rows[name])
                done[name] = text.getvalue().encode("utf8")
            folder = root/"public"/g/self.id
            folder.mkdir(parents=True)
            for name, data in done.items():
                (folder/(name+".csv")).write_bytes(data)
