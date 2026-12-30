"""Which cars did an incident touch, when tightenings may have left no record and times were written by hand? Reads one shift of blind2/SPEC.md.

It is the inquiry of E38 (inquiry.py, which stays as it was) with three things changed:

- A tightening may leave neither a result nor a number. Without a torque count one may hide in every run of the tool. With pulls.csv every rise of
  the count is a tightening, and those that no number can stand for are the unrecorded ones.
- The time of an incident is right to half a minute only.
- pointers.csv names the moments of an incident by what the tool had counted. What was numbered is then in or out by its number, not by a time.
  A pointer that no moment near the written time fits is not believed, and neither is the time: every car stays held."""

import bisect
import collections

from blindfeed import ms, rows
from inquiry import ANYONE, EVER, UNSYNCED, Choice, Shift as Before

TOUCH = 5.0  # N·m: above it a tightening is going on
# A tightening: when it may have started; its program if known; whether it took place; its session; its number or its place in the torque count, if
# it has one; and the readings between which the count rose.
Work = collections.namedtuple("Work", "spans program certain session number pull between")


class Broken(Exception):
    """The records contradict each other."""


class Shift(Before):
    def __init__(self, folder, without=()):
        apart = folder / "pulls.csv"
        self.pulls = collections.defaultdict(dict)  # {(tool, session): {reading: count}}
        if apart.exists() and "pulls" not in without:
            for r in rows(folder, "pulls.csv"):
                if r["quality"] == "good" and r["count"] != "":
                    self.pulls[r["tool"], r["session"]][int(r["sequence"])] = int(r["count"])
        self.counted = bool(self.pulls)
        self.told, self.places, self.contradicted = {}, {}, set()
        super().__init__(folder, without)
        apart = folder / "pointers.csv"
        self.pointers = {r["incidentId"]: r for r in rows(folder, "pointers.csv")} if apart.exists() and "pointers" not in without else {}
        self.marks = {tool: self.read_marks(tool) for tool in self.equipment}

    def span(self, clock, at, received=None):
        if clock == "qms":
            return at - UNSYNCED, at + UNSYNCED if received is None else min(at + UNSYNCED, received)
        return super().span(clock, at, received)

    # -------------------------------------------------------------------------------------------------- tightenings

    def read_scans(self, table, last):
        """Also where a car surely stood: between an arrival and a departure of its own with no scan lost between them."""
        self.stood, root, final = collections.defaultdict(list), {}, {}  # {car: [(station, since, until)]}
        for r in sorted(table, key=lambda r: ms(r["receivedAt"])):
            if r["eventId"] not in root:
                of = root[r["eventId"]] = root.get(r["replaces"], r["replaces"]) or r["eventId"]
                final[of] = r
        at = {(r["station"], int(r["scanNumber"])): r for r in final.values()}
        for (station, n), r in at.items():
            q = at.get((station, n + 1))
            if q and (r["step"], q["step"], r["unit"]) == ("arrive", "depart", q["unit"]):
                since, until = (self.span("mes", ms(x["scannedAt"]), ms(x["receivedAt"])) for x in (r, q))
                if since[1] < until[0]:
                    self.stood[r["unit"]].append((station, since[1], until[0]))
        return super().read_scans(table, last)

    def gaps(self, tool, spans):
        """The parts of the spans in which a visit without scans may have been."""
        stays = [s for s in self.stays[self.equipment[tool]["station"]] if ANYONE in s.units]
        return [(max(a, s.since), min(b, s.until)) for a, b in spans for s in stays if s.since <= b and s.until >= a]

    def elsewhere(self, unit, tool, gaps):
        """Whether the car surely stood at another station all through each of the gaps."""
        here = self.equipment[tool]["station"]
        return all(any(s != here and since < a and b < until for s, since, until in self.stood[unit]) for a, b in gaps)

    def read_works(self, tool, table):
        found, works, clock = collections.defaultdict(dict), [], self.equipment_clock(tool, "resultClock")
        for r in table:
            found[r["session"]][int(r["sequence"])] = (self.span(clock, ms(r["startedAt"]), ms(r["receivedAt"])), r["program"])
            if r["session"] not in dict(self.sessions.get(tool, [])):
                self.sessions.setdefault(tool, []).append((r["session"], found[r["session"]][int(r["sequence"])][0]))
                self.sessions[tool].sort(key=lambda x: x[1])
        for session, _ in self.sessions.get(tool, []):
            of, runs, (low, high) = found[session], self.running(tool, session), self.reach(tool, session)
            starts = [r[0] for r in runs]

            def within(a, b):
                k, out = max(0, bisect.bisect_right(starts, a) - 1), []
                while k and runs[k - 1][1] >= a:
                    k -= 1
                while k < len(runs) and runs[k][0] <= b:
                    if runs[k][1] >= a:
                        out.append((max(a, runs[k][0]), min(b, runs[k][1])))
                    k += 1
                return out

            # every number up to the last one that was told: [spans, program]
            numbered, known = {}, sorted(of)
            ordered = dict(zip(known, self.ordered(of[n][0] for n in known)))
            after = low
            for i, n in enumerate(known):
                for lost in range(known[i - 1] + 1 if i else 1, n):
                    numbered[lost] = (within(after, ordered[n][1]), None)
                numbered[n] = (within(*ordered[n]) or [ordered[n]], of[n][1])
                after = ordered[n][0]
            self.told[tool, session] = numbered
            count = self.pulls.get((tool, session))
            if not self.counted:
                works += [Work(spans, program, True, session, n, None, None) for n, (spans, program) in numbered.items()]
                works.append(Work(within(low, high), None, False, session, None, None, None))
                works += self.felt(tool, session, runs, numbered)
            elif not count:
                works += [Work(spans, program, True, session, n, None, None) for n, (spans, program) in numbered.items()]
                works.append(Work(within(low, high), None, False, session, None, None, None))
            else:
                works += self.matched(tool, session, count, numbered, within, low, high)
        return works

    def felt(self, tool, session, runs, numbered):
        """Torque was read while nothing that has a number can have been going on: a tightening that nobody told of, for certain."""
        out = []
        for _, span, values in self.readings.get((tool, session), []):
            if float(values.get("Torque") or 0) <= TOUCH:
                continue
            here = [(a, min(b, span[1])) for a, b in runs if a <= span[1] and b >= span[0]]
            if here and not any(x <= b and y >= a for a, b in here for spans, _ in numbered.values() for x, y in spans):
                out.append(Work(here, None, True, session, None, None, None))
        return out

    def matched(self, tool, session, count, numbered, within, low, high):
        """Every rise of the torque count is a tightening. The numbers follow the same order, so each of them stands for one rise, and a rise that
        no number can stand for left no record."""
        spans = {n: s for n, s, _ in self.readings.get((tool, session), [])}
        rises, last, at, since = [], 0, None, low
        for n in sorted(count):
            if n not in spans:
                continue
            if count[n] < last:
                self.contradicted.add((tool, session))
                return []
            rises += [((since, spans[n][1]), (at, n))] * (count[n] - last)
            last, at, since = count[n], n, spans[n][0]
        total, numbers = len(rises), sorted(numbered)

        def fits(k, p):  # places from `total` on lie after the last reading
            a, b = rises[p][0] if p < total else (since, high)
            return any(x <= b and y >= a for x, y in numbered[numbers[k]][0])

        first, latest, p = [], [0] * len(numbers), -1
        for k in range(len(numbers)):
            p += 1
            while p < total and not fits(k, p):
                p += 1
            if p >= total and not fits(k, p):
                self.contradicted.add((tool, session))
                return []
            first.append(p)
        p = total + len(numbers)
        for k in reversed(range(len(numbers))):
            p -= 1
            while p >= 0 and not fits(k, p):
                p = p - 1 if p < total else total - 1
            if p < 0:
                self.contradicted.add((tool, session))
                return []
            latest[k] = p
        out, stands = [], collections.defaultdict(list)
        for k in range(len(numbers)):
            for p in range(first[k], min(latest[k], total - 1) + 1):
                if fits(k, p):
                    stands[p].append(k)
        for p, ((a, b), between) in enumerate(rises):
            split = bisect.bisect_left(first, p)  # so many numbers can stand before it
            alone = split == len(numbers) or latest[split] > p
            of = stands[p]
            if alone or not of:
                where, program = within(a, b), None
            else:
                where = sorted({(max(a, x), min(b, y)) for k in of for x, y in numbered[numbers[k]][0] if x <= b and y >= a})
                programs = {numbered[numbers[k]][1] for k in of}
                program = programs.pop() if len(programs) == 1 else None
            out.append(Work(where, program, True, session, None, p + 1, between))
        for k, n in enumerate(numbers):
            if latest[k] >= total:
                where = [(max(since, x), y) for x, y in numbered[n][0] if y >= since]
                out.append(Work(where, numbered[n][1], first[k] >= total, session, n, None, None))
        out.append(Work(within(since, high), None, False, session, None, None, (at, None)))
        self.places[tool, session] = rises
        return out

    # -------------------------------------------------------------------------------------------------- selections, by their readings

    def read_marks(self, tool):
        """{id of a choice: (the last reading before it, its first, its last, the first one after it)}"""
        out = {}
        for session, _ in self.sessions.get(tool, []):
            seen = []
            for n, _, values in self.selected.get((tool, session), []):
                if "SelectionCount" in values:
                    if not seen or seen[-1][0] != int(values["SelectionCount"]):
                        seen.append([int(values["SelectionCount"]), n, n])
                    seen[-1][2] = n
            for i, (count, first, last) in enumerate(seen):
                out[session, count] = (seen[i - 1][2] if i else None, first, last, seen[i + 1][1] if i + 1 < len(seen) else None)
        return out

    def during(self, tool, work, choice):
        """(whether the tightening may have started under the selection, whether it must have)"""
        marks = self.marks[tool].get((choice.session, choice.count)) if choice.count is not None else None
        if work.between and marks and work.session == choice.session:
            (i, j), (before, first, last, after) = work.between, marks
            may = (after is None or i is None or i < after) and (before is None or j is None or j > before)
            return may, i is not None and j is not None and i >= first and j <= last
        may = work.session == choice.session and any(b >= choice.since and a <= choice.until for a, b in work.spans)
        return may, may and all(choice.since <= a and b <= choice.until for a, b in work.spans)

    def pointed(self, incident, pointer):
        """The selections that a pointer names. The count itself, or the hidden ones among which it lies."""
        tool, session, count = incident["tool"], pointer["session"], int(pointer["selectionCount"])
        here = [c for c in self.choices[tool] if c.session == session]
        found = [c for c in here if c.count == count]
        if not found:
            for k, c in enumerate(here):
                below = max((x.count for x in here[:k] if x.count is not None), default=-1)
                above = min((x.count for x in here[k + 1:] if x.count is not None), default=EVER)
                if c.count is None and below < count < above:
                    found.append(Choice(session, None, incident["program"], c.since, c.until))
        if not found or any(c.program not in (incident["program"], None) for c in found):
            raise Broken("the pointer names a selection that the readings do not show")
        if incident["noticedAt"] and not incident["changeId"]:  # a named change may be noticed long after it ended
            a, b = self.span("qms", ms(incident["noticedAt"]), ms(incident["receivedAt"]))
            if not any(c.since <= b and c.until >= a for s in found for c in self.goes_on(tool, s)):
                raise Broken("the selection that the pointer names was not in force near the written time")
        if incident["changeId"]:
            may = super().meant(incident)
            if not any(c.since <= f.until and c.until >= f.since for c in may for f in found):
                raise Broken("the selection that the pointer names is not the one of the change")
        return found

    def goes_on(self, tool, choice):
        return super().goes_on(tool, choice) if any(c is choice for c in self.choices[tool]) else [choice]

    # -------------------------------------------------------------------------------------------------- the moments of a check

    def moment(self, tool, incident, which, pointer):
        """(the span of a check, (session order, number), (session order, torque count))"""
        a, b = self.span("qms", ms(incident["suspect" + which]), ms(incident["receivedAt"]))
        if not pointer:
            return (a, b), None, None
        side = which.lower()
        session, number, pulls = pointer[side + "Session"], int(pointer[side + "Sequence"]), pointer[side + "Pulls"]
        if session not in dict(self.sessions.get(tool, [])):
            raise Broken("the pointer names a session that the records do not show")
        order, numbered = self.order(tool, session), self.told.get((tool, session), {})
        low, high = self.reach(tool, session)
        a, b = max(a, low), min(b, high)
        before = [n for n in numbered if n <= number]
        if before and numbered[max(before)][0]:
            a = max(a, min(x for x, _ in numbered[max(before)][0]))
        if number + 1 in numbered and numbered[number + 1][0]:
            b = min(b, max(y for _, y in numbered[number + 1][0]))
        if pulls != "" and (tool, session) in self.places:
            rises, n = self.places[tool, session], int(pulls)
            if 0 < n <= len(rises):
                a = max(a, rises[n - 1][0][0])
            elif n > len(rises) and rises:
                a = max(a, rises[-1][0][0])
            if n < len(rises):
                b = min(b, rises[n][0][1])
            if n < number:
                raise Broken("more numbers than tightenings before a check")
        if a > b:
            raise Broken("no moment near the written time fits the pointer")
        return (a, b), (order, number), (order, int(pulls)) if pulls != "" else None

    def suspects(self, tool, incident, pointer):
        """[(work, spans in which it may have counted, whether it must count)] of a tool check"""
        (since, n0, p0), (until, n1, p1) = (self.moment(tool, incident, w, pointer) for w in ("From", "To"))
        if n0 and (n0 > n1 or p0 and p1 and p0 > p1):
            raise Broken("the pointers run backwards")
        out = []
        for w in self.works[tool]:
            order, exact = self.order(tool, w.session), None
            if w.pull is not None and p0:
                exact = p0 < (order, w.pull) <= p1
            elif w.number is not None and n0:
                exact = n0 < (order, w.number) <= n1
            if exact is False:
                continue
            spans = [(max(a, since[0]), min(b, until[1])) for a, b in w.spans if b >= since[0] and a <= until[1]]
            if exact and not spans and w.certain:
                raise Broken("a tightening between the checks lies outside their times")
            out.append((w, spans, w.certain and (exact or all(a >= since[1] and b <= until[0] for a, b in w.spans))))
        return out

    # -------------------------------------------------------------------------------------------------- answers

    def answers(self, incident_id):
        incident, units = self.incidents[incident_id], self.scope[incident_id]
        if incident["status"] == "withdrawn":
            return {u: ("not-affected", "the incident was withdrawn") for u in units}
        try:
            return self.judged(incident, units, self.pointers.get(incident_id))
        except Broken as why:
            return {u: ("unknown", str(why)) for u in units}

    def judged(self, incident, units, pointer):
        tool = incident["tool"]
        if any(t == tool for t, _ in self.contradicted):
            raise Broken("the torque count and the numbers contradict each other")
        if incident["kind"] == "tool-check":
            cases = [self.suspects(tool, incident, pointer)]
        else:
            cases, choices = [], self.choices[tool]
            for choice in self.pointed(incident, pointer) if pointer else self.meant(incident):
                same, works = self.goes_on(tool, choice), []
                others = [c for c in choices if c is not choice and not (choice.count is None and c.since == choice.since and c.until == choice.until)]
                for w in self.works[tool]:
                    fits = [c for c in same if (w.program is None or c.program in (w.program, None)) and self.during(tool, w, c)[0]]
                    spans = [(max(a, c.since), min(b, c.until)) for c in fits for a, b in w.spans if b >= c.since and a <= c.until]
                    sure = w.certain and choice.count is not None and spans and self.during(tool, w, choice)[1] and (
                        bool(w.between) or not any((w.program is None or c.program in (w.program, None)) and self.during(tool, w, c)[0] for c in others))
                    works.append((w, spans, sure))
                cases.append(works)
            if not cases:
                return {u: ("not-affected", "the records shut out that the change took effect") for u in units}
        possible, hidden, certain, gaps = set(), set(), [], []
        for works in cases:
            proven = set()
            for w, spans, sure in works:
                if not spans:
                    continue
                who = self.who(tool, spans)
                possible |= who
                gaps += self.gaps(tool, spans)
                if w.number is None:
                    hidden |= who
                if sure and not who:
                    raise Broken("a tightening while no car was there")
                if sure and len(who) == 1 and ANYONE not in who:
                    proven |= who
            certain.append(proven)
        out = {}
        for u in units:
            if all(u in p for p in certain):
                out[u] = ("affected", "a tightening of the suspect tool can only have been on this car")
            elif u in possible:
                out[u] = ("unknown", "a tightening of the suspect tool may have been on this car" + (", one without a record included" if u in hidden else ""))
            elif not self.elsewhere(u, tool, gaps):
                out[u] = ("unknown", "scans are missing: a visit of this car may be among them")
            else:
                out[u] = ("not-affected", "every tightening that counts was on another car")
        return out
