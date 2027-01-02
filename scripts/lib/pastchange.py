"""What the records of a plant say about a change it once made: whether the reason was written down before it, whether it was applied and when, which
cars came before and after it, whether the time before it may be compared with the time after it, and what was measured in both.

Nothing holds that nobody warrants. What was measured is given as the range that the clocks leave open; that the change caused the difference, or that
the difference is more than chance, is not said. A time is a pair (earliest, latest) in ms, and a window holds its start and not its end."""

import bisect
import collections
import itertools

from plantfiles import Form, Refused
from warranted import EVER, Warranted

OUT = "OutOfService"
STATES = ("NotAvailable", OUT, "NotExecuting", "Executing")  # MachineryItemState of OPC 40001-1
SERIES = ("visits", "applications", "states", "work")
CODES = ("calendar", "down", "gaps", "meaning", "mix", "not-applied", "overlap", "short", "untracked")
MEASURES = ("output", "stay", "work")  # what a change can be expected to move; the cars that came in are given beside those that left
CARS, DOWN = 30, 60_000  # fewer cars than this are too few; the time out of service may differ by this much; the shares of the models by a tenth

TABLES = {
    "stations": {"station": ("STATION", True), "position": ("number", True)},
    "visits": {"eventId": ("EVENT", True), "station": ("STATION", True), "unit": ("UNIT", True), "step": (("arrive", "depart", "cancel"), True),
               "scannedAt": ("time", True), "replaces": ("EVENT", False), "scanNumber": ("number", False)},
    "totals": {"series": (SERIES, True), "station": ("STATION", False), "first": ("number", False), "last": ("number", True)},
    "orders": {"unit": ("UNIT", True), "model": ("MODEL", True)},
    "changes": {"changeId": ("CHANGE", True), "station": ("STATION", True), "what": ("text", False), "why": ("text", False), "whyAt": ("time", False),
                "expected": ("text", False), "expects": ((*MEASURES, "other"), False), "direction": (("more", "less"), False), "expectedAt": ("time", False)},
    # a plant that numbers its registrations in the same series says which row is which
    "applications": {"changeId": ("CHANGE", True), "appliedAt": ("time", True), "applicationNumber": ("number", False), "step": (("applied", "registered"), False)},
    "settings": {"station": ("STATION", True), "count": ("number", True), "readAt": ("time", True)},
    "states": {"station": ("STATION", True), "code": ("CODE", True), "at": ("time", True), "stateNumber": ("number", False), "quality": (("good", "bad"), False)},
    "codes": {"code": ("CODE", True), "state": (STATES, True), "from": ("time", True)},
    "calendar": {"from": ("time", True), "to": ("time", True)},
    "work": {"station": ("STATION", True), "unit": ("UNIT", True), "step": (("start", "finish"), True), "at": ("time", True), "workNumber": ("number", False)},
    "comparisons": {"comparisonId": ("COMPARISON", True), "changeId": ("CHANGE", True), **{k: ("time", True) for k in ("beforeFrom", "beforeTo", "afterFrom", "afterTo")}},
}
NUMBERED = {"visits-numbered", "applications-numbered", "settings-counted", "states-numbered", "work-numbered"}
# from and to of a claim: of a clock, the times that are written down; of a series of numbers, the time that the file holds: whatever happened
# then raised the number by one and lies between the first and the last one, and nothing else need have a number. In one file no number stands for two things,
# not even when the numbers began again in between; of applied-once, a change applied then was applied at no other time; of models-right, the cars that were on the line then
CLAIMS = {"clock-error": {"of", "seconds"}, **{k: set() for k in (*sorted(NUMBERED), "visits-corrected", "line-complete", "models-right", "applied-once", "changes-listed", "down-told",
                                                                  "codes-complete", "calendar-kept", "written-then")}}
CLOCKS = ("visits", "changes", "applications", "settings", "states", "codes", "calendar", "work")
CHANGE = Form("past-change/1", TABLES, {"changeId", "eventId", "step", "series", "last", "position", "count", "state", "comparisonId", "beforeFrom", "beforeTo", "afterFrom", "afterTo"}
              | {f"{t}.station" for t, of in TABLES.items() if "station" in of and t != "totals"}, set(), CLAIMS, CLOCKS, ("stations", "changes"), "stations", NUMBERED)

