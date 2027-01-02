"""Holds checkwork.py against small shifts made for what the counts are for: one good check, some cars, one failed check, and holes in the readings between
them. An independent reviewer of the tool designed them; checkwork_test.py makes wilder plants, in which the counts seldom decide anything.

  python scripts/lib/checkwork_gaps.py [first seed] [how many]

No affected car may be released, none accused wrongly, no record called contradictory, and some cars have to be cleared by the count alone."""

import collections
import concurrent.futures
import pathlib
import random
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import checkwork  # noqa: E402
from checkwork_test import SETS, stamp, write  # noqa: E402


def world(seed, folder):
    """Writes one shift, in seconds, and returns {car: whether it is affected}."""
    rng = random.Random(seed)
    runs, bolts, visits, checks = [(45, 48)], [], [], []  # [from, to], [when, whether it has a number], [car, from, to]
    checks.append({"id": "X", "passed": True, "from": 40, "to": 55, "written": (40, 55), "read": 35, "of": 35, "gone": False})

    def check(name, passed, a, gone=False):
        b = a + rng.choice((10, 12, rng.uniform(10, 60)))
        r = a + rng.choice((0, rng.uniform(0, b - a - 2)))
        for _ in range(rng.choice((1, 1, 2, 3))):
            if r + 2 > b:
                break
            runs.append((r, min(b, r + rng.choice((2, rng.uniform(2, 6))))))
            r = runs[-1][1] + rng.uniform(2, 6)
        read = a - rng.choice((.01, rng.uniform(.01, 60))) if passed else b + rng.choice((.01, rng.uniform(.01, 60)))
        checks.append({"id": name, "passed": passed, "from": a, "to": b, "written": (a + rng.uniform(-30, 30), b + rng.uniform(-30, 30)), "read": read,
                       "of": read if rng.random() < .8 else max(1, read - rng.uniform(0, 80)), "gone": gone})
        return b

    def visit(car, a):
        b = a + rng.uniform(20, 70)
        visits.append((car, a, b))
        x = max(a + rng.choice((0, rng.uniform(0, 10))), runs[-1][1] + 2.001)
        for _ in range(rng.choice((0, 1, 1, 1, 2, 3))):
            z = x + rng.choice((2, rng.uniform(2, 7)))
            if z > b - .3:
                break
            kind, y, n = rng.choice(("told", "told", "told", "untold", "partly", "idle")), x + rng.choice((0, rng.uniform(0, 1))), 0
            while kind != "idle" and y + .25 <= z:
                bolts.append((y, kind == "told" or kind == "partly" and n > 0))
                n, y = n + 1, y + rng.uniform(1.5, 3)
            runs.append((x, z))
            x = z + rng.choice((2, rng.uniform(2, 12)))
        return b

    def still(t):
        return max(t, max(z for _, z in runs) + 2.1)

    t = still(visit("Z", 110) + rng.uniform(2.1, 60))
    good = t
    t = check("P", True, t) + rng.choice((2.1, rng.uniform(2.1, 15)))
    cars = [f"U{k}" for k in range(rng.randint(2, 7))]
    between = {rng.randrange(len(cars) + 1): rng.choice(((False, False), (True, True), (False, True)))} if rng.random() < .5 else {}
    for k in range(len(cars) + 1):
        if k in between:
            t = check("N", between[k][0], still(t), between[k][1]) + 2.1
        if k < len(cars):
            t = visit(cars[k], t) + rng.choice((1, rng.uniform(1, 15)))
    bad = check("F", False, still(t))
    runs.sort()
    t = visit("D", check("R", True, bad + rng.uniform(2.1, 12)) + rng.uniform(2.1, 10))
    runs.sort()
    assert all(a[1] - a[0] > 1.999 and b[0] - a[1] > 1.999 for a, b in zip(runs, runs[1:])), "a run or a stop of less than two seconds"
    end = max(t, *(c["read"] for c in checks), runs[-1][1]) + 30
    holes = [(a, a + rng.uniform(5, 90)) for a in (rng.uniform(good - 20, bad + 20) for _ in range(rng.choice((0, 1, 1, 1, 2))))]
    spotty, lost_rows = rng.choice((0, 0, .02)), rng.choice((0, .15))
    sessions = [0] + ([round(rng.uniform(good, bad))] if rng.random() < .2 else [])
    lost_scans = {rng.randint(1, 2 * len(visits)) for _ in range(rng.choice((1, 2)))} if rng.random() < .2 else set()

    # what counts: another component, or the same one set anew, just where a careless reader would not see it
    sets, breaks = [(-1, 0, "urn:x")], []  # (from when, added to the count, component)
    if rng.random() < .4:
        t, by = rng.uniform(good - 60, bad), rng.choice((-3, -2, -1, -1, 1, 2))
        sets.append((t, by, rng.choice(("urn:x", "urn:y"))))
        if sets[-1][2] == "urn:x":
            breaks.append(("B1", "T11", "NR-1", stamp(1000 * (t - rng.choice((0, rng.uniform(0, 30))))), stamp(1000 * (t + rng.choice((0, rng.uniform(0, 30))))), "reported", stamp(1000 * (t + 60))))

    def count(t):
        return 1000 + sum(a <= t for a, _ in runs) + sum(by for since, by, _ in sets if since <= t)

    # clocks: an error of their own for every moment, and for a while up to half a minute
    table, blocks, wide = collections.defaultdict(list), {}, {}
    for clock in ("plc-s1", "tool-s1", "mes"):
        table["clock"].append((clock, "synced", stamp(-90_000)))
        if rng.random() < (.5 if clock == "plc-s1" else .1):
            a = rng.uniform(good - 100, bad)
            wide[clock] = a, a + rng.uniform(5, 200), rng.choice((7, 40, 1000))

    def says(clock, t):
        a, b, block = wide.get(clock, (0, 0, 1))
        if a <= t < b:
            key = clock, t // block
            return stamp(1000 * (t + blocks.setdefault(key, rng.choice((-30, 30, rng.uniform(-30, 30))))))
        return stamp(1000 * (t + blocks.setdefault((clock, "synced", round(1000 * t)), rng.uniform(-1, 1))))

    for clock, (a, b, _) in wide.items():
        table["clock"] += [(clock, "unsynced", says(clock, a - .001)), (clock, "synced", says(clock, rng.choice((b, b - .001))))]
    table["equipment"].append(("S1", "T11", 1000, "plc-s1", "tool-s1"))
    for n, (car, step, t) in enumerate(((car, step, t) for car, a, b in visits for step, t in (("arrive", a), ("depart", b))), 1):
        if n not in lost_scans:
            table["occupancy"].append((f"E{n}", car, "S1", step, says("mes", t), stamp(1000 * (t + 1)), "", n))
    table["scan-totals"].append(("S1", 2 * len(visits)))
    for k, a in enumerate(sessions):
        table["sessions"].append(("T11", "AB"[k], "start", says("plc-s1", a), stamp(1000 * a + 300)))
        t, n, late = a + .5, 0, rng.uniform(.3, 4.5)
        while t < (sessions + [end])[k + 1]:
            n += 1
            if not any(x <= t < y for x, y in holes) and rng.random() >= spotty:
                tail = says("plc-s1", t), stamp(1000 * (t + late)), "good", "AB"[k], n
                table["signals"].append(("T11", int(any(x <= t < y for x, y in runs)), *tail))
                table["cycles"].append(("T11", count(t), *tail))
            t += 1
    last = collections.Counter()
    for t, told in sorted(bolts):
        k = "AB"[sum(a <= t for a in sessions) - 1]
        last[k] += told
        if told and rng.random() >= lost_rows:
            table["tightenings"].append(("T11", k, last[k], says("tool-s1", t), stamp(1000 * (t + 2)), "P1", 42, "OK"))
    for n, c in enumerate(checks, 1):
        part = [p for since, _, p in sets if since <= c["read"]][-1]
        table["checks"].append((c["id"], n, "T11", "NR-1", "passed" if c["passed"] else "failed", *(stamp(1000 * w) for w in c["written"]),
                                stamp(1000 * (max(c["to"], c["read"]) + 80)), stamp(1000 * (c["to"] + 90)) if c["gone"] else "", says("plc-s1", c["read"]),
                                count(c["of"]), says("plc-s1", c["of"]), "good", part, "S-1"))
    table["breaks"] = breaks
    table["incidents"].append(("I", 1, "T11", "F", "closed", stamp(1000 * end)))
    table["scope"] = [("I", car) for car, _, _ in visits if car != "D"]
    write(folder, table)
    hit = {car for t, _ in bolts if good <= t <= bad for car, a, b in visits if a <= t <= b}
    return {car: car in hit for _, car in table["scope"]}


