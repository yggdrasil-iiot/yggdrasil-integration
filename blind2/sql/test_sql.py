"""Hand-made shifts with answers written by hand (class Cases), and random small worlds in which no answer may
contradict what really happened (class Soundness).  Times below are seconds after 06:00:00.

    python -m unittest test_sql            SQL_SEEDS=200 for more random worlds
"""
import bisect, csv, json, os, random, shutil, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run

T0 = datetime(2026, 3, 2, 6, tzinfo=timezone.utc)
BUNDLES = ('base', 'pulls', 'pointers', 'full')
TOOLS = {'T11': 'S1', 'T12': 'S1', 'T21': 'S2', 'T22': 'S2'}
A, U, N = 'affected', 'unknown', 'not-affected'


def iso(s):
    return '' if s is None else (T0 + timedelta(milliseconds=round(s * 1000))).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


def car(c):
    return c if len(c) == 17 else 'KMH' + '0' * 13 + c


class World:
    """What really happened, and which rows the records lose."""

    def __init__(self, end=520):
        self.end = end
        self.visits = {'S1': [('A', 10, 100), ('B', 110, 200), ('C', 210, 300), ('D', 310, 400), ('E', 410, 500)], 'S2': []}
        self.runs, self.starts, self.sel = {}, {}, {}          # tool -> [(a,b)], [(t, 'ok'|'norow'|'unrec')], [(t,prog)]
        self.sessions = {t: [(-5, 's1')] for t in TOOLS}       # tool -> [(start, name)]
        self.offline = []                                      # (tool, a, b): readings missing
        self.nopulls = []                                      # (tool, a, b): only the pull reading is missing
        self.badrun = []                                       # (tool, a, b): Running is 'bad'
        self.first = {t: 'TP-10' for t in TOOLS}
        self.lost_scans, self.extra_occ = set(), []            # {(station, number)}
        self.offs = {}                                         # clock -> f(t) error
        self.commands, self.incidents, self.scope, self.pointers = [], [], [], {}
        self.clock = [(c, 'synced', -3600) for c in
                      ('plc-s1', 'plc-s2', 'tool-s1', 'tool-s2', 'mes', 'gateway', 'qms')]
        self.lag, self.phase = 0.3, 0.2
        self.torque_on = 1.0                                   # how long torque stays above 5 after a start

    def off(self, c, t):
        return self.offs[c](t) if c in self.offs else 0.0

    def session(self, tool, t):
        s = [x for x in self.sessions[tool] if x[0] <= t]
        return s[-1]

    def selected(self, tool, t):
        p = [x[1] for x in self.sel.get(tool, []) if x[0] <= t]
        return p[-1] if p else self.first[tool]

    def selcount(self, tool, t):
        s = self.session(tool, t)[0]
        return sum(1 for x in self.sel.get(tool, []) if s <= x[0] <= t)

    def pulls(self, tool, t):
        s = self.session(tool, t)[0]
        return sum(1 for x in self.starts.get(tool, []) if s <= x[0] <= t)

    def seq(self, tool, t):
        s = self.session(tool, t)[0]
        return sum(1 for x in self.starts.get(tool, []) if s <= x[0] <= t and x[1] != 'unrec')

    def tool_check(self, iid, tool, f, t, wf=None, wt=None, pf=None, pt=None, **kw):
        """f,t: true moments; wf,wt: as written; pf,pt: the moment a (wrong) pointer names."""
        self.incidents.append(dict(incidentId=iid, revision=1, kind='tool-check', tool=tool, suspectFrom=wf if wf is not None else f,
                                   suspectTo=wt if wt is not None else t, status='closed', receivedAt=9000, **kw))
        self.pointers[iid] = ('tc', tool, pf if pf is not None else f, pt if pt is not None else t)

    def wrong(self, iid, tool, program, sel_t, noticed=None, wn=None, change=None):
        """sel_t: true time of the selection in question (or a moment in it, after a restart)."""
        self.incidents.append(dict(incidentId=iid, revision=1, kind='wrong-program', tool=tool, program=program, changeId=change or '',
                                   noticedAt=wn if wn is not None else noticed, status='closed', receivedAt=9000))
        self.pointers[iid] = ('wp', tool, sel_t)

    def command(self, change, tool, program, applied, result='applied'):
        n = 'c' + change
        for ev, t in (('requested', applied - 10), ('approved', applied - 5)) + (((result, applied + 1),) if result else ()):
            self.commands.append(dict(commandId=n, changeId=change, tool=tool, program=program, event=ev,
                                      at=iso(t + self.off('gateway', t)), receivedAt=iso(t + 1)))

    # ---- truth
    def at(self, station, t):
        return next((c for c, a, b in self.visits[station] if a <= t <= b), None)

    def truth_tc(self, tool, f, t):
        return {car(self.at(TOOLS[tool], s)) for s, _ in self.starts.get(tool, []) if f < s <= t}

    def truth_wp(self, tool, sel_t):
        end = min([x[0] for x in self.sel[tool] if x[0] > sel_t] or [1e9])
        return {car(self.at(TOOLS[tool], s)) for s, _ in self.starts.get(tool, []) if sel_t <= s < end}

    # ---- files
    def write(self, root, shift, bundle):
        d = os.path.join(root, bundle, shift)
        os.makedirs(d)

        def out(name, cols, rows):
            with open(os.path.join(d, name), 'w', newline='', encoding='utf-8') as f:
                w = csv.writer(f, lineterminator='\n')
                w.writerow(cols.split(','))
                w.writerows(rows)

        clk = {t: ('plc-' + s.lower(), 'tool-' + s.lower()) for t, s in TOOLS.items()}
        out('equipment.csv', 'station,tool,periodMs,signalClock,resultClock', [(s, t, 1000, *clk[t]) for t, s in TOOLS.items()])
        sig, pul, ses, tig = [], [], [], []
        for tool in TOOLS:
            if tool not in self.runs:
                continue
            pc, tc = clk[tool]
            runs, starts = sorted(self.runs[tool]), sorted(self.starts.get(tool, []))
            ra = [r[0] for r in runs]
            nseq = {}
            for i in range(self.end):
                t = i + self.phase
                s = self.session(tool, t)[1]
                nseq[s] = q = nseq.get(s, 0) + 1
                if any(o[0] == tool and o[1] <= t <= o[2] for o in self.offline):
                    continue
                j = bisect.bisect_right(ra, t) - 1
                running = int(j >= 0 and runs[j][0] <= t < runs[j][1])
                tq = 30 if running and any(x[0] <= t < x[0] + self.torque_on for x in starts) else 0
                bad = any(o[0] == tool and o[1] <= t <= o[2] for o in self.badrun)
                st, rc = iso(t + self.off(pc, t)), iso(t + self.lag)
                for name, v in (('Running', running), ('Torque', tq), ('Program', self.selected(tool, t)), ('SelectionCount', self.selcount(tool, t))):
                    b = bad and name in ('Running', 'Torque')
                    sig.append((tool, name, 0 if b else v, st, rc, 'bad' if b else 'good', s, q))
                if not any(o[0] == tool and o[1] <= t <= o[2] for o in self.nopulls):
                    pul.append((tool, self.pulls(tool, t), st, rc, 'good', s, q))
            for k, (t, name) in enumerate(self.sessions[tool]):
                ses.append((tool, name, 'start', iso(t + self.off(pc, t)), iso(t + 0.2)))
                if k + 1 < len(self.sessions[tool]):
                    e = self.sessions[tool][k + 1][0] - 0.3
                    ses.append((tool, name, 'lost', iso(e + self.off(pc, e)), iso(e + 0.2)))
            for t, kind in starts:
                if kind == 'ok':
                    tig.append((tool, self.session(tool, t)[1], self.seq(tool, t), iso(t + self.off(tc, t)), iso(t + 20), self.selected(tool, t), 30, 'OK'))
        out('signals.csv', 'tool,signal,value,sourceTime,receivedAt,quality,session,sequence', sig)
        out('sessions.csv', 'tool,session,event,sourceTime,receivedAt', ses)
        out('tightenings.csv', 'tool,session,sequence,startedAt,receivedAt,program,torque,result', tig + tig[:1])
        occ, last = list(self.extra_occ), []
        for s, vs in self.visits.items():
            n = 0
            for c, a, b in vs:
                for step, t in (('arrive', a), ('depart', b)):
                    n += 1
                    if (s, n) not in self.lost_scans:
                        occ.append((f'{s}-{n}', car(c), s, step, iso(t + self.off('mes', t)), iso(t + 5), '', n))
            last.append((s, n))
        out('occupancy.csv', 'eventId,unit,station,step,scannedAt,receivedAt,replaces,scanNumber', occ)
        out('scan-totals.csv', 'station,last', last)
        with open(os.path.join(d, 'commands.jsonl'), 'w', newline='', encoding='utf-8') as f:
            f.writelines(json.dumps(c) + '\n' for c in self.commands)
        cols = 'incidentId,revision,kind,tool,suspectFrom,suspectTo,changeId,program,noticedAt,status,receivedAt'
        times = ('suspectFrom', 'suspectTo', 'noticedAt', 'receivedAt')
        out('incidents.csv', cols, [[iso(i.get(c)) if c in times else i.get(c, '') for c in cols.split(',')] for i in self.incidents])
        out('clock.csv', 'clock,status,at', [(c, s, iso(t)) for c, s, t in self.clock])
        units = self.scope or sorted({v[0] for v in self.visits['S1']} | {'Z'})
        out('scope.csv', 'incidentId,unit', [(i, car(c)) for i in sorted({x['incidentId'] for x in self.incidents}) for c in units])
        if bundle in ('pulls', 'full'):
            out('pulls.csv', 'tool,count,sourceTime,receivedAt,quality,session,sequence', pul)
        if bundle in ('pointers', 'full'):
            rows, full = [], bundle == 'full'
            for iid, p in self.pointers.items():
                if p[0] == 'tc':
                    r = [iid]
                    for t in p[2:]:
                        r += [self.session(p[1], t)[1], self.seq(p[1], t), self.pulls(p[1], t) if full else '']
                    rows.append(r + ['', ''])
                else:
                    rows.append([iid] + [''] * 6 + [self.session(p[1], p[2])[1], self.selcount(p[1], p[2])])
            out('pointers.csv', 'incidentId,fromSession,fromSequence,fromPulls,toSession,toSequence,toPulls,session,selectionCount', rows)


