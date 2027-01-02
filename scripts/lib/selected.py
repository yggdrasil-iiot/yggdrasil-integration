"""Which program had a tool selected, and when may it have been the wrong one? Of readings and results, and of what a plant warrants about them.

Reads for warranted.Inquiry. A time is a pair (earliest, latest) in ms. Two readings with one count have one program all the time between them;
a count that is one higher means that it changed once at most. Between two sessions of a controller nothing is known, whatever was read before and after."""

import collections

EVER = 1 << 60
Reading = collections.namedtuple("Reading", "span program count row")
Block = collections.namedtuple("Block", "on since until low high")  # since..until: certain. low..high: every moment with the program in it is of one stretch


class Selected:
    def __init__(self, inquiry, tool):
        self.sessions, self.moments, self.results, self.wrong = [], [], {}, []  # moments: (program, span, table, row): it was selected at some moment of the span
        place, t, lost, counted, unnamed = (tool, inquiry.at[tool]), inquiry.t, 0, [], collections.Counter()
        empty = collections.Counter()

        def named(span, table):  # a name that may stand for another program here than elsewhere tells nothing
            if not (said := inquiry.said("program-names", None, place, *span)):
                unnamed[table] += 1
            return said

        for r in t.get("programs", []) if "quality" in inquiry.columns.get("programs", ()) else []:
            if r["tool"] != tool:
                continue
            span = inquiry.span("programs", place, r["readAt"])
            lost += r["quality"] != "good" or r["program"] is None
            if r["quality"] == "good" and r["program"] is not None and span and inquiry.said("program-read", None, place, *span) and named(span, "readings"):
                self.moments.append((r["program"], span, "programs", r["row"]))
                empty.update(k for k in ("session", "readNumber", "selectionCount") if k in r and r[k] is None)
                if r.get("session") is not None:
                    counted.append((r["session"], r.get("readNumber"), Reading(span, r["program"], r.get("selectionCount"), r["row"])))
        if "programs" in t and (lost or not self.moments):
            inquiry.note("programs", "partial", tool, detail=f"{lost} readings bad or without a program" if lost else "no reading of this tool that can be used")
        for cell, n in empty.items():
            inquiry.note(f"programs.{cell}", "partial", tool, detail=f"empty in {n} readings")
        for claim in inquiry.said("selections-counted", None, place):  # only within it is a session one start, and its readings in order
            self.read([r for r in counted if claim.get("from", -EVER) <= r[2].span[0] and r[2].span[1] <= claim.get("to", EVER)])
        for r in t.get("tightenings", []):
            if r["tool"] == tool and r.get("program") is not None and (span := inquiry.span("tightenings", place, r["startedAt"])):
                if all(inquiry.said(i, None, place, *span) for i in ("results-real", "results-program")) and named(span, "results"):
                    self.results[r["row"]] = r["program"]
                    self.moments.append((r["program"], span, "tightenings", r["row"]))
        if unnamed:
            inquiry.note("program-names", "partial", tool, detail=" and ".join(f"{n} {of}" for of, n in unnamed.items()) + " at times without it")
        for program in {m[0] for m in self.moments}:
            for b in self.blocks(program):
                for p, (x, y), table, row in self.moments:
                    if b.since < x and y < b.until and (p == program) != b.on:
                        self.wrong.append((table, "a reading or a result with another program than the one selected", [row]))

    def read(self, counted):
        by = collections.defaultdict(dict)
        for session, number, new in counted:
            if None in (number, new.count):
                continue
            old = by[session].setdefault(number, new)
            if old[:3] != new[:3]:
                self.wrong.append(("programs", "one number, two different readings", [old.row, new.row]))
        chains = {session: [of[n] for n in sorted(of)] for session, of in by.items()}
        for session, chain in chains.items():
            for a, b in zip(chain, chain[1:]):
                if b.span[1] < a.span[0]:
                    self.wrong.append(("programs", "a later number with an earlier time", [a.row, b.row]))
                if b.count < a.count:
                    self.wrong.append(("programs", "the count of selections went back", [a.row, b.row]))
                if b.count == a.count and a.program != b.program:
                    self.wrong.append(("programs", "another program and no selection", [a.row, b.row]))
                if back := next((r.row for other, _, r in counted if other != session and a.span[1] < r.span[0] and r.span[1] < b.span[0]), None):
                    self.wrong.append(("programs", "one session goes on after another one", [back]))  # its id came back after another start
        self.sessions += chains.values()

    def blocks(self, program):
        out = []
        for chain in self.sessions:
            of, joined = [], []  # [on, since, until]; joined: whether one selection lies between a block and the next
            for n, r in enumerate(chain):
                on, link = r.program == program, r.count - chain[n - 1].count if n else None
                if of and (link == 0 or link == 1 and of[-1][0] == on):
                    of[-1][1:] = min(of[-1][1], r.span[1]), max(of[-1][2], r.span[0])
                else:
                    joined.append(link == 1)
                    of.append([on, r.span[1], r.span[0]])
            for n, (on, since, until) in enumerate(of):
                low = min(since, of[n - 1][1]) if joined[n] else since  # once the other program was read, it changed only once more
                high = max(until, of[n + 1][2]) if n + 1 < len(of) and joined[n + 1] else until
                out.append(Block(on, since, until, low, high))
        return out

    def elsewhere(self, program, spans):
        """When the tool may have had the program around the readings and results that show it outside of the spans."""
        seen = [(b.since, b.until) for b in self.blocks(program) if b.on and b.since < b.until] + [m[1] for m in self.moments if m[0] == program]
        return [s for at in seen if not any(at[0] <= y and at[1] >= x for x, y in spans) for s in (self.stretch(program, [at]) or [[]])[0]]

    def stretch(self, program, windows):
        """At some moment of every window the tool had the program. Returns the times at which it may have had it without a break from then or until
        then, and whether a given start of a tightening surely lies in such a time; None when it never had the program in one of the windows."""
        blocks = self.blocks(program)
        off = sorted((b.since, b.until) for b in blocks if not b.on and b.since < b.until)
        others = [m[1] for m in self.moments if m[0] != program]
        may, left = [], []
        for window in windows:
            rest = without([window], off)
            if not rest:
                return None
            left.append(rest)
            for a, b in rest:
                may.append((max((x for x, y in others if y < a), default=-EVER), min((y for x, y in others if x > b), default=EVER)))
        sure = [b for b in blocks if b.on and all(b.low < x and y < b.high for rest in left for x, y in rest)]

        def certain(span, row):
            return any(b.since < span[0] and span[1] < b.until or self.results.get(row) == program and b.low < span[0] and span[1] < b.high for b in sure)

        return without(may, off), certain


def without(spans, gone):
    """The spans, joined where they meet, less the sorted ones that are gone. What is left keeps its ends."""
    joined, out = [], []
    for a, b in sorted(spans):
        if joined and a <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], b)
        else:
            joined.append([a, b])
    for at, high in joined:
        for a, b in gone:
            if b > at and a < high:
                if a > at:
                    out.append((at, a))
                at = max(at, b)
        if at <= high:
            out.append((at, high))
    return out