def held(seed):
    told, bad, clear = collections.Counter(), [], collections.defaultdict(set)
    with tempfile.TemporaryDirectory() as d:
        truth = world(seed, pathlib.Path(d))
        for name in SETS:
            for car, (said, why) in checkwork.Shift(pathlib.Path(d) / name).answers("I").items():
                what = "affected" if truth[car] else "clear"
                told[name, f"{what} {said}"] += 1
                if said == "not-affected":
                    clear[name].add(car)
                if said == ("not-affected" if truth[car] else "affected") or "contradict" in why:
                    bad.append(f"seed {seed} {name} {car}: {what}, but {said}: {why}")
    return told, bad, len(clear["counted"] - clear["stamped"])


def main(first=1, many=400):
    with concurrent.futures.ProcessPoolExecutor(4) as pool:
        of = list(pool.map(held, range(first, first + many), chunksize=4))
    told, bad, by_count = sum((t for t, _, _ in of), collections.Counter()), [b for _, x, _ in of for b in x], sum(n for _, _, n in of)
    print("\n".join(bad[:12] + [f"{name} " + ", ".join(f"{what} {n}" for (s, what), n in sorted(told.items()) if s == name) for name in SETS]))
    print(f"{'FAIL' if bad else 'PASS'}  {len(bad)} wrong in {many} shifts")
    print(f"{'PASS' if by_count else 'FAIL'}  {by_count} cars that only the count clears")
    return bool(bad) or not by_count


if __name__ == "__main__":
    sys.exit(main(*map(int, sys.argv[1:])))