def solve(world, bundle, query='best.sql'):
    root = tempfile.mkdtemp(prefix='e40sql', dir=HERE)
    try:
        world.write(root, 'shift', bundle)
        rows = run.solve((os.path.join(root, bundle), 'shift', os.path.join(HERE, query), 2))
    finally:
        shutil.rmtree(root)
    return {(i, u): (a, r) for _, i, u, a, r in rows}


def world(unrec=(), norow=(), idle=(), extra=()):
    """T11 works 20 s into every visit: a run of 8 s with a start 2 s and 5 s into it."""
    w = World()
    w.runs['T11'], w.starts['T11'] = [], []
    for c, a, _ in w.visits['S1']:
        w.runs['T11'].append((a + 20, a + 28))
        if c in idle:
            continue
        for k, t in enumerate((a + 22, a + 25)):
            n = f'{c}{k + 1}'
            kind = 'unrec' if c in unrec or n in unrec else 'norow' if c in norow or n in norow else 'ok'
            w.starts['T11'].append((t, kind))
    for a, b in extra:
        w.runs['T11'].append((a, b))
    return w


class Cases(unittest.TestCase):
    def check(self, w, iid='I1', query='best.sql', **want):
        """want: bundle='AUNNNN' for cars A B C D E Z."""
        code = {'A': A, 'U': U, 'N': N}
        for b, s in want.items():
            got = solve(w, b, query)
            for c, x in zip('ABCDEZ', s):
                with self.subTest(bundle=b, car=c):
                    self.assertEqual(got[(iid, car(c))][0], code[x], got[(iid, car(c))][1])

    def test_recorded(self):
        # window 95..295 covers B and C whole; every boundary is far from a run
        w = world()
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, base='NAANNN', pulls='NAANNN', pointers='NAANNN', full='NAANNN')
        self.check(w, query='plain.sql', base='NAANNN', pulls='NAANNN', pointers='NAANNN', full='NAANNN')

    def test_whole_run_unrecorded(self):
        # B's two tightenings left no result.  Torque was read above 5, so even base knows one was going on.
        w = world(unrec=('B',))
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, base='NAANNN', pulls='NAANNN', pointers='NAANNN', full='NAANNN')
        self.check(w, query='plain.sql', base='NNANNN', full='NNANNN')

    def test_whole_run_unrecorded_torque_not_seen(self):
        w = world(unrec=('B',))
        w.torque_on = 0
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, base='NUANNN', pulls='NAANNN', pointers='NUANNN', full='NAANNN')

    def test_part_of_run_unrecorded(self):
        # C1 is recorded and before the window, C2 is unrecorded and inside it: window 233.5..295
        w = world(unrec=('C2',))
        w.torque_on = 0
        w.tool_check('I1', 'T11', 233.5, 295)
        # base/pulls: +-30 s round 233.5 reaches C's run only.  pointers: after C1 an unrecorded one is possible.
        # full: pull count 6 lies after the pointer's 5
        self.check(w, base='NNUNNN', pulls='NNUNNN', pointers='NNUNNN', full='NNANNN')
        self.check(w, query='plain.sql', pointers='NNNNNN')

    def test_unrecorded_just_before_the_window_full_releases(self):
        # window opens 1.5 s after C's unrecorded last start (pull 6).  Only the pull number tells
        w = world(unrec=('C2',))
        w.torque_on = 0
        w.tool_check('I1', 'T11', 236.5, 295)
        self.check(w, base='NNUNNN', pulls='NNUNNN', pointers='NNUNNN', full='NNNNNN')

    def test_idle_run(self):
        # the tool ran at C without tightening (loosening bolts)
        w = world(idle=('C',))
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, base='NAUNNN', pulls='NANNNN', pointers='NAUNNN', full='NANNNN')

    def test_result_row_missing(self):
        # numbers 5,6 (C) are missing: they exist, and lie between B2 and D1, so in C's run -
        # or in what is left of B's run (136.5..138), which only the pull count rules out
        w = world(norow=('C',))
        w.torque_on = 0
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, base='NAUNNN', pulls='NAANNN', pointers='NAUNNN', full='NAANNN')

    def test_time_wrong_by_25s(self):
        # true window 140..295 opens after B's run (130..138); written 25 s early (115): stamps say B is in.
        # pointers: after B's last recorded start an unrecorded one is possible; full: pull 4 is the last before
        w = world()
        w.tool_check('I1', 'T11', 140, 295, wf=115)
        self.check(w, base='NUANNN', pulls='NUANNN', pointers='NUANNN', full='NNANNN')
        self.check(w, query='plain.sql', base='NAANNN', pointers='NNANNN')

    def test_check_at_the_moment_of_a_start(self):
        # the first check is at 135.000, exactly when B's last tightening starts: the window opens after it, B is out
        w = world()
        w.tool_check('I1', 'T11', 135, 295)
        self.assertEqual(w.truth_tc('T11', 135, 295), {car('C')})
        self.check(w, base='NUANNN', pulls='NUANNN', pointers='NUANNN', full='NNANNN')
        self.check(w, query='plain.sql', pointers='NNANNN')
        # the last check exactly at C's first start: C is in and the pointer counts it
        w = world()
        w.tool_check('I1', 'T11', 95, 232)
        self.assertEqual(w.truth_tc('T11', 95, 232), {car('B'), car('C')})
        self.check(w, base='NAUNNN', pulls='NAUNNN', pointers='NAANNN', full='NAANNN')

    def test_numbers_release_the_car_before(self):
        # C starts at 232 and the check comes at 233: the pointer reads 5.  Written 25 s early (208), and B's run is
        # moved to 190..198 so that the stamp alone cannot release B; number 5 is C's, so B (3,4) is out.
        w = world()
        w.runs['T11'][1] = (190, 198)
        w.starts['T11'][2:4] = [(192, 'ok'), (195, 'ok')]
        w.tool_check('I1', 'T11', 233, 295, wf=208)
        self.check(w, base='NUUNNN', pulls='NUUNNN', pointers='NNANNN', full='NNANNN')

    def test_time_wrong_by_25s_late(self):
        # true window opens before B's run (125), written after it (150)
        w = world()
        w.tool_check('I1', 'T11', 125, 295, wf=150)
        self.check(w, base='NUANNN', pulls='NUANNN', pointers='NAANNN', full='NAANNN')
        self.check(w, query='plain.sql', base='NNANNN', pointers='NAANNN')

    def test_scans_missing(self):
        # B left and C came unseen (numbers 4,5): B then C, but not when.  Between 230 and 238 either can be there.
        w = world()
        w.lost_scans = {('S1', 4), ('S1', 5)}
        w.tool_check('I1', 'T11', 195, 295)
        self.check(w, base='NUUNNN', pulls='NUUNNN', pointers='NUUNNN', full='NUUNNN')

    def test_whole_visit_unseen(self):
        # both scans of C missing: any car can be it, except one that is certainly at S2 (E, 205..305)
        w = world()
        w.lost_scans = {('S1', 5), ('S1', 6)}
        w.visits['S2'] = [('E', 205, 305)]
        w.tool_check('I1', 'T11', 195, 295)
        self.check(w, base='UUUUNU', pulls='UUUUNU', pointers='UUUUNU', full='UUUUNU')

    def test_one_scan_missing(self):
        # only C's departure is missing: still nobody but C
        w = world()
        w.lost_scans = {('S1', 6)}
        w.tool_check('I1', 'T11', 195, 295)
        self.check(w, base='NNANNN', pulls='NNANNN', pointers='NNANNN', full='NNANNN')

    def test_cancelled_and_corrected_scan(self):
        w = world()
        w.lost_scans = {('S1', 5)}
        w.extra_occ = [('x1', car('D'), 'S1', 'arrive', iso(210), iso(211), '', 5),
                       ('x2', car('C'), 'S1', 'arrive', iso(210), iso(260), 'x1', 5)]
        w.tool_check('I1', 'T11', 195, 295)
        self.check(w, base='NNANNN', full='NNANNN')

    def test_session_change(self):
        # the tool session restarts at 205; numbers and counts start again.  Window 95..295 spans it.
        w = world()
        w.sessions['T11'] = [(-5, 's1'), (205, 's2')]
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, base='NAANNN', pulls='NAANNN', pointers='NAANNN', full='NAANNN')
        self.check(w, query='plain.sql', pointers='NAANNN')

    def test_pointer_40s_off(self):
        # written 295, pointer reads the moment 345 (numbers of D): they cannot both be right, D is not released.
        # pointers: if the time is the wrong one, an unrecorded start at the head of E's run came before the check too
        w = world()
        w.tool_check('I1', 'T11', 95, 295, pt=345)
        self.check(w, base='NAANNN', pulls='NAANNN', pointers='NAAUUN', full='NAAUNN')

    def test_pointer_40s_off_too_early(self):
        # the wrong pointer leaves C out (moment 225), the time says C is in
        w = world()
        w.tool_check('I1', 'T11', 95, 265, pt=205)
        self.check(w, base='NAANNN', pulls='NAANNN', pointers='NAUNNN', full='NAUNNN')

    def test_named_change(self):
        # command applied at 205 selects TP-20, next selection at 305: C got it
        w = world()
        w.sel['T11'] = [(205, 'TP-20'), (305, 'TP-10')]
        w.command('X1', 'T11', 'TP-20', 205)
        w.wrong('I1', 'T11', 'TP-20', 205, change='X1')
        self.check(w, base='NNANNN', pulls='NNANNN', pointers='NNANNN', full='NNANNN')
        self.check(w, query='plain.sql', base='NNANNN', full='NNANNN')

    def test_named_change_unrecorded(self):
        w = world(unrec=('C',), idle=('B',))
        w.torque_on = 0
        w.sel['T11'] = [(105, 'TP-20'), (305, 'TP-10')]
        w.command('X1', 'T11', 'TP-20', 105)
        w.wrong('I1', 'T11', 'TP-20', 105, change='X1')
        self.check(w, base='NUUNNN', pulls='NNANNN', pointers='NUUNNN', full='NNANNN')

    def test_named_change_without_result(self):
        # no applied/refused row; TP-20 was selected twice.  Only the pointer says which one is meant.
        w = world()
        w.sel['T11'] = [(105, 'TP-20'), (205, 'TP-10'), (305, 'TP-20'), (405, 'TP-10')]
        w.command('X1', 'T11', 'TP-20', 105, result=None)
        w.wrong('I1', 'T11', 'TP-20', 105, change='X1')
        self.check(w, base='NUNUNN', pulls='NUNUNN', pointers='NANNNN', full='NANNNN')

    def test_noticed_on_panel(self):
        # selected by hand at 205, noticed at 280, next selection 305
        w = world()
        w.sel['T11'] = [(205, 'TP-20'), (305, 'TP-10')]
        w.wrong('I1', 'T11', 'TP-20', 205, noticed=260)
        self.check(w, base='NNANNN', pulls='NNANNN', pointers='NNANNN', full='NNANNN')

    def test_noticed_near_a_reselection(self):
        # TP-20 chosen again at 205: two selections of the same program, noticed at 200 written 215
        w = world()
        w.sel['T11'] = [(105, 'TP-20'), (205, 'TP-20'), (305, 'TP-10')]
        w.wrong('I1', 'T11', 'TP-20', 105, noticed=200, wn=215)
        self.check(w, base='NUUNNN', pulls='NUUNNN', pointers='NANNNN', full='NANNNN')
        self.check(w, query='plain.sql', base='NNANNN', pointers='NANNNN')

    def test_noticed_after_restart(self):
        # selection made at 105, session restarts at 205 (count 0, same program): it may go on, never certainly
        w = world()
        w.sessions['T11'] = [(-5, 's1'), (205, 's2')]
        w.sel['T11'] = [(105, 'TP-20'), (305, 'TP-10')]
        w.wrong('I1', 'T11', 'TP-20', 105, noticed=150)
        self.check(w, base='NAUNNN', pulls='NAUNNN', pointers='NAUNNN', full='NAUNNN')

    def test_selection_pointer_wrong(self):
        # pointer names the selection at 305, the command was applied at 105
        w = world()
        w.sel['T11'] = [(105, 'TP-20'), (205, 'TP-10'), (305, 'TP-20'), (405, 'TP-10')]
        w.command('X1', 'T11', 'TP-20', 105)
        w.wrong('I1', 'T11', 'TP-20', 305, change='X1')
        self.check(w, base='NANNNN', pulls='NANNNN', pointers='NUNUNN', full='NUNUNN')

    def test_refused_and_withdrawn(self):
        w = world()
        w.command('X1', 'T11', 'TP-20', 105, result='refused')
        w.wrong('I1', 'T11', 'TP-20', 105, change='X1')
        self.check(w, base='NNNNNN')
        w = world()
        w.tool_check('I1', 'T11', 95, 295)
        w.incidents.append(dict(w.incidents[0], revision=2, status='withdrawn'))
        self.check(w, base='NNNNNN', full='NNNNNN')

    def test_pull_count_missing_at_the_end(self):
        # no pull reading from 220 on: base-like doubt for C's idle run, but full knows toPulls
        w = world(idle=('C',))
        w.nopulls = [('T11', 220, 600)]
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, pulls='NAUNNN', full='NANNNN')
        w = world(unrec=('C',))
        w.torque_on = 0
        w.nopulls = [('T11', 220, 600)]
        w.tool_check('I1', 'T11', 95, 295)
        self.check(w, pulls='NAUNNN', full='NAANNN')

    def test_running_not_read(self):
        # Running is bad 140..198 at B, after its run; an unrecorded run fits there.  Window 170..295.
        w = world()
        w.badrun = [('T11', 140, 198)]
        w.tool_check('I1', 'T11', 170, 295)
        self.check(w, base='NUANNN', pulls='NNANNN', pointers='NUANNN', full='NNANNN')


