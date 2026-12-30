"""Small hand-made shifts with answers known by construction.   python -m unittest test_sql

Times are seconds after 06:00. The line runs with a fixed move of 4 s, so every time can be worked out by hand.
"""
import bisect, csv, os, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run

T0 = datetime(2026, 3, 2, 6, tzinfo=timezone.utc)
END = 6 * 3600
BASE = ['line', 'scans', 'scan-totals', 'changes', 'change-totals', 'clock', 'moments', 'windows', 'shifts', 'comparisons']
WORK = BASE + ['work', 'work-totals']
FILES = {'scans': BASE, 'work': WORK, 'context': list(run.COLS)}
S = ['S1', 'S2', 'S3', 'S4', 'S5']
AWAY = 'calendar down meaning mix untracked'            # what scans and work can never check


def iso(s):
    return (T0 + timedelta(milliseconds=round(s * 1000))).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


class World:
    def __init__(self, work=(50, 50, 50, 50, 50), takt=1, slow=lambda s, t: None, down=()):
        self.lost = set()                               # (file, station, number)
        self.clock = [('mes', 'synced', 0), ('plc', 'synced', 0), ('gateway', 'synced', 0)]
        self.off = {}
        self.calendar, self.changes, self.steps = [], [], []
        self.codes = [(1, '1', 'NotAvailable', 0), (1, '2', 'OutOfService', 0), (1, '3', 'NotExecuting', 0), (1, '4', 'Executing', 0)]
        self.moments, self.windows, self.comparisons = {}, {}, {}
        self.model = lambda k: 'AB'[k % 2]
        self.down, buf = down, (0, 0, 3, 0, 2)          # down: (station, from, to)
        self.A, self.F, self.D, X = [[[] for _ in S] for _ in range(4)]
        A, F, D = self.A, self.F, self.D
        self.rel = [k * takt for k in range(420)]
        for k in range(420):
            for s in range(5):
                x = max(D[s - 1][k] if s else self.rel[k], D[s][k - 1] if k else 0)
                X[s].append(x)
                A[s].append(x + 4)
                f = x + 4 + (slow(s, x + 4) or work[s])
                for q, p, e in down:
                    if q == s and p < f and e > x + 4:
                        f += e - max(p, x + 4)
                F[s].append(f)
                c = buf[s + 1] if s < 4 else 0
                ahead = 0 if s == 4 or k - 1 < 0 else D[s + 1][k - 1] if c == 0 else X[s + 1][k - c] if k >= c else 0
                D[s].append(max(f, ahead))

    def at(self, clock, t):
        return iso(t + (self.off[clock](t) if clock in self.off else 0))

    def write(self, root, name='x'):
        rows = {f: [] for f in run.COLS}
        rows['line'] = [(x, i + 1, (0, 0, 3, 0, 2)[i]) for i, x in enumerate(S)]
        for s, x in enumerate(S):
            for file, clock, one, two in (('scans', 'mes', self.A, self.D), ('work', 'plc', self.A, self.F)):
                n = 0
                for k in range(420):
                    for step, t in ((0, one[s][k]), (1, two[s][k])):
                        if t >= END:
                            continue
                        n += 1
                        if (file, x, n) in self.lost:
                            continue
                        rows[file].append((f'U{k}', x, ('arrive', 'depart')[step], self.at(clock, t), n) if file == 'scans' else
                                          (x, f'U{k}', ('start', 'finish')[step], self.at(clock, t), n))
                rows['work-totals' if file == 'work' else 'scan-totals'].append((x, n))
            last, n = None, 0
            cuts = {0} | {t for t in self.A[s] + self.F[s] if t < END} | {t for q, p, e in self.down if q == s for t in (p, e)}
            for t in sorted(cuts):
                k = bisect.bisect_right(self.A[s], t) - 1
                code = '2' if any(q == s and p <= t < e for q, p, e in self.down) else '4' if k >= 0 and self.F[s][k] > t else '3'
                if code != last:
                    last, n = code, n + 1
                    if ('states', x, n) not in self.lost:
                        rows['states'].append((x, code, 'good', self.at('plc', t), n))
            rows['state-totals'].append((x, n))
            applied = [t - 1 for c, st, e, t in self.changes if e != 'registered' and st == x] + [t for st, t in self.steps if st == x]
            rows['settings'] += [(x, 7 + sum(a <= m * 60 + 20 for a in applied), self.at('plc', m * 60 + 20)) for m in range(360)]
        for n, (c, st, e, t) in enumerate(sorted(self.changes, key=lambda r: r[3]), 1):
            if e != 'lost':
                rows['changes'].append((c, st, e, iso(t), n))
        rows['change-totals'] = [(len(self.changes),)]
        rows['codes'] = [(v, c, m, iso(t)) for v, c, m, t in self.codes]
        rows['calendar'] = [(k, iso(p), iso(q)) for k, p, q in self.calendar]
        rows['orders'] = [(f'U{k}', self.model(k), iso(t)) for k, t in enumerate(self.rel) if t < END]
        rows['clock'] = [(c, x, iso(t)) for c, x, t in self.clock]
        rows['moments'] = [(i, x, iso(t)) for i, (x, t) in self.moments.items()]
        rows['windows'] = [(i, iso(p), iso(q)) for i, (p, q) in self.windows.items()]
        rows['shifts'] = [('sh',)]
        rows['comparisons'] = [(i, c) + tuple(iso(t) for t in ts) for i, (c, *ts) in self.comparisons.items()]
        for b, names in FILES.items():
            d = os.path.join(root, b, name)
            os.makedirs(d, exist_ok=True)
            for f in names:
                with open(os.path.join(d, f + '.csv'), 'w', newline='', encoding='utf-8') as h:
                    csv.writer(h, lineterminator='\n').writerows([list(run.COLS[f])] + rows[f])

    def ask(self, query='best.sql'):
        """{bundle: {question: row}}"""
        with tempfile.TemporaryDirectory() as root:
            self.write(root)
            return {b: {r[1]: dict(zip(run.OUT, r)) for r in run.solve((os.path.join(root, b), 'x', os.path.join(HERE, query), 1))} for b in FILES}


