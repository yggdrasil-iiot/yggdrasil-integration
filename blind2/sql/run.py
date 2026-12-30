"""run.py <public/bundle folder> <answers.csv> [--query best.sql] [--jobs N]

Loads each shift folder into DuckDB (ISO times become integer milliseconds, a missing file becomes an empty
table, nothing else happens here), runs the SQL file and writes shift,incidentId,unit,answer,reason.
"""
import argparse, csv, os, sys, time
from concurrent.futures import ProcessPoolExecutor
import duckdb

T, I, S = 'time', 'int', 'str'
COLS = {
    'equipment': dict(station=S, tool=S, periodMs=I, signalClock=S, resultClock=S),
    'signals': dict(tool=S, signal=S, value=S, sourceTime=T, receivedAt=T, quality=S, session=S, sequence=I),
    'sessions': dict(tool=S, session=S, event=S, sourceTime=T, receivedAt=T),
    'tightenings': dict(tool=S, session=S, sequence=I, startedAt=T, receivedAt=T, program=S, torque=S, result=S),
    'occupancy': dict(eventId=S, unit=S, station=S, step=S, scannedAt=T, receivedAt=T, replaces=S, scanNumber=I),
    'scan_totals': dict(station=S, last=I),
    'commands': dict(commandId=S, changeId=S, tool=S, program=S, event=S, at=T, receivedAt=T),
    'incidents': dict(incidentId=S, revision=I, kind=S, tool=S, suspectFrom=T, suspectTo=T, changeId=S, program=S,
                      noticedAt=T, status=S, receivedAt=T),
    'pulls': dict(tool=S, count=I, sourceTime=T, receivedAt=T, quality=S, session=S, sequence=I),
    'pointers': dict(incidentId=S, fromSession=S, fromSequence=I, fromPulls=I, toSession=S, toSequence=I, toPulls=I,
                     session=S, selectionCount=I),
    'clock': dict(clock=S, status=S, at=T),
    'scope': dict(incidentId=S, unit=S),
}
FILES = {'scan_totals': 'scan-totals.csv', 'commands': 'commands.jsonl'}
OPTIONAL = {'pulls', 'pointers'}
EXPR = {T: """epoch_ms(TRY_CAST(NULLIF("{0}",'') AS TIMESTAMPTZ))""", I: """TRY_CAST(NULLIF("{0}",'') AS BIGINT)""",
        S: """COALESCE("{0}",'')"""}


def load(con, folder, shift):
    for t, cols in COLS.items():
        defs = ', '.join(f'"{c}" {"VARCHAR" if k == S else "BIGINT"}' for c, k in cols.items())
        con.execute(f'CREATE TABLE {t} (shift VARCHAR, {defs})')
        path = os.path.join(folder, FILES.get(t, t + '.csv')).replace('\\', '/')
        if not os.path.exists(path):
            if t not in OPTIONAL:
                print(f'warning: {path} is missing, read as empty', file=sys.stderr)
            continue
        if os.path.getsize(path) == 0:
            continue
        if path.endswith('.jsonl'):
            src = "read_json(?, format='newline_delimited', columns={" + ','.join(f"'{c}':'VARCHAR'" for c in cols) + '})'
        else:
            src = "read_csv(?, header=true, all_varchar=true, delim=',', quote='\"', null_padding=true)"
        sel = ', '.join(EXPR[k].format(c) for c, k in cols.items())
        con.execute(f'INSERT INTO {t} SELECT ?, {sel} FROM {src}', [shift, path])


def statements(sql):
    """Split at ';' that ends a line; comment-only pieces are dropped."""
    for part in sql.replace('\r\n', '\n').split(';\n'):
        if any(l.strip() and not l.strip().startswith('--') for l in part.splitlines()):
            yield part


def solve(task):
    public, shift, query, threads = task
    con = duckdb.connect(':memory:')
    con.execute(f'SET threads={threads}')
    load(con, os.path.join(public, shift), shift)
    with open(query, encoding='utf-8') as f:
        cur = None
        for st in statements(f.read()):
            cur = con.execute(st)
    rows = cur.fetchall()
    con.close()
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('public')
    ap.add_argument('answers')
    ap.add_argument('--query', default='best.sql')
    ap.add_argument('--jobs', type=int, default=1)
    ap.add_argument('--threads', type=int, default=2)
    a = ap.parse_args()
    q = a.query if os.path.exists(a.query) else os.path.join(os.path.dirname(os.path.abspath(__file__)), a.query)
    t0 = time.time()
    shifts = sorted(d for d in os.listdir(a.public) if os.path.isdir(os.path.join(a.public, d)))
    tasks = [(a.public, s, q, a.threads) for s in shifts]
    if a.jobs > 1:
        with ProcessPoolExecutor(a.jobs) as ex:
            parts = list(ex.map(solve, tasks))
    else:
        parts = [solve(t) for t in tasks]
    n = 0
    with open(a.answers, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, lineterminator='\n')
        w.writerow(['shift', 'incidentId', 'unit', 'answer', 'reason'])
        for rows in parts:
            w.writerows(rows)
            n += len(rows)
    print(f'{len(shifts)} shifts, {n} answers, {time.time() - t0:.1f}s', file=sys.stderr)


if __name__ == '__main__':
    main()
