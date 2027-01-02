"""Did the suspect tool work on this car between its last good check and the failed one, or while it had the wrong program? Answers from the records of a plant and from what the
plant warrants about them, and from nothing else: affected, not-affected or unknown.

What nobody warrants does not hold. A tightening may always have left no result, so a car is let go only when it cannot have stood at the
station while the tool may have run. Records that contradict each other do not say which of them is wrong: every car of the incident stays held."""

import collections

from selected import EVER, Selected, without

ANYONE = None
OTHERS = "*"  # in an answer: every car that a scan shows and that is not listed
ALWAYS = (("visits-numbered", None), ("visits-corrected", None), ("one-car", None), ("tool-stays", None), ("incident-final", None), ("clock-error", "visits"), ("clock-error", "incidents"))
SCANS = ("visits-numbered", "visits-corrected", "one-car")  # together they say who stood at a station from one scan to the next
TO_CONFIRM = (("results-real", None), ("clock-error", "tightenings"))
TO_NARROW = (("running-read", None), ("clock-error", "signals"))
PROGRAM = (("program-read", None), ("selections-counted", None), ("clock-error", "programs"), ("results-program", None))  # what an incident of a wrong program needs besides
# what goes unanswered without it, and what to keep from now on
WHY = {
    "visits-numbered": ("no car can be let go or confirmed", "a number that the reader raises with every arrival and departure, and its last value when the file is closed"),
    "visits-corrected": ("no car can be let go or confirmed", "every correction and cancellation of a scan, with the id of the scan it stands for"),
    "one-car": ("no car can be let go or confirmed", "how many cars the station holds at a time"),
    "tool-stays": ("no car can be let go or confirmed", "which station a tool worked at, from when to when"),
    "incident-final": ("no car can be let go or confirmed", "the revisions of an incident and which one is the last"),
    "clock-error/visits": ("no car can be let go or confirmed", "how far the clock of the scanner was off, and how far a scan is from the real arrival"),
    "clock-error/incidents": ("no car can be let go or confirmed", "the time of both checks from a clock, not by hand"),
    "results-real": ("no car can be confirmed as affected", "a result for every tightening, with the time it started"),
    "clock-error/tightenings": ("no car can be confirmed as affected", "how far the clock of the tool was off"),
    "running-read": ("cars at the station while the tool stood still stay held", "whether the tool runs, read more often than its shortest run lasts"),
    "clock-error/signals": ("cars at the station while the tool stood still stay held", "how far the clock of the controller was off"),
    "scanTotals": ("no car can be let go or confirmed", "the last number of the reader when the file is closed, and the first when it does not begin at 1"),
    "visits.scanNumber": ("no car can be let go or confirmed", "a number that the reader raises with every arrival and departure"),
    "visits.replaces": ("corrections cannot be followed", "the id of the scan that a correction stands for"),
    "tightenings": ("no car can be confirmed as affected", "a result for every tightening, with the time it started"),
    "signals": ("cars at the station while the tool stood still stay held", "whether the tool runs, with a number for every reading"),
    "signals.readNumber": ("cars at the station while the tool stood still stay held", "a number for every reading"),
    "signals.session": ("cars at the station while the tool stood still stay held", "an id for every start of the controller"),
    "signals.quality": ("cars at the station while the tool stood still stay held", "the quality of every reading"),
    "scope": ("a car that the plant suspects and no scan shows is not asked about", "the cars that were looked at for an incident"),
    "incidents.revision": ("which row of an incident stands is not recorded", "a revision number of every incident"),
    "incidents.suspectFrom": ("the incident cannot be answered", "when the tool last passed a check"),
    "incidents.suspectTo": ("the incident cannot be answered", "when the tool failed the check"),
    "wrong-program": ("incidents of a wrong program are not judged", "which program was wrong, a time at which the tool had it or the change that brought it, and readings of the program that the tool has selected"),
    "applications": ("the incident cannot be answered", "every application of a change, with the time it took effect"),
    "applied-within": ("the incident cannot be answered", "how long after its effect an application is written down, and every application of a change that was applied again"),
    "clock-error/applications": ("the incident cannot be answered", "how far the clock of the applications was off"),
    "program-names": ("readings and results do not tell when the wrong program began and ended, and an incident at a time without it cannot be answered", "one name for a program in every table"),
    "program-read": ("readings do not tell when the wrong program began and ended", "the program that the tool has selected and its count of selections, read from the tool at one moment"),
    "selections-counted": ("cars that were there while another program was surely selected may stay held, and no car can be confirmed as affected", "a count that rises whenever the program changes, by whoever, and never goes back, and a new id for every start of the controller"),
    "clock-error/programs": ("readings do not tell when the wrong program began and ended", "how far the clock of these readings was off"),
    "results-program": ("results do not tell when the wrong program began and ended", "the program that was selected when a tightening started, on its result"),
    "programs": ("when the wrong program began and ended may stay open", "the program that the tool has selected, read again and again"),
    "programs.quality": ("readings do not tell when the wrong program began and ended", "the quality of every reading"),
    "programs.session": ("cars that were there while another program was surely selected may stay held, and no car can be confirmed as affected", "an id for every start of the controller"),
    "programs.readNumber": ("cars that were there while another program was surely selected may stay held, and no car can be confirmed as affected", "a number for every reading"),
    "programs.selectionCount": ("cars that were there while another program was surely selected may stay held, and no car can be confirmed as affected", "a count that rises whenever the program changes"),
    "tightenings.program": ("results do not tell when the wrong program began and ended", "the program that was selected when a tightening started, on its result"),
    "another-time": ("the answers are about the time around the incident only", "an incident of its own for every other time at which the program was wrong"),
}
State = collections.namedtuple("State", "who since until surely_since surely_until")  # the widest span and the one that is certain


