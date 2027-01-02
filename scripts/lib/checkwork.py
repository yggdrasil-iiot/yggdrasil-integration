"""Which cars did a tool work on between its last good check and the check it failed, when each check also recorded what the tool had counted? Reads
one shift of blind4/SPEC.md.

What may have been work on a car is a run of the tool. Everything here is about runs, in the order in which they took place:

- Two readings of a stopped tool leave a stretch between them. It holds one run if the tool was seen running, perhaps one if readings are missing.
- Every check has a run of its own on the rig, and no car is worked on during a check. So a run that counts comes after the one of the good check and
  before the one of the failed check, whatever the times say that people wrote.
- The count rises by one with every run. If the runs that were seen and those that the checks need use up the difference between two counts, nothing
  ran in the stretches without readings between them. That holds only if one component counted at both and nobody reported a break.

Where the counts, the times and the checks contradict each other, nobody is released. Not every contradiction is looked for, and a run that all records
leave out shows nowhere."""

import bisect
import collections

from blindfeed import ms, rows
from inquiry import ANYONE, EVER, SYNCED, UNSYNCED
from lostwork import Broken, Shift as Before

HAND, SHORTEST, LONGEST = 30_000, 10_000, 60_000  # the error of a time written by hand, and how long a check takes
# The readings that bound it: the last one of the stopped tool before, the first and the last of the running tool, the next one of the stopped tool.
Stretch = collections.namedtuple("Stretch", "before first last after single")
Reading = collections.namedtuple("Reading", "key span on")
Point = collections.namedtuple("Point", "key span count")  # a count; the key is that of its reading, None if it was read at a check
ALWAYS, NEVER = Reading((-1, 0), (-EVER, -EVER), False), Reading((EVER, 0), (EVER, EVER), False)


