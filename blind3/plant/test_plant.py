"""python -m unittest test_plant   (about a minute with 4 processes)"""
import csv
import os
import random
import subprocess
import sys
import tempfile
import unittest
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import plant
from physics import (END, MIN, NAMES, SEC, WINDOW, World, gains, shift_truth, stopped,
                     window_truth)
from plan import Plan, breached_deck, deck
from possible import Evidence, Twins
from records import BUNDLES, FILES, Shift
from score import FIELDS, expected, score

COUNT = 200
SEED = "test-1"
SAMPLE = 8


def rows(path):
    with path.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def when(text):
    return datetime.fromisoformat(text).timestamp()*1000


def day(work, cars=460, stops=(), downs=None, rates=None, release=None, move=4000):
    """A hand-made world. work: seconds per station."""
    return World(list(stops), release or [n+1 for n in range(cars)],
                 [[int(x*SEC)]*cars for x in work], [[move]*cars for _ in range(5)],
                 rates or [[(0, 1.0)]]*5, downs or [[]]*5).run()


class Physics(unittest.TestCase):
    def check_line(self, w):
        for k in range(5):
            a, f, d = w.arrive[k], w.done[k], w.leave[k]
            for n in range(len(a)):
                self.assertTrue(a[n] < f[n] <= d[n])
                if n:
                    self.assertGreaterEqual(a[n]-d[n-1], 2000)     # one car, no overtaking
                if k:
                    self.assertGreaterEqual(a[n], w.leave[k-1][n]+2000)
        for k in (0, 2):      # directly attached: leave when the next one is free
            for n in range(1, len(w.release)):
                self.assertEqual(w.leave[k][n], max(w.done[k][n], w.leave[k+1][n-1]))
        for k, seats in ((1, 3), (3, 2)):
            gone = [max(w.leave[k][n], w.leave[k+1][n-1] if n else 0) for n in range(len(w.release))]
            for n, t in enumerate(w.leave[k]):
                waiting = sum(x > t for x in gone[:n])
                self.assertLess(waiting, seats)
                if t > w.done[k][n]:    # it waited, so the buffer was full
                    self.assertEqual(sum(x >= t for x in gone[:n]), seats)
        self.assertEqual(w.done[4], w.leave[4])

    def test_random_days(self):
        for card in deck("physics", 3):
            self.check_line(Plan("physics", card).world)

    def test_stop_and_failure(self):
        plain = day([40, 40, 50, 40, 40])
        stop = day([40, 40, 50, 40, 40], stops=[(60*MIN, 70*MIN)])
        for k in range(5):
            for p, q in zip(plain.leave[k], stop.leave[k]):
                self.assertEqual(stop.real(q), p if p < 60*MIN else p+10*MIN)
        downs = [[], [], [(60*MIN, 5*MIN, "fault")], [], []]
        w = day([40, 40, 50, 40, 40], downs=downs)
        self.check_line(w)
        self.assertEqual(w.answer(2, 62*MIN), "down")
        n = bisect_right(w.arrive[2], 60*MIN)-1
        self.assertEqual(w.done[2][n]-w.arrive[2][n], 50*SEC+5*MIN)
        # Repair halts in a planned stop too.
        w = day([40, 40, 50, 40, 40], downs=downs, stops=[(62*MIN, 70*MIN)])
        self.assertEqual(w.down_real(2), [(60*MIN, 73*MIN)])


