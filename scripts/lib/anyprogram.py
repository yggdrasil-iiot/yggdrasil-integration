"""The plants of anyplant.py with programs: a tool whose program is changed by commands, at its panel and by restarts, with readings of it that are
lost, bad or late, and with guarantees that are true but often end somewhere. Outside of a guarantee anything happens."""

import bisect

import anyplant

WRONG, PROGRAMS = "TP-W", ("TP-W", "TP-W", "TP-A", "TP-A", "TP-B")


def world(rng):
    return anyplant.world(rng, add, rng.choice((.5, .9, 1)))


def add(rng, here):
    end, warrant, inside, ms, records = (here[k] for k in ("end", "warrant", "inside", "ms", "records"))
    error = {}
    for of, loose in (("programs", 3), ("applications", 6)):
        when, tight = anyplant.between(rng, 0, end), rng.choice((.2, .5, 1))
        error[of] = when, tight, loose
        warrant("clock-error", None, of=of, seconds=loose)
        warrant("clock-error", when, of=of, seconds=tight)

    def clock(of, t):
        return ms(anyplant.written(rng, t, *error[of]))

    # when the controller began again, and what was selected from when on
    starts, t = [-200], 0
    while (t := t + rng.expovariate(1 / 400)) < end:
        starts.append(t)
    breaks = [(s - rng.uniform(.5, 20), s) for s in starts[1:]]
    chosen, t = [(-300, rng.choice(PROGRAMS))], rng.uniform(-100, 100)
    while t < end + 50:
        chosen.append((t, rng.choice(PROGRAMS)))
        t += rng.choice((.05, rng.uniform(.1, 3), rng.uniform(5, 200), rng.uniform(40, 200)))
    if rng.random() < .5:
        chosen += [(a + (b - a) * rng.random(), rng.choice(PROGRAMS)) for a, b in breaks]  # a restart may bring another program
    chosen.sort()
    times = [t for t, _ in chosen]

    def program(t):
        return chosen[bisect.bisect_right(times, t) - 1][1]

    counted, read, real, names = (anyplant.between(rng, 0, end, full) for full in (.7, .8, .8, .8))
    warrant("selections-counted", counted)
    warrant("program-read", read)
    warrant("results-program", real)
    warrant("program-names", names)
    other = dict(zip(sorted(set(PROGRAMS)), rng.choice((("90", "A", "TP-W"), ("TP-A", "TP-W", "TP-B"), ("90", "A", "B")))))  # what a program may be called outside of it

    def named(p, t):
        return other.get(p, p) if not inside(names, t) and rng.random() < .7 else p
    # every change raises the count, and the same program selected again may or may not
    raised = [(t, rng.choice((1, 1, 1, 2) if inside(counted, t) and p != before else (0, 1, 2))) for (t, p), before in zip(chosen, [None, *(p for _, p in chosen)])]

    readings, period = [], rng.choice((1, 1, 5, 20))
    for k, since in enumerate(starts):
        until, t, number = breaks[k][0] if k < len(breaks) else end, max(since, 0), rng.choice((1, 50))
        while t < until:
            good = rng.random() > .05
            value = program(t) if inside(read, t) and good else rng.choice((program(t), *PROGRAMS, None))
            row = {"tool": "T1", "program": named(value, t), "readAt": clock("programs", t), "readNumber": number if rng.random() > .01 else None, "session": f"p{k}",
                   "quality": "good" if good else "bad", "selectionCount": sum(n for s, n in raised if since <= s <= t) if good and rng.random() > .02 else None}
            if rng.random() > .05:
                readings.append(row)
            number, t = number + 1, t + rng.uniform(.3, 1) * period + rng.choice((0, 0, 0, 0, 0, rng.uniform(0, 60)))
    tightenings = []
    for t, _ in here["worked"]:
        if rng.random() < .8:
            tightenings.append({"tool": "T1", "startedAt": here["clock"]("tightenings", t), "program": named(rng.choice((program(t), program(t), None)), t) if inside(real, t) else rng.choice(PROGRAMS)})
    for _ in range(rng.choice((0, 0, 2))):
        t = rng.uniform(0, end)
        if not inside(here["real"], t - 12, t + 12):
            tightenings.append({"tool": "T1", "startedAt": ms(t), "program": rng.choice(PROGRAMS)})

    stretches = []
    for (t, p), until in zip(chosen, [*times[1:], end + 1000]):
        if p == WRONG and stretches and stretches[-1][1] == t:
            stretches[-1][1] = until
        elif p == WRONG:
            stretches.append([t, until])
    incident = {"incidentId": "I", "kind": "wrong-program", "tool": "T1", "suspectFrom": None, "suspectTo": None, "revision": 1, "program": WRONG, "noticedAt": None, "changeId": None}
    within, sooner, applications = rng.choice((3, 30)), anyplant.between(rng, 0, end), []
    warrant("applied-within", None, seconds=within)
    warrant("applied-within", sooner, seconds=.5)

    def written(t):  # the time on the record of an application that took effect at t; which guarantee holds goes by that time
        at = clock("applications", t + rng.uniform(0, within - .01))
        return clock("applications", t + rng.uniform(0, .49)) if inside(sooner, (at - ms(0)) / 1000 - 2, (at - ms(0)) / 1000 + 2) else at
    commands = [t for t, p in chosen if p == WRONG and 0 <= t <= end]
    if commands and rng.random() < .5:
        meant = rng.sample(commands, rng.choice((1, 1, 1, min(2, len(commands)))))
        applications = [{"changeId": "X", "tool": "T1", "appliedAt": written(t), "program": named(rng.choice((WRONG, None)), t)} for t in meant]
        incident["changeId"] = "X"
    else:
        seen = [(max(a, 0), min(b, end)) for a, b in stretches if a < end and b > 0]
        if not seen:
            return None
        a, b = rng.choice(seen)
        meant = [a + (b - a) * rng.choice((.001, .999, rng.random()))]
        incident["noticedAt"] = here["clock"]("incidents", meant[0])
    asked = [(a, b) for a, b in stretches if any(a <= t < b for t in meant)]
    for of, rows, k in (("programs", readings, "readAt"), ("applications", applications, "appliedAt"), ("tightenings", tightenings, "startedAt")):
        fine = records["resolution"].setdefault(of, rng.choice((1, 1, 1000)))
        up = rng.choice((0, fine - 1))
        for r in rows:
            r[k] = (r[k] + up) // fine * fine
    records["tables"].update(programs=readings, applications=applications, tightenings=tightenings, incidents=[incident])
    touched = {u for u, x, y in here["stays"] for a, b in here["runs"] for c, d in asked if max(x, a, c) <= min(y, b, d)}
    hit = {u for t, of in here["worked"] if any(a <= t < b for a, b in asked) for u in of}
    return records, touched, hit, here["known"]
