"""run.py <public/bundle folder> <out.csv> [--query best.sql] [--jobs N]

Loads each shift folder into DuckDB (ISO times become integer milliseconds, a missing file becomes an empty table,
`files` lists the ones that exist; nothing else happens here), runs the SQL file and writes the answer columns of
SPEC section 4.
"""
import argparse, csv, os, sys, time
from concurrent.futures import ProcessPoolExecutor
import duckdb

T, I, S = 'time', 'int', 'str'
COLS = {
    'line': dict(station=S, position=I, bufferBefore=I),
    'scans': dict(unit=S, station=S, step=S, scannedAt=T, scanNumber=I),
    'scan-totals': dict(station=S, last=I),
    'work': dict(station=S, unit=S, step=S, at=T, workNumber=I),
    'work-totals': dict(station=S, last=I),
    'states': dict(station=S, code=S, quality=S, at=T, stateNumber=I),
    'state-totals': dict(station=S, last=I),
    'codes': {'version': S, 'code': S, 'state': S, 'from': T},
    'calendar': {'kind': S, 'from': T, 'to': T},
    'orders': dict(unit=S, model=S, releasedAt=T),
    'changes': dict(changeId=S, station=S, event=S, at=T, changeNumber=I),
    'change-totals': dict(last=I),
    'settings': dict(station=S, count=I, at=T),
    'clock': dict(clock=S, status=S, at=T),
    'moments': dict(momentId=S, station=S, at=T),
    'windows': {'windowId': S, 'from': T, 'to': T},
    'shifts': dict(shiftId=S),
    'comparisons': dict(comparisonId=S, changeId=S, beforeFrom=T, beforeTo=T, afterFrom=T, afterTo=T),
}
OUT = ['shift', 'question', 'answer', 'from', 'to', 'after', 'before', 'codes', 'reason']
EXPR = {T: """epoch_ms(TRY_CAST(NULLIF("{0}",'') AS TIMESTAMPTZ))""", I: """TRY_CAST(NULLIF("{0}",'') AS BIGINT)""",
        S: """COALESCE("{0}",'')"""}


def load(con, folder):
    con.execute('CREATE TABLE files (name VARCHAR)')
    for t, cols in COLS.items():
        name = t.replace('-', '_')
        con.execute('CREATE TABLE %s (%s)' % (name, ', '.join(
            f'"{c}" {"VARCHAR" if k == S else "BIGINT"}' for c, k in cols.items())))
        path = os.path.join(folder, t + '.csv').replace('\\', '/')
        if not os.path.exists(path):
            continue
        con.execute('INSERT INTO files VALUES (?)', [name])
        if os.path.getsize(path) == 0:
            continue
        with open(path, encoding='utf-8', newline='') as f:
            rows = list(csv.reader(f))
        head, rows = rows[0], [r for r in rows[1:] if r]
        if not rows:
            continue
        data = {c: [r[head.index(c)] if c in head and head.index(c) < len(r) else '' for r in rows] for c in cols}
        sel = ', '.join(EXPR[k].format(c) for c, k in cols.items())
        lists = ', '.join(f'unnest(${i + 1}::VARCHAR[]) AS "{c}"' for i, c in enumerate(cols))
        con.execute(f'INSERT INTO {name} SELECT {sel} FROM (SELECT {lists})', [data[c] for c in cols])


def statements(sql):
    """Split at ';' that ends a line; comment-only pieces are dropped."""
    for part in sql.replace('\r\n', '\n').split(';\n'):
        if any(l.strip() and not l.strip().startswith('--') for l in part.splitlines()):
            yield part


def connect(folder, query, threads=1):
    con = duckdb.connect(':memory:')
    con.execute(f"SET threads={threads}")
    con.execute("SET TimeZone='UTC'")
    load(con, folder)
    cur = None
    with open(query, encoding='utf-8') as f:
        for st in statements(f.read()):
            cur = con.execute(st)
    return con, cur


def solve(task):
    public, shift, query, threads = task
    con, cur = connect(os.path.join(public, shift), query, threads)
    rows = [(shift,) + r for r in cur.fetchall()]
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
    if a.jobs > 1:
        with ProcessPoolExecutor(a.jobs) as ex:
            parts = list(ex.map(solve, tasks, chunksize=2))
    else:
        parts = [solve(t) for t in tasks]
    with open(a.answers, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, lineterminator='\n')
        w.writerow(OUT)
        for rows in parts:
            w.writerows(['' if v is None else v for v in r] for r in rows)
    print(f'{len(shifts)} shifts, {sum(map(len, parts))} answers, {time.time() - t0:.1f}s', file=sys.stderr)


if __name__ == '__main__':
    main()