class Moments(unittest.TestCase):
    def check(self, w, q, scans, work, context):
        got = w.ask()
        self.assertEqual([got[b][q]['answer'] for b in FILES], [scans, work, context])

    def world(self, **k):
        # S2 is slow: S1 finishes its second car at 108 and is held until S2's first leaves at 138
        w = World(work=(50, 80, 50, 50, 50), **k)
        w.moments = dict(empty=('S5', 20), wait=('S1', 120), work=('S2', 100))
        return w

    def test_plain(self):
        w = self.world()
        self.assertEqual((w.F[0][1], w.D[0][1]), (108, 138))
        self.check(w, 'empty', 'empty', 'empty', 'empty')
        self.check(w, 'wait', 'unknown', 'waiting-out', 'waiting-out')
        self.check(w, 'work', 'unknown', 'unknown', 'working')

    def test_down(self):
        w = self.world(down=[(1, 90, 130)])
        self.check(w, 'work', 'unknown', 'unknown', 'down')

    def test_lost_rows(self):
        w = self.world()
        w.lost = {('work', 'S1', 4)}                    # finish of the second car
        self.check(w, 'wait', 'unknown', 'unknown', 'unknown')
        w.lost = {('scans', 'S1', 4)}                   # its departure: S2's first departure still brackets it
        self.check(w, 'wait', 'unknown', 'waiting-out', 'waiting-out')
        w.lost = {('states', 'S2', n) for n in range(1, 9)}
        self.check(w, 'work', 'unknown', 'unknown', 'unknown')

    def test_loose_clock(self):
        w = self.world()
        w.clock = [('mes', 'unsynced', 0), ('plc', 'unsynced', 0), ('gateway', 'synced', 0)]
        w.off = {'mes': lambda t: -25, 'plc': lambda t: 25}
        self.check(w, 'wait', 'unknown', 'unknown', 'unknown')

    def test_changed_meaning(self):
        w = self.world()
        w.codes += [(2, '4', 'NotExecuting', 95), (2, '3', 'Executing', 95)]
        got = w.ask()['context']['work']['answer']
        self.assertEqual(got, 'working')                # not out of service either way