UNCOMPARED = "no comparison can be confirmed"
# what goes unanswered without it, and what to keep from now on
WHY = {
    "visits-numbered": ("cars, figures, short, mix and gaps stay open", "a number that the reader raises with every arrival and departure, and its last value when the file is closed"),
    "visits-corrected": ("cars, figures, short and mix stay open", "every correction and cancellation of a scan, with the id of the scan it stands for"),
    "line-complete": (UNCOMPARED, "every station of the line in the time compared, and that cars leave the line at the last one only"),
    "models-right": ("mix stays open", "the model of every car"),
    "applications-numbered": ("whether and when the change was applied stays open, and overlap", "a number for every application of a registered change, with the time it took effect, and the last number"),
    "applied-once": ("not-applied stays open, and which cars came before and after", "a number of its own for a change that is applied again or taken back"),
    "changes-listed": ("untracked and overlap may stay open", "every registered change, applied or not"),
    "settings-counted": ("untracked stays open", "a count that rises by one with every change of a setting, by one for every application of a registered change, and never goes back, read before and after the time compared"),
    "states-numbered": ("down stays open", "a number for every change of state, and a row whenever the connection is lost"),
    "down-told": ("down stays open", "that the equipment says it is out of service as long as it is down and no longer"),
    "codes-complete": ("meaning and down stay open", "what every code means, and from when"),
    "calendar-kept": ("calendar stays open", "when the line really stood by plan, from when to when"),
    "work-numbered": ("the figure of the work stays open, and which cars were worked on before and after", "a number for every start and finish of the work, and the last number"),
    "written-then": ("whether a reason or an expectation was written before the change stays open", "when the text was last altered, or every version of it"),
    "clock-error/visits": ("cars and figures stay open, and short, mix and gaps", "how far the clock of the scanner was off, and how far a scan is from the real arrival"),
    "clock-error/changes": ("whether a reason or an expectation was written before the change stays open", "how far the time of a text may be off"),
    "clock-error/applications": ("when the change was applied stays open", "how long after its effect an application is written down, and how far that clock was off"),
    "clock-error/settings": ("untracked stays open", "how far the clock of the readings was off"),
    "clock-error/states": ("down stays open", "how far the clock of the states was off"),
    "clock-error/codes": ("meaning and down stay open", "how exact the time is from which a code means something else"),
    "clock-error/calendar": ("calendar stays open", "how exact the times of the planned stops are"),
    "clock-error/work": ("the figure of the work stays open, and which cars were worked on before and after", "how far the clock of the work was off"),
    "visits": ("cars and figures stay open, and short, mix and gaps", "every arrival and departure of a car at every station, with its number"),
    "visits.scanNumber": ("cars and figures stay open, and short, mix and gaps", "a number that the reader raises with every arrival and departure"),
    "visits.replaces": ("corrections cannot be followed", "the id of the scan that a correction stands for"),
    "totals": ("rows lost at the end cannot be seen", "the last number of every series when the file is closed, and the first when it does not begin at 1"),
    "orders": ("mix stays open", "the model of every car"),
    "changes.why": ("why the change was made is not recorded", "the reason, before the change is applied"),
    "changes.whyAt": ("whether the reason was written before the change stays open", "when the reason was written"),
    "changes.expects": ("whether the figures went the way that was expected is not said", "what was expected of the change: which figure, and more or less of it"),
    "changes.expectedAt": ("whether the expectation was written before the change stays open", "when the expectation was written"),
    "applications": ("whether and when the change was applied stays open, and overlap", "every application of a registered change, with its number and the time it took effect"),
    "applications.applicationNumber": ("whether and when the change was applied stays open, and overlap", "a number for every application of a registered change"),
    "settings": ("untracked stays open", "a count that rises by one with every change of a setting and by one for every application of a registered change, read every few minutes"),
    "states": ("down stays open", "the state of every station, with a number for every change of it"),
    "states.stateNumber": ("down stays open", "a number for every change of state"),
    "states.quality": ("down stays open", "whether the connection held"),
    "codes": ("meaning and down stay open", "what every code means, and from when"),
    "calendar": ("calendar stays open", "when the line really stood by plan, from when to when"),
    "work": ("the figure of the work stays open, and which cars were worked on before and after", "every start and finish of the work, with its number"),
    "work.workNumber": ("the figure of the work stays open, and which cars were worked on before and after", "a number for every start and finish of the work"),
    "comparisons": ("nothing is compared", "two windows of one length, before and after the change"),
}


class Gap(collections.namedtuple("Gap", "number spans count")):
    """Numbers without a row, the first of them, and the times in any of which they can have been."""

    def touches(self, window):
        return any(touches(s, window) for s in self.spans)

    def inside(self, window):
        return all(inside(s, window) for s in self.spans)


Row = collections.namedtuple("Row", "number span row")
Piece = collections.namedtuple("Piece", "start end unit row odd", defaults=(False,))  # a visit or a piece of work: spans, None where the row is missing; odd: the time of one row is not known


def inside(span, window):
    return window[0] <= span[0] and span[1] < window[1]


def touches(span, window):
    return span[0] < window[1] and window[0] <= span[1]


def tell(yes, maybe):
    return True if yes else None if maybe else False


