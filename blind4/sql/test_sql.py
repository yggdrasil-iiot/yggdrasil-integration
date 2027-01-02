"""Hand-made shifts with answers written by hand (class Cases), and random small worlds with a hidden truth in which
no answer may contradict what really happened (class Soundness).  Times below are seconds after 06:00:00.

    python -m unittest test_sql            SQL_SEEDS=120 SQL_FIRST=100 SQL_SHAPED=150 for more random worlds
"""
import bisect, csv, os, random, shutil, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone

import duckdb

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run

T0 = datetime(2026, 3, 2, 6, tzinfo=timezone.utc)
BUNDLES = ('hand', 'stamped', 'counted', 'collected')
TOOLS = {'T11': 'S1', 'T12': 'S1', 'T21': 'S2', 'T22': 'S2'}
SIG = {'S1': 'plc-s1', 'S2': 'plc-s2'}
RES = {'S1': 'tool-s1', 'S2': 'tool-s2'}
A, U, N = 'affected', 'unknown', 'not-affected'
READ = ('observedAt', 'cycles', 'cyclesAt', 'quality', 'productInstanceUri', 'serialNumber')


def iso(s):
    return '' if s is None else (T0 + timedelta(milliseconds=round(s * 1000))).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


class World:
    """What really happened, and which rows the records lose."""

    def __init__(self, end=260):
        self.end = end
        self.live = ['T11']                                    # tools that send readings
        self.visits = []                                       # (station, unit, arrive, depart)
        self.runs = {t: [] for t in TOOLS}                     # (a, b, 'car'|'idle'|'rig', unit, [(t, recorded)])
        self.checks = []                                       # dicts, see check()
        self.sets = {t: [(-1e9, 'urn:part:%s:0' % t, 'SN-1', 100)] for t in TOOLS}   # (t, uri, serial, count)
        self.assets = {t: [(-1e9, 'A-' + t)] for t in TOOLS}
        self.sessions = {t: [(-5.0, 's1')] for t in TOOLS}
        self.gaps, self.cgaps = [], []                         # (tool, a, b): signal / collected count rows missing
        self.drop, self.bad, self.cdrop = set(), set(), set()  # (tool, i)
        self.nouri = set()
        self.breaks = []                                       # (id, tool, asset, from, to, withdrawn)
        self.offs = {}                                         # clock -> f(t)
        self.clock = [(c, 'synced', -3600) for c in ('plc-s1', 'plc-s2', 'tool-s1', 'tool-s2', 'mes')]
        self.phase = {t: 0.2 for t in TOOLS}
        self.lag = lambda tool, i: 0.3
        self.lost_rows, self.dup_rows, self.late = set(), set(), {}   # keys (tool, index of the recorded tightening)
        self.lost_scans, self.wrong_scans = set(), {}          # (station, number)
        self.chain, self.fix_lag = set(), (1, 30)              # corrected twice; receive delay of (original, correction)
        self.incidents, self.scope = [], []                    # (id, revision, tool, check dict, status), (id, unit)

    # ---- what happened
    def car(self, tool, a, b, unit, *starts, unrecorded=()):
        self.runs[tool].append((a, b, 'car', unit, [(t, True) for t in starts] + [(t, False) for t in unrecorded]))

    def idle(self, tool, a, b):
        self.runs[tool].append((a, b, 'idle', None, []))

    def check(self, tool, start, end, outcome, rig=None, read=None, **kw):
        for a, b in (rig if rig is not None else [(start + 2, start + 5)]):
            self.runs[tool].append((a, b, 'rig', None, []))
        c = dict(tool=tool, start=start, end=end, outcome=outcome,
                 read=read if read is not None else (start - 1 if outcome == 'passed' else end + 1),
                 cyc_at=None, quality='good', withdrawn=False, ds=0, de=0, rec=5, nocount=False, noread=False, noobs=False)
        c.update(kw)
        c['asset'] = kw.get('asset', self.at(self.assets[tool], start)[1])
        self.checks.append(c)
        return c

    def incident(self, check, units, status='closed', iid=None):
        iid = iid or 'I%d' % (len({i[0] for i in self.incidents}) + 1)
        self.incidents.append((iid, 1 + sum(1 for i in self.incidents if i[0] == iid), check['tool'], check, status))
        self.scope += [(iid, u) for u in units if (iid, u) not in self.scope]
        return iid

    @staticmethod
    def at(lst, t):
        return [x for x in lst if x[0] <= t][-1]

    def off(self, c, t):
        return self.offs[c](t) if c in self.offs else 0.0

    def count(self, tool, t):
        s = self.at(self.sets[tool], t)
        return s[3] + sum(1 for r in self.runs[tool] if s[0] < r[0] <= t)

    def number(self):
        for n, c in enumerate(sorted(self.checks, key=lambda c: c['start']), 1):
            c['num'], c['id'] = n, 'C%d' % n

    def truth(self, f):
        """Units this tool really tightened between the start of the prior pass and the end of the failed check."""
        ok = [c for c in self.checks if not c['withdrawn']]
        ps = [c for c in ok if c['tool'] == f['tool'] and c['asset'] == f['asset'] and c['outcome'] == 'passed' and c['num'] < f['num']]
        p = max(ps, key=lambda c: c['num']) if ps else None
        if p and any(p['num'] < c['num'] < f['num'] and ((c['tool'] == f['tool']) != (c['asset'] == f['asset'])) for c in ok):
            p = None
        lo = p['start'] if p else -1e18
        return {r[3] for r in self.runs[f['tool']] if r[2] == 'car' for t, _ in r[4] if lo <= t <= f['end']}

    def answers(self):
        """{(incident, unit): truth} for the highest revisions."""
        self.number()
        out, last = {}, {}
        for i in self.incidents:
            last[i[0]] = i
        for iid, u in self.scope:
            i = last[iid]
            out[(iid, u)] = A if i[4] == 'closed' and u in self.truth(i[3]) else N
        return out

    # ---- the records
    def write(self, root, shift):
        self.number()
        rows = {}
        rows['equipment'] = [('station', 'tool', 'periodMs', 'signalClock', 'resultClock')] + \
            [(s, t, 1000, SIG[s], RES[s]) for t, s in TOOLS.items()]
        sig = [('tool', 'value', 'sourceTime', 'receivedAt', 'quality', 'session', 'sequence')]
        cyc = [('tool', 'cycles', 'sourceTime', 'receivedAt', 'quality', 'session', 'sequence')]
        ses = [('tool', 'session', 'event', 'sourceTime', 'receivedAt')]
        tig = [('tool', 'session', 'sequence', 'startedAt', 'receivedAt', 'program', 'torque', 'result')]
        for tool in self.live:
            ck = SIG[TOOLS[tool]]
            runs = sorted(self.runs[tool])
            starts = [r[0] for r in runs]
            sets = self.sets[tool]
            ss = self.sessions[tool]
            for n, (st, name) in enumerate(ss):
                ses.append((tool, name, 'start', iso(st + self.off(ck, st)), iso(st + 0.2)))
                if n + 1 < len(ss):
                    e = ss[n + 1][0] - 0.05
                    ses.append((tool, name, 'end', iso(e + self.off(ck, e)), iso(e + 0.2)))
            first = {}
            gaps = [g for g in self.gaps if g[0] == tool]
            cgaps = [g for g in self.cgaps if g[0] == tool]
            for i in range(int(self.end)):
                r = self.phase[tool] + i
                name = self.at(ss, r)[1]
                seq = i - first.setdefault(name, i) + 1
                if any(g[1] <= r <= g[2] for g in gaps):
                    gone, cgone = True, any(g[1] <= r <= g[2] for g in cgaps)
                else:
                    gone, cgone = (tool, i) in self.drop, (tool, i) in self.cdrop
                j = bisect.bisect_right(starts, r) - 1
                val = 1 if j >= 0 and runs[j][1] >= r else 0
                stamp, rcv = iso(r + self.off(ck, r)), iso(r + self.lag(tool, i))
                if not gone:
                    if (tool, i) in self.bad:
                        sig.append((tool, 1 - val, stamp, rcv, 'bad', name, seq))
                    else:
                        sig.append((tool, val, stamp, rcv, 'good', name, seq))
                if not cgone:
                    s = self.at(sets, r)
                    cnt = s[3] + bisect.bisect_right(starts, r) - bisect.bisect_right(starts, s[0])
                    cyc.append((tool, cnt, stamp, rcv, 'good', name, seq))
            ck, n, seqs = RES[TOOLS[tool]], 0, {}
            for t in sorted(t for r in runs for t, rec in r[4] if rec):
                name = self.at(ss, t)[1]
                seqs[name] = seqs.get(name, 0) + 1
                row = (tool, name, seqs[name], iso(t + self.off(ck, t)), iso(t + self.late.get((tool, n), 0.5)), 'TP-10', '42.0', 'OK')
                if (tool, n) not in self.lost_rows:
                    tig += [row] * (2 if (tool, n) in self.dup_rows else 1)
                n += 1
        rows.update(signals=sig, cycles=cyc, sessions=ses, tightenings=tig)
        occ = [('eventId', 'unit', 'station', 'step', 'scannedAt', 'receivedAt', 'replaces', 'scanNumber')]
        tot = [('station', 'last')]
        e = 0
        for st in ('S1', 'S2'):
            ev = sorted([(v[2], 'arrive', v[1]) for v in self.visits if v[0] == st] + [(v[3], 'depart', v[1]) for v in self.visits if v[0] == st])
            for num, (t, step, unit) in enumerate(ev, 1):
                if (st, num) in self.lost_scans:
                    continue
                e += 1
                stamp = iso(t + self.off('mes', t))
                if (st, num) in self.wrong_scans:
                    occ.append(('E%d' % e, self.wrong_scans[(st, num)], st, step, stamp, iso(t + self.fix_lag[0]), '', num))
                    if (st, num) in self.chain:
                        e += 1
                        occ.append(('E%d' % e, 'X-' + unit, st, step, stamp, iso(t + sum(self.fix_lag) / 2), 'E%d' % (e - 1), num))
                    e += 1
                    occ.append(('E%d' % e, unit, st, step, stamp, iso(t + self.fix_lag[1]), 'E%d' % (e - 1), num))
                else:
                    occ.append(('E%d' % e, unit, st, step, stamp, iso(t + 1), '', num))
            tot.append((st, len(ev)))
        rows['occupancy'], rows['scan-totals'] = occ, tot
        chk = [('checkId', 'checkNumber', 'tool', 'asset', 'outcome', 'startedAt', 'endedAt', 'recordedAt', 'withdrawnAt') + READ]
        for c in sorted(self.checks, key=lambda c: c['num']):
            ck = SIG[TOOLS[c['tool']]]
            rt = c['read']
            obs = iso(rt + self.off(ck, rt))
            ca = c['cyc_at']
            s = self.at(self.sets[c['tool']], rt)
            read = [obs, self.count(c['tool'], rt if ca is None else ca), obs if ca is None else iso(ca + self.off(ck, ca)),
                    c['quality'], '' if c['tool'] in self.nouri else s[1], s[2]]
            if c['quality'] == 'bad':
                read[1] = 7
            if c['nocount']:
                read[1] = read[2] = read[3] = ''
            if c['noread']:
                read = [''] * 6
            if c['noobs']:
                read[0] = ''
            chk.append((c['id'], c['num'], c['tool'], c['asset'], c['outcome'], iso(c['start'] + c['ds']), iso(c['end'] + c['de']),
                        iso(c['end'] + c['rec']), iso(c['end'] + 60) if c['withdrawn'] else '') + tuple(read))
        brk = [('breakId', 'tool', 'asset', 'happenedFrom', 'happenedTo', 'status', 'reportedAt')]
        for b in self.breaks:
            brk.append((b[0], b[1], b[2], iso(b[3]), iso(b[4]), 'reported', iso(b[4] + 5)))
            if b[5]:
                brk.append((b[0], b[1], b[2], iso(b[3]), iso(b[4]), 'withdrawn', iso(b[4] + 50)))
        rows['incidents'] = [('incidentId', 'revision', 'tool', 'failedCheck', 'status', 'receivedAt')] + \
            [(i[0], i[1], i[2], i[3]['id'], i[4], iso(i[3]['end'] + 20 + i[1])) for i in self.incidents]
        rows['clock'] = [('clock', 'status', 'at')] + [(c, s, iso(t)) for c, s, t in self.clock]
        rows['scope'] = [('incidentId', 'unit')] + list(self.scope)
        for b in BUNDLES:
            d = os.path.join(root, b, shift)
            os.makedirs(d)
            for name, rr in rows.items():
                if name == 'cycles' and b != 'collected':
                    continue
                dump(os.path.join(d, name + '.csv'), rr)
            if b != 'hand':
                dump(os.path.join(d, 'breaks.csv'), brk)
            blank = {'hand': range(9, 15), 'stamped': (10, 11, 12)}.get(b, ())
            dump(os.path.join(d, 'checks.csv'), [chk[0]] + [tuple('' if i in blank else v for i, v in enumerate(r)) for r in chk[1:]])


