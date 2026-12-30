"""run.py <public folder> <answers.csv> [--query best.sql] [--db file]

Loads every shift folder under <public folder> into DuckDB (or SQLite-free: DuckDB only),
turning ISO times into integer milliseconds since the epoch and nothing else,
runs the query and writes shift,incidentId,unit,answer,reason.
All reasoning is in the SQL file.
"""
import sys, os, json, csv, argparse, time
import duckdb

TIMECOLS = {
    'equipment': [], 'signals': ['sourceTime', 'receivedAt'], 'sessions': ['sourceTime', 'receivedAt'],
    'tightenings': ['startedAt', 'receivedAt'], 'occupancy': ['scannedAt', 'receivedAt'],
    'scan_totals': [], 'commands': ['at', 'receivedAt'],
    'incidents': ['suspectFrom', 'suspectTo', 'noticedAt', 'receivedAt'], 'clock': ['at'], 'scope': [],
}
COLS = {
    'equipment': ['station', 'tool', 'periodMs', 'signalClock', 'resultClock'],
    'signals': ['tool', 'signal', 'value', 'sourceTime', 'receivedAt', 'quality', 'session', 'sequence'],
    'sessions': ['tool', 'session', 'event', 'sourceTime', 'receivedAt'],
    'tightenings': ['tool', 'session', 'sequence', 'startedAt', 'receivedAt', 'program', 'torque', 'result'],
    'occupancy': ['eventId', 'unit', 'station', 'step', 'scannedAt', 'receivedAt', 'replaces', 'scanNumber'],
    'scan_totals': ['station', 'last'],
    'commands': ['commandId', 'changeId', 'tool', 'program', 'event', 'at', 'receivedAt'],
    'incidents': ['incidentId', 'revision', 'kind', 'tool', 'suspectFrom', 'suspectTo', 'changeId', 'program',
                  'noticedAt', 'status', 'receivedAt'],
    'clock': ['clock', 'status', 'at'],
    'scope': ['incidentId', 'unit'],
}
INTCOLS = {'equipment': ['periodMs'], 'signals': ['sequence'], 'tightenings': ['sequence'],
           'occupancy': ['scanNumber'], 'scan_totals': ['last'], 'incidents': ['revision']}
FILES = {'scan_totals': 'scan-totals.csv', 'commands': 'commands.jsonl'}


def ms(col):
    return f"epoch_ms(TRY_CAST(NULLIF({col},'') AS TIMESTAMPTZ))"


def load(con, public):
    shifts = sorted(d for d in os.listdir(public) if os.path.isdir(os.path.join(public, d)))
    for t, cols in COLS.items():
        defs = []
        for c in cols:
            ty = 'BIGINT' if (c in TIMECOLS[t] or c in INTCOLS.get(t, [])) else 'VARCHAR'
            defs.append(f'"{c}" {ty}')
        con.execute(f'CREATE TABLE {t} (shift VARCHAR, {", ".join(defs)})')
    for s in shifts:
        for t, cols in COLS.items():
            path = os.path.join(public, s, FILES.get(t, t + '.csv')).replace('\\', '/')
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                continue
            if path.endswith('.jsonl'):
                src = ("read_json(?, format='newline_delimited', columns={" +
                       ",".join(f"'{c}':'VARCHAR'" for c in cols) + "})")
            else:
                src = "read_csv(?, header=true, all_varchar=true, delim=',', quote='\"', null_padding=true)"
            sel = []
            for c in cols:
                if c in TIMECOLS[t]:
                    sel.append(ms(f'"{c}"'))
                elif c in INTCOLS.get(t, []):
                    sel.append(f"""TRY_CAST(NULLIF("{c}",'') AS BIGINT)""")
                else:
                    sel.append(f"""COALESCE("{c}",'')""")
            con.execute(f'INSERT INTO {t} SELECT ?, {", ".join(sel)} FROM {src}', [s, path])
    return shifts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('public')
    ap.add_argument('answers')
    ap.add_argument('--query', default='best.sql')
    ap.add_argument('--db', default=':memory:')
    ap.add_argument('--threads', type=int, default=3)
    a = ap.parse_args()
    t0 = time.time()
    fresh = a.db == ':memory:' or not os.path.exists(a.db)
    con = duckdb.connect(a.db)
    con.execute(f'SET threads={a.threads}')
    if fresh:
        shifts = load(con, a.public)
    else:
        shifts = [r[0] for r in con.execute('select distinct shift from scope order by 1').fetchall()]
    t1 = time.time()
    here = os.path.dirname(os.path.abspath(__file__))
    q = a.query if os.path.exists(a.query) else os.path.join(here, a.query)
    sql = open(q, encoding='utf-8').read()
    stmts = [x.strip() for x in sql.split(';\n') if x.strip() and not all(
        l.strip().startswith('--') or not l.strip() for l in x.splitlines())]
    cur = None
    for st in stmts:
        cur = con.execute(st)
    rows = cur.fetchall()
    with open(a.answers, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, lineterminator='\n')
        w.writerow(['shift', 'incidentId', 'unit', 'answer', 'reason'])
        w.writerows(rows)
    t2 = time.time()
    print(f'{len(shifts)} shifts, {len(rows)} answers; load {t1 - t0:.1f}s, query {t2 - t1:.1f}s', file=sys.stderr)


if __name__ == '__main__':
    main()