class Windows(unittest.TestCase):
    def ask(self, w, n=17):
        w.windows = {f'w{i:02d}': (i * 1200, i * 1200 + 1200) for i in range(1, n)}
        return w.ask()

    def test_one_slow_station(self):
        for s in range(5):
            got = self.ask(World(work=[60 if i == s else 45 for i in range(5)]), 5)
            for b in ('work', 'context'):
                self.assertEqual({got[b][f'w{i:02d}']['answer'] for i in range(1, 5)}, {S[s]}, (b, S[s]))

    def test_no_supply(self):
        got = self.ask(World(takt=90), 5)
        self.assertEqual({got[b]['w02']['answer'] for b in FILES}, {'none'})

    def test_repair_holds_the_line(self):
        w = World(work=(45, 60, 45, 45, 45), down=[(3, 3700, 4500)])
        got = self.ask(w, 5)
        self.assertEqual([got['context'][f'w0{i}']['answer'] for i in (1, 3)], ['S2', 'S4'])

    def test_moved_and_stayed(self):
        w = World(work=(45, 60, 45, 45, 45), slow=lambda s, t: (72 if s == 3 else 45 if s == 1 else None) if t > 10800 else None)
        got = self.ask(w)
        for b in ('work', 'context'):
            r = got[b]['sh']
            self.assertEqual((r['answer'], r['from'], r['to']), ('moved', 'S2', 'S4'))
            self.assertLessEqual(r['after'], iso(10800))
            self.assertGreaterEqual(r['before'], iso(10800))
        r = self.ask(World(work=(45, 60, 45, 45, 45)))['context']['sh']
        self.assertEqual((r['answer'], r['from'], r['after']), ('stayed', '', ''))


