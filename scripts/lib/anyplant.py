"""Plants made up at random for E45. Their people warrant only what is true, often for a part of the time only; outside of it anything happens,
and everywhere records are lost, wrong or late as far as the guarantees allow. world() gives the records and what really happened."""

START = 1_772_431_200_000


def between(rng, a, b, full=.5):
    """A part of the time from a to b, or all of it."""
    x, y = sorted((rng.uniform(a, b), rng.uniform(a, b)))
    return (a, b) if rng.random() < full or y - x < 20 else (x, y)


def written(rng, t, when, tight, loose):
    """What a clock shows at t. It is off by less than loose seconds, and by less than tight ones where the time it shows lies in when."""
    for most in (loose, tight):
        e = most - .002
        at = t + rng.choice((-e, e, rng.uniform(-e, e)))
        if not when[0] - 2 <= at <= when[1] + 2:  # what is left out of the time on a record is less than that
            break
    return at


def world(rng, add=None, full=.5):
    def ms(t):
        return START + round(t * 1000)

    end, claims = 600, []

    def warrant(id_, when, **of):
        claims.append({"id": id_, **of, **({} if when is None else {"from": ms(when[0]), "to": ms(when[1])})})

    def inside(when, *times):
        return any(when[0] - .01 <= t <= when[1] + .01 for t in times) or when[0] <= max(times) and min(times) <= when[1]

    error = {}
    for of, loose in (("visits", 8), ("tightenings", 5), ("signals", 3), ("incidents", 20)):
        when, tight = between(rng, 0, end), rng.choice((.2, .5, 1))
        error[of] = when, tight, loose
        warrant("clock-error", None, of=of, seconds=loose)
        warrant("clock-error", when, of=of, seconds=tight)

    def clock(of, t):
        return ms(written(rng, t, *error[of]))

    numbered, corrected, alone = (between(rng, 0, end, full) for _ in range(3))
    for id_, when in (("visits-numbered", numbered), ("visits-corrected", corrected), ("one-car", alone)):
        warrant(id_, when)
    warrant("tool-stays", None)
    warrant("incident-final", None)

    # who stood there
    stays, t, n = [], rng.uniform(-80, 60), 0
    while t < end + 40:
        long = rng.uniform(15, 120)
        stays.append((f"C{n}" if rng.random() < .85 or n < 2 else f"C{rng.randrange(n - 1)}", t, t + long))
        t, n = t + long + rng.choice((.05, 1, rng.uniform(5, 60))), n + 1
    for _ in range(rng.choice((0, 0, 1, 3))):  # cars beside another one, where nobody says there is one car only
        a = rng.uniform(0, end)
        b = a + rng.uniform(5, 60)
        if not inside(alone, a, b):
            stays.append((f"D{n}", a, b))
            n += 1

    # the scans of it
    happened = sorted((t, step, u) for u, a, b in stays for t, step in ((a, "arrive"), (b, "depart")) if 0 <= t <= end and (inside(numbered, t) or rng.random() < .5))
    happened += [(rng.uniform(0, end), "void", "C0") for _ in range(rng.choice((0, 0, 1)))]
    visits, first = [], rng.choice((1, 1, 4711))
    for number, (t, step, unit) in enumerate(sorted(happened), first):
        row = {"eventId": f"e{number}", "unit": unit, "station": "S1", "step": step, "scannedAt": clock("visits", t), "replaces": None, "scanNumber": number}
        other = f"C{rng.randrange(n)}"
        said = inside(corrected, t) or rng.random() < .5
        if step == "void":
            if not said:
                continue  # its number is missing then
            rows = [{**row, "step": "arrive", "unit": other}, {**row, "step": "cancel", "eventId": f"x{number}", "replaces": row["eventId"]}]
        elif rng.random() < .1:
            rows = [{**row, "unit": other}, *([{**row, "eventId": f"x{number}", "replaces": row["eventId"]}] if said else [])]
        else:
            rows = [{**row, "unit": None if rng.random() < .03 else unit, "scanNumber": None if rng.random() < .02 else number}]
        if rng.random() > .08:
            visits += rows
    visits += [{"eventId": "s2", "unit": u, "station": "S2", "step": "depart", "scannedAt": ms(0), "replaces": None, "scanNumber": 1} for u in (rng.choice(stays)[0],)]

    # the tool
    period, shortest, watched, real = rng.choice((1, 1, 5)), rng.choice((2, 3, 12)), between(rng, 0, end), between(rng, 0, end, .7)
    warrant("running-read", watched, periodSeconds=period, minRunSeconds=shortest)
    warrant("results-real", real)
    runs, t = [], rng.uniform(0, 30)
    while t < end:
        long = rng.uniform(.3, 15)
        if inside(watched, t - 5, t + long + 5):
            long = max(long, shortest + .01)
        runs.append((t, t + long))
        t += long + rng.choice((rng.uniform(.5, 5), rng.uniform(10, 90)))
    signals, t, session, number = [], 0, 0, 1
    while t < end:
        running = any(a <= t <= b for a, b in runs)
        good = rng.random() > .02
        if rng.random() > .02:
            signals.append({"tool": "T1", "running": str(int(running if good else rng.random() < .5)), "readAt": clock("signals", t), "readNumber": number, "session": f"s{session}", "quality": "good" if good else "bad"})
        number += 1
        t += rng.uniform(.8, .999) * period if inside(watched, t, t + period) else rng.uniform(.5, 30)
        if rng.random() < .01:
            session, number, t = session + 1, 1, t + rng.uniform(.5, 20)
    worked = [(a + .1, [u for u, x, y in stays if x <= a + .1 <= y]) for a, b in runs]
    worked = [w for w in worked if w[1]]
    tightenings = [{"tool": "T1", "startedAt": clock("tightenings", t)} for t, _ in worked if rng.random() < .8]
    for _ in range(rng.choice((0, 0, 2))):
        t = rng.uniform(0, end)
        if not inside(real, t - 12, t + 12):
            tightenings.append({"tool": "T1", "startedAt": ms(t)})

    coarse = {t: rng.choice((1, 1, 1000)) for t in ("visits", "tightenings", "signals")}  # files without fractions of a second
    for of, rows, k in (("visits", visits, "scannedAt"), ("tightenings", tightenings, "startedAt"), ("signals", signals, "readAt")):
        up = rng.choice((0, coarse[of] - 1))
        for r in rows:
            r[k] = (r[k] + up) // coarse[of] * coarse[of]
    good, failed = sorted((rng.uniform(0, end), rng.uniform(0, end)))
    if rng.random() < .6:
        failed = min(end, good + rng.uniform(.5, 100))
    touched = {u for u, x, y in stays for a, b in runs if max(x, a, good) <= min(y, b, failed)}
    hit = {u for t, of in worked if good < t < failed for u in of}
    records = {"tables": {
        "equipment": [{"station": "S1", "tool": "T1"}], "visits": visits, "signals": signals, "tightenings": tightenings,
        "scanTotals": [{"station": "S1", "first": first, "last": first + len(happened) - 1}] if rng.random() < .9 else [],
        "incidents": [{"incidentId": "I", "kind": "tool-check", "tool": "T1", "suspectFrom": clock("incidents", good), "suspectTo": clock("incidents", failed), "revision": 1}],
        "scope": [{"incidentId": "I", "unit": u} for u in sorted({u for u, _, _ in stays}) if rng.random() < .5]}, "claims": claims, "resolution": coarse}
    known = {r["unit"] for r in visits} | {r["unit"] for r in records["tables"]["scope"]}
    if not visits:
        return world(rng, add, full)
    return (add(rng, locals()) or world(rng, add, full)) if add else (records, touched, hit, known)