def random_world(rng):
    w = World(end=700)
    names = 'ABCDEFGH'
    w.visits = {'S1': [], 'S2': []}
    for s, t in (('S1', rng.uniform(3, 20)), ('S2', rng.uniform(3, 60))):
        k = 0
        while t < 640:
            d = rng.uniform(25, 90)
            w.visits[s].append((names[k % 8] if s == 'S1' else names[(k + 6) % 8], t, t + d))
            t += d + rng.choice((0.8, 3, 8, 20))
            k += 1
    # one place at a time: drop S2 visits that overlap the same car's S1 visit
    w.visits['S2'] = [v for v in w.visits['S2'] if not any(u[0] == v[0] and u[1] < v[2] + 1 and v[1] < u[2] + 1 for u in w.visits['S1'])]
    for tool in ('T11', 'T12'):
        runs, starts, last = [], [], -9
        for _, a, b in w.visits['S1']:
            t = a + rng.uniform(0.1, 6)
            while t < b - 4:
                e = min(b - 0.05, t + rng.uniform(2, 14))
                runs.append((t, e))
                x = max(t + rng.choice((0.01, rng.uniform(0, 3))), last + 1.5)
                mode = rng.choices(('normal', 'unrec', 'part', 'idle'), (6, 2, 2, 2))[0]
                while x < e and mode != 'idle':
                    kind = 'unrec' if mode == 'unrec' or (mode == 'part' and rng.random() < .5) else 'norow' if rng.random() < .06 else 'ok'
                    starts.append((x, kind))
                    last = x
                    x += rng.uniform(1.5, 5)
                t = e + rng.uniform(2, 25)
        w.runs[tool], w.starts[tool] = runs, starts
        sel, t = [], rng.uniform(5, 80)
        while t < 690:
            sel.append((t, rng.choice(('TP-10', 'TP-20', 'TP-20', 'TP-30'))))
            t += rng.choice((0.3, 20, 60, 120)) * rng.uniform(.5, 1.5)
        w.sel[tool] = sel
        if rng.random() < .5:
            w.sessions[tool].append((rng.uniform(100, 600), 's2'))
        for _ in range(rng.randrange(4)):
            a = rng.uniform(0, 690)
            rng.choice((w.offline, w.nopulls, w.badrun)).append((tool, a, a + rng.uniform(1, 30)))
    w.torque_on = rng.choice((0, .5, 1.2))
    n = 2 * len(w.visits['S1'])
    w.lost_scans = {('S1', k) for k in range(1, n + 1) if rng.random() < .06}
    w.lag, w.phase = rng.uniform(.1, 3), rng.uniform(.01, .99)
    for c in ('plc-s1', 'tool-s1', 'mes', 'gateway'):
        big = rng.random() < .15
        o1, o2, j = rng.uniform(-.99, .99), rng.uniform(-.99, .99), rng.uniform(0, 700)
        if big:
            o1, o2 = o1 * 30, o2 * 30
            w.clock = [(x, 'unsynced' if x == c else s, t) for x, s, t in w.clock]
        w.offs[c] = lambda t, o1=o1, o2=o2, j=j: o1 if t < j else o2
    truth = {}
    lie = lambda: rng.uniform(-29.9, 29.9)
    for k in range(6):
        tool, iid = rng.choice(('T11', 'T12')), f'I{k}'
        if rng.random() < .5:
            f = rng.uniform(5, 500)
            if rng.random() < .5:
                f = rng.choice(w.starts[tool])[0] + rng.choice((-.05, 0, 0, .05, 1))
            t = f + rng.uniform(20, 180)
            pt = None
            if rng.random() < .15:  # a pointer whose moment cannot be the written one
                pt = max(f + 1, t + rng.choice((-1, 1)) * 75)
            w.tool_check(iid, tool, f, t, wf=f + lie(), wt=t + lie(), pt=pt)
            truth[iid] = (w.truth_tc(tool, f, t), 'right')
            if pt is not None:
                # it shows only when the received row of the number read, or of the next one, is stamped well past the
                # written time; a lost row or a tool clock that is 30 s off leaves the wrong pointer possible
                ses, n, wt = w.session(tool, pt), w.seq(tool, pt), w.incidents[-1]['suspectTo']
                row = {w.seq(tool, x): x for x, k in w.starts[tool] if k == 'ok' and w.session(tool, x) == ses}
                shows = row.get(n, -99) > wt + 33 or row.get(n + 1, 9999) < wt - 33
                sync = ('tool-s1', 'synced', -3600) in w.clock
                truth[iid] = (truth[iid][0], 'shows' if shows and sync else 'hidden')
        else:
            t, p = rng.choice(w.sel[tool])
            end = min([x[0] for x in w.sel[tool] if x[0] > t] or [695])
            if rng.random() < .5:
                w.command(f'X{k}', tool, p, t + rng.uniform(0, 1.9), result=rng.choice(('applied', 'applied', None)))
                w.wrong(iid, tool, p, t, change=f'X{k}')
            else:
                nt = rng.uniform(t, end)
                # the pointer is read at the moment of noticing: after a restart it is the new session's count 0
                w.wrong(iid, tool, p, nt, noticed=nt, wn=nt + lie())
            truth[iid] = (w.truth_wp(tool, t), 'right')
    w.scope = list(names) + ['Z']
    return w, truth


