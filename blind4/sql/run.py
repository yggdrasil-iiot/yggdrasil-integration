"""run.py <public/set folder> <answers.csv> [--query best.sql] [--jobs N]

Loads each shift folder into DuckDB (ISO times become integer milliseconds, a missing file becomes an empty
table, nothing else happens here), runs the SQL file and writes shift,incidentId,unit,answer,reason.
"""
import argparse, csv, os, sys, time
from concurrent.futures import ProcessPoolExecutor
import duckdb

T, I, S = 'time', 'int', 'str'
COLS = {
    'equipment': dict(station=S, tool=S, periodMs=I, signalClock=S, resultClock=S),
    'signals': dict(tool=S, value=S, sourceTime=T, receivedAt=T, quality=S, session=S, sequence=I),
    'sessions': dict(tool=S, session=S, event=S, sourceTime=T, receivedAt=T),
    'tightenings': dict(tool=S, session=S, sequence=I, startedAt=T, receivedAt=T, program=S, torque=S, result=S),
    'occupancy': dict(eventId=S, unit=S, station=S, step=S, scannedAt=T, receivedAt=T, replaces=S, scanNumber=I),
    'scan_totals': dict(station=S, last=I),
    # withdrawnAt stays text: any non-empty value means "withdrawn", parsable or not
    'checks': dict(checkId=S, checkNumber=I, tool=S, asset=S, outcome=S, startedAt=T, endedAt=T, recordedAt=T,
                   withdrawnAt=S, observedAt=T, cycles=I, cyclesAt=T, quality=S, productInstanceUri=S, serialNumber=S),
    'breaks': dict(breakId=S, tool=S, asset=S, happenedFrom=T, happenedTo=T, status=S, reportedAt=T),
    'cyc': dict(tool=S, cycles=I, sourceTime=T, receivedAt=T, quality=S, session=S, sequence=I),
    'incidents': dict(incidentId=S, revision=I, tool=S, failedCheck=S, status=S, receivedAt=T),
    'clock': dict(clock=S, status=S, at=T),
    'scope': dict(incidentId=S, unit=S),
}
FILES = {'scan_totals': 'scan-totals.csv', 'cyc': 'cycles.csv'}
OPTIONAL = {'breaks', 'cyc'}
EXPR = {T: """epoch_ms(TRY_CAST(NULLIF("{0}",'') AS TIMESTAMPTZ))""", I: """TRY_CAST(NULLIF("{0}",'') AS BIGINT)""",
        S: """COALESCE("{0}",'')"""}


def create(con):
    for t, cols in COLS.items():
        defs = ', '.join(f'"{c}" {"VARCHAR" if k == S else "BIGINT"}' for c, k in cols.items())
        con.execute(f'CREATE TABLE {t} (shift VARCHAR, {defs})')


def load(con, folder, shift):
    for t, cols in COLS.items():
        path = os.path.join(folder, FILES.get(t, t + '.csv')).replace('\\', '/')
        if not os.path.exists(path):
            if t not in OPTIONAL:
                print(f'warning: {path} is missing, read as empty', file=sys.stderr)
            continue
        if os.path.getsize(path) == 0:
            continue
        with open(path, encoding='utf-8', newline='') as f:
            head = next(csv.reader(f), [])
        if not head:
            continue
        names = ', '.join("'%s': 'VARCHAR'" % h.replace("'", "''") for h in head)
        src = ("read_csv(?, header=true, auto_detect=false, delim=',', quote='\"', escape='\"', null_padding=true, "
               "columns={" + names + "})")
        sel = ', '.join(EXPR[k].format(c) if c in head else 'NULL' if k != S else "''" for c, k in cols.items())
        con.execute(f'INSERT INTO {t} SELECT ?, {sel} FROM {src}', [shift, path])


def statements(sql):
    """Split at ';' that ends a line; comment-only pieces are dropped."""
    for part in sql.replace('\r\n', '\n').split(';\n'):
        if any(l.strip() and not l.strip().startswith('--') for l in part.splitlines()):
            yield part


def run_sql(con, query):
    with open(query, encoding='utf-8') as f:
        cur = None
        for st in statements(f.read()):
            cur = con.execute(st)
    return cur.fetchall()


def solve(task):
    public, shift, query, threads = task
    con = duckdb.connect(':memory:')
    con.execute(f'SET threads={threads}')
    create(con)
    load(con, os.path.join(public, shift), shift)
    rows = run_sql(con, query)
    con.close()
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('public')
    ap.add_argument('answers')
    ap.add_argument('--query', default='best.sql')
    ap.add_argument('--jobs', type=int, default=1)
    ap.add_argument('--threads', type=int, default=1)
    a = ap.parse_args()
    q = a.query if os.path.exists(a.query) else os.path.join(os.path.dirname(os.path.abspath(__file__)), a.query)
    t0 = time.time()
    shifts = sorted(d for d in os.listdir(a.public) if os.path.isdir(os.path.join(a.public, d)))
    tasks = [(a.public, s, q, a.threads) for s in shifts]
    jobs = max(1, min(a.jobs, 3))
    if jobs > 1:
        with ProcessPoolExecutor(jobs) as ex:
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
