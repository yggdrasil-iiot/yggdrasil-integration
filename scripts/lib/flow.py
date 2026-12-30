"""Answers the questions of blind3/SPEC.md from the records of one shift: what a station was doing, which station held the line and
whether that moved, and whether the time before a change may be compared with the time after it.

What a station was doing, and whether a comparison is refused, is only said if the records and the guarantees of the specification
leave nothing else. Every event is an interval of real time: what is written, give or take the error of its clock, narrowed by what
must come before and after it on the line. A missing row leaves its number open, so it is known that something happened, and between what.

Which station held the line is an estimate, by the active period method (Roser, Nakano and Tanaka, 2001): a station is active for as long
as it waits for no other one, repairs included, and the station whose active period is the longest holds the line at that moment.
"""

import bisect
import collections
import csv
import datetime
import math

INF = math.inf
FIRM, LOOSE = 1.0, 30.0  # the error of a clock that is synced, and of one that is not
MOVE = (2.0, 6.0)
CODES = ("calendar", "down", "gaps", "meaning", "mix", "not-applied", "overlap", "short", "untracked")
ALL = frozenset({"NotAvailable", "OutOfService", "NotExecuting", "Executing"})


def seconds(text):
    return datetime.datetime.fromisoformat(text).timestamp()


def written(t):
    return datetime.datetime.fromtimestamp(t, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(t * 1000) % 1000:03d}Z"