class Soundness(unittest.TestCase):
    def test_random_worlds(self):
        n, first = int(os.environ.get('SQL_SEEDS', '12')), int(os.environ.get('SQL_FIRST', '0'))
        tally, shown = {}, {}
        for seed in range(first, first + n):
            w, truth = random_world(random.Random(seed))
            ans = {b: solve(w, b) for b in BUNDLES}
            for b in BUNDLES:
                for (iid, u), (a, why) in ans[b].items():
                    real, ptr = truth[iid]
                    if ptr == 'hidden' and b in ('pointers', 'full'):
                        continue
                    good_ptr = ptr == 'right'
                    shown[b] = shown.get(b, 0) + (ptr == 'shows')
                    t = tally.setdefault(b, dict(aff=0, rel=0, unk=0, needless=0))
                    t['aff' if a == A else 'rel' if a == N else 'unk'] += 1
                    t['needless'] += a == U and u not in real
                    with self.subTest(seed=seed, bundle=b, incident=iid, unit=u):
                        if a != U:
                            self.assertEqual(a == A, u in real, why)
                        # more records never lose an answer
                        if b != 'base' and good_ptr and ans['base'][(iid, u)][0] != U:
                            self.assertEqual(a, ans['base'][(iid, u)][0])
                        if b == 'full' and good_ptr:
                            for c in ('pulls', 'pointers'):
                                if ans[c][(iid, u)][0] != U:
                                    self.assertEqual(a, ans[c][(iid, u)][0], c)
        print('\n' + '\n'.join(f'{b:9} {t}' for b, t in tally.items()), '\nanswers under a contradicting pointer:', shown.get('full', 0), file=sys.stderr)


