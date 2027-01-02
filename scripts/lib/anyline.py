"""Lines made up at random for E47. Their people warrant only what is true, often for a part of the time only; outside of it anything happens, and
everywhere records are lost, wrong or late as far as the guarantees allow. Much of it happens right at a limit: 30 cars, a tenth of the cars, 60 s
out of service, a change at the very edge of a window. line() gives the records and what really happened."""

import bisect

from anyplant import START, between

OUT, RUN, IDLE, OFF = "OutOfService", "Executing", "NotExecuting", "NotAvailable"


def ms(t):
    return START + round(t * 1000)


def within(when, *times):
    """Could any of this have fallen into the time that is warranted?"""
    return when is not None and min(times) <= when[1] + .01 and when[0] - .01 <= max(times)


def line(rng):
    claims, tables, truth, calm, parted = [], {}, {}, rng.random() < .6, {}

    def chance(p):
        """Where little goes wrong two windows may now and then be compared."""
        return rng.random() < (p / 20 if calm else p)

    def warrant(id_, when=None, **of):
        claims.append({"id": id_, **of, **({} if when is None else {"from": ms(when[0]), "to": ms(when[1])})})

    def perhaps(id_, full=.85):
        """Warranted always, for a part of the time, or not at all."""
        when = None if chance(.05) else between(rng, -60, end + 60, .99 if calm else full)
        if when and chance(.1):  # true all the time, and warranted in two parts
            x, y = sorted(rng.uniform(*when) for _ in "ab")
            warrant(id_, (when[0], x))
            warrant(id_, (y, when[1]))
            parted[id_] = x, y
        elif when:
            warrant(id_, when)
        return when

    def begun_again(id_, happened):
        """What happened, in the order of its numbers. Between two times that are warranted they may begin again at the first one."""
        x, y = parted.get(id_, (0, 0))
        if y - x < 1 or rng.random() < .3:
            return happened
        cut = rng.uniform(x + .1, y - .1)
        return [h for h in happened if h[0] > cut] + [h for h in happened if h[0] <= cut]

    pace = rng.uniform(8, 16)
    size = pace * rng.choice((rng.uniform(24, 34), rng.uniform(34, 50), rng.uniform(34, 50)))
    apart = rng.uniform(20, 120)
    size, apart, b0 = round(size, 3), round(apart, 3), round(rng.uniform(70, 250), 3)
    if calm and rng.random() < .15:  # time for two windows before any change
        b0 = round(b0 + 2 * size + apart, 3)
    b1, a0 = b0 + size, b0 + size + apart
    a1 = a0 + size
    end = a1 + rng.uniform(70, 250)
    windows, whole = ((b0, b1), (a0, a1)), (b0, a1)
    edges = [x + d for x in (b0, b1, a0, a1) for d in (-.001, 0, .001)]

    def moment(a=0, b=None):
        return rng.choice(edges) if rng.random() < .2 else rng.uniform(a, end if b is None else b)

    def in_windows(t):
        return any(x <= ms(t) < y for x, y in ((ms(a), ms(b)) for a, b in windows))

    def in_whole(t):
        return ms(b0) <= ms(t) < ms(a1)

    error, coarse = {}, {}
    for of in ("visits", "changes", "applications", "settings", "states", "codes", "calendar", "work"):
        when, tight, loose = between(rng, -60, end + 60, .99 if calm else .8), rng.choice((.001, .2, 1)), rng.choice((1, 3, 8))
        loose = max(loose, tight)
        error[of] = when, tight, loose
        coarse[of] = rng.choice((1, 1, 1, 1000))
        warrant("clock-error", of=of, seconds=loose)
        warrant("clock-error", when, of=of, seconds=tight)
    up = {of: rng.choice((0, c - 1)) for of, c in coarse.items()}

    def clock(of, t):
        def written(error):
            e = max(0, error - .002)
            return (ms(t + rng.choice((-e, e, rng.uniform(-e, e)))) + up[of]) // coarse[of] * coarse[of]

        when, tight, loose = error[of]
        at = written(loose)
        return written(tight) if ms(when[0]) <= at <= ms(when[1]) else at  # what is warranted of a clock holds for the times that are written down

    # ---------------------------------------------------------------- the line. What nobody warrants may be another station that no file speaks of
    complete = perhaps("line-complete", .95)
    hidden = [] if within(complete, *whole) and complete[0] <= b0 and complete[1] >= a1 or rng.random() < .5 else ["S3"]
    listed, real = ["S1", "S2"], ["S1", "S2", *hidden]
    tables["stations"] = [{"station": s, "position": n} for n, s in enumerate(listed, 1)]

    stays, free = {s: [] for s in real}, {s: -rng.uniform(0, 60) for s in real}
    t, n, back = free["S1"], 0, rng.choice((0, 0, .05))  # some cars come a second time
    while t < end:
        unit = f"C{rng.randrange(n - 5)}" if n > 5 and rng.random() < back else f"C{n}"
        for s in real:
            a = max(t, free[s]) + rng.uniform(.3, 1.5)
            d = a + pace * rng.uniform(.5, .9) * (1 + 4 * (rng.random() < .02))
            stays[s].append((unit, a, d))
            t = free[s] = d
        t, n = free["S1"] + (rng.uniform(20, 80) if chance(.01) else 0), n + 1
    left = [[u for u, _, d in stays[real[-1]] if ms(x) <= ms(d) < ms(y)] for x, y in windows]
    model = {f"C{k}": rng.choice("AAB") for k in range(n)}
    if rng.random() < .6 and all(left):
        share, more = rng.choice((.2, .5)), rng.choice((0, .08, .1, .1, .12))
        for cars, part in zip(left, (share, share + more)):
            for k, u in enumerate(cars):
                model[u] = "A" if k < round(part * len(cars)) else "B"
    parts = [{m: cars.count(m) for m in "AB"} for cars in ([model[u] for u in of] for of in left)]
    truth["short"] = any(len(of) < 30 for of in left)
    truth["mix"] = None if not all(left) else any(10 * abs(parts[0][m] * len(left[1]) - parts[1][m] * len(left[0])) > len(left[0]) * len(left[1]) for m in "AB")

    # ---------------------------------------------------------------- scans
    numbered, corrected = perhaps("visits-numbered"), perhaps("visits-corrected")
    visits, totals, event, lost = [], [], {}, []
    for s in real:
        happened = [(t, step, k) for k, (u, a, d) in enumerate(stays[s]) for t, step in ((a, "arrive"), (d, "depart")) if within(numbered, t) or 0 <= t <= end and rng.random() < .5]
        happened += [(moment(), "void", None) for _ in range(1 if chance(.3) else 0)]
        first, careless = rng.choice((1, 1, 4711)), rng.choice((.003, .03)) if chance(.4) else 0
        for number, (t, step, k) in enumerate(begun_again("visits-numbered", sorted(happened, key=lambda x: x[0])), first):
            unit = None if k is None else stays[s][k][0]
            row = {"eventId": f"{s}e{number}", "unit": unit, "station": s, "step": step, "scannedAt": clock("visits", t), "replaces": None, "scanNumber": number}
            other, said, rows = f"C{rng.randrange(n)}", within(corrected, t) or rng.random() < .5, [row]
            if step == "void":
                rows = [{**row, "step": "arrive", "unit": other}, {**row, "step": "cancel", "unit": other, "eventId": f"{s}x{number}", "replaces": row["eventId"]}] if said else []
            elif rng.random() < .05:
                rows = [{**row, "unit": other}, *([{**row, "eventId": f"{s}x{number}", "replaces": row["eventId"]}] if said else [])]
            elif rng.random() < careless:
                rows = [{**row, "unit": None}]
            elif rng.random() < careless:
                rows = [{**row, "scanNumber": None}]
            if rng.random() < careless:
                rows = []
            if not any(r["scanNumber"] for r in rows):
                lost.append(t)
            elif rng.random() < careless:
                rows = [{**r, "scannedAt": None} for r in rows]
            event[s, number] = k
            if s in listed:
                visits += rows
        seen = {(x, step) for x, step, _ in happened}
        for k, (u, a, d) in enumerate(stays[s]):  # before or after the time of the numbers a scan may have none
            for x, step in ((a, "arrive"), (d, "depart")):
                if s in listed and 0 <= x <= end and (x, step) not in seen and rng.random() < .1:
                    visits.append({"eventId": f"{s}n{k}{step}", "unit": u, "station": s, "step": step, "scannedAt": clock("visits", x), "replaces": None, "scanNumber": None})
        if s in listed and rng.random() < .97:
            totals.append({"series": "visits", "station": s, "first": first, "last": first + len(happened) - 1})
    truth["gaps"] = any(map(in_windows, lost))
    tables["visits"] = visits
    right = perhaps("models-right")
    gone = {u: d for u, _, d in stays[real[-1]]}
    came_in = {u: a for u, a, _ in reversed(stays["S1"])}
    tables["orders"] = [{"unit": u, "model": m if within(right, came_in[u], gone.get(u, end)) or rng.random() < .8 else "B"} for u, m in model.items() if u in came_in and rng.random() < .999]

    # ---------------------------------------------------------------- work
    kept, work, job = perhaps("work-numbered"), [], {}
    spans = {s: [(a + .05 * (d - a), d - rng.uniform(0, .3) * (d - a)) for _, a, d in stays[s]] for s in listed}
    for s in listed:
        happened = sorted((t, step, k) for k, span in enumerate(spans[s]) for t, step in zip(span, ("start", "finish")) if within(kept, t) or 0 <= t <= end and rng.random() < .5)
        careless = rng.choice((.003, .03)) if chance(.5) else 0
        for number, (t, step, k) in enumerate(begun_again("work-numbered", happened), 1):
            job[s, number] = k
            if rng.random() >= careless:
                work.append({"station": s, "unit": stays[s][k][0], "step": step, "at": None if rng.random() < careless else clock("work", t), "workNumber": number})
        totals.append({"series": "work", "station": s, "first": None, "last": len(happened)})
    tables["work"] = work

    # ---------------------------------------------------------------- changes, and what was done to the settings besides
    log, once, all_listed = perhaps("applications-numbered"), perhaps("applied-once"), perhaps("changes-listed")
    written, both = perhaps("written-then"), rng.random() < .4
    changes, happened = [], []
    for c in range(rng.choice((2, 3)) if chance(.5) else 1):
        where = rng.choice(real) if c else rng.choice(listed)
        where = "S9" if c and rng.random() < .1 else where
        asked = rng.uniform(-50, b0 if c == 0 else end)
        at = moment(b1, a0) if c == 0 and rng.random() < .8 else moment()
        times = [] if chance(.15) else [max(at, asked + .002)]
        if times and rng.random() < .1:
            again = moment()
            if again > asked and not within(once, times[0]) and not within(once, again):
                times.append(again)
        changes.append((f"K{c}", where, asked, times))
        happened += [(asked, "registered", f"K{c}")] + [(t, "applied", f"K{c}") for t in times]
    tables["changes"], why = [], {}
    for c, where, asked, times in changes:
        row = {"changeId": c, "station": where, "what": None, "why": "written", "expected": None, "expects": rng.choice(("output", "stay", "work")), "direction": rng.choice(("more", "less"))}
        for key in ("whyAt", "expectedAt"):
            # the last time that somebody touched the text; who does not warrant it may give the time of the form instead
            last = asked if rng.random() < .5 else rng.choice((moment(), *(t + d for t in times for d in (-.5, .5))))
            form = last if within(written, last, asked) else asked
            row[key], why[c, key] = clock("changes", form), last
        if c == "K0" or any(within(all_listed, t) for t in times) or rng.random() < .7:
            tables["changes"].append(row)
    applications = []
    happened = sorted((x for x in happened if x[1] == "applied" or both), key=lambda x: x[0])
    happened = [x for x in happened if within(log, x[0]) or rng.random() < .5]
    for number, (t, step, c) in enumerate(begun_again("applications-numbered", happened), 1):
        if not chance(.08):
            applications.append({"changeId": c, "appliedAt": None if chance(.02) else clock("applications", t), "applicationNumber": None if chance(.02) else number, "step": step})
    totals.append({"series": "applications", "station": None, "first": None, "last": len(happened)})
    tables["applications"] = applications
    truth["overlap"] = any(w in real and in_whole(t) for c, w, _, times in changes if c != "K0" for t in times)
    mine = changes[0][3]
    truth["not-applied"] = not any(ms(b1) <= ms(t) < ms(a0) for t in mine)

    counted, settings, ops = perhaps("settings-counted"), [], {s: [moment()] if chance(.15) else [] for s in real}
    truth["untracked"] = any(in_whole(t) for of in ops.values() for t in of)
    for s in listed:
        steps = sorted([t for _, w, _, times in changes if w == s for t in times] + ops[s])
        steps = [t for t in steps if within(counted, t) or rng.random() < .5]
        zero = moment()
        zero = None if within(counted, zero) or rng.random() < .8 else zero
        t, base = rng.uniform(-50, 10), rng.randrange(3, 900)
        while t < end + 50:
            count = base + bisect.bisect_right(steps, t) if zero is None or t < zero else bisect.bisect_right(steps, t) - bisect.bisect_right(steps, zero)
            settings.append({"station": s, "count": count, "readAt": clock("settings", t)})
            t += rng.uniform(15, 60)
    tables["settings"] = settings

    # ---------------------------------------------------------------- states
    saying, told, meaning = perhaps("states-numbered"), perhaps("down-told"), perhaps("codes-complete")
    table = {"1": RUN, "2": IDLE, "3": OUT, "4": OUT, "5": OFF, "6": IDLE}
    codes = [{"code": c, "state": state, "from": clock("codes", -55)} for c, state in table.items()]
    turn, odd = (moment(1) if chance(.2) else None), rng.choice("46")
    later = {**table, odd: RUN}
    if turn is not None and (meaning is None or meaning[1] + .01 >= turn or rng.random() < .5):
        codes.append({"code": odd, "state": RUN, "from": clock("codes", turn)})
    if rng.random() < .1:  # a code whose meaning was put right at once, before anything else happened
        x = rng.uniform(-40, -30)
        codes += rng.sample([{"code": "2", "state": OUT, "from": clock("codes", x)}, {"code": "2", "state": IDLE, "from": clock("codes", x + .001)}], 2)
    truth["meaning"] = turn is not None and ms(b0) < ms(turn) < ms(a1)
    if turn is not None and ms(turn) == ms(b0):
        truth["meaning"] = None  # at the very start of the window: both can be said
    tables["codes"] = codes
    states, differ = [], False
    for s in real:
        downs = []
        if rng.random() < .5:
            short = rng.uniform(5, 40)
            for (x, y), long in zip(windows, rng.sample((short, short + rng.choice((50, 59.999, 60, 60.001, 62, 75, 120))), 2)):
                if y - x > long + 2:
                    a = rng.uniform(x + .5, y - long - 1)
                    downs.append((round(a, 3), round(a, 3) + long))
        else:
            for _ in range(rng.choice((0, 1, 2))):
                a = moment(0, end - 50)
                downs.append((a, a + rng.uniform(5, 100)))
        downs.sort()
        downs = [d for k, d in enumerate(downs) if not k or d[0] > downs[k - 1][1] + 1][:2]
        down = [sum(max(0, min(ms(y), ms(b)) - max(ms(x), ms(a))) for a, b in downs) for x, y in windows]
        differ = differ or abs(down[0] - down[1]) > 60_000
        if s not in listed:
            continue
        shown = [d for d in downs if within(told, *d) or rng.random() < .5]
        false = (x := moment(0, end - 50), x + rng.uniform(5, 90))
        if told and not within(told, *false):
            shown.append(false)
        cuts = {-50: None, **{x: None for d in shown for x in d}, **({} if turn is None else {turn: None})}
        t = 0
        while t < end:
            t += rng.uniform(20, 90)
            cuts[t] = None
        rows, last = [], None
        for t in sorted(cuts):
            now = table if turn is None or t < turn else later
            state = OUT if any(a <= t < b for a, b in shown) else rng.choice((RUN, IDLE))
            if last and last[1] == state and t not in {x for d in shown for x in d} and t != turn:
                continue
            code = rng.choice([c for c, v in now.items() if v == state and (turn is None or c != odd or t >= turn)])
            rows.append([t, code, "good"])
            last = code, state
        if chance(.15):  # the connection is lost for a while
            a = rng.uniform(1, end - 40)
            b = a + rng.uniform(5, 40)
            there = [r for r in rows if r[0] <= b]
            rows = sorted([r for r in rows if not a <= r[0] <= b] + [[a, there[-1][1], "bad"], [b, there[-1][1], "good"]])
        rows = [r for r in rows if within(saying, r[0]) or rng.random() < .5]
        careless, late = .05 if chance(.3) else 0, rng.randrange(1, 6) if chance(.2) else 0  # the first rows may be gone
        for number, (t, code, quality) in enumerate(begun_again("states-numbered", rows), 1):
            if rng.random() >= careless and t not in [r[0] for r in rows[:late]]:
                states.append({"station": s, "code": code, "at": None if rng.random() < careless else clock("states", t), "stateNumber": number, "quality": quality})
        totals.append({"series": "states", "station": s, "first": None, "last": len(rows)})
    truth["down"] = differ
    tables["states"] = states
    tables["totals"] = totals

    # ---------------------------------------------------------------- planned stops
    plan, stops = perhaps("calendar-kept"), []
    for _ in range(1 if chance(.25) else 0):
        a = moment(0, end - 20)
        stops.append((a, rng.choice((a + rng.uniform(1, 60), *(x for x in edges if x > a + .01)))))
    truth["calendar"] = any(ms(a) < ms(y) and ms(b) > ms(x) for a, b in stops for x, y in windows)
    shown = [d for d in stops if within(plan, *d) or rng.random() < .5]
    false = (x := moment(0, end - 50), x + rng.uniform(1, 60))
    if rng.random() < .1 and not within(plan, *false):
        shown.append(false)
    tables["calendar"] = [{"from": clock("calendar", a), "to": clock("calendar", b)} for a, b in shown]
    tables["comparisons"] = [{"comparisonId": "Q", "changeId": "K0", "beforeFrom": ms(b0), "beforeTo": ms(b1), "afterFrom": ms(a0), "afterTo": ms(a1)}]

    def mean(spans_, window):
        here = [(ms(d) - ms(a)) for a, d in spans_ if ms(window[0]) <= ms(d) < ms(window[1])]
        return sum(here) / len(here) if here else None

    home = tables["changes"][0]["station"]
    came = [sum(ms(x) <= ms(a) < ms(y) for _, a, _ in stays["S1"]) for x, y in windows]
    figures = {"input": came, "output": [len(x) for x in left], "stay": [mean([(a, d) for _, a, d in stays[home]], w) for w in windows], "work": [mean(spans[home], w) for w in windows]}
    really = {"codes": truth, "applied": {c: [ms(t) for t in times] for c, _, _, times in changes}, "why": {k: ms(v) for k, v in why.items()}, "figures": figures, "on the line": [ms(t) for _, w, _, times in changes if w in real for t in times], "event": event, "job": job, "names": {s: [u for u, _, _ in stays[s]] for s in listed},
              "stays": {s: [(ms(a), ms(d)) for _, a, d in stays[s]] for s in listed}, "spans": {s: [(ms(a), ms(d)) for a, d in of] for s, of in spans.items()}, "hidden": bool(hidden),
              "windows": [(ms(x), ms(y)) for x, y in windows]}
    return {"tables": tables, "claims": claims, "resolution": {**dict.fromkeys(tables, 1), **coarse}}, really