class PastChange(Warranted):
    why, partial, totals, alone = WHY, "what the missing rows may speak of stays open", "totals", "changes."

    def __init__(self, records):
        super().__init__(records)
        rows = sorted(self.t["stations"], key=lambda r: (r["position"], r["row"]))
        self.line = [r["station"] for r in rows]
        if len({r["position"] for r in rows}) < len(rows) or len(set(self.line)) < len(rows):
            self.broken["line"].append(("stations", "two stations at one position, or one station twice", [r["row"] for r in rows]))
        self.changes = {}
        for r in self.t["changes"]:
            if r["changeId"] in self.changes:
                self.broken[r["changeId"]].append(("changes", "one change twice", [self.changes[r["changeId"]]["row"], r["row"]]))
            self.changes[r["changeId"]] = r
        for r in self.t.get("comparisons", ()):
            if r["changeId"] not in self.changes:
                raise Refused(f"comparison {r['comparisonId']}: its change is not in the file")
            if self.changes[r["changeId"]]["station"] not in self.line:
                raise Refused(f"comparison {r['comparisonId']}: the station of its change is not on the line")
            if not r["beforeFrom"] < r["beforeTo"] <= r["afterFrom"] < r["afterTo"] or r["beforeTo"] - r["beforeFrom"] != r["afterTo"] - r["afterFrom"]:
                raise Refused(f"comparison {r['comparisonId']}: two windows of one length are needed, the first one before the second")
        self.model, self.cache = {}, {}
        for r in self.t.get("orders", ()):
            if self.model.setdefault(r["unit"], r["model"]) != r["model"] and r["unit"] is not None:
                self.broken["line"].append(("orders", "one car of two models", [r["row"]]))
        self.visits = {s: self.read_visits(s) for s in self.line}
        log = self.read_numbers("applications", "applicationNumber", "appliedAt", None)
        self.applied = log and ([r for r in log[0] if r.row.get("step") != "registered"], log[1])
        self.rows_applied = []  # those without a number as well; the same row may be there twice
        for r in self.t.get("applications", ()):
            if r.get("step") != "registered" and not any(all(x.get(k) == v for k, v in r.items() if k != "row") for x in self.rows_applied):
                self.rows_applied.append(r)
        self.told = {s: self.read_numbers("states", "stateNumber", "at", s) for s in self.line}
        self.worked = {s: self.read_numbers("work", "workNumber", "at", s) for s in self.line}
        self.stays = {s: self.pair(self.visits[s], "arrive", "depart") for s in self.line}
        self.works = {s: self.pair(self.worked[s], "start", "finish") for s in self.line}
        self.reads = {s: self.read_settings(s) for s in self.line}
        for s in self.line:
            self.uncounted(s)
        self.stood = self.read_calendar()
        self.meanings = self.read_codes()
        again = collections.defaultdict(list)
        for r in self.rows_applied:
            again[r["changeId"]].append(r)
        for change, of in again.items():  # a change that was applied in the time that is warranted was applied at no other time
            if len(of) > 1 and any((span := self.when("applications", None, r["appliedAt"])) and self.said("applied-once", None, (), *span) for r in of):
                self.broken[change].append(("applications", "a change that is applied once has two applications", [r["row"] for r in of]))

    # ---------------------------------------------------------------------------------------------- what is warranted

    def warrants(self, id_, where, since, until):
        """Does the plant warrant this all the way from since to until? If not, the checklist gets it."""
        if self.said(id_, None, (where,) if where else (), since, until):
            return True
        self.note(id_, "missing", where or "")
        return False

    def when(self, table, where, at):
        if at is None:
            return None
        span = self.span(table, (where,) if where else (), at)
        if span is None:
            self.note(f"clock-error/{table}", "missing", where or "")
        return span

    # ---------------------------------------------------------------------------------------------- the rows, in the order of their numbers

    def read_visits(self, station):
        scans = self.usable(station, [r for r in self.t.get("totals", ()) if r["series"] == "visits" and r.get("station") == station]) if "visits" in self.t else None
        if scans is None:
            return None
        rows = self.placed("visits", station, "scannedAt", [(n, r) for n, r in scans.numbers.items()])
        gaps = self.gaps(rows, scans.first, scans.total, scans.void, "visits-numbered", station)
        self.astray("visits", station, "scannedAt", scans.nameless, gaps)
        return rows, gaps, scans.void

    def read_numbers(self, table, number, at, station):
        """([rows with a number], [gaps]) of a series, or None when the plant does not number it."""
        if table not in self.t or number not in self.columns[table]:
            return None
        mine, rows, nameless = [r for r in self.t[table] if station is None or r["station"] == station], {}, []
        for r in mine:
            if r[number] is None:
                nameless.append(r)
            elif {k: v for k, v in rows.setdefault(r[number], r).items() if k != "row"} != {k: v for k, v in r.items() if k != "row"}:
                self.broken[station or "applications"].append((table, "one number, two different rows", [rows[r[number]]["row"], r["row"]]))
        totals = [r for r in self.t.get("totals", ()) if r["series"] == table and (station is None or r.get("station") == station)]
        if len({(r.get("first"), r["last"]) for r in totals}) > 1:
            self.broken[station or "applications"].append(("totals", "two last numbers of one series", [r["row"] for r in totals]))
        first, total = max((1 if r.get("first") is None else r["first"] for r in totals), default=1), max((r["last"] for r in totals), default=None)
        if rows and (min(rows) < first or total is not None and max(rows) > total):
            self.broken[station or "applications"].append((table, "a number above the last one or below the first", [rows[min(rows)]["row"], rows[max(rows)]["row"]]))
        out = self.placed(table, station, at, [(n, rows[n]) for n in sorted(rows)])
        lost = (max(rows, default=first - 1) if total is None else total) - first + 1 - len(rows)
        if total is None and "totals" in self.t:
            self.note("totals", "partial", station or "", detail=f"no last number of {table}")
        gaps = self.gaps(out, first, total, set(), f"{table}-numbered", station)
        self.astray(table, station, at, nameless, gaps)
        if lost > 0:
            self.note(f"{table}-numbered", "partial", station or "", [r["row"] for r in nameless], f"{lost} numbers without a row that can be used")
        return out, gaps, set()

    def placed(self, table, station, at, rows):
        """The rows with their times. One whose time nobody knows lies between its neighbours, as far as the numbers are warranted."""
        out, where = [Row(n, self.when(table, station, r[at]), r) for n, r in rows], (station,) if station else ()
        if blank := [r["row"] for _, r in rows if r[at] is None]:
            self.note(table, "partial", station or "", blank, f"{len(blank)} rows without a time")
        before = list(itertools.accumulate((r.span for r in out), lambda a, b: b or a))
        after = list(itertools.accumulate((r.span for r in reversed(out)), lambda a, b: b or a))[::-1]
        return [r._replace(span=(a[0], b[1])) if r.span is None and a and b and a[0] <= b[1] and self.said(f"{table}-numbered", None, where, a[0], b[1]) else r for r, a, b in zip(out, before, after)]

    def astray(self, table, station, at, nameless, gaps):
        """A row without a number is one of those that are missing, or it is from a time in which nobody warrants a number."""
        held, place = [[] for _ in gaps], {}
        for r in nameless:
            span = self.when(table, station, r[at])
            if not span or not self.said(f"{table}-numbered", None, (station,) if station else (), *span):
                continue
            came, ask, free = {}, [(r["row"], span)], None  # a gap for it, if need be by moving rows that have one
            while ask and free is None:
                row = ask.pop()
                for i, g in enumerate(gaps):
                    if i not in came and g.touches((row[1][0], row[1][1] + 1)):
                        came[i] = row
                        if len(held[i]) < g.count:
                            free = i
                            break
                        ask += held[i]
            if free is None:
                self.broken[station or "applications"].append((table, "a row without a number where no number is missing", [r["row"]]))
                return
            while free is not None:
                row = came[free]
                held[free].append(row)
                place[row], free = free, place.get(row)
                if free is not None:
                    held[free].remove(row)

    def gaps(self, rows, first, total, void, claim, station):
        """The numbers without a row, and when they can have been. Within a time that is warranted in one piece numbers rise with time, and two rows of
        it have every number between them in it. From one such time to another they may have begun again."""
        name, where = claim.removesuffix("-numbered"), (station,) if station else ()
        out, holes, last = [], [], first - 1
        for i, n in enumerate([*(r.number for r in rows), EVER if total is None else total + 1]):
            if (missing := n - last - 1 - sum(last < v < n for v in void)) > 0:
                holes.append((i, last + 1, missing))  # i rows come before it
            last = n
        bounds = []
        for c in self.said(claim, None, where):
            a, b = c.get("from", -EVER), c.get("to", EVER)
            mine = [r.span if r.span and a <= r.span[0] and r.span[1] <= b else None for r in rows]
            low = list(itertools.accumulate((None, *(x and x[0] for x in mine)), lambda x, y: y if x is None else x if y is None else max(x, y)))
            high = list(itertools.accumulate((None, *(x and x[1] for x in reversed(mine))), lambda x, y: y if x is None else x if y is None else min(x, y)))[::-1]
            for i, x in enumerate(mine):
                if x and low[i] is not None and x[1] < low[i]:
                    late = next(r for r, y in zip(rows, mine) if y and y[0] == low[i])
                    self.broken[station or "applications"].append((name, "a later number with an earlier time", [late.row["row"], rows[i].row["row"]]))
            bounds.append((a, b, low, high))
        for i, number, count in holes:
            spans, between = [(-EVER, EVER)], [(low[i], high[i]) for _, _, low, high in bounds if None not in (low[i], high[i])]
            if between:
                spans = [(max(x for x, _ in between), min(y for _, y in between))]
            else:
                for a, b, low, high in bounds:  # elsewhere than in this time, or on the right side of its rows
                    cut = (a, low[i]) if low[i] is not None else (high[i], b) if high[i] is not None else None
                    if cut:
                        spans = [s for x, y in spans for s in ((x, min(y, cut[0])), (max(x, cut[1]), y)) if s[0] <= s[1]]
            out.append(Gap(number, spans, count))
        return out

    def pair(self, series, begin, end):
        """Arrivals with their departures, or starts with their finishes. Only numbers without a hole between them make a pair."""
        if series is None:
            return None
        rows, out, open_ = series[0], [], {}
        for i, (n, span, r) in enumerate(rows):
            whose = r["unit"]
            if i and n - rows[i - 1].number - 1 > sum(rows[i - 1].number < v < n for v in series[2]) or whose is None and r["step"] != begin:
                # a row is missing here, or any car may have been the one that ended: what is open stays without an end
                out, open_ = out + list(open_.values()), {}
            if whose is None:
                out.append(Piece(span, None, None, r["row"]) if r["step"] == begin else Piece(None, span, None, r["row"]))
            elif r["step"] == begin:
                if whose in open_:
                    out.append(open_.pop(whose))
                open_[whose] = Piece(span, None, whose, r["row"])
            else:
                start = open_.pop(whose, None)
                if start and start.start and span and start.start[0] > span[1]:  # the numbers began again: this one ends an earlier visit
                    out.append(start)
                    start = None
                out.append(Piece(start and start.start, span, whose, start.row if start else r["row"], bool(start) and (start.start is None) != (span is None)))
        return out + list(open_.values())

    def read_settings(self, station):
        """[(span, count)] in the order of time; None when nobody counts."""
        if "settings" not in self.t:
            return None
        rows = sorted((r for r in self.t["settings"] if r["station"] == station and r["readAt"] is not None), key=lambda r: (r["readAt"], r["row"]))
        out = [(span, r["count"], r["row"]) for r in rows if (span := self.when("settings", station, r["readAt"]))]
        if not out:
            self.note("settings", "partial", station, detail="no reading of this station")
        return out

    def uncounted(self, station):
        """The count never falls, and the changes that were applied between two readings raise it by as many at least."""
        here = [span for r in self.rows_applied if (self.changes.get(r["changeId"]) or {}).get("station") == station and (span := self.when("applications", None, r["appliedAt"]))]
        for c in self.said("settings-counted", None, (station,)):
            reads = [r for r in self.reads[station] or () if c.get("from", -EVER) <= r[0][0] and r[0][1] <= c.get("to", EVER)]
            for spans in ((), here):
                ends, starts = sorted(reads, key=lambda r: r[0][1]), sorted(reads, key=lambda r: r[0][0])
                most = list(itertools.accumulate(ends, lambda x, y: max(x, y, key=lambda r: r[1])))  # the highest count so far
                least = list(itertools.accumulate(reversed(starts), lambda x, y: min(x, y, key=lambda r: r[1])))[::-1]  # the lowest one from here on
                ends, starts = [r[0][1] for r in ends], [r[0][0] for r in starts]
                for a, b in ((a, b) for a in spans for b in spans if a[0] <= b[0]) if spans else ((x, None) for x in reads):
                    i = bisect.bisect_left(ends, a[0]) if b else bisect.bisect_left(ends, a[0][0])
                    later = least[j] if b and (j := bisect.bisect_right(starts, b[1])) < len(least) else None if b else a
                    if not i or later is None:
                        continue
                    fewest = sum(a[0] <= x[0] and x[1] <= b[1] for x in spans) if b else 0
                    if later[1] - most[i - 1][1] < fewest:
                        what = "fewer changes of the settings than were applied" if b else "a count that goes back"
                        self.broken[station].append(("settings", what, [most[i - 1][2], later[2]]))
                        return

    def read_calendar(self):
        if "calendar" not in self.t:
            return None
        out = []
        for r in self.t["calendar"]:
            a, b = (self.when("calendar", None, r[k]) for k in ("from", "to"))
            out.append((a or (-EVER, EVER), b or (-EVER, EVER)))
            if a and b and a[0] > b[1]:
                self.broken["line"].append(("calendar", "a stop that ends before it begins", [r["row"]]))
        return out

    def read_codes(self):
        """{code: [(span, state)]} in the order of time; None when nobody says what they mean."""
        if "codes" not in self.t:
            return None
        out = collections.defaultdict(list)
        for r in sorted(self.t["codes"], key=lambda r: (r["from"] is None, r["from"], r["row"])):
            out[r["code"]].append((self.when("codes", None, r["from"]), r["state"]))
        return {c: None if c is None or any(span is None for span, _ in of) else of for c, of in out.items()}

    # ---------------------------------------------------------------------------------------------- the nine reasons against a comparison

    def compare(self, change, before, after):
        """{code: True (it is so), False (it is not) or None (the records cannot tell)}. Without a change: a pair of windows in which there was none."""
        whole, told = (before[0], after[1]), {}
        line = self.warrants("line-complete", None, *whole)
        told["untracked"] = self.among(lambda s: self.untracked(s, whole), line)
        told["overlap"], told["not-applied"] = self.applications(change, before, after, line, told["untracked"] is False)
        told["calendar"] = self.stops(before, after)
        told["meaning"] = self.other_meaning(whole)
        told["down"] = self.among(lambda s: self.more_down(s, before, after), line)
        told["gaps"] = self.among(lambda s: self.holes(s, before, after), line)
        cars = [self.left(self.visits[self.line[-1]], self.line[-1], "depart", "visits-numbered", w) if line else None for w in (before, after)]
        told["short"], told["mix"] = self.few(cars), self.mixed(cars)
        if self.contradicted():
            told = dict.fromkeys(told)
        return told

    def contradicted(self, *where):
        of = [x for k, v in self.broken.items() if not where or k in where for x in v]
        return of[0][1] if of else None

    def among(self, ask, line):
        """True if it is so at one station, False only if it is not at any and these are all."""
        said = [ask(s) for s in self.line]
        return tell(True in said, None in said or not line)

    def applications(self, change, before, after, line, counted):
        """counted: at every station the rows that are there explain every change of a setting, so that none of the missing ones was in the time compared."""
        whole, between = (before[0], after[1]), (before[1], after[0])
        if self.applied is None or not self.warrants("applications-numbered", None, *whole):
            return None, None
        rows, gaps = self.applied[0], [] if counted else self.applied[1]
        mine = [r for r in rows if change is not None and r.row["changeId"] == change]
        where = {r.number: (self.changes.get(r.row["changeId"]) or {}).get("station") for r in rows}
        others = [r for r in rows if r not in mine and not (line and where[r.number] and where[r.number] not in self.line)]
        known = [r for r in others if where[r.number] in self.line]
        open_ = any(g.touches(whole) for g in gaps) or any(r.span is None for r in others)
        overlap = tell(any(r.span and inside(r.span, whole) for r in known), open_ or not line or any(r.span and touches(r.span, whole) for r in others) or len(mine) > 1)
        if change is None:
            return overlap, False
        there = [r for r in mine if r.span and r.span[0] >= between[0] and r.span[1] < between[1]]
        maybe = any(g.touches(between) for g in gaps) or any(r.span is None or touches(r.span, between) for r in mine)
        if len(mine) == 1 and there and self.warrants("applied-once", None, *there[0].span):
            return overlap, False
        return overlap, None if maybe else True

    def untracked(self, station, whole):
        """Was a setting of the station changed in the window by anything but the registered changes?"""
        reads = self.reads[station]
        if not reads or self.applied is None:
            return None
        rows, gaps = self.applied
        at = [(r.span, (self.changes.get(r.row["changeId"]) or {}).get("station")) for r in rows]
        here, perhaps = [x for x, s in at if s == station], [x for x, s in at if s is None]  # of a change that is not in the file

        # a missing application is of a change that has no other one
        left = EVER
        if self.warrants("changes-listed", None, *whole) and self.warrants("applied-once", None, *whole):
            left = len({c for c, r in self.changes.items() if r["station"] == station} - {r.row["changeId"] for r in rows})

        def explained(a, b):
            """(fewest, most) registered changes of the station that were applied between two readings."""
            sure = sum(s is not None and a[1] < s[0] and s[1] < b[0] for s in here)
            return sure, sum(s is None or a[0] <= s[1] and s[0] <= b[1] for s in here + perhaps) + min(left, sum(g.count for g in gaps if g.touches((a[0], b[1] + 1))))

        def counted(a, b):
            return self.said("settings-counted", None, (station,), a[0], b[1]) and self.said("applications-numbered", None, (), a[0], b[1])

        first = [i for i, (s, _, _) in enumerate(reads) if s[1] < whole[0]][-5:]
        last = [i for i, (s, _, _) in enumerate(reads) if s[0] >= whole[1]][:5]
        calm = False
        for i, j in itertools.product(reversed(first), last):
            (a, m, _), (b, n, _) = reads[i], reads[j]
            if counted(a, b):
                least, _ = explained(a, b)
                calm = calm or n - m == least
        if calm:
            return False
        part = [r for r in reads if inside(r[0], whole)]
        for i, (a, m, _) in enumerate(part):
            for b, n, _ in part[i + 1:i + 4]:
                if a[1] < b[0] and n > m and n - m > explained(a, b)[1] and counted(a, b):
                    return True
        if first and last:
            self.warrants("settings-counted", station, reads[first[-1]][0][0], reads[last[0]][0][1])
        else:
            self.note("settings", "partial", station, detail="no reading before or none after the time compared")
        return None

    def stops(self, before, after):
        if self.stood is None or not all([self.warrants("calendar-kept", None, *w) for w in (before, after)]):
            return None
        yes = any(a[1] < w[1] and b[0] > w[0] and b[0] > a[1] for a, b in self.stood for w in (before, after))
        return tell(yes, any(a[0] < w[1] and b[1] > w[0] for a, b in self.stood for w in (before, after)))

    def other_meaning(self, whole):
        if self.meanings is None or not self.warrants("codes-complete", None, *whole):
            return None
        yes = maybe = False
        for of in self.meanings.values():
            if of is None:
                maybe = True
                continue
            for i, (span, is_) in enumerate(of):
                # what it may have meant until then: clocks can leave open which of two rows came first
                was = [x for j, x in enumerate(of) if j != i and x[0][0] <= span[1] and not any(x[0][1] <= y[0] and y[1] <= span[0] for k, (y, _) in enumerate(of) if k not in (i, j))]
                if touches(span, whole) and (not was or any(x != is_ for _, x in was)):
                    yes, maybe = yes or len(was) == 1 and was[0][0][1] <= span[0] and inside(span, whole) and span[0] > whole[0], True
        return tell(yes, maybe)

    def holes(self, station, before, after):
        """Is a number of the reader without a scan in one of the windows? Whether the scan was a mistake is not in the records."""
        if self.visits[station] is None or not all([self.warrants("visits-numbered", station, *w) for w in (before, after)]):
            return None
        gaps, rows = self.visits[station][1], self.visits[station][0]
        return tell(any(g.inside(w) for g in gaps for w in (before, after)),
                    any(g.touches(w) for g in gaps for w in (before, after)) or any(r.span is None for r in rows))

    # Cars.

    def left(self, series, station, step, claim, window):
        """([cars that surely left in the window], [cars that may have]): a car is its model, None when nobody knows it. Rows that are missing may be cars."""
        if series is None or not self.warrants(claim, station, *window) or claim == "visits-numbered" and not self.warrants("visits-corrected", station, *window):
            return None
        right = "orders" in self.t and self.warrants("models-right", None, *window)
        sure, may = [], []
        for _, span, r in series[0]:
            if r["step"] == step:
                model = self.model.get(r["unit"]) if right and r["unit"] is not None else None
                if span is None or not inside(span, window):
                    may += [model] if span is None or touches(span, window) else []
                else:
                    sure.append(model)
        lost = sum(g.count for g in series[1] if g.touches(window))
        return (sure, may + [None] * lost) if lost < 100_000 else None  # no last number, or a number that is a slip of the pen

    @staticmethod
    def few(cars):
        if None in cars:
            return None
        return tell(any(len(s) + len(m) < CARS for s, m in cars), any(len(s) < CARS for s, _ in cars))

    @staticmethod
    def mixed(cars):
        """Do the shares of a model differ by more than a tenth? In whole numbers, so that a tenth is a tenth."""
        if None in cars or any(not s for s, _ in cars):
            return None
        maybe, unheard = False, object()
        for m in {x for s, may in cars for x in (*s, *may) if x is not None} | {unheard}:
            shares = []
            for sure, may in cars:
                is_, unsure = sum(x == m for x in sure), sum(x is None for x in sure)
                more, others = sum(x is None or x == m for x in may), sum(x != m for x in may)
                shares.append(((is_, len(sure) + others), (is_ + unsure + more, len(sure) + more)))
            (a, b), (c, d) = shares

            def above(x, y):
                return 10 * (x[0] * y[1] - y[0] * x[1]) > x[1] * y[1]

            if above(c, b) or above(a, d):
                return True
            maybe = maybe or above(d, a) or above(b, c)
        return None if maybe else False

    # States.

    def said_states(self, station):
        """[(from, to, states that it can have been)]; where several hold, any of them can be; where none does, all can."""
        if station in self.cache:
            return self.cache[station]
        out, every = [], frozenset(STATES)
        rows, gaps, _ = self.told[station]
        good = {"quality"} <= self.columns_of("states")
        for i, (n, span, r) in enumerate(rows):
            after = rows[i + 1] if i + 1 < len(rows) and rows[i + 1].number == n + 1 else None
            lost = after is None and not (i + 1 == len(rows) and not any(g.number > n for g in gaps))
            if span is None:
                continue
            last = rows[i - 1] if i and rows[i - 1].number == n - 1 else None
            if not last or not last.span or not self.said("states-numbered", None, (station,), last.span[0], span[1]):
                out.append((*span, every))  # nobody says what it was until then
            # where the row does not tell what follows, anything may be from its earliest time on
            unheard = (span[0], max(span[1], next((x.span[1] for x in rows[i + 1:] if x.span), EVER)), every)
            if lost or after and after.span is None:
                out.append(unheard)
                continue
            until = after.span[1] if after else max((c.get("to", EVER) for c in self.said("states-numbered", None, (station,), *span)), default=None)
            if until is None or until < span[0] or not self.said("states-numbered", None, (station,), span[0], until):
                out.append(unheard)
                continue
            known = good and r["quality"] == "good"
            out += [(a, b, can if known else every) for a, b, can in self.means(r["code"], span[0], max(until, span[1]))]
        self.cache[station] = out
        return out

    def columns_of(self, table):
        return set(self.columns.get(table, ()))

    def means(self, code, a, b):
        """What a code means from a to b, in pieces."""
        of = self.meanings.get(code) if self.meanings else None
        if not of or not self.said("codes-complete", None, (), max(a, -EVER), b):
            return [(a, b, frozenset(STATES))]
        edges = sorted({a, b, *(x for span, _ in of for x in span if a < x < b)})
        out = []
        for x, y in zip(edges, edges[1:] or edges):
            can = {state for span, state in of if span[0] < y and not any(span[1] <= later[0] and later[1] <= x for later, _ in of)}
            out.append((x, y, frozenset(can) if any(span[1] <= x for span, _ in of) else frozenset(STATES)))
        return out

    def down(self, station, window):
        """(least, most) ms that the station was out of service in the window."""
        pieces = [p for p in self.said_states(station) if p[0] < window[1] and p[1] > window[0]]
        edges = sorted({*window, *(x for a, b, _ in pieces for x in (a, b) if window[0] < x < window[1])})
        # pieces that overlap: a row may have been followed by the next one anywhere in the time that its clock leaves open
        least = most = 0
        for a, b in zip(edges, edges[1:]):
            can = set().union(*(c for x, y, c in pieces if x < b and y > a)) or set(STATES)
            most += (b - a) * (OUT in can)
            least += (b - a) * (can == {OUT})
        return least, most

    def more_down(self, station, before, after):
        if self.told[station] is None or self.meanings is None:
            return None
        if not all([self.warrants(i, station, *w) for i in ("states-numbered", "down-told") for w in (before, after)]) or not self.warrants("codes-complete", None, before[0], after[1]):
            return None
        (a, b), (c, d) = self.down(station, before), self.down(station, after)
        return tell(max(c - b, a - d) > DOWN, max(d - a, b - c) > DOWN)

    # ---------------------------------------------------------------------------------------------- what was measured

    def figure(self, measure, station, window):
        """{cars, low, high} of the cars that left the line, or of the mean time in ms of those that left the station, or why there is none."""
        if measure in ("input", "output"):
            at, step = (self.line[0], "arrive") if measure == "input" else (self.line[-1], "depart")
            cars = self.left(self.visits[at], at, step, "visits-numbered", window)
            return {"why": "the scans at the end of the line are not all there"} if cars is None else {"low": len(cars[0]), "high": len(cars[0]) + len(cars[1])}
        series, pieces, claim, step = ((self.visits, self.stays, "visits-numbered", "depart") if measure == "stay" else (self.worked, self.works, "work-numbered", "finish"))
        if series[station] is None:
            return {"why": "not recorded"}
        cars = self.left(series[station], station, step, claim, window)
        if cars is None:
            return {"why": "nobody warrants the rows"}
        if any(g.touches(window) for g in series[station][1]):
            return {"why": "rows are missing"}
        if any(r.span is None for r in series[station][0] if r.row["step"] == step):
            return {"why": "a time is missing"}
        sure, may = [], []
        for start, end, *_ in pieces[station]:
            if end is None:
                continue  # its end has no row, and no row is missing in the window
            if not touches(end, window):
                continue
            # the row that began it may be from before the numbers were warranted
            if start is None or not self.said(claim, None, (station,), start[0], end[1]) or measure == "stay" and not self.said("visits-corrected", None, (station,), start[0], end[1]):
                return {"why": "a beginning is missing"}
            (sure if inside(end, window) else may).append((max(0, end[0] - start[1]), end[1] - start[0]))
        if not sure:
            return {"why": "no car"}

        def mean(side, better):
            total, n = sum(x[side] for x in sure), len(sure)
            for x in sorted((x[side] for x in may), reverse=side == 1):
                if better(x * n, total):
                    total, n = total + x, n + 1
            return total / n

        return {"cars": len(sure), "low": mean(0, lambda x, y: x < y), "high": mean(1, lambda x, y: x > y), "models": cars}

    def measure(self, measure, station, before, after):
        """What was measured before and after, and the difference that the clocks leave open."""
        two = [self.figure(measure, station, w) for w in (before, after)]
        models = [x.pop("models", None) for x in two]
        out = {"before": two[0], "after": two[1]}
        if any("why" in x for x in two):
            return {**out, "difference": None, "direction": "not measured"}
        if measure not in ("input", "output"):  # the cars at this station are not those that left the line
            few, mixed = self.few(models), self.mixed(models)
            if few is not False or mixed is not False:
                return {**out, "difference": None, "direction": "not measured", "why": "too few cars at the station" if few else "other models at the station" if mixed else "cars or models of the station are not certain"}
        low, high = two[1]["low"] - two[0]["high"], two[1]["high"] - two[0]["low"]
        return {**out, "difference": [low, high], "direction": "more" if low > 0 else "less" if high < 0 else "same" if low == high else "open"}

    def usual(self, measure, station, before, after, difference):
        """Other pairs of windows of the same length, as far apart, without any change and with no reason against a comparison; how many of them surely
        differ as much, and how many may. They are tried one after another, half a window on each time: a pair shares cars with the next one."""
        size, apart, pairs = before[1] - before[0], after[0] - before[0], []
        step = max(size // 2, 60_000)
        times = [r.span for r in self.visits[self.line[-1]][0] if r.span]
        for start in range(min(a for a, _ in times), max(b for _, b in times) - apart - size + 1, step) if times else ():
            one, two = (start, start + size), (start + apart, start + apart + size)
            key = "pair", measure, station, one, two
            if key not in self.cache:
                self.cache[key] = None
                if all(v is False for v in self.quietly(lambda: self.compare(None, one, two)).values()):
                    self.cache[key] = self.quietly(lambda: self.measure(measure, station, one, two))["difference"]
            if self.cache[key]:
                pairs.append(self.cache[key])

        def far(d):
            return 0 if d[0] <= 0 <= d[1] else min(map(abs, d)), max(map(abs, d))

        least, most = far(difference)
        return {"pairsWithoutChange": len(pairs), "pairsThatDifferAsMuch": [sum(far(p)[0] >= most for p in pairs), sum(far(p)[1] >= least for p in pairs)], "pairsEveryMs": step}

    def quietly(self, ask):
        """What a pair that nobody asked about lacks is not on the checklist."""
        items, broken = dict(self.items), {k: list(v) for k, v in self.broken.items()}
        try:
            return ask()
        finally:
            self.items = items
            self.broken.clear()
            self.broken.update(broken)

    # ---------------------------------------------------------------------------------------------- answers

    def application(self, change):
        """{answer: applied, not-seen or unknown, at, row}"""
        if self.applied is None:
            return {"answer": "unknown", "why": "applications are not recorded with a number"}
        if why := self.contradicted("applications", change):
            return {"answer": "unknown", "why": f"the records contradict each other: {why}"}
        rows = [r for r in self.applied[0] if r.row["changeId"] == change]
        if len(rows) > 1:
            return {"answer": "unknown", "why": "applied more than once"}
        if rows:
            if rows[0].span is None or not self.warrants("applications-numbered", None, *rows[0].span):
                return {"answer": "unknown", "why": "nobody warrants the row or its clock"}
            return {"answer": "applied", "at": list(rows[0].span), "row": rows[0].row["row"]}
        if self.applied[1] or not self.said("applications-numbered"):
            self.said("applications-numbered") or self.note("applications-numbered", "missing")
            return {"answer": "unknown", "why": "an application is missing" if self.applied[1] else "nobody warrants that every application is there"}
        return {"answer": "not-seen", "why": "no application in the time that the file covers", "covers": [[c["from"], c["to"]] for c in self.said("applications-numbered")]}

    def written(self, change, text, at, applied):
        """Was the text there, and was it there before the change was applied?"""
        r, there = self.changes[change], self.columns_of("changes")
        if text == "expected":
            if "expects" not in there or r["expects"] is None:
                self.note("changes.expects", *(("partial", change, [r["row"]]) if "expects" in there else ("missing",)))
            if r.get("expected") is None and r.get("expects") is not None:
                text = "expects"  # no words, but which figure and which way
        if text not in there:
            text == "expected" or self.note(f"changes.{text}", "missing")
            return {"answer": "not-recorded"}
        if r[text] is None:
            text == "expected" or self.note(f"changes.{text}", "partial", change, [r["row"]])
            return {"answer": "empty"}
        if at not in there:
            self.note(f"changes.{at}", "missing")
        elif r[at] is None:
            self.note(f"changes.{at}", "partial", change, [r["row"]])
        span = self.when("changes", None, r.get(at))
        if span is None or not self.warrants("written-then", None, *span) or self.contradicted(change):
            return {"answer": "written", "when": "unknown"}
        if applied["answer"] != "applied" or not self.warrants("applied-once", None, *applied["at"]):
            return {"answer": "written", "when": "unknown", "at": list(span)}
        a, b = applied["at"]
        return {"answer": "written", "when": "before" if span[1] < a else "after" if span[0] > b else "unknown", "at": list(span)}

    def cars(self, change, applied):
        """[(visit or work, row, car, before, after, astride or unknown)]: when the car was at the station, or worked on, against the time of the change."""
        station, out = self.changes[change]["station"], []
        if station not in self.line:
            return out
        sure = applied["answer"] == "applied" and not self.contradicted(station, "line", "applications", change) and self.warrants("applied-once", None, *applied["at"])
        for what, pieces, claims in (("visit", self.stays[station], ("visits-numbered", "visits-corrected")), ("work", self.works[station], ("work-numbered",))):
            for start, end, unit, row, odd in pieces or ():
                answer, a, b = "unknown", *(applied["at"] if sure else (0, 0))
                right = [x is not None and sure and not odd and all([self.warrants(c, station, *x) for c in claims]) for x in (start, end)]
                if right[1] and end[1] < a:
                    answer = "before"
                elif right[0] and start[0] > b:
                    answer = "after"
                elif all(right) and start[1] < a and end[0] > b and all([self.warrants(c, station, start[0], end[1]) for c in claims]):
                    answer = "astride"
                out.append((what, row, unit, answer))
        return out

    def judge(self):
        """One answer for every change, with its cars and comparisons. The checklist is in self.items."""
        for table, needs in (("visits", ("scanNumber", "replaces")), ("totals", ()), ("orders", ()), ("applications", ("applicationNumber",)), ("settings", ()),
                             ("states", ("stateNumber", "quality")), ("codes", ()), ("calendar", ()), ("work", ("workNumber",)), ("comparisons", ())):
            if table not in self.t:
                self.note(table, "missing")
            for column in needs if table in self.t else ():
                if column not in self.columns[table]:
                    self.note(f"{table}.{column}", "missing")
        out, asked = [], collections.defaultdict(list)
        for r in self.t.get("comparisons", ()):
            asked[r["changeId"]].append(r)
        for change, r in self.changes.items():
            applied = self.application(change)
            why, expected = self.written(change, "why", "whyAt", applied), self.written(change, "expected", "expectedAt", applied)
            if expected["answer"] == "written":
                expected |= {"measure": r.get("expects"), "direction": r.get("direction")}
            out.append({"change": change, "row": r["row"], "station": r["station"], "why": why, "expected": expected, "applied": applied, "cars": self.cars(change, applied),
                        "comparisons": [self.comparison(c, r, expected) for c in asked[change]]})
        for where, of in self.broken.items():
            for table, what, rows in of:
                self.items[table, what, where] = {"item": table, "state": "contradictory", "where": where, "detail": what,
                                                  "rows": sorted({n for t, w, r in of if (t, w) == (table, what) for n in r})[:20], "stops": UNCOMPARED, "record": "find out which of the records is wrong"}
        return out

    def comparison(self, asked, change, expected):
        before, after = ((asked[f"{w}From"], asked[f"{w}To"]) for w in ("before", "after"))
        told = self.compare(change["changeId"], before, after)
        yes, open_ = [c for c in CODES if told[c]], [c for c in CODES if told[c] is None]
        out = {"comparison": asked["comparisonId"], "before": before, "after": after, "answer": "refused" if yes else "unverifiable" if open_ else "comparable", "reasons": yes, "open": open_, "figures": {}}
        if (why := self.contradicted()) and not yes:
            out["why"] = f"the records contradict each other: {why}"
        if out["answer"] != "comparable":
            return out
        for m in ("input", *MEASURES):
            f = self.measure(m, change["station"], before, after)
            if f["difference"]:
                f |= self.usual(m, change["station"], before, after, f["difference"])
            if expected.get("measure") == m and expected.get("direction"):
                f["asExpected"] = "yes" if f["direction"] == expected["direction"] else "no" if f["direction"] in ("more", "less", "same") else "open"
            out["figures"][m] = f
        return out

    def checklist(self):
        return [self.items[k] for k in sorted(self.items)]