class Shift(Before):
    def __init__(self, folder, without=()):
        self.clocks, self.without = {}, set(without)
        for r in sorted(rows(folder, "clock.csv"), key=lambda r: ms(r["at"])):
            self.clocks.setdefault(r["clock"], []).append((ms(r["at"]), r["status"]))
        self.equipment = {r["tool"]: r for r in rows(folder, "equipment.csv")}
        self.sessions = self.read_sessions(rows(folder, "sessions.csv"))
        self.readings = self.read_signals([r | {"signal": "Running"} for r in rows(folder, "signals.csv")])
        self.in_turn()
        self.stays = self.read_scans(self.in_force(rows(folder, "occupancy.csv")), {r["station"]: int(r["last"]) for r in rows(folder, "scan-totals.csv")})
        self.stretches = {tool: self.read_stretches(tool) for tool in self.equipment}
        results = rows(folder, "tightenings.csv")
        self.works = {tool: self.read_results(tool, [r for r in results if r["tool"] == tool]) for tool in self.equipment}
        self.owners = {tool: self.read_owners(tool) for tool in self.equipment}
        self.checks = {r["checkId"]: r for r in rows(folder, "checks.csv")}
        self.standing = sorted((r for r in self.checks.values() if not r["withdrawnAt"]), key=lambda r: int(r["checkNumber"]))
        self.breaks = self.read_breaks(folder)
        self.series = self.read_series(folder)
        self.times, self.rigs, self.wrong = {}, {}, collections.defaultdict(list)  # {tool: [(first check, last check, what contradicts)]}
        for tool in self.equipment:
            self.place(tool)
        self.full, self.earlier = collections.defaultdict(set), collections.defaultdict(set)
        for tool in self.equipment:
            self.count(tool)
        self.incidents, self.scope = {}, collections.defaultdict(list)
        for r in rows(folder, "incidents.csv"):
            if r["incidentId"] not in self.incidents or int(r["revision"]) > int(self.incidents[r["incidentId"]]["revision"]):
                self.incidents[r["incidentId"]] = r
        for r in rows(folder, "scope.csv"):
            self.scope[r["incidentId"]].append(r["unit"])

    def span(self, clock, at, received=None):
        """As before, but more is open near a change of the clock's state: the moment of the change and the time in question may each be off by half a
        minute. Two changes that were written down less than a minute apart may have taken place the other way round."""
        states = self.clocks.get(clock, [])
        last = max((since for since, _ in states if since <= at), default=EVER)
        synced = all(abs(since - at) > 2 * UNSYNCED for since, _ in states) and {state for since, state in states if last - 2 * UNSYNCED <= since <= last} == {"synced"}
        error = SYNCED if synced else UNSYNCED
        return at - error, at + error if received is None else min(at + error, received)

    def in_turn(self):
        """Puts the sessions of each tool in order. Their starts may be told the wrong way round, but every reading has a time of its own."""
        self.tangled = set()  # tools of which nobody can tell which session came first
        for tool, of in self.sessions.items():
            spans = {name: [start, *(span for _, span, _ in self.readings.get((tool, name), []))] for name, start in of}
            began = {name: min(b for _, b in at) for name, at in spans.items()}  # by then it had begun
            ended = {name: max(a for a, _ in at) for name, at in spans.items()}  # and not before then did it end
            of.sort(key=lambda x: sum(began[name] < ended[x[0]] for name in spans if name != x[0]))  # those that surely came before it
            if any(began[a] >= ended[b] for i, (a, _) in enumerate(of) for b, _ in of[i + 1:]):
                self.tangled.add(tool)

    @staticmethod
    def in_force(table):
        """The scans that no correction replaced, whatever came first. Rows with one number of a station tell of one scan. If two of them stand, it counts
        as lost."""
        scans, out, replaced = collections.defaultdict(dict), [], {r["replaces"] for r in table}
        for r in table:
            scans[r["station"], r["scanNumber"]][r["eventId"]] = r
        for of in scans.values():
            left = [r for r in of.values() if r["eventId"] not in replaced]
            if len({(r["unit"], r["step"], r["scannedAt"]) for r in left}) == 1:
                out.append(left[0] | {"replaces": ""})
        return out

    # -------------------------------------------------------------------------------------------------- runs

    def read_stretches(self, tool):
        """Between each two readings of the stopped tool, in order, those that may hold a run. Single: it holds one run and not two."""
        seen = [Reading((k, n), span, values["Running"] == "1") for k, (session, _) in enumerate(self.sessions.get(tool, []))
                for n, span, values in self.readings.get((tool, session), []) if "Running" in values]
        out, before, on = [], ALWAYS, []

        def near(a, b, most):  # a run and a stop take two seconds or more each, and a reading comes every second
            return a.key[0] == b.key[0] and b.key[1] - a.key[1] <= most

        for r in [*seen, NEVER]:
            if r.on:
                on.append(r)
                continue
            if on:
                single = near(before, on[0], 3) and near(on[-1], r, 3) and all(near(a, b, 2) for a, b in zip(on, on[1:]))
                out.append(Stretch(before, on[0], on[-1], r, single))
            elif not near(before, r, 2):
                out.append(Stretch(before, None, None, r, False))
            before, on = r, []
        return out

    def read_results(self, tool, table):
        """Every tightening of a car that has a number, as [[(stretch, since, until)] in which it may have started]."""
        found, out, clock = collections.defaultdict(dict), [], self.equipment[tool]["resultClock"]
        for r in table:
            found[r["session"]][int(r["sequence"])] = self.span(clock, ms(r["startedAt"]), ms(r["receivedAt"]))
        stretches = self.stretches[tool]
        ends = [s.after.span[1] for s in stretches]

        def within(a, b):
            at, k = [], bisect.bisect_left(ends, a)
            while k < len(stretches) and stretches[k].before.span[0] <= b:
                at.append((k, max(a, stretches[k].before.span[0]), min(b, ends[k])))
                k += 1
            return at

        for session, of in found.items():
            known = sorted(of)
            spans, after = self.ordered(of[n] for n in known), -EVER
            for i, n in enumerate(known):
                for _ in range(known[i - 1] + 1 if i else 1, n):
                    out.append(within(after, spans[i][1]))
                out.append(within(*spans[i]))
                after = spans[i][0]
        return out

    def read_owners(self, tool):
        """{stretch: cars that were surely worked on in it}"""
        found = collections.defaultdict(set)
        for at in self.works[tool]:
            who = self.who(tool, [(a, b) for _, a, b in at])
            if len(at) == 1 and len(who) == 1 and ANYONE not in who:
                found[at[0][0]] |= who
        return found

    # -------------------------------------------------------------------------------------------------- checks

    def read_breaks(self, folder):
        found = {}
        if (folder / "breaks.csv").exists() and "breaks" not in self.without:
            table = rows(folder, "breaks.csv")
            gone = {r["breakId"] for r in table if r["status"] == "withdrawn"}
            found = {r["breakId"]: r for r in table if r["breakId"] not in gone}
        return [(r["tool"], r["asset"], ms(r["happenedFrom"]), ms(r["happenedTo"])) for r in found.values()]

    def place(self, tool):
        """When each check of the tool began and ended: {check: ((since, until) of the start, the same of the end)}"""
        mine, clock, spans, held = [c for c in self.standing if c["tool"] == tool], self.equipment[tool]["signalClock"], [], []
        for c in mine:
            written, recorded = [ms(c[k]) for k in ("startedAt", "endedAt")], ms(c["recordedAt"])
            start, end = ([max(t - HAND, -EVER), min(t + HAND, recorded)] for t in written)
            if c["observedAt"] and "order" not in self.without:
                a, b = self.span(clock, ms(c["observedAt"]), recorded)
                if c["outcome"] == "passed":
                    start[0] = max(start[0], a)
                else:
                    end[1] = min(end[1], b)
            spans += [start, end]
            held.append((start, end))
        for _ in range(4):
            for start, end in held:
                end[0], end[1] = max(end[0], start[0] + SHORTEST), min(end[1], start[1] + LONGEST)
                start[0], start[1] = max(start[0], end[0] - LONGEST), min(start[1], end[1] - SHORTEST)
            for a, b in zip(spans, spans[1:]):
                b[0] = max(b[0], a[0])
            for a, b in zip(reversed(spans[:-1]), reversed(spans[1:])):
                a[1] = min(a[1], b[1])
        for c, (start, end) in zip(mine, held):
            self.times[c["checkId"]] = start, end
            if start[0] > start[1] or end[0] > end[1]:
                n = int(c["checkNumber"])
                self.wrong[tool].append((n, n, "no time fits what was written of a check and when its tool was read"))

    def rig(self, check):
        """The stretches that may hold the run on the rig of a check: it began and ended within the check."""
        if check["checkId"] not in self.rigs:
            start, end = self.times[check["checkId"]]
            self.rigs[check["checkId"]] = [k for k, s in enumerate(self.stretches[check["tool"]])
                                           if (s.first if s.single else s.after).span[1] >= start[0] and (s.last if s.single else s.before).span[0] <= end[1]]
        return self.rigs[check["checkId"]]

    # -------------------------------------------------------------------------------------------------- counts

    def read_series(self, folder):
        found = collections.defaultdict(list)
        if (folder / "cycles.csv").exists():
            for r in rows(folder, "cycles.csv"):
                if r["quality"] == "good" and r["cycles"] != "":
                    order = [s for s, _ in self.sessions[r["tool"]]].index(r["session"])
                    found[r["tool"]].append(Point((order, int(r["sequence"])), self.span(self.equipment[r["tool"]]["signalClock"], ms(r["sourceTime"]), ms(r["receivedAt"])), int(r["cycles"])))
        return {tool: sorted(set(of)) for tool, of in found.items()}

    def observed(self, check):
        return self.span(self.equipment[check["tool"]]["signalClock"], ms(check["observedAt"]), ms(check["recordedAt"]))

    def point(self, check):
        if check["quality"] != "good" or check["cycles"] == "" or not check["cyclesAt"] or not check["observedAt"] or "counts" in self.without:
            return None
        clock, recorded = self.equipment[check["tool"]]["signalClock"], ms(check["recordedAt"])
        (a, b), (_, last) = self.span(clock, ms(check["cyclesAt"]), recorded), self.observed(check)
        return Point(None, (a, min(b, last)), int(check["cycles"]))

    def fresh(self, check, point):
        """Whether the count of a failed check surely has its run on the rig in it. The run began two seconds or more before the check ended."""
        return check["outcome"] == "failed" and point.span[0] >= min(self.observed(check)[1], self.times[check["checkId"]][1][1]) - 2000

    def count(self, tool):
        """Finds the stretches in which nothing ran, by the counts, and where the counts contradict the rest."""
        of = [c for c in self.standing if c["tool"] == tool]
        read = [(c, *self.observed(c)) for c in of if c["productInstanceUri"] and c["observedAt"]]
        for c, _, b in read:
            for d, since, _ in read:
                if d["productInstanceUri"] == c["productInstanceUri"] and b < since and any(
                        x["productInstanceUri"] != c["productInstanceUri"] and b < low and high < since for x, low, high in read):
                    self.wrong[tool].append((int(c["checkNumber"]), int(d["checkNumber"]), "a component that was taken out counts again"))
        told = [(c, self.point(c)) for c in of]
        told = [(c, p) for c, p in told if p]
        for (c, p), (d, q) in ((a, b) for i, a in enumerate(told) for b in told[i + 1:i + 5]):
            # a good check is read before it and a failed one after it, so of these two the order is known; of others only the times tell it
            known = c["outcome"] == "passed" and self.fresh(d, q)
            if (known or p.span[1] <= q.span[0]) and self.one_component(tool, c, d, p, q):
                try:
                    self.between(tool, c, d, p, q)
                except Broken as why:
                    self.wrong[tool].append((int(c["checkNumber"]), int(d["checkNumber"]), str(why)))

    def one_component(self, tool, c, d, p, q):
        if "component" not in self.without and (not c["productInstanceUri"] or c["productInstanceUri"] != d["productInstanceUri"]):
            return False
        # The count may be a little older than the reading, even if the clock says the same of both. Then it may be of the component before, unless this one
        # was there earlier still.
        if "component" not in self.without and not any(x["tool"] == tool and x["productInstanceUri"] == c["productInstanceUri"] and x["observedAt"]
                                                       and self.observed(x)[1] <= p.span[0] for x in self.standing):
            return False
        first, last = int(c["checkNumber"]), int(d["checkNumber"])
        if c["asset"] != d["asset"] or any(first < int(x["checkNumber"]) < last and (x["tool"] == tool) != (x["asset"] == c["asset"]) for x in self.standing):
            return False
        return not any((t == tool or a == c["asset"]) and since <= q.span[1] and until >= p.span[0] for t, a, since, until in self.breaks)

    def between(self, tool, c, d, p, q):
        if c["serialNumber"] and d["serialNumber"] and c["serialNumber"] != d["serialNumber"]:
            raise Broken("one component with two serial numbers")
        fresh = d if self.fresh(d, q) else None
        self.balance(tool, c, fresh, p, q)
        inside = [x for x in self.series.get(tool, []) if x.span[0] >= p.span[1] and x.span[1] <= q.span[0]]
        if not inside:
            return
        if any(a.count > b.count for a, b in zip([p, *inside], [*inside, q])):
            raise Broken("the count went down")
        self.balance(tool, c, None, p, inside[0])
        self.balance(tool, None, fresh, inside[-1], q)
        keys = [x.key for x in inside]
        for s in self.stretches[tool]:
            i, j = bisect.bisect_right(keys, s.before.key) - 1, bisect.bisect_left(keys, s.after.key)
            if i >= 0 and j < len(keys):
                self.balance(tool, None, None, inside[i], inside[j])

    def balance(self, tool, check, other, p, q):
        """Holds the runs between two counts against their difference. check: the one at which the first count was read; other: the failed one after
        whose run on the rig the second was read."""
        stretches, rise = self.stretches[tool], q.count - p.count
        within = [c for c in self.standing if c["tool"] == tool and c is not check and c is not other
                  and self.times[c["checkId"]][0][0] >= p.span[1] and self.times[c["checkId"]][1][1] <= q.span[0]]
        after, before = EVER, -EVER  # from, and up to which stretch the runs surely came after the first count, and before the second
        first = check and check["outcome"] == "passed" and "order" not in self.without  # read before its run on the rig
        if first:
            after = max(self.rig(check), default=EVER)
            if other or self.times[check["checkId"]][1][1] <= q.span[0]:
                within.append(check)
        if other:
            before = min(self.rig(other), default=-EVER)
            if first or self.times[other["checkId"]][0][0] >= p.span[1]:
                within.append(other)
        alone = {of[0] for of in map(self.rig, within) if len(of) == 1 and stretches[of[0]].single}

        def later(reading, point):  # whether it surely came after the count
            return reading.key >= point.key if point.key else reading.span[0] >= point.span[1]

        def sooner(reading, point):
            return reading.key <= point.key if point.key else reading.span[1] <= point.span[0]

        certain, whole, open_, at_first, owners = 0, [], False, [], self.owners[tool]
        for k, s in enumerate(stretches):
            begun = (s.first if s.single else s.after)  # every run in it began before this reading
            if k not in alone and (sooner(begun, p) or later(s.before, q)):
                continue
            came, went = k in alone or k > after or later(s.before, p), k in alone or k < before or sooner(begun, q)
            one = s.first and came and (went or sooner(s.first, q))
            certain += max(bool(one), len(owners.get(k, ())) if came and went else 0)  # a run is of one car
            if s.single and went and not came:
                at_first.append(k)
            if not s.single and came and went:
                whole.append(k)
            if not (s.single and one):
                open_ = True
        certain += sum(not any(stretches[k].first for k in self.rig(c)) for c in within)  # the run of such a check was not seen
        if rise < certain:
            raise Broken("the tool ran more often than it counted")
        if rise > certain and not open_:
            raise Broken("the tool counted more often than it ran")
        if rise == certain:
            self.full[tool].update(whole)
            if check:
                self.earlier[check["checkId"]].update(at_first)

    # -------------------------------------------------------------------------------------------------- answers

    def last_good(self, failed):
        n = int(failed["checkNumber"])
        for c in reversed([c for c in self.standing if int(c["checkNumber"]) < n]):
            same = c["tool"] == failed["tool"], c["asset"] == failed["asset"]
            if any(same) and not all(same):
                return None
            if all(same) and c["outcome"] == "passed":
                return c
        return None

    def answers(self, incident_id):
        incident, units = self.incidents[incident_id], self.scope[incident_id]
        if incident["status"] == "withdrawn":
            return {u: ("not-affected", "the incident was withdrawn") for u in units}
        try:
            return self.judge(incident, units)
        except Broken as why:
            return {u: ("unknown", "the records contradict each other: " + str(why)) for u in units}

    def judge(self, incident, units):
        failed = self.checks[incident["failedCheck"]]
        good, tool = self.last_good(failed), failed["tool"]
        if tool in self.tangled:
            return {u: ("unknown", "the order of the sessions of the tool is open") for u in units}
        stretches, last = self.stretches[tool], int(failed["checkNumber"])
        first = int(good["checkNumber"]) if good else -EVER
        for a, b, why in self.wrong[tool]:
            if a <= last and b >= first and "contradictions" not in self.without:
                raise Broken(why)
        rigs = {c["checkId"]: self.rig(c) for c in self.standing if c["tool"] == tool and first <= int(c["checkNumber"]) <= last}
        if not all(rigs.values()):
            raise Broken("a check during which the tool did not run")
        since, until = self.times[good["checkId"]][1][0] if good else -EVER, self.times[failed["checkId"]][0][1]
        ended, begun = self.times[good["checkId"]][0][1] if good else -EVER, self.times[failed["checkId"]][1][0]
        low, high = min(rigs[good["checkId"]]) if good else -1, max(rigs[failed["checkId"]])
        sure = max(rigs[good["checkId"]]) if good else -1, min(rigs[failed["checkId"]])
        used = {of[0] for of in rigs.values() if len(of) == 1}  # the run of a check, if it can be no other
        full, owners = self.full[tool], self.owners[tool]  # full: no run in it but those that are known
        shut = {k for k in full if not stretches[k].first and not owners.get(k)} | (self.earlier[good["checkId"]] if good else set())

        def may(k):
            one = stretches[k].single
            return low <= k <= high and k not in shut and not (one and (k in used or good and k == low or k == high))

        def inside(k, a, b):  # surely between the two checks
            return sure[0] < k < sure[1] or a >= ended and b <= begun

        proven = set()
        for at in self.works[tool]:
            if not at:
                raise Broken("a tightening while the tool stood still")
            who = self.who(tool, [(a, b) for _, a, b in at])
            if not who:
                if all(inside(*x) for x in at):
                    raise Broken("a tightening while no car was there")
                continue
            if len(who) == 1 and ANYONE not in who:
                if all(inside(*x) for x in at):
                    proven |= who
        possible, gaps = set(), []
        for k, s in enumerate(stretches):
            spans = [(max(s.before.span[0], since), min(s.after.span[1], until))]
            if not may(k) or spans[0][0] > spans[0][1]:
                continue
            who = self.who(tool, spans)
            if owners.get(k) and (s.single or k in full):
                who &= owners[k]
            possible |= who
            if ANYONE in who:
                gaps += self.gaps(tool, spans)
        out = {}
        for u in units:
            if u in proven:
                out[u] = ("affected", "a tightening between the checks can only have been on this car")
            elif u in possible:
                out[u] = ("unknown", "the tool may have run on this car between the checks")
            elif not self.elsewhere(u, tool, gaps):
                out[u] = ("unknown", "scans are missing: a visit of this car may be among them")
            else:
                out[u] = ("not-affected", "the tool cannot have run on this car between the checks")
        return out