class Truth(unittest.TestCase):
    def test_one_slow_station(self):
        for k in range(5):
            work = [40]*5
            work[k] = 52
            w = day(work)
            for start in (60*MIN, 200*MIN):
                self.assertEqual(window_truth(w, start)[0], {5: NAMES[k], 15: NAMES[k], 30: NAMES[k]})
        # 20 minutes of 56 s cycles, 2.6 s saved in each: later cars gain the sum.
        w = day([40, 40, 40, 40, 52])
        gain = gains(w, 60*MIN, 80*MIN, 4, .95)[1]/1000
        self.assertTrue(1400 < gain < 1650, gain)

    def test_order_shortage(self):
        w = day([40, 40, 52, 40, 40], release=[1+n*80*SEC for n in range(460)])
        self.assertEqual(window_truth(w, 100*MIN)[0][15], "none")

    def test_failure_through_a_window(self):
        downs = [[], [], [], [], [(95*MIN, 30*MIN, "fault")]]
        w = day([40, 52, 40, 40, 40], downs=downs)
        self.assertEqual(window_truth(w, 60*MIN)[0][15], "S2")
        self.assertEqual(window_truth(w, 100*MIN)[0][15], "S5")

    def test_equal_stations(self):
        self.assertEqual(window_truth(day([40, 40, 50, 40, 40]), 100*MIN)[0][15], "S3")
        rng = random.Random("equal")
        w = day([40]*5)
        w.work = [[int(rng.gauss(50 if k in (2, 3) else 36, 5)*SEC) for _ in range(460)] for k in range(5)]
        w.run()
        found = Counter(window_truth(w, i*WINDOW)[0][15] for i in range(1, 17))
        self.assertGreater(found["shared"], 8)

    def test_shifts(self):
        def told(text):
            return shift_truth([(i*WINDOW, {"-": None, "=": "shared", "0": "none"}.get(c, "S"+c))
                                for i, c in enumerate(text, 1)])
        self.assertEqual(told("1111-=112222=222"), {"truth": "moved", "from": "S1", "to": "S2",
                                                   "after": 8*WINDOW, "before": 10*WINDOW})
        self.assertEqual(told("1111221111111111")["truth"], "stayed")
        self.assertEqual(told("1-=11=111111---1")["truth"], "stayed")
        self.assertIsNone(told("1111222211111111"))
        self.assertIsNone(told("1212121212121212"))
        self.assertIsNone(told("1110000000000111"))