class Comparisons(unittest.TestCase):
    P = (3600, 7200, 8400, 12000)

    def world(self, **k):
        w = World(**k)
        w.changes = [('C1', 'S2', 'registered', 3000), ('C1', 'S2', 'applied', 7800)]
        w.comparisons = {'c': ('C1',) + self.P}
        return w

    def check(self, w, context, scans=('unverifiable', AWAY)):
        got = w.ask()
        self.assertEqual((got['context']['c']['answer'], got['context']['c']['codes']), context)
        for b in ('scans', 'work'):
            self.assertEqual((got[b]['c']['answer'], got[b]['c']['codes']), scans)

    def test_comparable(self):
        self.check(self.world(), ('comparable', ''))

    def test_overlap(self):
        w = self.world()
        w.changes += [('C2', 'S4', 'registered', 3100), ('C2', 'S4', 'applied', 10000)]
        self.check(w, ('refused', 'overlap'), ('refused', 'overlap'))
        w.changes[-1] = ('C2', 'S4', 'applied', 14000)
        self.check(w, ('comparable', ''))

    def test_overlap_row_lost(self):
        w = self.world()
        w.changes += [('C2', 'S4', 'registered', 3100), ('C2', 'S4', 'lost', 10000), ('C3', 'S5', 'registered', 11500)]
        self.check(w, ('refused', 'overlap'), ('refused', 'overlap'))      # numbers 4 and 6 pin it
        w.changes.pop()
        self.check(w, ('unverifiable', 'overlap untracked'), ('unverifiable', 'calendar down meaning mix overlap untracked'))

    def test_not_applied(self):
        w = self.world()
        w.changes.pop()
        self.check(w, ('refused', 'not-applied'), ('refused', 'not-applied'))
        w.changes += [('C1', 'S2', 'lost', 7800), ('C9', 'S1', 'registered', 12500)]   # S2 stepped once, in the gap
        self.check(w, ('unverifiable', 'not-applied'), ('unverifiable', 'calendar down meaning mix not-applied untracked'))

    def test_untracked(self):
        w = self.world()
        w.steps = [('S5', 5000)]
        self.check(w, ('refused', 'untracked'))
        w.steps = [('S5', 13000)]
        self.check(w, ('comparable', ''))

    def test_mix(self):
        w = self.world()
        w.model = lambda k: 'A' if k < 125 else 'AB'[k % 2]
        self.check(w, ('refused', 'mix'))

    def test_calendar(self):
        w = self.world()
        w.calendar = [('break', 7400, 7700)]            # between the two intervals
        self.check(w, ('comparable', ''))
        w.calendar = [('break', 9000, 9300)]
        self.check(w, ('refused', 'calendar'))

    def test_down(self):
        w = self.world(down=[(2, 9000, 9200)])
        self.check(w, ('refused', 'down'))
        w = self.world(down=[(2, 9000, 9200), (2, 5000, 5195)])
        self.check(w, ('comparable', ''))

    def test_down_unknown(self):
        w = self.world(down=[(2, 9000, 9200)])
        with tempfile.TemporaryDirectory() as root:     # find the number of the row that says "out of service"
            w.write(root)
            with open(os.path.join(root, 'context', 'x', 'states.csv')) as f:
                n = next(int(r['stateNumber']) for r in csv.DictReader(f) if r['station'] == 'S3' and r['code'] == '2')
        w.lost = {('states', 'S3', i) for i in range(n, n + 2)}
        self.check(w, ('unverifiable', 'down'))

    def test_short(self):
        self.check(self.world(takt=160), ('refused', 'short'), ('refused', 'short'))

    def test_gaps(self):
        w = self.world()
        w.lost = {('scans', 'S4', 200)}
        t = w.D[3][99]
        self.assertTrue(3800 < t < 7000)
        self.check(w, ('refused', 'gaps'), ('refused', 'gaps'))

    def test_meaning(self):
        w = self.world()
        w.codes += [(2, c, m, 5000) for c, m in (('1', 'NotAvailable'), ('2', 'OutOfService'), ('3', 'NotExecuting'), ('4', 'Executing'))]
        self.check(w, ('comparable', ''))               # a new version that says the same
        w.codes[-1] = (2, '4', 'NotExecuting', 5000)
        self.check(w, ('refused', 'meaning'))


class Command(unittest.TestCase):
    def test_every_question_once(self):
        w = World(work=(50, 80, 50, 50, 50))
        w.moments, w.windows = {'m': ('S1', 120)}, {'w': (1200, 2400)}
        w.changes = [('C1', 'S2', 'registered', 3000)]
        w.comparisons = {'c': ('C1', 3600, 7200, 8400, 12000)}
        with tempfile.TemporaryDirectory() as root:
            w.write(root, 'a')
            w.write(root, 'b')
            for q in ('best.sql', 'plain.sql'):
                for b in FILES:
                    out = os.path.join(root, 'out.csv')
                    subprocess.run([sys.executable, os.path.join(HERE, 'run.py'), os.path.join(root, b), out, '--query', q, '--jobs', '2'],
                                   check=True, stderr=subprocess.DEVNULL)
                    with open(out, encoding='utf-8') as f:
                        rows = list(csv.reader(f))
                    self.assertEqual(rows[0], run.OUT)
                    self.assertEqual(sorted((r[0], r[1]) for r in rows[1:]), [(s, x) for s in 'ab' for x in ('c', 'm', 'sh', 'w')])

    def test_plain(self):
        w = World(work=(50, 80, 50, 50, 50))
        w.moments, w.windows = {'m': ('S1', 120), 'e': ('S5', 20)}, {'w': (1200, 2400)}
        got = w.ask('plain.sql')
        self.assertEqual([got[b]['m']['answer'] for b in FILES], ['working', 'waiting-out', 'waiting-out'])
        self.assertEqual([got[b]['w']['answer'] for b in FILES], ['S1'] * 3)
        self.assertEqual(got['scans']['e']['answer'], 'empty')


if __name__ == '__main__':
    unittest.main()
