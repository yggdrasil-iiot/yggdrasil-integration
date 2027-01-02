"""Holds checkwork.py against small plants whose truth is known.

  python scripts/lib/checkwork_test.py [first seed] [how many]
  python scripts/lib/checkwork_test.py traps                      shifts made by hand, in which a clock misleads
  python scripts/lib/checkwork_test.py controls [how many]        takes each guard away: every one has to cost an affected car

Every plant keeps the guarantees of blind4/SPEC.md and nothing more: clocks jump, readings and scans are lost, work leaves no number, parts are exchanged,
counts are set anew. It is not the plant of the exam and was written without it. No affected car may be released and none accused wrongly, and the records
of such a plant may not be called contradictory."""

import collections
import concurrent.futures
import csv
import datetime
import pathlib
import random
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import checkwork  # noqa: E402

SETS = ("hand", "stamped", "counted", "collected")
HEADS = {
    "equipment": "station,tool,periodMs,signalClock,resultClock", "signals": "tool,value,sourceTime,receivedAt,quality,session,sequence",
    "sessions": "tool,session,event,sourceTime,receivedAt", "tightenings": "tool,session,sequence,startedAt,receivedAt,program,torque,result",
    "occupancy": "eventId,unit,station,step,scannedAt,receivedAt,replaces,scanNumber", "scan-totals": "station,last",
    "checks": "checkId,checkNumber,tool,asset,outcome,startedAt,endedAt,recordedAt,withdrawnAt,observedAt,cycles,cyclesAt,quality,productInstanceUri,serialNumber",
    "breaks": "breakId,tool,asset,happenedFrom,happenedTo,status,reportedAt", "cycles": "tool,cycles,sourceTime,receivedAt,quality,session,sequence",
    "incidents": "incidentId,revision,tool,failedCheck,status,receivedAt", "clock": "clock,status,at", "scope": "incidentId,unit"}
BASE = datetime.datetime(2026, 3, 2, 6, tzinfo=datetime.UTC)