class Shift:
    """guards: what may be left out to see that it is needed. "numbers": rows that are missing. "clock": the errors of the clocks.
    "meaning": the version of the codes. "waiting": that a station waits for another one. "line": changes at other stations."""

    def __init__(self, folder, without=()):
        self.folder, self.without = folder, set(without)
        self.clocks = collections.defaultdict(list)
        for r in self.rows("clock"):
            self.clocks[r["clock"]].append((seconds(r["at"]), r["status"]))
        for c in self.clocks.values():
            c.sort()
        line = sorted(self.rows("line"), key=lambda r: int(r["position"]))
        self.stations = [r["station"] for r in line]
        self.buffer = [int(r["bufferBefore"] or 0) for r in line]
        self.calendar = sorted((seconds(r["from"]), seconds(r["to"])) for r in self.rows("calendar") or ())
        self.passages()
        self.narrow()
        self.reported()
        self.applications()
        self.estimated = None

    def rows(self, name):
        """None if this set of records does not have the file."""
        path = self.folder / f"{name}.csv"
        if not path.is_file():
            return None
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def span(self, clock, text):
        """The real time of what this clock wrote down: (earliest, latest)."""
        t = seconds(text)
        if "clock" in self.without:
            return t, t
        firm, since = True, -INF
        for at, status in [*self.clocks[clock], (INF, "")]:
            if not firm and since - LOOSE - FIRM <= t <= at + LOOSE + FIRM:
                return t - LOOSE, t + LOOSE
            firm, since = status == "synced", at
        return t - FIRM, t + FIRM

    # The cars. The n-th arrival at every station is the n-th car, because no car overtakes another.

    def passages(self):
        scans = {s: {int(r["scanNumber"]): r for r in self.rows("scans") if r["station"] == s} for s in self.stations}
        self.last = {r["station"]: int(r["last"]) for r in self.rows("scan-totals")}
        if "numbers" in self.without:  # as if the rows that are there were all
            self.last = {s: max(scans[s], default=0) for s in self.stations}
        self.cars = max(((n + 1) // 2 for n in self.last.values()), default=0)
        self.units, self.missing = {}, {s: [n for n in range(1, self.last[s] + 1) if n not in scans[s]] for s in self.stations}
        K = range(len(self.stations))
        self.arrive, self.finish, self.depart = ([[(-INF, INF)] * self.cars for _ in K] for _ in range(3))
        for k, s in enumerate(self.stations):
            for c in range(self.cars):
                for table, n in ((self.arrive, 2 * c + 1), (self.depart, 2 * c + 2)):
                    if n in scans[s]:
                        self.units[c] = scans[s][n]["unit"]
                        table[k][c] = self.span("mes", scans[s][n]["scannedAt"])
                    elif n > self.last[s]:
                        table[k][c] = (INF, INF)
        work = self.rows("work")
        self.worked = work is not None
        for r in work or ():
            k, n = self.stations.index(r["station"]), int(r["workNumber"])
            c, table = (n - 1) // 2, self.arrive if n % 2 else self.finish
            if c < self.cars:
                (lo, hi), (a, b) = table[k][c], self.span("plc", r["at"])
                if max(lo, a) <= min(hi, b):
                    table[k][c] = max(lo, a), min(hi, b)
        if self.worked:
            total = {r["station"]: int(r["last"]) for r in self.rows("work-totals")}
            for k, s in enumerate(self.stations):
                for c in range(self.cars):
                    if 2 * c + 2 > total.get(s, 0):
                        self.finish[k][c] = (INF, INF)

    def narrow(self):
        """What comes first on the line, and what follows at once if nothing is in the way and no stop is planned."""
        K, last = range(len(self.stations)), len(self.stations) - 1

        def least(table, k, c, lo):
            a, b = table[k][c]
            if a < lo <= b:
                table[k][c] = lo, b
                return True

        def most(table, k, c, hi):
            a, b = table[k][c]
            if a <= hi < b:
                table[k][c] = a, hi
                return True

        for _ in range(12):
            changed = False
            for c in range(self.cars):
                for k in K:
                    A, F, D = self.arrive, self.finish, self.depart
                    if c:
                        changed |= bool(least(A, k, c, D[k][c - 1][0] + MOVE[0]))
                    if k:
                        changed |= bool(least(A, k, c, D[k - 1][c][0] + MOVE[0]))
                    changed |= bool(least(F, k, c, A[k][c][0]))
                    changed |= bool(least(D, k, c, F[k][c][0]))
                    if k == last:
                        changed |= bool(least(F, k, c, D[k][c][0]))
                    elif (n := c - self.buffer[k + 1] - 1) >= 0:
                        changed |= bool(least(D, k, c, D[k + 1][n][0]))
            for c in reversed(range(self.cars)):
                for k in reversed(K):
                    A, F, D = self.arrive, self.finish, self.depart
                    if c + 1 < self.cars:
                        changed |= bool(most(D, k, c, A[k][c + 1][1] - MOVE[0]))
                    if k < last:
                        changed |= bool(most(D, k, c, A[k + 1][c][1] - MOVE[0]))
                        if k and (n := c + self.buffer[k] + 1) < self.cars:
                            changed |= bool(most(D, k, c, D[k - 1][n][1]))
                    changed |= bool(most(F, k, c, D[k][c][1]))
                    changed |= bool(most(A, k, c, F[k][c][1]))
            if not changed:
                break

    def room(self, k, c):
        """The latest time at which the place in front of car c at station k became free."""
        if k == len(self.stations) - 1:
            return -INF
        n = c - self.buffer[k + 1]
        if self.buffer[k + 1]:
            return self.arrive[k + 1][n][1] - MOVE[0] if n >= 0 else -INF
        return self.depart[k + 1][c - 1][1] if c else -INF

    # What the machines say of themselves.

    def meaning(self, code, lo, hi):
        """What a code can mean if it was said between lo and hi."""
        versions = [(seconds(r["from"]), r["state"]) for r in self.codes if r["code"] == code]
        versions.sort()
        if "meaning" in self.without:
            return {versions[0][1]}
        out, before = set(), None
        for at, state in versions:
            if at - FIRM > hi:
                break
            if at + FIRM >= lo and before:
                out.add(before)
            before = state
            if at + FIRM < lo:
                out.clear()
        return out | {before} if before else set(ALL)

    def reported(self):
        """For each station the stretches (earliest start, latest start, the states that it can be in from then on)."""
        rows = self.rows("states")
        self.codes = self.rows("codes")
        self.said = None
        if rows is None:
            return
        self.said = {s: [] for s in self.stations}
        last = {r["station"]: int(r["last"]) for r in self.rows("state-totals")}
        versions = sorted({seconds(r["from"]) for r in self.codes})
        for s in self.stations:
            mine = sorted((int(r["stateNumber"]), r) for r in rows if r["station"] == s)
            out, number, since = self.said[s], 0, -INF  # since: when the last row was said, after which a missing one can lie
            for i, (n, r) in enumerate(mine):
                lo, hi = self.span("plc", r["at"])
                if n != number + 1 and "numbers" not in self.without:
                    out.append((since, lo, ALL))
                number, since = n, lo
                out.append((lo, hi, frozenset(self.meaning(r["code"], lo, hi)) if r["quality"] == "good" else ALL))
                # A code goes on being said when its meaning changes, but then it means what the new version says.
                until = self.span("plc", mine[i + 1][1]["at"])[0] if i + 1 < len(mine) else INF
                if (mine[i + 1][0] if i + 1 < len(mine) else last.get(s, 0) + 1) != n + 1 and "numbers" not in self.without:
                    continue  # a missing row leaves everything open until the next one
                for v in versions:
                    if hi < v < until and r["quality"] == "good" and "meaning" not in self.without:
                        out.append((v - FIRM, v + FIRM, frozenset(self.meaning(r["code"], v + 2 * FIRM, v + 2 * FIRM))))
            if number < last.get(s, 0) and "numbers" not in self.without:
                out.append((since, INF, ALL))

    def states(self, k, t):
        """Every state that the machine can have been in at t."""
        if self.said is None:
            return ALL
        out, before = set(), ALL
        for lo, hi, can in self.said[self.stations[k]]:
            if lo > t:
                break
            if hi <= t and can is not ALL:
                out = set()
            elif not out:
                out |= before
            out |= can
            before = can
        return out or ALL

    def down(self, k, lo, hi):
        """The least and the most time that station k was out of service between lo and hi."""
        marks = sorted({lo, hi, *(x for a, b, _ in self.said[self.stations[k]] for x in (a, b) if lo < x < hi)})
        least = most = 0
        for a, b in zip(marks, marks[1:]):
            can = self.states(k, (a + b) / 2)
            most += (b - a) * ("OutOfService" in can)
            least += (b - a) * (can == {"OutOfService"})
        return least, most

    # What a station was doing.

    def moment(self, station, t):
        k = self.stations.index(station)
        A, F, D = self.arrive[k], self.finish[k], self.depart[k]
        here = [c for c in range(self.cars) if A[c][0] <= t < D[c][1]]
        gone = [c for c in range(self.cars) if D[c][1] <= t]
        can, why = set(), []
        sure = [c for c in here if A[c][1] <= t < D[c][0]]
        if not sure:
            can.add("empty")
            why.append(f"between car {len(gone)} and the next" if not here else "a scan is not certain enough")
        said = self.states(k, t)
        for c in here:
            if self.room(k, c) > t and F[c][0] <= t:
                can.add("waiting-out")
            if F[c][1] > t:
                if said - {"OutOfService"}:
                    can.add("working")
                if "OutOfService" in said:
                    can.add("down")
        if said == {"Executing"}:
            can = {"working"}
        if len(can) == 1:
            return can.pop(), "; ".join(why) or f"car {here[0] + 1}, state {'/'.join(sorted(said)) if self.said else 'not recorded'}"
        return "unknown", "can be " + ", ".join(sorted(can))

    # Which station held the line.

    def stopped(self, a, b):
        return sum(max(0, min(b, y) - max(a, x)) for x, y in self.calendar)

    def periods(self):
        """For each station its active periods: (start, end, active seconds, cars)."""
        def middle(x):
            return (x[0] + x[1]) / 2 if math.isfinite(x[0]) and math.isfinite(x[1]) else x[0] if math.isfinite(x[0]) else x[1]

        out, slack = [], 3.0
        for k in range(len(self.stations)):
            A, D = [middle(x) for x in self.arrive[k]], [middle(x) for x in self.depart[k]]
            F, waited = [], set()
            for c in range(self.cars):
                room, f = self.room(k, c), self.finish[k][c]
                if self.worked and f[1] - f[0] <= 2 * LOOSE:
                    F.append(min(D[c], middle(f)))
                elif not math.isfinite(room) or D[c] - room > slack or "waiting" in self.without:
                    F.append(D[c])  # there was room, so it left when it was done
                else:
                    F.append(D[c])  # it left as soon as there was room: it had been done for some time, nobody knows how long
                    waited.add(c)
            runs = []
            for c in range(self.cars):
                if not math.isfinite(A[c]):
                    break
                end = F[c] if math.isfinite(F[c]) else INF
                linked = runs and c - 1 not in waited and D[c - 1] - F[c - 1] <= slack and A[c] - D[c - 1] - self.stopped(D[c - 1], A[c]) <= MOVE[1] + slack
                if linked or runs and "waiting" in self.without:
                    runs[-1][1], runs[-1][2] = end, runs[-1][2] + 1
                else:
                    runs.append([A[c], end, 1])
            out.append([(a, b, b - a - self.stopped(a, b), n) for a, b, n in runs])
        return out

    def held(self, lo, hi, step=15.0, share=0.6, cars=4):
        """(answer, how much of the window each station held)."""
        if self.estimated is None:
            self.estimated = self.periods()
        ahead, idle, total, t = collections.Counter(), 0, 0, lo + step / 2
        while t < hi:
            best = max(((b[2], k, b[3]) for k, p in enumerate(self.estimated) for b in p[max(0, bisect.bisect(p, (t, INF)) - 1):][:1] if b[0] <= t < b[1]), default=None)
            total += 1
            if best is None or best[2] < cars and best[0] < 240:
                idle += 1  # no station has worked for long without waiting: the line waits for cars
            else:
                ahead[best[1]] += 1
            t += step
        told = {self.stations[k]: round(n / total, 2) for k, n in ahead.items()}
        if idle > total / 2:
            return "none", told
        (k, n), *others = ahead.most_common()
        if n >= share * total:
            return self.stations[k], told
        return ("shared" if others and others[0][1] >= total / 4 else "unknown"), told

    def moved(self, windows):
        """windows: [(from, to, answer)] in order."""
        seen = [w for w in windows if w[2] in self.stations]
        runs = []
        for lo, hi, s in seen:
            if runs and runs[-1][2] == s:
                runs[-1][1], runs[-1][3] = lo, runs[-1][3] + 1
            else:
                runs.append([lo, lo, s, 1, hi])
        long = [r for r in runs if r[3] >= 3]
        steps = [(x, y) for x, y in zip(long, long[1:]) if x[2] != y[2]]
        if len(steps) == 1:
            (x, y), = steps
            after, before = x[1], y[4]
            if before - after > 3600:
                middle = (after + before) / 2
                after, before = middle - 1800, middle + 1800
            return "moved", x[2], y[2], after, before
        most = collections.Counter(w[2] for w in seen).most_common(1)
        if not steps and long and most and most[0][1] >= 0.7 * len(windows):
            return "stayed", "", "", None, None
        return "unknown", "", "", None, None

    # Whether before and after may be compared.

    def applications(self):
        """Every registered change that was applied: change -> (station, earliest, latest). open: the missing numbers with the changes that they can be."""
        rows = {int(r["changeNumber"]): r for r in self.rows("changes")}
        last = max([int(r["last"]) for r in self.rows("change-totals")] + [0])
        self.changes, self.registered = {}, {}
        for n, r in rows.items():
            if r["event"] == "applied":
                lo, hi = self.span("gateway", r["at"])
                self.changes[r["changeId"]] = r["station"], lo - 3, hi
            else:
                self.registered[r["changeId"]] = r["station"], n
        self.open, self.possible, self.written = [], {}, set(self.changes)
        if "numbers" in self.without:
            return
        times = {n: self.span("gateway", r["at"]) for n, r in rows.items()}
        for n in range(1, last + 1):
            if n not in rows:
                lo = max([times[m][0] for m in times if m < n], default=-INF) - 3
                hi = min([times[m][1] for m in times if m > n], default=INF)
                self.open.append((lo, hi, {c for c, (_, at) in self.registered.items() if at < n and c not in self.changes}))
        self.possible = {c: [(a, b)] for a, b, who in self.open for c in who}
        for c in self.possible:
            self.possible[c] = [(max(a, x), min(b, y)) for a, b, who in self.open if c in who for x, y in self.rises(self.registered[c][0]) if x < b and y > a]
        self.open = [(a, b, {c for c in who if any(x < b and y > a for x, y in self.possible[c])} or who) for a, b, who in self.open]
        while True:  # a number that can only be one change is that change
            sure = next((o for o in self.open if len(o[2]) == 1), None)
            if sure is None:
                break
            self.open.remove(sure)
            change, = sure[2]
            when = [w for w in self.possible[change] if w[0] < sure[1] and w[1] > sure[0]] or [sure[:2]]
            self.changes[change] = self.registered[change][0], min(a for a, _ in when), max(b for _, b in when)
            self.open = [(a, b, c - {change}) for a, b, c in self.open]

    def rises(self, station):
        """When the settings of a station were changed by something other than the changes whose application was written down."""
        rows = self.rows("settings")
        if rows is None:
            return [(-INF, INF)]
        reads = sorted(((*self.span("plc", r["at"]), int(r["count"])) for r in rows if r["station"] == station), key=lambda r: (r[2], r[0]))
        known = [(a, b) for st, a, b in self.changes.values() if st == station]
        groups = [r for r in reads if not any(a < r[1] and b > r[0] for a, b in known)]
        if not groups:
            return [(-INF, INF)]
        out = [(x[0], y[1]) for x, y in zip(groups, groups[1:]) if y[2] - x[2] > sum(a < y[1] and b > x[0] for a, b in known)]
        return [(-INF, groups[0][1]), *out, (groups[-1][0], INF)]

    def adjusted(self, lo, hi):
        """Was a setting changed between lo and hi that no registered change explains? True, False or None."""
        rows = self.rows("settings")
        if rows is None:
            return None
        unsure = False
        for s in self.stations:
            reads = sorted((*self.span("plc", r["at"]), int(r["count"])) for r in rows if r["station"] == s)
            reads.sort(key=lambda r: (r[2], r[0]))
            mine = [(a, b) for st, a, b in self.changes.values() if st == s]
            maybe = [w for c in {c for *_, who in self.open for c in who} if self.registered[c][0] == s for w in self.possible[c]]
            first = max((i for i, r in enumerate(reads) if r[1] <= lo), default=None)
            until = min((i for i, r in enumerate(reads) if r[0] >= hi), default=None)
            unsure |= first is None or until is None
            part = reads[first or 0:None if until is None else until + 1]
            groups = []  # readings between which it is certain how many of the known changes were applied
            for r in part:
                if groups and any(a < r[1] and b > r[0] for a, b in mine):
                    continue
                groups.append(r)
            for x, y in zip(groups, groups[1:]):
                known = sum(a < y[1] and b > x[0] for a, b in mine)
                more = y[2] - x[2] - known
                if more <= 0:
                    continue
                if sum(a < y[1] and b > x[0] for a, b in maybe) >= more:
                    unsure = True
                elif x[0] >= lo and y[1] <= hi:
                    return True
                else:
                    unsure = True
            if groups and part and groups[-1] != part[-1]:
                known = sum(b > groups[-1][0] for a, b in mine if a < part[-1][1])
                unsure |= part[-1][2] - groups[-1][2] != known
        return None if unsure else False

    def left(self, lo, hi):
        """The cars that left the line between lo and hi, and those that may have."""
        D = self.depart[-1]
        sure = [c for c in range(self.cars) if D[c][0] >= lo and D[c][1] < hi]
        return sure, [c for c in range(self.cars) if D[c][1] >= lo and D[c][0] < hi and c not in sure]

    def models(self):
        orders = self.rows("orders")
        if orders is None:
            return None
        model = {r["unit"]: r["model"] for r in orders}
        orders.sort(key=lambda r: seconds(r["releasedAt"]))
        in_order = all(c < len(orders) and orders[c]["unit"] == u for c, u in self.units.items())
        return {c: model.get(self.units.get(c) or (orders[c]["unit"] if in_order and c < len(orders) else None)) for c in range(self.cars)}

    def compare(self, change, before, after):
        """code -> True (it is so), False (it is not) or None (these records cannot tell)."""
        lo, hi, told = before[0], after[1], {}

        def tell(yes, maybe):
            return True if yes else None if maybe else False

        others = [(st, a, b) for c, (st, a, b) in self.changes.items() if c != change]
        if "line" in self.without:
            others = [o for o in others if o[0] == self.registered[change][0]]
        gaps = [(a, b, who) for a, b, who in self.open if a < hi and b >= lo]
        told["overlap"] = tell(any(a >= lo and b < hi for _, a, b in others),
                               any(a < hi and b >= lo for _, a, b in others) or any(a < hi and b >= lo for *_, who in gaps for c in who - {change} for a, b in self.possible[c]))
        if change in self.written:
            _, a, b = self.changes[change]
            told["not-applied"] = tell(b < before[1] or a >= after[0], not (a >= before[1] and b < after[0]))
        else:  # the specification leaves it open if a missing number can be this change, whatever the settings say
            told["not-applied"] = tell(change not in self.possible, True)
        told["untracked"] = self.adjusted(lo, hi)
        told["calendar"] = None if self.rows("calendar") is None else any(a < y and b > x for a, b in self.calendar for x, y in (before, after))
        told["meaning"] = None if self.codes is None else "meaning" not in self.without and any(
            lo < seconds(r["from"]) < hi and self.meaning(r["code"], lo, lo) != {r["state"]} for r in self.codes)
        if self.said is None:
            told["down"] = None
        else:
            told["down"] = False
            for k in range(len(self.stations)):
                (a, b), (c, d) = self.down(k, *before), self.down(k, *after)
                if max(c - b, a - d) > 60:
                    told["down"] = True
                    break
                if max(d - a, b - c) > 60:
                    told["down"] = None
        cars = [self.left(*w) for w in (before, after)]
        told["short"] = tell(any(len(s) + len(m) < 30 for s, m in cars), any(len(s) < 30 for s, _ in cars))
        told["mix"] = self.mixed(cars)
        yes = maybe = False
        for k, s in enumerate(self.stations):
            for n in self.missing[s]:
                a, b = (self.depart if n % 2 == 0 else self.arrive)[k][(n - 1) // 2]
                for x, y in (before, after):
                    yes |= a >= x and b < y
                    maybe |= a < y and b >= x
        told["gaps"] = "numbers" not in self.without and tell(yes, maybe)
        return told

    def mixed(self, cars):
        model = self.models()
        if model is None:
            return None
        maybe = False
        for m in sorted({x for x in model.values() if x}):
            shares = []
            for sure, may in cars:
                is_, open_ = sum(model[c] == m for c in sure), sum(model[c] is None for c in sure) + len(may)
                total = len(sure)
                shares.append((is_ / max(1, total + len(may)), min(1, (is_ + open_) / max(1, total))))
            (a, b), (c, d) = shares
            if max(c - b, a - d) > 0.10:
                return True
            maybe |= max(d - a, b - c) > 0.10
        return None if maybe else False

    # The questions of the shift.

    def answers(self):
        """[(question, answer, from, to, after, before, codes, reason)]"""
        out, windows = [], []
        for r in self.rows("moments"):
            answer, why = self.moment(r["station"], seconds(r["at"]))
            out.append((r["momentId"], answer, "", "", "", "", "", why))
        for r in self.rows("windows"):
            lo, hi = seconds(r["from"]), seconds(r["to"])
            answer, told = self.held(lo, hi)
            windows.append((lo, hi, answer))
            out.append((r["windowId"], answer, "", "", "", "", "", " ".join(f"{s}={n}" for s, n in sorted(told.items())) or "no station"))
        windows.sort()
        for r in self.rows("shifts"):
            answer, a, b, after, before = self.moved(windows)
            out.append((r["shiftId"], answer, a, b, *(written(t) if t else "" for t in (after, before)), "", " ".join(w[2] for w in windows)))
        for r in self.rows("comparisons"):
            told = self.compare(r["changeId"], *[(seconds(r[f"{w}From"]), seconds(r[f"{w}To"])) for w in ("before", "after")])
            yes, open_ = [c for c in CODES if told[c]], [c for c in CODES if told[c] is None]
            answer = "refused" if yes else "unverifiable" if open_ else "comparable"
            out.append((r["comparisonId"], answer, "", "", "", "", " ".join(yes or open_), "all nine checked" if answer == "comparable" else "see codes"))
        return out