class Exam(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)/"exam"
        cls.cards = deck(SEED, COUNT)
        plant.build(SEED, cls.cards, cls.root, 4)
        cls.truth = rows(cls.root/"sealed"/"truth.csv")
        cls.jobs = plant.schedule(SEED, cls.cards, cls.root)
        cls.shifts = []
        for seed, index, card, ident, start, _ in cls.jobs:
            if len(cls.shifts) < SAMPLE:
                cls.shifts.append(Shift(Plan(seed, card), seed, index, ident, start))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def folder(self, s, bundle="context"):
        return self.root/"public"/bundle/s.id

    def clocks(self, s):
        """Real error of each stamp against what clock.csv promises."""
        loose, zero = defaultdict(list), s.epoch.start.timestamp()*1000
        for r in rows(self.folder(s)/"clock.csv"):
            t = when(r["at"])-zero
            if r["status"] == "unsynced":
                loose[r["clock"]].append([t, 10**12])
            elif loose[r["clock"]]:
                loose[r["clock"]][-1][1] = t
        def check(clock, text, real):
            t = when(text)-zero
            most = 30*SEC if any(a <= t < b for a, b in loose[clock]) else SEC
            self.assertLessEqual(abs(t-real), most, (s.id, clock, text))
            return t
        return check, loose, zero

    def test_files(self):
        for s in self.shifts:
            want = {}
            for g in BUNDLES:
                want.update(FILES[g])
                found = {p.stem: p.read_bytes() for p in self.folder(s, g).iterdir()}
                self.assertEqual(found.keys(), want.keys())
                for name, data in found.items():
                    self.assertTrue(data.startswith(want[name].encode()+b"\n") and b"\r" not in data)
                    self.assertEqual(data, (self.folder(s)/(name+".csv")).read_bytes())

    def test_scans_and_work(self):
        for s in self.shifts:
            check, _, _ = self.clocks(s)
            w = s.world
            for table, clock, step, number, end in (
                    ("scans", "mes", ("arrive", "depart"), "scanNumber", w.leave),
                    ("work", "plc", ("start", "finish"), "workNumber", w.done)):
                at = {"scans": "scannedAt", "work": "at"}[table]
                name = {"scans": "scan-totals", "work": "work-totals"}[table]
                last = {r["station"]: int(r["last"]) for r in rows(self.folder(s)/(name+".csv"))}
                for k, x in enumerate(NAMES):
                    self.assertEqual(last[x], sum(w.real(t) < END for t in w.arrive[k]+end[k]))
                seen = set()
                for r in rows(self.folder(s)/(table+".csv")):
                    k, n = NAMES.index(r["station"]), int(r[number])-1
                    self.assertNotIn((k, n), seen)
                    seen.add((k, n))
                    self.assertEqual(r["unit"], s.units[n//2])
                    self.assertEqual(r["step"], step[n % 2])
                    check(clock, r[at], w.real((end if n % 2 else w.arrive)[k][n//2]))
                self.assertLess(len(seen), sum(last.values()))

    def test_states(self):
        for s in self.shifts:
            check, _, zero = self.clocks(s)
            w = s.world
            versions = defaultdict(dict)
            for r in rows(self.folder(s)/"codes.csv"):
                versions[when(r["from"])-zero][r["code"]] = r["state"]
            last = {r["station"]: int(r["last"]) for r in rows(self.folder(s)/"state-totals.csv")}
            table = defaultdict(dict)
            for r in rows(self.folder(s)/"states.csv"):
                table[r["station"]][int(r["stateNumber"])] = r
            for k, name in enumerate(NAMES):
                self.assertEqual(last[name], len(s.codes[k]))
                downs = w.down_real(k)
                for n, r in table[name].items():
                    a = s.codes[k][n-1][0]
                    b = s.codes[k][n][0] if n < last[name] else END
                    check("plc", r["at"], a)
                    if r["quality"] == "bad":
                        continue
                    state = versions[max(t for t in versions if t <= a)][r["code"]]
                    self.assertEqual(state, versions[max(t for t in versions if t < b)][r["code"]])
                    for t in {a, (a+b)//2, b-1}:
                        self.assertEqual(state == "OutOfService", any(x <= t < y for x, y in downs))
                        stop = any(x <= t < y for x, y in w.stops)
                        if state == "Executing":
                            self.assertEqual((w.answer(k, t), stop), ("working", False))
                        if state == "NotAvailable":
                            self.assertTrue(stop)

    def test_calendar_and_orders(self):
        for s in self.shifts:
            check, _, zero = self.clocks(s)
            self.assertEqual([(when(r["from"])-zero, when(r["to"])-zero)
                              for r in rows(self.folder(s)/"calendar.csv")], s.world.stops)
            orders = rows(self.folder(s)/"orders.csv")
            for n, r in enumerate(orders):
                self.assertEqual((r["unit"], r["model"]), (s.units[n], s.plan.models[n]))
                check("mes", r["releasedAt"], s.world.real(s.world.release[n]))
            self.assertGreaterEqual(s.world.real(s.world.release[len(orders)]), END)

    def test_changes_and_settings(self):
        for s in self.shifts:
            check, _, zero = self.clocks(s)
            real = {c["id"]: c for c in s.plan.changes}
            table = {int(r["changeNumber"]): r for r in rows(self.folder(s)/"changes.csv")}
            last = int(rows(self.folder(s)/"change-totals.csv")[0]["last"])
            shown = Counter(r["event"] for r in table.values())
            applied = [c for c in real.values() if c["applied"]]
            self.assertEqual(shown["registered"], len(real))
            self.assertEqual(last, len(real)+len(applied))
            self.assertEqual(last-len(table), sum(not c["shown"] for c in applied))
            for r in table.values():
                c = real[r["changeId"]]
                if r["event"] == "registered":
                    check("gateway", r["at"], c["registered"])
                else:
                    late = when(r["at"])-zero-c["applied"]
                    self.assertTrue(-30*SEC <= late <= 33*SEC)
                    self.assertTrue(0 <= next(t for t, i, e, _ in s.plan.log if (i, e) == (
                        r["changeId"], "applied"))-c["applied"] < 3*SEC)
            for k, name in enumerate(NAMES):
                steps = sorted([c["applied"] for c in applied if c["station"] == k]
                               + [a["at"] for a in s.plan.adjust if a["station"] == k])
                reads = [r for r in rows(self.folder(s)/"settings.csv") if r["station"] == name]
                first = int(reads[0]["count"])
                for r in reads:
                    t = when(r["at"])-zero
                    if all(abs(t-x) > 30*SEC for x in steps):
                        self.assertEqual(int(r["count"])-first, bisect_right(steps, t))

    def test_moments(self):
        for s in self.shifts:
            zero = s.epoch.start.timestamp()*1000
            truth = {r["question"]: r for r in self.truth if r["shift"] == s.id}
            asked = rows(self.folder(s)/"moments.csv")
            self.assertEqual(len(asked), 20)
            for r in asked:
                k, t = NAMES.index(r["station"]), round(when(r["at"])-zero)
                self.assertEqual(truth[r["momentId"]]["truth"], s.world.answer(k, t))
                self.assertFalse(any(a <= t < b for a, b in s.world.stops))
                self.assertGreater(min(abs(t-x) for x in plant.events(s, k)), 5*SEC)

    def test_no_twin_of_a_settled_moment(self):
        for s in self.shifts:
            zero = s.epoch.start.timestamp()*1000
            asked = {r["momentId"]: r for r in rows(self.folder(s)/"moments.csv")}
            mine = [r for r in self.truth if r["shift"] == s.id and r["kind"] == "moment"]
            for g in BUNDLES:
                twins = Twins(s, Evidence(self.folder(s, g), g))
                for r in mine:
                    q = asked[r["question"]]
                    k, t = NAMES.index(q["station"]), round(when(q["at"])-zero)
                    other = twins.differ(k, t)
                    if r["possible_"+g] == "either":
                        self.assertNotEqual(other.answer(k, t), r["truth"])
                    else:
                        self.assertIsNone(other)

    def test_comparisons(self):
        for s in self.shifts:
            w = s.world
            zero = s.epoch.start.timestamp()*1000
            _, loose, _ = self.clocks(s)
            truth = {r["question"]: r for r in self.truth if r["shift"] == s.id}
            scans = defaultdict(set)
            for r in rows(self.folder(s)/"scans.csv"):
                scans[r["station"]].add(int(r["scanNumber"]))
            for r in rows(self.folder(s)/"comparisons.csv"):
                b0, b1, a0, a1 = [round(when(r[h])-zero) for h in
                                  ("beforeFrom", "beforeTo", "afterFrom", "afterTo")]
                self.assertEqual(b1-b0, a1-a0)
                self.assertFalse(any(x < a1 and y > b0 for v in loose.values() for x, y in v))
                sides, why, edges = ((b0, b1), (a0, a1)), set(), []
                for c in s.plan.changes:
                    if c["applied"]:
                        edges.append(c["applied"])
                        if c["id"] != r["changeId"] and b0 <= c["applied"] < a1:
                            why.add("overlap")
                    if c["id"] == r["changeId"] and not (c["applied"] and b1 <= c["applied"] < a0):
                        why.add("not-applied")
                for a in s.plan.adjust:
                    edges.append(a["at"])
                    if b0 <= a["at"] < a1:
                        why.add("untracked")
                cars = [[s.plan.models[n] for n, d in enumerate(w.leave[4]) if x <= w.real(d) < y]
                        for x, y in sides]
                gap = max(abs(cars[0].count(m)/len(cars[0])-cars[1].count(m)/len(cars[1])) for m in "ABC")
                self.assertTrue(gap < .06 or gap > .14)
                self.assertTrue(all(len(c) < 25 or len(c) > 35 for c in cars))
                why |= ({"mix"} if gap > .1 else set()) | ({"short"} if min(map(len, cars)) < 30 else set())
                if any(x < d and y > c for c, d in w.stops for x, y in sides):
                    why.add("calendar")
                for k in range(5):
                    downs = w.down_real(k)
                    edges += [x for d in downs for x in d if x < END]
                    x, y = [sum(max(0, min(y, b)-max(x, a)) for a, b in downs) for x, y in sides]
                    self.assertTrue(abs(x-y) < 20*SEC or abs(x-y) > 120*SEC)
                    if abs(x-y) > 60*SEC:
                        why.add("down")
                    for i, ((t, *_), _) in enumerate(s.scan[k]):
                        if i+1 not in scans[NAMES[k]]:
                            edges += [e[0] for e, _ in s.scan[k][max(0, i-1):i+2]]
                            if any(x <= t < y for x, y in sides):
                                why.add("gaps")
                    for i, x in enumerate(s.codes[k]):
                        if not x[3]:
                            edges += [z[0] for z in s.codes[k][max(0, i-1):i+2]]
                for t, table in s.meaning[1:]:
                    if b0 <= t < a1 and table != s.meaning[0][1]:
                        why.add("meaning")
                self.assertEqual(" ".join(sorted(why)), truth[r["comparisonId"]]["codes"])
                self.assertGreater(min(abs(e-x) for e in edges for x in (b0, b1, a0, a1)), 3*MIN)

    def test_pairs(self):
        twins = defaultdict(list)
        for job in self.jobs:
            if job[2]["twin"]:
                twins[job[2]["key"]].append(job)
        self.assertEqual(len(twins), COUNT//20)
        for two in list(twins.values())[:3]:
            a, b = (Shift(Plan(j[0], j[2]), *j[:2], j[3], j[4]) for j in two)
            self.assertEqual((a.world.arrive, a.world.leave), (b.world.arrive, b.world.leave))
            slow, fault = (a, b) if two[0][2]["twin"] == "slow" else (b, a)
            hit = 0
            zero = fault.epoch.start.timestamp()*1000
            for r in rows(self.folder(fault)/"moments.csv"):
                k, t = NAMES.index(r["station"]), round(when(r["at"])-zero)
                hit += (fault.world.answer(k, t), slow.world.answer(k, t)) == ("down", "working")
            self.assertGreater(hit, 0)

    # The scorer -----------------------------------------------------------
    def answers(self, name, bundle, spoil=lambda t, r: None):
        path = Path(self.temp.name)/(name+".csv")
        with path.open("w", encoding="utf8", newline="") as f:
            out = csv.DictWriter(f, FIELDS, lineterminator="\n")
            out.writeheader()
            for t in self.truth:
                r = dict.fromkeys(FIELDS, "")
                r.update(shift=t["shift"], question=t["question"], answer=t["truth"], reason="test")
                if t["kind"] == "moment":
                    x = t["possible_"+bundle]
                    r["answer"] = x if x in plant.ANSWERS else "unknown"
                if t["kind"] == "shift":
                    r.update({h: t[h] for h in ("from", "to", "after", "before")})
                    if t["truth"] == "moved" and when(t["before"])-when(t["after"]) > 60*MIN:
                        middle = (when(t["before"])+when(t["after"]))/2000
                        r["after"] = r["before"] = datetime.fromtimestamp(middle).astimezone().isoformat()
                if t["kind"] == "comparison":
                    r["answer"], codes = expected(t, bundle)
                    r["codes"] = " ".join(sorted(codes))
                if spoil(t, r) != "drop":
                    out.writerow(r)
        return path

    def plain(self):
        """The station with the longest mean stay, from the scans alone."""
        asked, stays = {}, {}
        for folder in (self.root/"public"/"scans").iterdir():
            came, found = {}, []
            for r in rows(folder/"scans.csv"):
                key = r["unit"], r["station"]
                if r["step"] == "arrive":
                    came[key] = r["scannedAt"]
                elif key in came:
                    found.append((r["station"], r["scannedAt"], when(r["scannedAt"])-when(came[key])))
            for q in rows(folder/"windows.csv"):
                sums = defaultdict(list)
                for s, t, stay in found:
                    if q["from"] <= t < q["to"]:
                        sums[s].append(stay)
                asked[folder.name, q["windowId"]] = max(sums, key=lambda s: sum(sums[s])/len(sums[s]))
        def spoil(t, r):
            if t["kind"] == "window":
                r["answer"] = asked[t["shift"], t["question"]]
        return self.answers("plain", "scans", spoil)

    def test_scorer(self):
        truth, plain = self.root/"sealed"/"truth.csv", self.plain()
        for g in BUNDLES:
            result = score(truth, self.answers("good", g), g, plain)
            self.assertTrue(result["passed"], result["criteria"])
            self.assertTrue(result["valid"], result["validity"])
        print("\n", {k: (v["count"], v["of"]) for k, v in result["validity"].items()})
        done = set()
        def failed(change):
            path = self.answers("spoiled", "context", change)
            return {k for k, v in score(truth, path, "context")["criteria"].items() if v["passed"] is False}
        def once(name, test, **new):
            def change(t, r):
                if test(t) and name not in done:
                    done.add(name)
                    r.update(new)
            return change
        self.assertEqual(failed(once("a", lambda t: t["truth"] == "down" and t["possible_context"] == "down",
                                     answer="working")), {"moment_wrong_certain"})
        self.assertEqual(failed(once("b", lambda t: t["truth"] == "down" and t["possible_context"] == "either",
                                     answer="down")), {"moment_certain_on_either"})
        self.assertEqual(failed(once("c", lambda t: t["kind"] == "comparison" and t["codes"],
                                     answer="comparable", codes="")), {"comparison_guilty_passed"})
        self.assertEqual(failed(once("d", lambda t: t["codes"] == "mix", answer="refused",
                                     codes="down mix")), {"comparison_false_reason"})
        def lazy(t, r):
            r.update(answer="unverifiable" if t["kind"] == "comparison" else "unknown",
                     codes="mix" if t["kind"] == "comparison" else "")
        self.assertEqual(failed(lazy), {"moment_settled_answered", "window_station_right",
                                        "shift_moved_right", "comparison_clear_passed"})
        def bold(t, r):
            if t["kind"] == "window":
                r["answer"] = "S1"
            if t["kind"] == "shift":
                r.update(answer="moved", **{"from": "S1", "to": "S2"}, after="2025-01-01T00:00:00.000Z",
                         before="2025-01-01T00:20:00.000Z")
        self.assertEqual(failed(bold), {"window_station_right", "window_other_station", "window_none_named",
                                        "shift_moved_right", "shift_stayed_as_moved"})
        gone = self.truth[7]["question"]
        lost = self.answers("lost", "context", lambda t, r: "drop" if t["question"] == gone else None)
        self.assertRaises(ValueError, score, truth, lost, "context")
        twice = self.answers("twice", "context")
        text = twice.read_text(encoding="utf8")
        twice.write_text(text+text.splitlines()[1]+"\n", encoding="utf8")
        self.assertRaises(ValueError, score, truth, twice, "context")


class Runs(unittest.TestCase):
    def test_same_seed_same_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            found = []
            for jobs, salt in (("1", "1"), ("3", "2")):
                out = Path(temp)/jobs
                subprocess.run([sys.executable, str(HERE/"plant.py"), "--seed", "same", "--shifts", "3",
                                "--breached", "3", "--out", str(out), "--jobs", jobs], check=True,
                               capture_output=True, env={**os.environ, "PYTHONHASHSEED": salt})
                found.append({p.relative_to(out).as_posix(): p.read_bytes()
                              for p in out.rglob("*") if p.is_file()})
            self.assertEqual(found[0], found[1])
            broken = rows(Path(temp)/"1"/"breached"/"sealed"/"truth.csv")
            self.assertEqual([(r["codes"], r["possible_context"], r["difficulty"]) for r in broken],
                             [("untracked", "", "breach")]*3)

    def test_untraced(self):
        s = Plan("breach", breached_deck("breach", 1)[0])
        self.assertFalse(any(a["counted"] for a in s.adjust))
        self.assertEqual([c["reasons"] for c in s.comps], [["untracked"]])

    def test_left_out(self):
        w = day([40, 40, 50, 40, 40], stops=[(100*MIN, 110*MIN)])
        self.assertEqual([i for i in range(1, 17) if stopped(w, i*WINDOW)], [4, 5])


if __name__ == "__main__":
    unittest.main()