def stamp(t):
    return (BASE + datetime.timedelta(milliseconds=round(t))).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def plant(rng, folder, breach=None):
    """Writes the four sets and returns {(incident, unit): whether it is affected}."""
    end = rng.randint(400, 900) * 1000
    calm = not breach and rng.random() < .6  # little goes wrong but for a hole in the readings: there the counts can tell something
    table, truth, clocks = collections.defaultdict(list), {}, {}
    for c in ("plc-s1", "plc-s2", "tool-s1", "tool-s2", "mes"):
        states = [(-60_000, "synced")]
        if rng.random() < .3:
            a = rng.randint(50_000, end)
            states += [(a, "unsynced"), (a + rng.randint(*rng.choice(((1000, 30_000), (20_000, 150_000)))), "synced")]
            if rng.random() < .4:
                b = states[-1][0] + rng.randint(1000, 90_000)
                states += [(b, "unsynced"), (b + rng.randint(1000, 90_000), "synced")]
        jumps = sorted([(t, s, 1) for t, s in states] + [(rng.randint(0, end), None, 0) for _ in range(rng.randint(0, 6))])
        clocks[c], state = [], "synced"
        for t, s, told in jumps:
            state = s or state
            wide = 1000 if state == "synced" else 30_000
            clocks[c].append((t, rng.choice((-wide, wide, rng.randint(-wide, wide)))))
            if told:
                table["clock"].append((c, state, stamp(t + clocks[c][-1][1])))

    def says(clock, t):
        return stamp(t + [o for a, o in clocks[clock] if a <= t][-1])

    units = [f"V{k:016d}" for k in range(rng.randint(4, 12))]
    route = units + rng.sample(units, 2)
    visits, free = {"S1": [], "S2": []}, {"S1": 2000, "S2": 2000}
    for u in route:
        t = 0
        for s in ("S1", "S2"):
            t = a = max(t, free[s]) + rng.choice((50, rng.randint(50, 20_000)))
            t = a + rng.randint(8000, 60_000)
            free[s] = t + 50
            if t < end:
                visits[s].append((a, t, u))
    lossy = rng.choice((0, .05, .2))
    for s, of in visits.items():
        n = 0
        for a, b, u in of:
            for step, t in (("arrive", a), ("depart", b)):
                n += 1
                if rng.random() < lossy:
                    continue
                row = (f"{s}-{n}", u, s, step, says("mes", t), stamp(t + rng.randint(0, 60_000)), "", n)
                if rng.random() < .05:
                    table["occupancy"].append((f"{s}-{n}w", rng.choice(units), s, step, says("mes", t + rng.randint(-9000, 9000)), stamp(t + 20_000), "", n))
                    row = row[:5] + (stamp(t + rng.choice((1000, 70_000))), f"{s}-{n}w", n)
                    if rng.random() < .3:
                        table["occupancy"].append((f"{s}-{n}v", rng.choice(units), s, step, says("mes", t + 500), stamp(t + 30_000), f"{s}-{n}w", n))
                        row = row[:6] + (f"{s}-{n}v", n)
                table["occupancy"] += [row] * rng.choice((1, 1, 1, 2))
        table["scan-totals"].append((s, n))

    checks = []
    for station, tool in (("S1", "T11"), ("S2", "T21")):
        plc, clock = "plc-" + station.lower(), "tool-" + station.lower()
        table["equipment"].append((station, tool, 1000, plc, clock))
        pause = 70_000 if calm else rng.choice((15_000, 70_000))
        runs, mine, t = [], [], rng.randint(0, 5000)  # [from, to, [(start, car)]] and [start, end, passed]
        while t < end - 70_000:
            t += rng.choice((2000, rng.randint(2000, pause), rng.randint(2000, pause)))
            if rng.random() < .15 and mine[-1:] != [None] or not mine and rng.random() < .5:
                a, long = t, rng.randint(10_000, 60_000)
                r = a + rng.choice((0, rng.randint(0, long - 2000)))
                inside = []
                while r + 2000 <= a + long and len(inside) < 4:
                    z = rng.choice((r + 2000, rng.randint(r + 2000, a + long)))
                    inside.append([r, z, []])
                    r = z + rng.randint(2000, 9000)
                runs += inside
                mine.append([a, a + long, rng.random() < .5])
                t = a + long
                continue
            z = t + rng.choice((2000, rng.randint(2000, 9000)))
            run = [t, z, []]
            here = [v for v in visits[station] if v[0] < z and v[1] > t]
            if here and rng.random() < .7:
                v = rng.choice(here)
                b = max(t, v[0]) + rng.choice((0, rng.randint(0, 1500)))
                while b + 250 <= min(z, v[1]):
                    run[2].append((b, v[2]))
                    b += rng.randint(1500, 4000)
            runs.append(run)
            t = z
        sessions = [0]
        if rng.random() < .4:
            a = rng.randint(60_000, end - 60_000)
            sessions += sorted({a, *(a + rng.randint(3000, 30_000) for _ in range(rng.choice((0, 0, 1, 2))))})
        for k, a in enumerate(sessions):
            table["sessions"].append((tool, "ABCD"[k], "start", says(plc, a), stamp(a + 300)))

        def session(t):
            return sum(a <= t for a in sessions) - 1

        holes = [(a, a + rng.randint(2000, 90_000)) for a in (rng.randint(0, end) for _ in range(rng.choice((0, 1, 1, 3))))]
        pairs = [(x[1], y[0]) for x, y in zip(mine, mine[1:]) if x[2] and not y[2] and y[0] - x[1] > 12_000]
        if not breach and pairs and rng.random() < .7:  # what the counts are for: nobody read the tool for a while between a good check and a failed one
            a, b = rng.choice(pairs)
            a = rng.randint(a + 2000, b - 8000)
            holes = [(a, rng.randint(a + 5000, b))]
        if breach == "unlucky":  # the exchange hides just as many runs as nobody read
            pairs = [(x[1], y[0]) for x, y in zip(mine, mine[1:]) if x[2] and not y[2]]
            run = rng.choice([x for x in runs if x[2] and any(a + 4000 < x[0] and x[1] < b - 4000 for a, b in pairs)] or runs)
            holes = [(run[0] - 2500, run[1] + 2500)]
        # what counts: [(from when, uri, serial, count at that time)]
        named = calm or rng.random() < .9
        parts, asset = [(-1, f"urn:{tool}:0", "S-0", rng.randint(0, 50))], f"NR-{tool}"

        def count(t, upto=None):
            since, _, _, base = [p for p in parts if p[0] <= t][-1]
            return base + sum(since < a <= t for a, _, _ in runs)

        for t in [holes[0][1] + 500] if breach == "unlucky" else sorted(rng.randint(1, end) for _ in range(0 if calm and rng.random() < .8 else rng.choice((0, 0, 1, 2)))):
            had = count(t)
            new = max(0, had - 1 if breach == "unlucky" else had + rng.randint(-8, 8))
            if breach == "reset" or rng.random() < .5:
                parts.append((t, parts[-1][1], parts[-1][2], new))
                if breach != "reset":
                    key = f"B-{tool}-{t}"
                    table["breaks"].append((key, tool, asset, stamp(t - rng.choice((0, rng.randint(0, 30_000)))), stamp(t + rng.choice((0, rng.randint(0, 30_000)))), "reported", stamp(t + 60_000)))
            else:
                parts.append((t, f"urn:{tool}:{len(parts)}", rng.choice(("S-0", f"S-{len(parts)}")), new))
        if rng.random() < .2:
            t = rng.randint(0, end)
            table["breaks"] += [(f"W-{tool}", tool, asset, stamp(t), stamp(t + 9000), x, stamp(t + 9000 + 5000 * k)) for k, x in enumerate(("reported", "withdrawn"))]

        poor, phase = 0 if calm or breach == "unlucky" else rng.choice((0, .02, .2)), rng.randint(0, 999)
        for k, a in enumerate(sessions):
            stop, n, t = (sessions + [end])[k + 1], 0, a + phase
            while t < stop:
                n += 1
                got = stamp(t + rng.choice((0, rng.randint(0, 5000))))
                for what, value in (("signals", int(any(x <= t < y for x, y, _ in runs))), ("cycles", count(t))):  # no count without its reading
                    if any(x <= t < y for x, y in holes) or rng.random() < poor:
                        break
                    else:
                        good = rng.random() >= poor / 2
                        table[what].append((tool, value if good else 7, says(plc, t), got, "good" if good else "bad", "ABCD"[k], n))
                t += 1000
        last = collections.Counter()
        for _, _, work in runs:
            for b, u in work:
                if rng.random() < .25 or breach == "unlucky" and holes[0][0] < b < holes[0][1]:
                    continue  # no number, no result
                last[session(b)] += 1
                if rng.random() < .9:
                    table["tightenings"] += [(tool, "ABCD"[session(b)], last[session(b)], says(clock, b), stamp(b + rng.randint(0, 90_000)), "TP-10", 42, "OK")] * rng.choice((1, 1, 2))

        def by_hand(t):
            return stamp(t + rng.choice((-30_000, 30_000, rng.randint(-30_000, 30_000))))

        for k, (a, b, passed) in enumerate(mine):
            least, most = mine[k - 1][1] if k else 0, mine[k + 1][0] if k + 1 < len(mine) else end
            at = rng.choice((a - 1, rng.randint(min(a - 1, max(least, a - 40_000)), a - 1))) if passed else rng.choice((b, rng.randint(b, max(b, min(most, b + 40_000)))))
            if breach == "order" and rng.random() < .5:
                at = rng.randint(b, max(b, min(most, b + 90_000))) if passed else rng.randint(max(least, a - 90_000), a)
            of = at if rng.random() < .8 else rng.randint(max(0, at - 30_000), at)
            alike = [x for x in range(max(0, at - 2000), at) if says(plc, x) == says(plc, at)]
            of = rng.choice(alike) if alike and rng.random() < .5 else of
            part = [p for p in parts if p[0] <= at][-1]
            there, good = calm or rng.random() < .9, calm or rng.random() < .9
            row = [f"C-{tool}-{k}", 0, tool, asset, "passed" if passed else "failed", by_hand(a), by_hand(b), stamp(max(b, at) + rng.randint(0, 40_000)), "",
                   says(plc, at) if there else "", (count(of) if good else 3) if there else "", says(plc, of) if there else "", ("good" if good else "bad") if there else "",
                   part[1] if there and named else "", part[2] if there else ""]
            if rng.random() < .05:
                row[rng.choice((9, 11))] = ""
            if rng.random() < .07:
                row[8], row[5], row[10] = stamp(b + 90_000), stamp(rng.randint(0, end)), 9999
            checks.append((a, row, (a, b)))
        for k, (a, b, passed) in enumerate(mine):
            row = next(r for _, r, _ in checks if r[0] == f"C-{tool}-{k}")
            if passed or row[8]:
                continue
            before = next((w for _, r, w in reversed([c for c in checks if c[1][2] == tool and c[0] < a]) if r[4] == "passed" and not r[8]), (-1, 0))
            key = f"I-{tool}-{k}"
            revisions = [(1, f"C-{tool}-0"), (2, row[0])] if rng.random() < .2 else [(1, row[0])]
            table["incidents"] += [(key, n, tool, c, "closed", stamp(b + 80_000 - 9000 * n)) for n, c in revisions]
            hit = {u for _, _, work in runs for t, u in work if before[0] <= t <= b}
            for u in [*units, "NEVER-SEEN"]:
                table["scope"].append((key, u))
                truth[key, u] = u in hit
    for n, (_, row, _) in enumerate(sorted(checks, key=lambda c: c[0])):
        row[1] = n + 1
        table["checks"].append(row)
    write(folder, table)
    return truth