Scans = collections.namedtuple("Scans", "numbers void nameless unclear first total lost")  # numbers: {number: the scan that stands}


class Warranted:
    """Records, and what their plant warrants about them."""

    why, partial, totals, alone = WHY, "cars that the missing rows may speak of stay held", "scanTotals", "incidents."  # alone: a row of these lacks what WHY says itself

    def __init__(self, records):
        self.t, self.columns, self.resolution, self.claims = records["tables"], records["columns"], records["resolution"], records["claims"]
        self.broken, self.items, self.found = collections.defaultdict(list), {}, {}
        self.odd = collections.defaultdict(list)  # what contradicts itself about the programs of a tool only

    # ---------------------------------------------------------------------------------------------- what is warranted

    def said(self, id_, of=None, equipment=(), since=None, until=None):
        key = id_, of, equipment
        if key not in self.found:
            self.found[key] = [c for c in self.claims if c["id"] == id_ and c.get("of") == of and ("equipment" not in c or set(equipment) & set(c["equipment"]))]
        return self.found[key] if since is None else [c for c in self.found[key] if c.get("from", -EVER) <= since and until <= c.get("to", EVER)]

    def span(self, table, equipment, at):
        """The true times that a recorded one leaves open, or None when nobody says how wrong the clock may be."""
        if at is None:
            return None
        # near the end of a better claim the time may have been written under a worse one
        near = max((round(c["seconds"] * 1000) for c in self.said("clock-error", table, equipment)), default=0) + self.resolution[table]
        errors = [c["seconds"] for c in self.said("clock-error", table, equipment, at, at) if c.get("from", -EVER) <= at - near and at + near <= c.get("to", EVER)]
        return (at - round(min(errors) * 1000) - self.resolution[table], at + round(min(errors) * 1000) + self.resolution[table]) if errors else None

    def note(self, item, state, where="", rows=(), detail=""):
        stops, record = self.why[item]
        if state == "partial" and not item.startswith(self.alone):
            stops = self.partial
        self.items[item, state, where] = {"item": item, "state": state, "where": where, "detail": detail, "rows": list(rows)[:20], "stops": stops, "record": record}

    def usable(self, station, totals):
        """The scan of every number of a station after its corrections, and what is missing."""
        rows, by_id, wrong = [], {}, self.broken[station]
        for r in self.t["visits"]:
            if r["station"] != station:
                continue
            same = {k: v for k, v in r.items() if k != "row"}
            if r["eventId"] not in by_id:
                by_id[r["eventId"]] = same
                rows.append(r)
            elif by_id[r["eventId"]] != same:
                wrong.append(("visits", "one id, two different scans", [r["row"]]))
        if "scanNumber" not in self.columns["visits"]:
            return None
        # a correction at another station takes its scan away from here, and whoever it was may have stood here or not
        moved = {r["replaces"] for r in self.t["visits"] if r.get("replaces") and r["station"] != station}
        groups = collections.defaultdict(list)
        for r in rows:
            first, chain = r["eventId"], {r["eventId"]}
            while (before := by_id.get(first, {}).get("replaces")) and before not in chain:
                first = before
                chain.add(first)
            groups[min(chain) if before else first].append(r)
        numbers, unclear, nameless = {}, [], []
        for of in groups.values():
            replaced = {r.get("replaces") for r in of}
            last, given = [r for r in of if r["eventId"] not in replaced], {r["scanNumber"] for r in of} - {None}
            if len(last) != 1:
                wrong.append(("visits", "two corrections of one scan, or corrections in a circle", [r["row"] for r in of]))
            elif len(given) > 1:
                wrong.append(("visits", "a correction has another number than the scan it stands for", [r["row"] for r in of]))
            elif not given:
                nameless.append(last[0])
            elif any(r["eventId"] in moved for r in of):
                unclear += [r["row"] for r in of]
            elif (n := given.pop()) in numbers:
                wrong.append(("visits", "two scans with one number", [numbers[n]["row"], last[0]["row"]]))
            else:
                numbers[n] = last[0]
        if len({(r.get("first"), r["last"]) for r in totals}) > 1:
            wrong.append((self.totals, "two last numbers of one station", [r["row"] for r in totals]))
        first, total = max((1 if r.get("first") is None else r["first"] for r in totals), default=1), max((r["last"] for r in totals), default=None)
        if numbers and (total is not None and max(numbers) > total or min(numbers) < first):
            wrong.append(("visits", "a number above the last one or below the first", [numbers[min(numbers)]["row"], numbers[max(numbers)]["row"]]))
        if total is None and self.totals in self.t:
            self.note(self.totals, "partial", station)
        lost = (max(numbers, default=first - 1) if total is None else total) - first + 1 - len(numbers)
        if lost > 0 or unclear or nameless:
            self.note("visits-numbered", "partial", station, unclear + [r["row"] for r in nameless], f"{lost} numbers without a scan that can be used")
        void = {n for n, r in numbers.items() if r["step"] == "cancel"}
        return Scans({n: numbers[n] for n in sorted(numbers) if n not in void}, void, nameless, unclear, first, total, lost)