class SameBytes(unittest.TestCase):
    def test_threads_jobs_and_row_order(self):
        """The answer file is the same bytes for any thread count, job count and order of the input rows."""
        root = tempfile.mkdtemp(prefix='e40sql', dir=HERE)
        try:
            for seed in range(4):
                w, _ = random_world(random.Random(seed))
                for b in BUNDLES:
                    w.write(root, f'shift{seed}', b)
            for b in BUNDLES:
                pub, mixed = os.path.join(root, b), os.path.join(root, 'mixed-' + b)
                shutil.copytree(pub, mixed)
                rng = random.Random(9)
                for d, _, names in os.walk(mixed):
                    for name in sorted(names):
                        with open(os.path.join(d, name), encoding='utf-8', newline='') as f:
                            lines = f.readlines()
                        head = [] if name.endswith('.jsonl') else lines[:1]
                        body = lines[len(head):]
                        rng.shuffle(body)
                        with open(os.path.join(d, name), 'w', encoding='utf-8', newline='') as f:
                            f.writelines(head + body)
                for q in ('best.sql', 'plain.sql'):
                    out = []
                    for k, (src, threads, jobs) in enumerate(((pub, 1, 1), (pub, 8, 1), (pub, 3, 3), (mixed, 8, 2))):
                        path = os.path.join(root, f'{b}-{q}-{k}.csv')
                        subprocess.run([sys.executable, os.path.join(HERE, 'run.py'), src, path, '--query', q, '--threads', str(threads),
                                        '--jobs', str(jobs)], check=True, stderr=subprocess.DEVNULL)
                        with open(path, 'rb') as f:
                            out.append(f.read())
                    with self.subTest(bundle=b, query=q):
                        self.assertGreater(out[0].count(b'\n'), 100)
                        self.assertNotIn(b'\r', out[0])
                        for k in (1, 2, 3):
                            self.assertTrue(out[0] == out[k], f'run {k} differs')
        finally:
            shutil.rmtree(root)


if __name__ == '__main__':
    unittest.main()