def write(folder, table):
    for name in SETS:
        (folder / name).mkdir()
        for file, head in HEADS.items():
            if file == "cycles" and name != "collected" or file == "breaks" and name == "hand":
                continue
            of = table[file]
            if file == "checks":
                blank = {"hand": range(9, 15), "stamped": (10, 11, 12)}.get(name, ())
                of = [["" if k in blank else v for k, v in enumerate(r)] for r in of]
            with open(folder / name / f"{file}.csv", "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerow(head.split(","))
                w.writerows(of)


def trap(folder, which, worked=True):
    """A shift made by hand, in seconds. Car U is worked on at 151 (in the trap of the clock at 204), and no number, result or reading tells of it. Whoever
    believes the clock more than it says releases the car by the count, or by its scans. worked=False: no work, no trap, and the count clears the car."""
    table, which = collections.defaultdict(list), which if worked else ""
    wrong = {"stamp": [(0, 1), (79.5, -1)], "sessions": [(0, 0), (105, 17), (121, -20), (131, 0)], "late": [(0, 0), (200, 30), (230, 10), (245, 0)]}.get(which, [(0, 0)])

    def says(t):
        return stamp(1000 * (t + [e for since, e in wrong if since <= max(t, 0)][-1]))

    def put(file, *row):
        table[file].append(row)

    put("equipment", "S1", "T11", 1000, "plc-s1", "tool-s1")
    told = {"sessions": ((-90, "synced"), (105, "unsynced"), (170, "synced")), "late": ((-90, "synced"), (200, "unsynced"), (245, "synced"))}.get(which, ((-90, "synced"),))
    for at, status in told:
        put("clock", "plc-s1", status, stamp(1000 * at))
    put("clock", "tool-s1", "synced", stamp(-90_000))
    for at, status in ((100, "synced"), (80, "unsynced")) if which == "clock" else ((-90, "synced"),):  # of the first two the second came last
        put("clock", "mes", status, stamp(1000 * at))
    visits = (("A", 20, 95, 0), ("U", 200, 210, -30)) if which == "clock" else (("A", 20, 95, 0), ("U", 140, 180, 0))
    for n, (car, a, b, off) in enumerate(visits):
        for k, (step, t) in enumerate((("arrive", a), ("depart", b))):
            put("occupancy", f"e{2 * n + k}", car, "S1", step, stamp(1000 * (t + off)), stamp(1000 * (t + 1)), "", 2 * n + k + 1)
    put("scan-totals", "S1", 4)
    runs = [(8, 11), (104, 107), (224, 227)] + ([(203, 206) if which == "clock" else (150, 154)] if worked else []) + ([(119, 125)] if which == "sessions" else [])
    starts = [0, 113, 122, 132] if which == "sessions" else [0]
    for k, a in enumerate(starts):
        put("sessions", "T11", "ABCD"[k], "start", says(a), stamp(1000 * a + 300))
        for n, t in enumerate(range(a, (starts + [300])[k + 1])):
            if not 135 <= t <= 185:
                put("signals", "T11", int(any(x <= t < y for x, y in runs)), says(t), stamp(1000 * t + 250), "good", "ABCD"[k], n + 1)

    def count(t):
        return 1000 + sum(a <= t for a, _ in runs) - (1 if which == "stamp" and t >= 80 else 0)

    before = ("urn:0", "S-0") if which == "stamp" else ("urn:1", "S-1")
    for n, (outcome, a, b, read, of, part) in enumerate((("passed", 5, 15, 2, 2, before), ("passed", 100, 112, *{"stamp": (81, 79), "sessions": (30, 30)}.get(which, (95, 95)), ("urn:1", "S-1")),
                                                         ("failed", 220, 232, *((240, 220) if which == "late" else (250, 250)), ("urn:1", "S-1")))):
        put("checks", f"C{n}", n + 1, "T11", "NR-1", outcome, stamp(1000 * a), stamp(1000 * b), stamp(290_000), "", says(read), count(of), says(of), "good", *part)
    put("incidents", "I", 1, "T11", "C2", "closed", stamp(290_000))
    put("scope", "I", "U")
    write(folder, table)


def moved(folder):
    """The scans of U at S1 are lost, and those of A there turn out to be scans of U at S2."""
    trap(folder, "none")
    for name in SETS:
        path = folder / name / "occupancy.csv"
        rows = [("a1", "A", "S1", "arrive", 140, 285, "", 1), ("c1", "U", "S2", "arrive", 250, 281, "a1", 1),
                ("a2", "A", "S1", "depart", 180, 285, "", 2), ("c2", "U", "S2", "depart", 280, 281, "a2", 2)]
        text = [HEADS["occupancy"]] + [",".join(map(str, (*r[:4], stamp(1000 * r[4]), stamp(1000 * r[5]), *r[6:]))) for r in rows]
        path.write_text("\n".join(text) + "\n", encoding="utf-8", newline="\n")
        (folder / name / "scan-totals.csv").write_text("station,last\nS1,2\nS2,2\n", encoding="utf-8", newline="\n")


def traps():
    bad = 0
    with tempfile.TemporaryDirectory() as d:
        moved(pathlib.Path(d))
        said = {name: checkwork.Shift(pathlib.Path(d) / name).answers("I")["U"][0] for name in SETS}
        bad += set(said.values()) != {"unknown"}
        print(f"{'FAIL' if bad else 'PASS'}  trap moved: {said}")
    for which in ("stamp", "clock", "sessions", "late", "none"):
        with tempfile.TemporaryDirectory() as d:
            trap(pathlib.Path(d), which, which != "none")
            said = {name: checkwork.Shift(pathlib.Path(d) / name).answers("I")["U"] for name in SETS}
            good = all(a == ("not-affected" if which == "none" and name in ("counted", "collected") else "unknown") for name, (a, _) in said.items())
            bad += not good
            print(f"{'PASS' if good else 'FAIL'}  trap {which}: " + ", ".join(f"{name} {a}" for name, (a, _) in said.items()))
    return bad


def held(seed):
    """What the tool says of one plant: {(set, what it is and what was said): how often}, what is wrong, and how many cars only the count clears."""
    told, bad, clear = collections.Counter(), [], {}
    with tempfile.TemporaryDirectory() as d:
        truth = plant(random.Random(seed), pathlib.Path(d))
        for name in SETS:
            shift = checkwork.Shift(pathlib.Path(d) / name)
            clear[name] = set()
            for i in shift.incidents:
                for u, (said, why) in shift.answers(i).items():
                    what = "affected" if truth[i, u] else "clear"
                    told[name, f"{what} {said}"] += 1
                    if said == "not-affected":
                        clear[name].add((i, u))
                    if said == ("not-affected" if truth[i, u] else "affected") or "contradict" in why:
                        bad.append(f"seed {seed} {name} {i} {u}: {what}, but {said}: {why}")
    return told, bad, len(clear["counted"] - clear["stamped"])


def main(first=1, many=300):
    with concurrent.futures.ProcessPoolExecutor(4) as pool:
        of = list(pool.map(held, range(first, first + many)))
    told, bad, by_count = sum((t for t, _, _ in of), collections.Counter()), [b for _, x, _ in of for b in x], sum(n for _, _, n in of)
    print("\n".join(bad[:12] + [f"{name} " + ", ".join(f"{what} {n}" for (s, what), n in sorted(told.items()) if s == name) for name in SETS]))
    print(f"{'FAIL' if bad else 'PASS'}  {len(bad)} wrong in {many} plants")
    print(f"      {by_count} cars that only the count clears: checkwork_gaps.py makes more of them")
    return bool(bad)


def unguarded(seed):
    """{guard: how many affected cars are released without it}"""
    lost = collections.Counter()
    for breach, of in {"unlucky": ("component", "breaks"), "order": ("contradictions",)}.items():
        with tempfile.TemporaryDirectory() as d:
            truth = plant(random.Random(seed), pathlib.Path(d), breach)
            freed = {}
            for without in ("", *of):
                shift = checkwork.Shift(pathlib.Path(d) / "counted", (without,))
                freed[without] = {(i, u) for i in shift.incidents for u, (said, _) in shift.answers(i).items() if said == "not-affected" and truth[i, u]}
            for g in of:
                lost[g] += len(freed[g] - freed[""])
    return lost


def controls(many=200):
    with concurrent.futures.ProcessPoolExecutor(4) as pool:
        lost = sum(pool.map(unguarded, range(1, many + 1)), collections.Counter())
    guards = ("component", "breaks", "contradictions")
    for g in guards:
        print(f"{'PASS' if lost[g] else 'FAIL'}  without the guard {g}: {lost[g]} affected cars released")
    return not all(lost[g] for g in guards)


if __name__ == "__main__":
    if sys.argv[1:2] == ["traps"]:
        sys.exit(traps() > 0)
    if sys.argv[1:2] == ["controls"]:
        sys.exit(controls(*map(int, sys.argv[2:])))
    sys.exit(main(*map(int, sys.argv[1:])))