class Inquiry(Warranted):
    def __init__(self, records):
        super().__init__(records)
        self.at = {}
        for r in self.t["equipment"]:
            if self.at.setdefault(r["tool"], r["station"]) != r["station"]:
                self.broken[r["tool"]].append(("equipment", "the tool has two stations", [r["row"]]))
        self.seen = collections.defaultdict(set)  # {station: cars}
        for r in self.t["visits"]:
            self.seen[r["station"]].add(r["unit"])
        self.states = {s: self.read_visits(s) for s in set(self.at.values()) | set(self.seen)}
        self.stops = {tool: self.read_signals(tool) for tool in self.at}
        self.works = {tool: self.read_tightenings(tool) for tool in self.at}
        self.selected = {tool: Selected(self, tool) for tool in {r["tool"] for r in self.t["incidents"] if r["kind"] == "wrong-program" and r.get("program")} & set(self.at)}
        for tool, of in self.selected.items():
            self.odd[tool] += of.wrong

    # ---------------------------------------------------------------------------------------------- cars

    def read_visits(self, station):
        """Who may have stood at the station and who surely did, in order. None when the scans cannot tell."""
        scans = self.usable(station, [r for r in self.t.get("scanTotals", []) if r["station"] == station])
        if scans is None:
            return None
        numbers, void, nameless, _, first, total, lost = scans
        wrong = self.broken[station]
        marks = []  # (number, car that stands there after it, car that stood there before it, span)
        for n in sorted(numbers):
            r = numbers[n]
            if r["unit"] is not None and (span := self.span("visits", (station,), r["scannedAt"])):
                marks.append((n, r["unit"] if r["step"] == "arrive" else "", r["unit"] if r["step"] == "depart" else "", span))
        out, (last, there, since) = [], (first - 1, ANYONE, (-EVER, -EVER))
        late = (-EVER, 0)  # the latest time that an earlier number surely has, and its row
        for n, after, stood, span in [*marks, (EVER if total is None else total + 1, ANYONE, ANYONE, (EVER, EVER))]:
            if span[1] < late[0] and self.holds(("visits-numbered",), station, span[1], late[0]):
                wrong.append(("visits", "a later number with an earlier time", [late[1], numbers[n]["row"]]))
            whole = n - last - 1 == sum(last < v < n for v in void)
            if whole and ANYONE not in (there, stood) and there != stood and self.holds(SCANS, station, since[0], span[1]):
                wrong.append(("visits", "a car comes while another one stands there, or leaves without having come", [late[1], numbers[n]["row"]]))
            known = [] if not whole or ANYONE not in (there, stood) and there != stood else self.reach(station, since, span)
            who = there if there is not ANYONE else stood
            for low, high in known if who is not ANYONE else []:
                out += [State(who, low, high, max(low, since[1]), min(high, span[0])), State(ANYONE, since[0], low - 1, EVER, -EVER), State(ANYONE, high + 1, span[1], EVER, -EVER)]
            if who is ANYONE or not known:
                out.append(State(ANYONE, since[0], span[1], EVER, -EVER))
            last, there, since, late = n, after, span, max(late, (span[0], numbers[n]["row"] if n in numbers else 0))
        # a scan without its number is one of those that are missing, or there is a scan that was never numbered
        odd = [(r["row"], span) for r in nameless if (span := self.span("visits", (station,), r["scannedAt"])) is None or self.holds(("visits-numbered",), station, *span)]
        if astray := [row for row, span in odd if span and not any(s.who is ANYONE and s.since <= span[1] and span[0] <= s.until for s in out)] or total is not None and len(odd) > lost and [row for row, _ in odd]:
            wrong.append(("visits", "a scan without a number where no number is missing", astray))
        return [s for s in out if s.since <= s.until]

    def holds(self, ids, station, a, b):
        return all(self.said(i, None, (station,), a, b) for i in ids)

    def reach(self, station, since, until):
        """The parts of the time between two scans in which the guarantees hold all the way to one of the scans, so that it tells who was there."""
        a, b = since[0], until[1]
        if self.holds(SCANS, station, a, b):
            return [(a, b)]
        edges = [e for c in self.claims if c["id"] in SCANS for k in ("from", "to") if (e := c.get(k)) is not None and a < e < b]
        left, right = [e for e in edges if self.holds(SCANS, station, a, e)], [e for e in edges if self.holds(SCANS, station, e, b)]
        return ([(a, max(left))] if left else []) + ([(min(right), b)] if right else [])

    def who(self, station, spans):
        """Cars that may have been at the station in one of the spans; ANYONE is among them when a scan is missing there."""
        found = {s.who for a, b in spans for s in self.states[station] if s.since <= b and s.until >= a}
        return found - {""}

    def surely(self, station, a, b):
        """The car, or "" for none, that was there all through the span, or ANYONE when the scans do not say."""
        return next((s.who for s in self.states[station] if s.surely_since < a and b < s.surely_until), ANYONE)

    # ---------------------------------------------------------------------------------------------- the tool

    def read_signals(self, tool):
        """Spans in which the tool surely stood still."""
        if not {"readNumber", "session", "quality"} <= set(self.columns.get("signals", ())):
            return []  # a restart or a bad reading would pass for a standstill
        by, wrong = collections.defaultdict(dict), self.broken[tool]
        for r in self.t["signals"]:
            if r["tool"] == tool and None not in (r["readNumber"], r["session"]):
                value = (r["readAt"], r["running"] if r["quality"] == "good" else None, r["row"])
                if by[r["session"]].setdefault(r["readNumber"], value)[:2] != value[:2]:
                    wrong.append(("signals", "one number, two different readings", [value[2]]))
        if not by:
            self.note("signals", "partial", tool, detail="no reading of this tool")
            return []
        if lost := sum(max(of) - min(of) + 1 - sum(v[1] is not None for v in of.values()) for of in by.values()):
            self.note("signals", "partial", tool, detail=f"{lost} readings missing or bad")
        out = []
        for of in by.values():
            last = still = None  # still: (earliest end, latest start) that the readings of one standstill leave open
            for n in sorted(of):
                at, running, row = of[n]
                span = self.span("signals", (tool, self.at[tool]), at)
                if span is None or running is None:
                    continue
                joined = False
                if last:
                    m, before, stood, line = last
                    if span[1] < before[0]:
                        wrong.append(("signals", "a later number with an earlier time", [line, row]))
                    for c in self.said("running-read", None, (tool, self.at[tool]), before[0], span[1]):
                        apart = (n - m) * c["periodSeconds"] * 1000
                        if span[0] - before[1] > apart:
                            wrong.append(("signals", "the readings are further apart than warranted", [line, row]))
                        joined = joined or stood == running == "0" and apart < c["minRunSeconds"] * 1000
                if joined:
                    still = (min(still[0], span[1]), max(still[1], span[0]))
                else:
                    out.append(still)
                    still = (span[1], span[0]) if running == "0" else None
                last = (n, span, running, row)
            out.append(still)
        return sorted(s for s in out if s and s[0] < s[1])

    def read_tightenings(self, tool):
        rows = [r for r in self.t.get("tightenings", []) if r["tool"] == tool]
        if "tightenings" in self.t and not rows:
            self.note("tightenings", "partial", tool, detail="no result of this tool")
        if empty := [r["row"] for r in rows if r["startedAt"] is None]:
            self.note("tightenings", "partial", tool, empty, f"{len(empty)} results without a time")
        place = (tool, self.at[tool])
        return [(span, r["row"]) for r in rows if (span := self.span("tightenings", place, r["startedAt"])) and self.said("results-real", None, place, *span)]

    # ---------------------------------------------------------------------------------------------- answers

    def judge(self):
        """[(incident, car, answer, reason)], and the checklist in self.items"""
        for tool, station in self.at.items():
            if self.states[station] is None:
                continue
            for (a, b), row in self.works[tool]:
                if self.surely(station, a, b) == "" and self.said("tool-stays", None, (tool, station), a, b):
                    self.broken[station].append(("tightenings", "a tightening while no car was there", [row]))
                if any(x < a and b < y for x, y in self.stops[tool]):
                    self.broken[tool].append(("tightenings", "a tightening while the tool stood still", [row]))
        for table, needs in (("scanTotals", ()), ("tightenings", ()), ("signals", ("readNumber", "session", "quality")), ("scope", ()), ("visits", ("scanNumber", "replaces")), ("incidents", ("revision",))):
            if table not in self.t:
                self.note(table, "missing")
            else:
                for column in needs:
                    if column not in self.columns[table]:
                        self.note(f"{table}.{column}", "missing")
        asked, nameless = collections.defaultdict(set), collections.defaultdict(list)
        for r in self.t.get("scope", []):
            if r["unit"] is None:
                nameless[r["incidentId"]].append(r["row"])
            else:
                asked[r["incidentId"]].add(r["unit"])
        sure = collections.defaultdict(list)
        for station, states in self.states.items():
            for s in states or []:
                if s.who and s.surely_since < s.surely_until:
                    sure[s.who].append((s.surely_since, s.surely_until, station))
        for of in sure.values():
            of.sort()
            for n, (a, b, station) in enumerate(of):
                for c, d, other in of[n + 1:]:
                    if c >= b:
                        break
                    if other != station:
                        for where in (station, other):
                            self.broken[where].append(("visits", "one car at two stations at a time", []))
        for r in self.t["incidents"]:
            if r["kind"] != "tool-check":
                continue
            good, failed = (self.span("incidents", (r["tool"], self.at.get(r["tool"])), r.get(k)) for k in ("suspectFrom", "suspectTo"))
            if good and failed and good[0] > failed[1]:
                self.broken[r["tool"]].append(("incidents", "the failed check comes before the good one", [r["row"]]))
        self.stretches = {r["incidentId"]: self.stretch(r) for r in self.t["incidents"] if r["kind"] == "wrong-program"}
        out = []
        for incident in self.t["incidents"]:
            id_ = incident["incidentId"]
            if "scope" in self.t and (nameless[id_] or not asked[id_]):
                self.note("scope", "partial", id_, nameless[id_])
            answers = self.answers(incident, asked[id_])
            if nameless[id_]:
                answers[OTHERS] = ("unknown", "the plant asked about a car and its number is not recorded")
            out += [(id_, unit, *said) for unit, said in sorted(answers.items())]
        for where, of, whose in [(w, of, "of this equipment") for w, of in self.broken.items()] + [(w, of, "of a wrong program of this tool") for w, of in self.odd.items()]:
            for table, what, rows in of:
                self.items[table, what, where] = {"item": table, "state": "contradictory", "where": where, "detail": what, "rows": sorted({n for t, w, r in of if (t, w) == (table, what) for n in r})[:20],
                                                  "stops": f"every car of the incidents {whose} stays held", "record": "find out which of the records is wrong"}
        return out

    def stretch(self, incident):
        """(moments at one of which the tool had the wrong program, when it may have had it without a break around them, what surely started then, why not).
        What comes before the reason is None as far as nothing can be said of it."""
        id_, tool, of, place = incident["incidentId"], incident["tool"], self.selected.get(incident["tool"]), (incident["tool"], self.at.get(incident["tool"]))
        change, seen = incident.get("changeId"), incident.get("noticedAt")
        if not incident.get("program") or not change and seen is None or "programs" not in self.t and "program" not in self.columns.get("tightenings", ()):
            self.note("wrong-program", "missing")
            return None, None, None, "incidents of a wrong program are not judged"
        if of is None:
            return None, None, None, "the records do not say where the tool works"
        if "programs" not in self.t:
            self.note("programs", "missing")
        for column in ("quality", "session", "readNumber", "selectionCount") if "programs" in self.t else ():
            if column not in self.columns["programs"]:
                self.note(f"programs.{column}", "missing")
        if "tightenings" in self.t and "program" not in self.columns["tightenings"]:
            self.note("tightenings.program", "missing")
        windows, rows = [], []
        if change:  # the change brought the program shortly before each of its applications was written down
            rows = [r for r in self.t.get("applications", []) if (r["changeId"], r["tool"]) == (change, tool)]
            nameless = [r["row"] for r in self.t.get("applications", []) if r["tool"] == tool and r["changeId"] is None]  # any of them may be one more of this change
            if not rows or nameless or any(r["appliedAt"] is None for r in rows):
                self.note("applications", "partial" if "applications" in self.t else "missing", id_, nameless)
                return None, None, None, "the applications of the change are not all recorded"
            for r in rows:
                span = self.span("applications", place, r["appliedAt"])
                fine = self.resolution["applications"]
                within = [round(c["seconds"] * 1000) for c in self.said("applied-within", None, place, r["appliedAt"] - fine, r["appliedAt"] + fine)]  # like a clock-error, it goes by the time written
                if not span or not within:
                    self.note("applied-within" if span else "clock-error/applications", "missing", tool)
                    return None, None, None, "nobody warrants when the change was applied"
                windows.append((span[0] - min(within), span[1]))
        elif span := self.span("incidents", place, seen):
            windows.append(span)
        else:
            self.note("clock-error/incidents", "missing", tool)
            return None, None, None, "nobody warrants clock-error/incidents"
        for id_ in ("incident-final", "program-names"):  # before the readings narrow the windows: that takes the incident at its word
            if not all(self.said(id_, None, place, *w) for w in windows):
                self.note(id_, "missing", tool)
                return windows, None, None, f"nobody warrants {id_}"
        if any(r.get("program") not in (None, incident["program"]) for r in rows):
            self.odd[tool].append(("applications", "the change brought another program than the incident says", [r["row"] for r in rows]))
        found = of.stretch(incident["program"], windows)
        if found is None:
            self.odd[tool].append(("incidents", "the tool had another program at the time of the incident", [incident["row"]]))
            return windows, None, None, "the tool had another program at the time of the incident"
        if not any(m[0] == incident["program"] for m in of.moments):
            self.note("programs" if "programs" in self.t else "tightenings.program", "partial", tool, detail="no reading and no result that can be used shows the wrong program")
            return windows, None, None, "no reading and no result that can be used shows the wrong program"
        return windows, *found, None

    def answers(self, incident, asked):
        tool, station = incident["tool"], self.at.get(incident["tool"])
        place = (tool, station)

        def held(why):
            return {u: ("unknown", why) for u in asked | {OTHERS}}

        def lacking(needs, some="missing"):
            lack = []
            for id_, of in needs:
                if of == "incidents":
                    there = all(wide)
                elif of:  # one clock may be warranted piece by piece
                    edges = sorted({low, high, *(t for c in self.said(id_, of, place) for k in ("from", "to") if (t := c.get(k)) is not None and low < t < high)})
                    there = all(self.said(id_, of, place, a, b) for a, b in zip(edges, edges[1:] or edges))
                else:
                    there = self.said(id_, of, place, low, high)
                if not there:
                    lack.append(f"{id_}/{of}" if of else id_)
                    self.note(lack[-1], some if self.said(id_, of, place) else "missing", tool, detail="not warranted all the time" if some == "partial" and self.said(id_, of, place) else "")
            return lack

        broken = [what for of in (self.broken[tool], self.broken[station], self.odd[tool] if incident["kind"] == "wrong-program" else ()) for _, what, _ in of]
        if incident["kind"] == "wrong-program":
            windows, spans, certain, why = self.stretches[incident["incidentId"]]
            if windows is None:
                return held(f"the records contradict each other: {broken[0]}" if broken else why)
            wide, low, high = windows, min(a for a, _ in spans or windows), max(b for _, b in spans or windows)
            open_ = low == -EVER or high == EVER
            if open_:  # the guarantees are asked for around the incident then
                low, high = min(a for a, _ in windows), max(b for _, b in windows)
            lacking([n for n in PROGRAM if ("program" in self.columns.get("tightenings", ()) if n[0] == "results-program" else "programs" in self.t)], "partial")
            if open_ and "programs" in self.t:
                self.note("programs", "partial", tool, detail="no other program is seen before the incident, or none after it")
            during = "while the tool may have run with the wrong program"
            other = self.selected[tool].elsewhere(incident["program"], spans or windows)
            if other and not why:
                self.note("another-time", "found", incident["incidentId"], detail="the tool had the program at another time too")
        else:
            if station is None:
                return held("the records do not say where the tool works")
            since, until, why = incident.get("suspectFrom"), incident.get("suspectTo"), None
            for k, v in (("suspectFrom", since), ("suspectTo", until)):
                if v is None:
                    self.note(f"incidents.{k}", "missing" if k not in self.columns["incidents"] else "partial", incident["incidentId"])
            if since is None or until is None:
                return held("the time of a check is not recorded")
            wide = [self.span("incidents", place, t) for t in (since, until)]
            low, high = (wide[0][0], wide[1][1]) if all(wide) else (since, until)
            spans, open_, during = [(low, high)] if low <= high else [], False, "while the tool may have run"

            def certain(span, _):
                return wide[0][1] < span[0] and span[1] < wide[1][0]

        lack, unconfirmed = lacking([n for n in ALWAYS if incident["kind"] == "tool-check" or n[0] != "incident-final"]), lacking(TO_CONFIRM)
        lacking(TO_NARROW)
        if broken:
            return held(f"the records contradict each other: {broken[0]}")
        if lack:
            return held(f"nobody warrants {', '.join(lack)}")
        if why:
            return held(why)
        if self.states[station] is None:
            return held("the scans have no numbers")
        if open_:
            return held("nothing shows when the wrong program began, or when it ended")
        may = self.who(station, without(spans, self.stops[tool]))  # without the times in which the tool surely stood still
        surely = set() if unconfirmed else {self.surely(station, *span) for span, row in self.works[tool] if certain(span, row)}
        again = set()  # cars that may have been there when the tool had the program at another time: that is not what was asked, but it must be said
        if incident["kind"] == "wrong-program":
            again = self.who(station, without(other, self.stops[tool])) | {ANYONE for s in other if not self.said("tool-stays", None, place, *s)}
        out = {}
        for u in asked | (may - {ANYONE}) | {OTHERS}:
            if u in surely:
                out[u] = ("affected", "a tightening of the tool " + ("between the checks" if incident["kind"] == "tool-check" else "with the wrong program") + " can only have been on this car")
            elif u in may:
                out[u] = ("unknown", f"the car may have been there {during}")
            elif ANYONE in may:
                out[u] = ("unknown", "scans are missing: this car may have been there")
            elif u != OTHERS and not any(u in of for of in self.seen.values()):
                out[u] = ("unknown", "no scan shows this car")
            else:
                out[u] = ("not-affected", f"the car was not there {during}" + (" around the incident, but it may have been when the tool had that program at another time" if {u, ANYONE} & again or u == OTHERS and again else ""))
        return out

    def checklist(self):
        return [self.items[k] for k in sorted(self.items)]
