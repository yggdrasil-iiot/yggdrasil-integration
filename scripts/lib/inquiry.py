"""Which cars did an incident touch? Reads one shift of blind/SPEC.md and answers for every car in question: affected, not-affected, or
unknown when the records allow both. Nothing is guessed: every recorded time is the span its clock leaves open, every hole in a numbered
series is something that may have happened, and an answer other than unknown stands only when all the other possibilities are shut out."""

import bisect
import collections
import json

from blindfeed import ms, rows

SYNCED, UNSYNCED, SIGNAL_DELAY, APPLY_DELAY = 1000, 30_000, 5000, 3000
EVER = 1 << 60
ANYONE = "*"  # a visit that no scan tells of may be of any car
Work = collections.namedtuple("Work", "spans program certain")  # a tightening: when it may have started, its program if known, whether it took place
Choice = collections.namedtuple("Choice", "session count program since until")  # a selected program: the widest span in which it may have been in force
Stay = collections.namedtuple("Stay", "units since until")  # who may have been at the station in a span


class Shift:
    def __init__(self, folder, without=()):
        """without: records to do as if they were not there, to see what each of them is worth."""
        self.clocks, self.without = {}, set(without)
        for r in sorted(rows(folder, "clock.csv"), key=lambda r: ms(r["at"])):
            self.clocks.setdefault(r["clock"], []).append((ms(r["at"]), r["status"]))
        self.equipment = {r["tool"]: r for r in rows(folder, "equipment.csv")}
        self.sessions = self.read_sessions(rows(folder, "sessions.csv"))
        self.readings = self.read_signals([] if "signals" in self.without else rows(folder, "signals.csv"))
        apart = folder / "selections.csv"  # a plant may read the selected program on its own, with numbers of its own
        self.selected = self.read_signals(rows(folder, "selections.csv")) if apart.exists() else self.readings
        self.stays = self.read_scans(rows(folder, "occupancy.csv"), {r["station"]: int(r["last"]) for r in rows(folder, "scan-totals.csv")})
        self.commands = [json.loads(line) for line in (folder / "commands.jsonl").read_text(encoding="utf-8").splitlines() if line]
        results = [] if "results" in self.without else rows(folder, "tightenings.csv")
        self.works = {tool: self.read_works(tool, [r for r in results if r["tool"] == tool]) for tool in self.equipment}
        self.choices = {tool: self.read_choices(tool) for tool in self.equipment}
        self.incidents, self.scope = {}, collections.defaultdict(list)
        for r in rows(folder, "incidents.csv"):
            if r["incidentId"] not in self.incidents or int(r["revision"]) > int(self.incidents[r["incidentId"]]["revision"]):
                self.incidents[r["incidentId"]] = r
        for r in rows(folder, "scope.csv"):
            self.scope[r["incidentId"]].append(r["unit"])

    # -------------------------------------------------------------------------------------------------- when

    def span(self, clock, at, received=None):
        """The true times that a recorded one leaves open. Near a change of the clock's state the wider error counts."""
        error, states = SYNCED, self.clocks.get(clock, [])
        status = "unsynced"
        for since, state in states:
            if since <= at:
                status = state
            if abs(since - at) <= UNSYNCED and len(states) > 1 and since != states[0][0]:
                error = UNSYNCED
        if status != "synced" or "clock" in self.without and not states:
            error = UNSYNCED
        return at - error, at + error if received is None else min(at + error, received)

    @staticmethod
    def ordered(spans):
        """Narrows spans of things known to have followed each other."""
        low, out = -EVER, []
        for a, b in spans:
            low = max(low, a)
            out.append([low, b])
        high = EVER
        for s in reversed(out):
            high = s[1] = min(high, s[1])
        return [(a, b) if a <= b else (b, a) for a, b in out]

    # -------------------------------------------------------------------------------------------------- sessions and signals

    def read_sessions(self, table):
        """The sessions of each tool in order: {tool: [(session, span of the start)]}."""
        found = collections.defaultdict(dict)
        for r in sorted(table, key=lambda r: ms(r["receivedAt"])):
            if r["event"] == "start":
                found[r["tool"]].setdefault(r["session"], self.span(self.equipment_clock(r["tool"], "signalClock"), ms(r["sourceTime"]), ms(r["receivedAt"])))
        return {tool: sorted(of.items(), key=lambda x: x[1]) for tool, of in found.items()}

    def equipment_clock(self, tool, which):
        return self.equipment[tool][which]

    def read_signals(self, table):
        """{(tool, session): [(sequence, span, {signal: value})]}, without the values that say nothing."""
        found = collections.defaultdict(dict)
        for r in table:
            n, received = int(r["sequence"]), ms(r["receivedAt"])
            if n not in found[r["tool"], r["session"]]:
                a, b = self.span(self.equipment_clock(r["tool"], "signalClock"), ms(r["sourceTime"]), received)
                found[r["tool"], r["session"]][n] = ((max(a, min(b, received - SIGNAL_DELAY)), b), {})
            if r["quality"] == "good" and r["value"] != "":
                found[r["tool"], r["session"]][n][1][r["signal"]] = r["value"]
        out = {}
        for key, of in found.items():
            numbers = sorted(of)
            out[key] = list(zip(numbers, self.ordered(of[n][0] for n in numbers), (of[n][1] for n in numbers)))
            if key[1] not in dict(self.sessions.get(key[0], [])):  # its start was not told
                self.sessions.setdefault(key[0], []).append((key[1], out[key][0][1]))
        for tool in self.sessions:
            self.sessions[tool].sort(key=lambda x: x[1])
        return out

    def reach(self, tool, session):
        """The widest span of a session: from its start to the start of the next one."""
        names = [s for s, _ in self.sessions[tool]]
        n = names.index(session)
        return self.sessions[tool][n][1][0] if n else -EVER, self.sessions[tool][n + 1][1][1] if n + 1 < len(names) else EVER

    def running(self, tool, session):
        """The spans in which the tool may have run. A run lasts two seconds or more and there is a reading every second, so none hides between two
        readings of a stopped tool, even when the one between them is missing. That a run lies within one visit is likely, but nobody warrants it."""
        a, b = self.reach(tool, session)
        out, last, low, ran = [], (None, None), a, False
        for n, span, values in self.readings.get((tool, session), []):
            if "Running" not in values:
                continue
            on = values["Running"] == "1"
            if on:
                ran = True
            else:
                if ran or last[1] is not False or n > last[0] + 2:
                    out.append((low, span[1]))
                low, ran = span[0], False
            last = (n, on)
        return out + [(low, b)]

    # -------------------------------------------------------------------------------------------------- tightenings

    def read_works(self, tool, table):
        """Every tightening that was told, and in every hole of the numbers those that may have been."""
        found, works = collections.defaultdict(dict), []
        clock = self.equipment_clock(tool, "resultClock")
        for r in table:
            found[r["session"]][int(r["sequence"])] = (self.span(clock, ms(r["startedAt"]), ms(r["receivedAt"])), r["program"] if "program" not in self.without else None)
            if r["session"] not in dict(self.sessions.get(tool, [])):
                self.sessions.setdefault(tool, []).append((r["session"], found[r["session"]][int(r["sequence"])][0]))
                self.sessions[tool].sort(key=lambda x: x[1])
        for session, _ in self.sessions.get(tool, []):
            of, runs = found[session], self.running(tool, session)
            starts, numbers = [r[0] for r in runs], sorted(of)
            spans = self.ordered(of[n][0] for n in numbers)

            def within(a, b):
                k, out = max(0, bisect.bisect_right(starts, a) - 1), []
                while k and runs[k - 1][1] >= a:
                    k -= 1
                while k < len(runs) and runs[k][0] <= b:
                    if runs[k][1] >= a:
                        out.append((max(a, runs[k][0]), min(b, runs[k][1])))
                    k += 1
                return out

            low, high = self.reach(tool, session)
            last, after = 0, low
            for n, span in zip(numbers, spans):
                if n > last + 1 or "numbers" in self.without:
                    works.append(Work(within(after, span[1]), None, "numbers" not in self.without))
                works.append(Work(within(*span) or [span], of[n][1], True))
                last, after = n, span[0]
            works.append(Work(within(after, high), None, False))
        return works

    # -------------------------------------------------------------------------------------------------- cars

    def read_scans(self, table, last):
        """Who may have been at each station, and when. The reader numbers its scans, so a lost one leaves a hole."""
        rank, root, final = {}, {}, {}
        for r in sorted(table, key=lambda r: ms(r["receivedAt"])):
            if r["eventId"] in root:
                continue
            of = root[r["eventId"]] = root.get(r["replaces"], r["replaces"]) or r["eventId"]
            final[of] = r
        stays = {}
        for station, total in last.items():
            here = sorted((int(r["scanNumber"]), r) for r in final.values() if r["station"] == station)
            void = {n for n, r in here if r["step"] == "cancel"}
            real = [(n, r) for n, r in here if r["step"] != "cancel"]
            spans = self.ordered(self.span("mes", ms(r["scannedAt"]), ms(r["receivedAt"])) for _, r in real)
            marks = [(0, None, (-EVER, -EVER))] + [(n, r, s) for (n, r), s in zip(real, spans)] + [(total + 1, None, (EVER, EVER))]
            out = []
            for (n, r, s), (m, q, t) in zip(marks, marks[1:]):
                lost = m - n - 1 - sum(n < v < m for v in void)
                if "scan-numbers" in self.without:
                    lost = EVER
                there = r["unit"] if r and r["step"] == "arrive" else None  # who stands there after the one scan
                comes = q["unit"] if q and q["step"] == "depart" else None  # who must stand there before the next
                units = {u for u in (there, comes) if u}
                # Arrivals and departures take turns. One more car takes two scans of its own, on top of those that the two ends lack. Fewer
                # lost scans than the two ends lack cannot be: then nothing is known.
                own = 0 if there == comes else len(units)
                open_end = r is None or q is None
                if lost >= own + (2 if there is None or comes is None or there != comes else 4) or lost and open_end or lost < own and not open_end:
                    units.add(ANYONE)
                if units:
                    out.append(Stay(frozenset(units), s[0], t[1]))
            stays[station] = out
        return stays

    def who(self, tool, spans):
        """The cars that a work in these spans may be of."""
        found, stays = set(), self.stays[self.equipment[tool]["station"]]
        for a, b in spans:
            for s in stays:
                if s.since <= b and s.until >= a:
                    found |= s.units
        return found

    # -------------------------------------------------------------------------------------------------- selections

    def read_choices(self, tool):
        """The selections of a tool in order. A count that jumps hides selections whose program nobody knows."""
        out = []
        for session, _ in self.sessions.get(tool, []):
            low, high = self.reach(tool, session)
            seen = []  # [count, program, first span, last span]
            for _, span, values in self.selected.get((tool, session), []):
                if "SelectionCount" not in values or "selections" in self.without:
                    if "Program" in values and "selections" in self.without and (not seen or seen[-1][1] != values["Program"]):
                        seen.append([len(seen), values["Program"], span, span])
                    elif seen and "selections" in self.without:
                        seen[-1][3] = span
                    continue
                count = int(values["SelectionCount"])
                if not seen or seen[-1][0] != count:
                    seen.append([count, None, span, span])
                seen[-1][3] = span
                seen[-1][1] = values.get("Program", seen[-1][1])
            before = (-1, low)
            for n, (count, program, first, last) in enumerate(seen):
                if count > before[0] + 1:
                    out.append(Choice(session, None, None, before[1], first[1]))
                until = seen[n + 1][2][1] if n + 1 < len(seen) else high
                out.append(Choice(session, count, program, before[1], until))
                before = (count, last[0])
            out.append(Choice(session, None, None, before[1], high))  # after the last reading of a session anything may have been selected
        return out

    def meant(self, incident):
        """The selections that the incident may speak of; one of them is it."""
        choices, program = self.choices[incident["tool"]], incident["program"]
        may = [c for c in choices if c.program in (program, None)]
        if incident["changeId"] and "ledger" not in self.without:
            told = {}
            for c in self.commands:
                if c["changeId"] == incident["changeId"]:
                    told[c["event"]] = self.span("gateway", ms(c["at"]), ms(c["receivedAt"]))
            if "refused" in told:
                return []
            low = max((s[0] for s in told.values() if s is not told.get("applied")), default=-EVER)
            a, b = told.get("applied", (low + APPLY_DELAY, EVER))
            a = max(a - APPLY_DELAY, low)
            # It began there: the selection was not in force before, and its first sign comes at the latest when `began` ends.
            return [c for c in may if c.since <= b and self.began(c) >= a and c.count != 0]
        if incident["noticedAt"]:
            a, b = self.span("qms", ms(incident["noticedAt"]), ms(incident["receivedAt"]))
            return [c for c in may if c.since <= b and c.until >= a]
        return may

    def began(self, choice):
        """The latest moment at which a selection can have been made."""
        if choice.count is None:
            return choice.until
        for _, span, values in self.selected.get(self.key(choice), []):
            if values.get("SelectionCount") == str(choice.count):
                return span[1]
        return choice.until

    def key(self, choice):
        return next((t, choice.session) for t, of in self.choices.items() if any(c is choice for c in of))

    def goes_on(self, tool, choice):
        """The selection itself and those that may be the same one: a new session counts from zero again without anyone having selected."""
        choices, out = self.choices[tool], [choice]
        for step in (1, -1):
            at = choice
            while True:
                near = [c for c in choices if c.session != at.session and c.program in (choice.program, None) and
                        ((c.count == 0 and c.since <= at.until and self.last_of(choices, at)) if step > 0 else (at.count == 0 and self.last_of(choices, c) and c.until >= at.since))
                        and c not in out and abs(self.order(tool, c.session) - self.order(tool, at.session)) == 1]
                if not near:
                    break
                out += near
                at = near[0]
        return out

    def order(self, tool, session):
        return [s for s, _ in self.sessions[tool]].index(session)

    @staticmethod
    def last_of(choices, choice):
        """Whether it may have been the last one of its session."""
        return choice.until >= max(c.until for c in choices if c.session == choice.session)

    # -------------------------------------------------------------------------------------------------- answers

    def answers(self, incident_id):
        """{unit: (answer, reason)}"""
        incident, units = self.incidents[incident_id], self.scope[incident_id]
        if incident["status"] == "withdrawn":
            return {u: ("not-affected", "the incident was withdrawn") for u in units}
        tool = incident["tool"]
        if incident["kind"] == "tool-check":
            since, until = (self.span("qms", ms(incident[k]), ms(incident["receivedAt"])) for k in ("suspectFrom", "suspectTo"))
            cases = [([], [(w, [(max(a, since[0]), min(b, until[1])) for a, b in w.spans if b >= since[0] and a <= until[1]],
                            w.certain and all(a >= since[1] and b <= until[0] for a, b in w.spans)) for w in self.works[tool]])]
        else:
            cases, choices = [], self.choices[tool]
            for choice in self.meant(incident):
                same, works = self.goes_on(tool, choice), []
                others = [c for c in choices if c is not choice]
                for w in self.works[tool]:
                    fits = [c for c in same if w.program is None or c.program in (w.program, None)]
                    spans = [(max(a, c.since), min(b, c.until)) for c in fits for a, b in w.spans if b >= c.since and a <= c.until]
                    sure = w.certain and choice.count is not None and spans and all(choice.since <= a and b <= choice.until for a, b in w.spans) and not any(
                        c.since <= b and c.until >= a and (w.program is None or c.program in (w.program, None)) for c in others for a, b in w.spans)
                    works.append((w, spans, sure))
                cases.append((same, works))
            if not cases:
                return {u: ("not-affected", "the records shut out that the change took effect") for u in units}
        possible, certain = set(), []
        for _, works in cases:
            proven = set()
            for w, spans, sure in works:
                if not spans:
                    continue
                who = self.who(tool, spans)
                possible |= who
                if sure and not who:
                    return {u: ("unknown", "the records contradict each other: a tightening while no car was there") for u in units}
                if sure and w.spans:
                    whole = self.who(tool, w.spans)
                    if len(whole) == 1 and ANYONE not in whole:
                        proven |= whole
            certain.append(proven)
        out = {}
        for u in units:
            if all(u in p for p in certain):
                out[u] = ("affected", "a tightening of the suspect tool can only have been on this car")
            elif u in possible:
                out[u] = ("unknown", "a tightening of the suspect tool may have been on this car")
            elif ANYONE in possible:
                out[u] = ("unknown", "scans are missing: a visit of this car may be among them")
            else:
                out[u] = ("not-affected", "every tightening that counts was on another car")
        return out