def dump(path, rows):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        csv.writer(f, lineterminator='\n').writerows(rows)


def solve(root, shifts, queries=('best.sql',)):
    """For each query {bundle: {(shift, incident, unit): (answer, reason)}}; all shifts in one database, loaded once."""
    con = duckdb.connect(':memory:')
    con.execute('SET threads=2')
    run.create(con)
    for b in BUNDLES:
        for s in shifts:
            run.load(con, os.path.join(root, b, s), b + '/' + s)
    res = []
    for q in queries:
        out = {b: {} for b in BUNDLES}
        for shift, iid, unit, ans, why in run.run_sql(con, os.path.join(HERE, q)):
            b, s = shift.split('/')
            out[b][(s, iid, unit)] = (ans, why)
        res.append(out)
    con.close()
    return res


# ------------------------------------------------------------------ hand-made cases
def late(**kw):
    """T11: a pass check before the records begin, pass check at 100..112 (rig run 104..107), failed check at 220..232
    (rig run 224..227).  C stands in a signal hole 135..185 and is worked there; no result row tells."""
    w = World(end=270, **kw)
    w.visits = [('S1', 'A', 10, 40), ('S1', 'B', 60, 90), ('S1', 'C', 140, 180), ('S1', 'E', 240, 262)]
    w.pre = w.check('T11', -40, -28, 'passed')
    w.car('T11', 15, 19, 'A', 16)
    w.p = w.check('T11', 100, 112, 'passed', rig=[(104, 107)])
    w.gaps.append(('T11', 135, 185))
    w.cgaps.append(('T11', 135, 185))
    w.car('T11', 150, 154, 'C', unrecorded=[151])
    w.f = w.check('T11', 220, 232, 'failed', rig=[(224, 227)])
    return w


def base(**kw):
    """A..E pass S1.  T11: a pass check before the records begin, pass check at 45..60 (read at 44), failed check at 185..200 (read at 201).
    A is worked before the pass, B and D between the checks, E after; C stands in a signal hole 105..145."""
    w = World(**kw)
    w.visits = [('S1', 'A', 10, 40), ('S1', 'B', 70, 100), ('S1', 'C', 110, 140), ('S1', 'D', 150, 180), ('S1', 'E', 210, 240)]
    w.pre = w.check('T11', -40, -28, 'passed')                 # an earlier reading of the same component
    w.car('T11', 15, 19, 'A', 16)
    w.p = w.check('T11', 45, 60, 'passed')
    w.car('T11', 75, 79, 'B', 76)
    w.gaps.append(('T11', 105, 145))
    w.cgaps.append(('T11', 105, 145))
    w.car('T11', 155, 159, 'D', 156)
    w.f = w.check('T11', 185, 200, 'failed')
    w.car('T11', 215, 219, 'E', 216)
    return w


class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix='e46sql')
        cls.worlds = {}
        for name in sorted(n for n in dir(cls) if n.startswith('w_')):
            w = getattr(cls, name)()
            if not w.incidents:
                w.incident(w.f, 'ABCDE')
            w.write(cls.root, name[2:])
            cls.worlds[name[2:]] = w
        cls.plain, cls.best = solve(cls.root, sorted(cls.worlds), ('plain.sql', 'best.sql'))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def expect(self, shift, want, src=None, iid='I1', sound=True):
        """want: {bundle or '*': 'NAUAN'-style string over units A..E}"""
        src = src or self.best
        key = dict(A=A, U=U, N=N)
        truth = self.worlds[shift].answers()
        for b in BUNDLES:
            s = want.get(b, want.get('*'))
            got = ''.join(src[b][(shift, iid, u)][0][0].upper() for u in 'ABCDE')
            self.assertEqual(got, s, '%s/%s: %s' % (b, shift, {u: src[b][(shift, iid, u)] for u in 'ABCDE'}))
            for u, ch in zip('ABCDE', s):
                t = truth[(iid, u)]
                if sound:
                    self.assertFalse(key[ch] == N and t == A or key[ch] == A and t == N, 'the expectation itself is wrong')

    # the count releases the car in the hole; without it the hole can hide a run
    @staticmethod
    def w_plain():
        return base()

    def test_plain(self):
        self.expect('plain', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NANAN', 'collected': 'NANAN'})
        self.expect('plain', {'*': 'NANAN'}, self.plain)

    # an unrecorded tightening in the hole: the count is one too high for the runs seen
    @staticmethod
    def w_gapwork():
        w = base()
        w.car('T11', 120, 124, 'C', unrecorded=[121])
        return w

    def test_gapwork(self):
        self.expect('gapwork', {'*': 'NAUAN'})
        self.expect('gapwork', {'*': 'NANAN'}, self.plain, sound=False)       # plain releases an affected car

    # results go on while the signal is missing: C2 is worked in the hole (recorded), C is not.
    # The count pays for the run the result proves and leaves none for C.
    @staticmethod
    def w_gapresult():
        w = base()
        w.visits[2] = ('S1', 'C', 108, 122)
        w.visits.append(('S1', 'F', 126, 142))
        w.car('T11', 130, 134, 'F', 131)
        w.incident(w.f, 'ABCDEF')
        return w

    def test_gapresult(self):
        self.expect('gapresult', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NANAN', 'collected': 'NANAN'})
        for b in BUNDLES:
            self.assertEqual(self.best[b][('gapresult', 'I1', 'F')][0], A, b)

    # the counting component was changed in the hole (count made to look right): the two counts are not comparable
    @staticmethod
    def w_partswap():
        w = base()
        w.car('T11', 120, 124, 'C', unrecorded=[121])
        w.sets['T11'].append((118, 'urn:part:T11:1', 'SN-1', 101))
        return w

    def test_partswap(self):
        self.expect('partswap', {'*': 'NAUAN'})

    @staticmethod
    def w_noidentity():
        w = base()
        w.nouri.add('T11')
        return w

    def test_noidentity(self):
        self.expect('noidentity', {'*': 'NAUAN'})

    # a reported reset between the checks; a withdrawn report is no reset
    @staticmethod
    def w_break():
        w = base()
        w.car('T11', 120, 124, 'C', unrecorded=[121])
        w.sets['T11'].append((118, 'urn:part:T11:0', 'SN-1', 101))
        w.breaks.append(('B1', 'T11', 'A-T11', 100, 130, False))
        return w

    def test_break(self):
        self.expect('break', {'*': 'NAUAN'})

    @staticmethod
    def w_breakgone():
        w = base()
        w.breaks.append(('B1', 'T11', 'A-T11', 100, 130, True))
        return w

    def test_breakgone(self):
        self.expect('breakgone', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NANAN', 'collected': 'NANAN'})

    # another component for a while, then the old one again, unreported: more runs seen than counted -> hold all
    @staticmethod
    def w_swapback():
        w = base()
        w.sets['T11'] += [(72, 'urn:part:T11:9', 'SN-9', 0), (82, 'urn:part:T11:0', 'SN-1', 101)]
        return w

    def test_swapback(self):
        self.expect('swapback', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'UUUUU', 'collected': 'UUUUU'})

    # the pass was read after it ended (order broken): no run is left for its rig run -> hold all
    @staticmethod
    def w_order():
        w = base()
        w.p['read'] = 62
        return w

    def test_order(self):
        self.expect('order', {'hand': 'NAUAN', 'stamped': 'UUUUU', 'counted': 'UUUUU', 'collected': 'UUUUU'})

    @staticmethod
    def w_withdrawn():
        w = base()
        w.incident(w.f, 'ABCDE')
        w.incident(w.f, 'ABCDE', status='withdrawn', iid='I1')
        return w

    def test_withdrawn(self):
        self.expect('withdrawn', {'*': 'NNNNN'})
        self.expect('withdrawn', {'*': 'NNNNN'}, self.plain)

    # the pass is withdrawn: the window starts with the shift
    @staticmethod
    def w_nopass():
        w = base()
        w.p['withdrawn'] = True
        return w

    def test_nopass(self):
        # the earlier pass is the prior pass now; it is the first reading of the component, so its count proves nothing
        self.expect('nopass', {'*': 'AAUAN', 'collected': 'AANAN'})

    # a check of another asset at this tool between the two: no prior pass
    @staticmethod
    def w_assetswap():
        w = base()
        w.check('T11', 62, 74, 'failed', rig=[(64, 67)], asset='A-other')
        w.visits[1] = ('S1', 'B', 80, 104)
        w.runs['T11'] = [r for r in w.runs['T11'] if r[3] != 'B']
        w.car('T11', 85, 89, 'B', 86)
        return w

    def test_assetswap(self):
        # the collected counts around the hole still stand: the same component is named before and after it
        self.expect('assetswap', {'*': 'AAUAN', 'collected': 'AANAN'})

    # the failed count is stale (taken at 150, before D's run): it still covers the hole
    @staticmethod
    def w_stale():
        w = base()
        w.f['cyc_at'] = 150
        return w

    def test_stale(self):
        self.expect('stale', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NANAN', 'collected': 'NANAN'})

    # the failed count is older than the pass count (a run lies between the two): no contradiction, the difference
    # just says nothing about the window
    @staticmethod
    def w_staleold():
        w = base()
        w.visits[0] = ('S1', 'A', 10, 34)
        w.idle('T11', 39.5, 42)
        w.f['cyc_at'] = 37
        return w

    def test_staleold(self):
        self.expect('staleold', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NAUAN', 'collected': 'NANAN'})

    # the pass count is bad: only the collected counts around the hole can empty it
    @staticmethod
    def w_badcount():
        w = base()
        w.p['quality'] = 'bad'
        return w

    def test_badcount(self):
        self.expect('badcount', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NAUAN', 'collected': 'NANAN'})

    # the rig run of the failed check is in a second hole: the count pays for it, nothing else is hidden
    @staticmethod
    def w_hiddenrig():
        w = base()
        w.gaps.append(('T11', 182, 204))
        w.cgaps.append(('T11', 182, 204))
        return w

    def test_hiddenrig(self):
        self.expect('hiddenrig', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NANAN', 'collected': 'NANAN'})

    # an idle run while C stands there: nothing proves it idle
    @staticmethod
    def w_idle():
        w = base()
        w.gaps, w.cgaps = [], []
        w.idle('T11', 120, 124)
        return w

    def test_idle(self):
        self.expect('idle', {'*': 'NAUAN'})

    # work between the reading and the pass: out of the window, although the count includes it
    @staticmethod
    def w_between():
        w = base()
        w.p['read'] = 12
        return w

    def test_between(self):
        self.expect('between', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NANAN', 'collected': 'NANAN'})

    def held(self, shift, unit='C'):
        """The unit was worked in the window and nothing may release it; no other answer contradicts the truth."""
        truth = self.worlds[shift].answers()
        self.assertEqual(truth[('I1', unit)], A)
        for b in BUNDLES:
            self.assertEqual(self.best[b][(shift, 'I1', unit)][0], U, '%s/%s' % (b, shift))
            for u in 'ABCDE':
                got = self.best[b][(shift, 'I1', u)]
                self.assertFalse({got[0], truth[('I1', u)]} == {A, N}, '%s/%s %s: %s' % (b, shift, u, got))

    # the clock jumps inside its 1 s: the count stamped like the reading is the removed component's, read before
    # the change; the new component starts one lower, so the difference looks used up
    @staticmethod
    def w_jump():
        w = late()
        w.p.update(read=81, cyc_at=79)
        w.f['read'] = 250
        w.offs['plc-s1'] = lambda t: 1.0 if t < 80 else -1.0
        w.sets['T11'].append((80, 'urn:part:T11:1', 'SN-2', w.count('T11', 79) - 1))
        return w

    def test_jump(self):
        self.held('jump')

    # the failed count is older than the rig run of the failed check (which no reading shows) although its stamp
    # equals the stamp of the reading: the clock is off by 30 s, then by 10 s
    @staticmethod
    def w_lateread():
        w = late()
        w.gaps.append(('T11', 215, 236))
        w.cgaps.append(('T11', 215, 236))
        w.f.update(read=240, cyc_at=220)
        w.clock += [('plc-s1', 'unsynced', 200), ('plc-s1', 'synced', 245)]
        w.offs['plc-s1'] = lambda t: 30.0 if 200 <= t < 230 else 10.0 if 230 <= t < 245 else 0.0
        return w

    def test_lateread(self):
        self.held('lateread')

    # corrections of the two scans of C arrive before the rows they replace, through a chain of two
    @staticmethod
    def w_lateorig():
        w = base()
        w.car('T11', 120, 124, 'C', 121)
        w.wrong_scans = {('S1', 5): 'E', ('S1', 6): 'E'}
        w.chain = {('S1', 5)}
        w.fix_lag = (100, 60)
        return w

    def test_lateorig(self):
        self.expect('lateorig', {'*': 'NAAAN'})
        self.expect('lateorig', {'*': 'NAAAN'}, self.plain)

    # the MES clock goes "synced" at 100 and "unsynced" at 110, the second change stamped 80; from then on it is 30 s
    # slow.  C is scanned 170..180, is there 200..210 and is worked at 204 (no result row).
    @staticmethod
    def w_clockflip():
        w = World(end=270)
        w.visits = [('S1', 'A', 10, 40), ('S1', 'B', 60, 90), ('S1', 'C', 200, 210)]
        w.pre = w.check('T11', -40, -28, 'passed')
        w.car('T11', 15, 19, 'A', 16)
        w.p = w.check('T11', 45, 58, 'passed')
        w.car('T11', 203, 206, 'C', unrecorded=[204])
        w.f = w.check('T11', 225, 240, 'failed')
        w.clock = [c for c in w.clock if c[0] != 'mes'] + [('mes', 'unsynced', -3600), ('mes', 'synced', 100), ('mes', 'unsynced', 80)]
        w.offs['mes'] = lambda t: -30.0 if t >= 110 else 0.0
        return w

    def test_clockflip(self):
        self.held('clockflip')

    # sessions start at 113, 122 and 132 while the PLC clock is off; the first two starts are stamped 130 and 102.
    # One idle run 119..125 goes across the start at 122: it is one run, and the count leaves one for C.
    @staticmethod
    def w_sessflip():
        w = late()
        w.p['read'] = 30
        w.f['read'] = 265                                      # late enough for the count to hold the rig run
        w.sessions['T11'] += [(113, 's2'), (122, 's3'), (132, 's4')]
        w.clock += [('plc-s1', 'unsynced', 105), ('plc-s1', 'synced', 135)]
        w.offs['plc-s1'] = lambda t: 17.0 if 105 <= t < 122 else -20.0 if 122 <= t < 130 else 0.0
        w.idle('T11', 119, 125)
        return w

    def test_sessflip(self):
        self.held('sessflip')

    # the pass row has no observedAt: its count cannot be placed, the collected counts still work
    @staticmethod
    def w_noobs():
        w = base()
        w.p['noobs'] = True
        return w

    def test_noobs(self):
        self.expect('noobs', {'hand': 'NAUAN', 'stamped': 'NAUAN', 'counted': 'NAUAN', 'collected': 'NANAN'})

    # the departure scan of A is lost: for the plain rule A's visit ends when B arrives
    @staticmethod
    def w_nodepart():
        w = base()
        w.lost_scans.add(('S1', 2))
        return w

    def test_nodepart(self):
        self.expect('nodepart', {'*': 'NANAN'}, self.plain)
        truth = self.worlds['nodepart'].answers()
        for b in BUNDLES:
            for u in 'ABCDE':
                self.assertFalse({self.best[b][('nodepart', 'I1', u)][0], truth[('I1', u)]} == {A, N}, b + u)

    def test_cli(self):
        out, pub = os.path.join(self.root, 'answers.csv'), os.path.join(self.root, 'cli')
        for s in ('plain', 'gapresult', 'swapback'):
            shutil.copytree(os.path.join(self.root, 'counted', s), os.path.join(pub, s))
        r = subprocess.run([sys.executable, os.path.join(HERE, 'run.py'), pub, out, '--jobs', '2'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, encoding='utf-8', newline='') as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ['shift', 'incidentId', 'unit', 'answer', 'reason'])
        got = {(s, i, u): a for s, i, u, a, _ in rows[1:]}
        self.assertEqual(got, {k: v[0] for k, v in self.best['counted'].items() if k[0] in ('plain', 'gapresult', 'swapback')})


# ------------------------------------------------------------------ random worlds
def random_world(seed):
    rng = random.Random(seed)
    w = World(end=rng.randint(420, 700))
    w.live = ['T11', 'T12']
    t, units = 12.0, []
    while True:
        arr = t + rng.choice([rng.uniform(3, 10)] * 3 + [rng.uniform(25, 70)])
        dep = arr + rng.choice([rng.uniform(12, 35)] * 3 + [rng.uniform(45, 80)])
        if dep > w.end - 40:
            break
        unit = rng.choice(units) if units and rng.random() < 0.1 else 'U%02d' % len(units)
        if unit not in units:
            units.append(unit)
        w.visits.append(('S1', unit, arr, dep))
        t = dep
    s1 = list(w.visits)
    for n, v in enumerate(s1):
        nxt = s1[n + 1][3] if n + 1 < len(s1) else v[3] + 30
        w.visits.append(('S2', v[1], v[3] + 1, v[3] + 1 + min(10, nxt - v[3] - 2) * rng.uniform(0.4, 1)))
    nb = 0
    for tool in w.live:
        w.phase[tool] = rng.uniform(0.05, 0.95)
        if rng.random() < 0.15:
            w.nouri.add(tool)
        slots, prev = [], 4.0
        for v in s1:
            slots += [('gap', prev, v[2], None), ('visit', v[2], v[3], v[1])]
            prev = v[3]
        slots.append(('gap', prev, w.end - 12, None))
        free, npart, nses, nasset = 0.0, 0, 1, 0
        for kind, a, b, unit in slots:
            c = max(a + rng.uniform(0.3, 2), free)
            while b - c - 0.5 >= 3:
                rem, r = b - c - 0.5, rng.random()
                if rem >= 13 and r < (0.12 if kind == 'visit' else 0.45):
                    d = rng.uniform(10.5, min(rem, 40))
                    x = c + rng.uniform(0.5, 2)
                    rig = [(x, x + rng.uniform(2.2, 4))]
                    if d > 16 and rng.random() < 0.3:
                        x = rig[0][1] + rng.uniform(2.5, 4)
                        rig.append((x, x + rng.uniform(2.2, 3)))
                    out = 'failed' if rng.random() < 0.45 else 'passed'
                    far = rng.random() < 0.2
                    read = max(1.0, c - (rng.uniform(3, 40) if far else rng.uniform(0.2, 1.5))) if out == 'passed' else \
                        min(w.end - 2, c + d + (rng.uniform(3, 40) if far else rng.uniform(0.2, 1.5)))
                    k = w.check(tool, c, c + d, out, rig=rig, read=read, ds=rng.uniform(-25, 25), de=rng.uniform(-25, 25),
                                rec=rng.uniform(1, 90), withdrawn=rng.random() < (0.12 if out == 'passed' else 0.05),
                                quality='bad' if rng.random() < 0.05 else 'good', nocount=rng.random() < 0.05,
                                noread=rng.random() < 0.04)
                    if rng.random() < 0.15:
                        k['cyc_at'] = max(0.5, read - rng.uniform(2, 40))
                    c += d + rng.uniform(2.2, 6)
                elif kind == 'visit' and r < 0.85:
                    d = rng.uniform(2.2, min(7, rem))
                    tt, tg, whole = c + rng.uniform(0.2, 0.6), [], rng.random() < 0.1
                    while tt < c + d - 0.2 and len(tg) < 3:
                        tg.append((tt, not whole and rng.random() > 0.1))
                        tt += rng.uniform(1.6, 2.5)
                    w.runs[tool].append((c, c + d, 'car', unit, tg))
                    c += d + rng.uniform(2.2, 6)
                elif r < (0.93 if kind == 'visit' else 0.6):
                    d = rng.uniform(2.2, min(5, rem))
                    w.idle(tool, c, c + d)
                    c += d + rng.uniform(2.2, 6)
                elif kind == 'gap' and r < 0.7:
                    npart += 1
                    cur = w.count(tool, c)
                    w.sets[tool].append((c, 'urn:part:%s:%d' % (tool, npart), rng.choice(['SN-1', 'SN-%d' % npart]),
                                         rng.choice([cur + rng.randint(0, 3), rng.randint(0, 500)])))
                    c += 1
                elif kind == 'gap' and r < 0.78:
                    s = w.at(w.sets[tool], c)
                    w.sets[tool].append((c, s[1], s[2], rng.choice([w.count(tool, c) - rng.randint(0, 3), rng.randint(0, 500)])))
                    nb += 1
                    w.breaks.append(('B%d' % nb, tool, w.at(w.assets[tool], c)[1], c - rng.uniform(0, 20), c + rng.uniform(0, 20), False))
                    c += 1
                elif kind == 'gap' and r < 0.84:
                    nasset += 1
                    npart += 1
                    w.assets[tool].append((c, 'A-%s-%d' % (tool, nasset)))
                    w.sets[tool].append((c, 'urn:part:%s:%d' % (tool, npart), 'SN-%d' % npart, rng.randint(0, 500)))
                    c += 1
                elif kind == 'gap' and r < 0.9:
                    nses += 1
                    w.sessions[tool].append((c, 's%d' % nses))
                    c += 1
                else:
                    break
            free = c
        if rng.random() < 0.3:
            nb += 1
            x = rng.uniform(20, w.end - 40)
            w.breaks.append(('B%d' % nb, tool, 'A-' + tool, x, x + 15, True))
        for _ in range(rng.randint(1, 3)):
            x = rng.uniform(20, w.end - 90)
            g = (tool, x, x + rng.uniform(6, 70))
            w.gaps.append(g)
            if rng.random() < 0.8:
                w.cgaps.append(g)
        for i in range(int(w.end)):
            if rng.random() < 0.02:
                w.drop.add((tool, i))
            if rng.random() < 0.01:
                w.bad.add((tool, i))
            if (tool, i) in w.drop and rng.random() < 0.7 or rng.random() < 0.02:
                w.cdrop.add((tool, i))
        for n in range(200):
            if rng.random() < 0.06:
                w.lost_rows.add((tool, n))
            if rng.random() < 0.04:
                w.dup_rows.add((tool, n))
            if rng.random() < 0.1:
                w.late[(tool, n)] = rng.uniform(5, 200)
    lags = [rng.uniform(0, 4.9) for _ in range(997)]
    w.lag = lambda tool, i: lags[(i * 7 + len(tool)) % 997]
    for st in ('S1', 'S2'):
        for n in range(1, 80):
            if rng.random() < 0.05:
                w.lost_scans.add((st, n))
            elif rng.random() < 0.03:
                w.wrong_scans[(st, n)] = 'U%02d' % rng.randint(0, 30)
    for ck in ('plc-s1', 'tool-s1', 'mes'):
        cut = sorted(rng.uniform(0, w.end) for _ in range(rng.randint(0, 4)))
        val = [rng.uniform(-0.9, 0.9) for _ in range(len(cut) + 1)]
        spans = []
        if ck == 'plc-s1' and rng.random() < 0.35:
            ua = rng.uniform(30, w.end - 150)
            ub = ua + rng.uniform(40, 120)
            wild = [rng.uniform(-25, 25) for _ in range(8)]
            spans.append((ua, ub, wild))
            # the change itself is stamped by the clock that is going wrong
            w.clock += [(ck, 'unsynced', ua + rng.uniform(-25, 25)), (ck, 'synced', ub + rng.uniform(-25, 25))]

        def f(t, cut=cut, val=val, spans=spans):
            for ua, ub, wild in spans:
                if ua <= t < ub:
                    return wild[int((t - ua) / 20) % 8]
            return val[bisect.bisect(cut, t)]
        w.offs[ck] = f
    w.number()
    failed = [c for c in w.checks if c['outcome'] == 'failed' and not c['withdrawn']]
    for f in failed:
        near = sorted({v[1] for v in s1 if v[3] >= f['end'] - 300 and v[2] <= f['end'] + 40})
        if rng.random() < 0.3:
            near.append('GHOST')
        other = [c for c in failed if c is not f and c['tool'] == f['tool']]
        iid = 'I%d' % f['num']
        if other and rng.random() < 0.12:
            w.incident(rng.choice(other), near, iid=iid)
        w.incident(f, near, iid=iid)
        if rng.random() < 0.08:
            w.incident(f, near, status='withdrawn', iid=iid)
    return w


def shaped_world(seed, incidents=3, traps=True):
    """A shift of the shape the SPEC fixes: 2..12 cars between the checks, 75 % of them worked on, one or two runs
    of 1..4 tightenings, a signal hole of 20..120 s in some incidents while results and scans go on."""
    rng = random.Random(seed)
    w = World()
    t, n, fails = 10.0, 0, []
    if traps and rng.random() < 0.08:
        w.nouri.add('T11')

    def cars(k):
        nonlocal t, n
        out = []
        for _ in range(k):
            t += rng.uniform(1, 15)
            n += 1
            unit, arr = 'K%03d' % n, t
            dep = arr + rng.uniform(20, 70)
            c = arr + rng.uniform(1, 4)
            if rng.random() < 0.75:
                lose = rng.random() < 0.1
                for _ in range(rng.randint(1, 2)):
                    k2 = rng.randint(1, 4)
                    d = 0.6 + 1.7 * k2 + rng.uniform(0, 1)
                    if c + d > dep - 1:
                        break
                    whole = lose and rng.random() < 0.5
                    w.runs['T11'].append((c, c + d, 'car', unit, [(c + 0.3 + 1.7 * i, not (whole or lose and rng.random() < 0.5)) for i in range(k2)]))
                    c += d + rng.uniform(2.2, 5)
            if rng.random() < 0.1 and c + 4 < dep - 1:
                w.idle('T11', c, c + rng.uniform(2.2, 3.5))
            w.visits.append(('S1', unit, arr, dep))
            out.append(unit)
            t = dep
        return out

    def check(outcome, **kw):
        nonlocal t
        t += rng.uniform(2.2, 5)
        d = rng.uniform(10, 60)
        x = t + rng.uniform(0.5, d - 5)
        gap = rng.uniform(0, 60)
        k = w.check('T11', t, t + d, outcome, rig=[(x, x + rng.uniform(2.2, 4))], ds=rng.uniform(-30, 30), de=rng.uniform(-30, 30),
                    rec=rng.uniform(1, 90), read=max(1.0, t - gap) if outcome == 'passed' else t + d + gap, **kw)
        if traps and rng.random() < 0.1:
            k['cyc_at'] = max(0.5, k['read'] - rng.uniform(2, 40))
        if traps and rng.random() < 0.04:
            k['quality'] = 'bad'
        if traps and rng.random() < 0.04:
            k['nocount'] = True
        t += d + rng.uniform(2.2, 4)
        return k

    def trap():
        """Things that spoil a count or move the window, between two cars."""
        nonlocal t
        r = rng.random()
        t += 2.5
        cur, st = w.count('T11', t), w.at(w.sets['T11'], t)
        if r < 0.12:                                           # component changed, unreported, count made to look right or not
            w.sets['T11'].append((t, 'urn:part:T11:%d' % len(w.sets['T11']), st[2], rng.choice([cur, cur - 1, cur - 2, rng.randint(0, 500)])))
        elif r < 0.20:                                         # reset, reported
            w.sets['T11'].append((t, st[1], st[2], rng.choice([cur - 1, cur - 2, rng.randint(0, 500)])))
            w.breaks.append(('B%d' % len(w.breaks), 'T11', w.at(w.assets['T11'], t)[1], t - rng.uniform(0, 25), t + rng.uniform(0, 25), False))
        elif r < 0.27:
            check('failed')                                    # another failed check in between
        elif r < 0.33:
            check('passed', withdrawn=True)                    # a pass that was withdrawn
        elif r < 0.38:                                         # the whole tool changed: its check comes with another asset
            w.assets['T11'].append((t, 'A-T11-%d' % len(w.assets['T11'])))
            w.sets['T11'].append((t, 'urn:part:T11:%d' % len(w.sets['T11']), 'SN-%d' % len(w.sets['T11']), rng.randint(0, 500)))
            if rng.random() < 0.5:
                check('failed')
        elif r < 0.43:
            w.sessions['T11'].append((t, 's%d' % (len(w.sessions['T11']) + 1)))
        elif r < 0.47:
            w.breaks.append(('B%d' % len(w.breaks), 'T11', 'A-T11', t - 5, t + 5, True))
        t += 0.5

    before = cars(2)
    for i in range(incidents):
        p = check('passed')
        k = rng.randint(2, 12)
        k1 = rng.randint(0, k)
        mid = cars(k1)
        if traps:
            trap()
        mid += cars(k - k1)
        f = check('failed')
        after = cars(2)
        if rng.random() < 0.5 or not traps:
            x = rng.uniform(p['end'], max(p['end'] + 1, f['start'] - 20))
            g = ('T11', x, min(x + rng.uniform(20, 120), f['start'] - 1))
            w.gaps.append(g)
            w.cgaps.append(g)
        fails.append((f, before + mid + after))
        before = after
    w.end = t + 70
    w.phase['T11'] = rng.uniform(0.05, 0.95)
    for i in range(int(w.end)):
        if rng.random() < 0.01:
            w.drop.add(('T11', i))
            w.cdrop.add(('T11', i))
    for ck in ('plc-s1', 'tool-s1', 'mes'):
        cut = sorted(rng.uniform(0, w.end) for _ in range(3))
        val = [rng.uniform(-0.9, 0.9) for _ in range(4)]
        ua = ub = -1
        if traps and ck == 'plc-s1' and rng.random() < 0.15:
            ua = rng.uniform(30, w.end - 150)
            ub = ua + rng.uniform(40, 120)
            w.clock += [(ck, 'unsynced', ua + rng.uniform(-25, 25)), (ck, 'synced', ub + rng.uniform(-25, 25))]
        wild = [rng.uniform(-25, 25) for _ in range(8)]
        w.offs[ck] = lambda t, cut=cut, val=val, ua=ua, ub=ub, wild=wild: \
            wild[int((t - ua) / 20) % 8] if ua <= t < ub else val[bisect.bisect(cut, t)]
    lags = [rng.uniform(0, 4.9) for _ in range(997)]
    w.lag = lambda tool, i: lags[i % 997]
    w.number()
    for f, units in fails:
        w.incident(f, units, iid='I%d' % f['num'])
    return w


class Shaped(unittest.TestCase):
    def test_traps(self):
        """Component changes, resets, stale counts, checks in between: nothing wrong may come out."""
        self.family(int(os.environ.get('SQL_SHAPED', '4')), True)

    def test_counts_release_more(self):
        """Quiet shifts: each richer set must release more cars."""
        stat = self.family(4, False)
        self.assertGreater(stat['counted'][N], stat['stamped'][N])

    def family(self, n, traps):
        root = tempfile.mkdtemp(prefix='e46shp')
        try:
            truth = {}
            for seed in range(n):
                w = shaped_world(seed, traps=traps)
                w.write(root, 's%03d' % seed)
                truth.update({('s%03d' % seed,) + k: v for k, v in w.answers().items()})
            best, = solve(root, ['s%03d' % s for s in range(n)])
            stat = {}
            for b in BUNDLES:
                c = stat[b] = {A: 0, U: 0, N: 0}
                for k, t in truth.items():
                    ans, why = best[b][k]
                    self.assertFalse(t == A and ans == N, 'wrong release %s %s: %s' % (b, k, why))
                    self.assertFalse(t == N and ans == A, 'wrong accusation %s %s: %s' % (b, k, why))
                    c[ans] += 1
            print('\nshaped%s: %d answers a set, %d really affected' % (' with traps' if traps else '', len(truth), sum(v == A for v in truth.values())))
            for b in BUNDLES:
                print('  %-9s affected %4d  unknown %4d  not-affected %4d' % (b, stat[b][A], stat[b][U], stat[b][N]))
            self.assertGreaterEqual(stat['stamped'][N], stat['hand'][N])
            self.assertGreaterEqual(stat['counted'][N], stat['stamped'][N])
            self.assertGreaterEqual(stat['collected'][N], stat['counted'][N])
            return stat
        finally:
            shutil.rmtree(root, ignore_errors=True)


class Soundness(unittest.TestCase):
    def test_random_worlds(self):
        n, first = int(os.environ.get('SQL_SEEDS', '8')), int(os.environ.get('SQL_FIRST', '0'))
        root = tempfile.mkdtemp(prefix='e46rnd')
        try:
            truth = {}
            for seed in range(first, first + n):
                w = random_world(seed)
                w.write(root, 'w%04d' % seed)
                truth.update({('w%04d' % seed,) + k: v for k, v in w.answers().items()})
            best, = solve(root, ['w%04d' % s for s in range(first, first + n)])
            stat = {}
            for b in BUNDLES:
                self.assertEqual(set(best[b]), set(truth), b + ': an answer is missing')
                c = stat[b] = {A: 0, U: 0, N: 0, 'need': 0}
                for k, t in truth.items():
                    ans, why = best[b][k]
                    self.assertFalse(t == A and ans == N, 'wrong release %s %s: %s' % (b, k, why))
                    self.assertFalse(t == N and ans == A, 'wrong accusation %s %s: %s' % (b, k, why))
                    c[ans] += 1
                    c['need'] += t == A
            print('\n%d answers a set, %d really affected' % (len(truth), stat['hand']['need']))
            for b in BUNDLES:
                print('  %-9s affected %4d  unknown %4d  not-affected %4d' % (b, stat[b][A], stat[b][U], stat[b][N]))
            # the test means something only if answers are given
            self.assertGreater(stat['hand'][N] + stat['hand'][A], len(truth) // 4)
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
