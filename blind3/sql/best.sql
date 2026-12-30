-- best.sql: one shift folder, any bundle. All times are integer milliseconds.
-- Parts: 0 clocks and helpers, 1 time bounds of every arrival/finish/departure, 2 moments, 3 replay of the line for
-- windows and shifts, 4 comparisons. Parts 1, 2 and 4 are proofs; part 3 is an estimate.
-- Output: question, answer, from, to, after, before, codes, reason   (run.py puts the shift in front)

-- ---------------------------------------------------------------------------------------------- 0 helpers
CREATE MACRO inf() AS 9000000000000000;
CREATE MACRO iso(ms) AS strftime(make_timestamp(ms * 1000), '%Y-%m-%dT%H:%M:%S.%gZ');
CREATE MACRO has(f) AS EXISTS (FROM files WHERE name = f);

-- Stretches in which a clock may be 30 s off. A clock can jump when its status changes, so a written time up to a
-- minute away from an unsynced stretch may still have been written inside it. Before its first status row: unsynced.
CREATE TABLE unsync AS
SELECT clock, p, q FROM (
  SELECT clock, status, "at" - 60000 AS p, coalesce(lead("at") OVER (PARTITION BY clock ORDER BY rowid), inf()) + 60000 AS q
  FROM clock) WHERE status <> 'synced'
UNION ALL SELECT c, 0, coalesce((SELECT min("at") FROM clock WHERE clock = c), inf()) FROM unnest(['mes', 'plc', 'gateway']) t(c);
SET VARIABLE u_mes = (SELECT list({'p': p, 'q': q}) FROM unsync WHERE clock = 'mes');
SET VARIABLE u_plc = (SELECT list({'p': p, 'q': q}) FROM unsync WHERE clock = 'plc');
SET VARIABLE u_gw = (SELECT list({'p': p, 'q': q}) FROM unsync WHERE clock = 'gateway');
SET VARIABLE cal = (SELECT count(*) > 0 FROM files WHERE name = 'calendar');
SET VARIABLE stops = (SELECT coalesce(list({'p': "from", 'q': "to"}), []::STRUCT(p BIGINT, q BIGINT)[]) FROM calendar);
CREATE MACRO er(l, x) AS CASE WHEN len(list_filter(l, lambda i: x >= i.p AND x < i.q)) > 0 THEN 30000 ELSE 1000 END;
-- m ms of moving after / before x, planned stops added (they freeze moves)
CREATE MACRO fwd(x, m) AS x + m + coalesce(list_sum(list_transform(getvariable('stops'), lambda i: CASE WHEN i.q > x AND i.p < x + m THEN i.q - i.p ELSE 0 END)), 0)::BIGINT;
CREATE MACRO bwd(x, m) AS x - m - coalesce(list_sum(list_transform(getvariable('stops'), lambda i: CASE WHEN i.q > x - m AND i.p < x THEN i.q - i.p ELSE 0 END)), 0)::BIGINT;

CREATE TABLE st AS
SELECT station, position AS s, coalesce(bufferBefore, 0) AS c, max(position) OVER () AS smax,
       (SELECT max(last) FROM scan_totals t WHERE t.station = line.station) AS slast,
       (SELECT max(last) FROM work_totals t WHERE t.station = line.station) AS wlast
FROM line;

-- ---------------------------------------------------------------------------------------------- 1 bounds
-- Arrivals and departures alternate, and nobody overtakes: scan number 2k-1 is the arrival and 2k the departure of the
-- k-th car at every station; work number 2k-1 is its start (the same instant as the arrival) and 2k its finish.
CREATE TABLE sr AS SELECT s, (scanNumber + 1) // 2 AS k, scanNumber % 2 AS odd, scannedAt AS x, unit,
  er(getvariable('u_mes'), scannedAt) AS e FROM scans JOIN st USING (station);
CREATE TABLE wr AS SELECT s, (workNumber + 1) // 2 AS k, workNumber % 2 AS odd, "at" AS x, unit,
  er(getvariable('u_plc'), "at") AS e FROM work JOIN st USING (station);

CREATE TABLE car AS
SELECT k, u.unit, o.model, o.releasedAt AS rel, er(getvariable('u_mes'), o.releasedAt) AS rele
FROM (SELECT unnest(generate_series(1, (SELECT coalesce(max((greatest(slast, coalesce(wlast, 0)) + 1) // 2), 0) FROM st))) AS k)
LEFT JOIN (SELECT k, min(unit) AS unit FROM (SELECT k, unit FROM sr UNION ALL SELECT k, unit FROM wr) GROUP BY k) u USING (k)
LEFT JOIN orders o ON o.unit = u.unit;

CREATE TABLE ev AS
SELECT st.s, st.c, smax, car.k, sa.x AS sa, sd.x AS sd, ws.x AS ws, wf.x AS wf, car.unit, model, rel, rele,
  CASE WHEN 2 * car.k - 1 > slast THEN inf() ELSE greatest(0, coalesce(sa.x - sa.e, 0), coalesce(ws.x - ws.e, 0)) END::BIGINT AS alo,
  CASE WHEN 2 * car.k - 1 > slast THEN inf() ELSE least(inf(), coalesce(sa.x + sa.e, inf()), coalesce(ws.x + ws.e, inf())) END::BIGINT AS ahi,
  CASE WHEN 2 * car.k > wlast THEN inf() ELSE coalesce(wf.x - wf.e, 0) END::BIGINT AS flo,
  CASE WHEN 2 * car.k > wlast THEN inf() ELSE coalesce(wf.x + wf.e, inf()) END::BIGINT AS fhi,
  CASE WHEN 2 * car.k > slast THEN inf() ELSE coalesce(sd.x - sd.e, 0) END::BIGINT AS dlo,
  CASE WHEN 2 * car.k > slast THEN inf() ELSE coalesce(sd.x + sd.e, inf()) END::BIGINT AS dhi
FROM st CROSS JOIN car
LEFT JOIN sr sa ON sa.s = st.s AND sa.k = car.k AND sa.odd = 1 LEFT JOIN sr sd ON sd.s = st.s AND sd.k = car.k AND sd.odd = 0
LEFT JOIN wr ws ON ws.s = st.s AND ws.k = car.k AND ws.odd = 1 LEFT JOIN wr wf ON wf.s = st.s AND wf.k = car.k AND wf.odd = 0;

-- States: row n holds from its time to the time of row n+1. Missing rows get the bounds of their neighbours.
CREATE TABLE sg AS
WITH r AS (
  SELECT s, n, x.code, x.quality, x."at", er(getvariable('u_plc'), x."at") AS e, last
  FROM (SELECT s, station, last, unnest(generate_series(0, last)) AS n FROM st JOIN state_totals USING (station)) g
  LEFT JOIN states x ON x.station = g.station AND x.stateNumber = g.n
), b AS (
  SELECT *, coalesce(max("at" - e) OVER (PARTITION BY s ORDER BY n), 0) AS lo,
         coalesce(min("at" + e) OVER (PARTITION BY s ORDER BY n DESC), inf()) AS hi FROM r
)
SELECT s, n, "at", CASE WHEN quality = 'good' THEN code END AS code, lo, hi,
  coalesce(lead(lo) OVER w, inf()) AS nlo, coalesce(lead(hi) OVER w, inf()) AS nhi
FROM b WINDOW w AS (PARTITION BY s ORDER BY n);

-- meaning of a code: from its row until the next row of the same code
CREATE TABLE mean AS
SELECT code, state, "from" AS p, coalesce(lead("from") OVER (PARTITION BY code ORDER BY "from", rowid), inf()) AS q,
  lag(state) OVER (PARTITION BY code ORDER BY "from", rowid) AS was
FROM codes;

-- One Executing row is the work of one car: that car was there and not finished until the row ended.
CREATE TABLE exec AS
SELECT s, lo, hi, greatest(lo, CASE WHEN nlo < inf() AND EXISTS (FROM states x JOIN st USING (station) WHERE st.s = sg.s AND x.stateNumber = sg.n + 1)
  THEN nlo END) AS until
FROM sg WHERE code IS NOT NULL
  AND (SELECT count(DISTINCT state) = 1 AND min(state) = 'Executing' FROM mean m WHERE m.code = sg.code AND m.p < sg.nhi + 60000 AND m.q > sg.lo - 60000);

PREPARE tighten AS
UPDATE ev SET alo = n.alo, ahi = n.ahi, flo = n.flo, fhi = n.fhi, dlo = n.dlo, dhi = n.dhi
FROM (
  SELECT e.s, e.k,
    greatest(e.alo, pd.dlo + 2000, up.dlo + 2000, CASE WHEN e.s = 1 THEN e.rel - e.rele END) AS alo,
    CASE WHEN e.alo >= inf() THEN e.ahi ELSE least(e.ahi, e.fhi,
      CASE WHEN NOT getvariable('cal') THEN NULL
           WHEN e.s = 1 THEN fwd(greatest(e.rel + e.rele, coalesce(pd.dhi, 0)), 6000)
           ELSE fwd(greatest(up.dhi + CASE WHEN e.c > 0 THEN 6000 ELSE 0 END, coalesce(pd.dhi, 0)), 6000) END) END AS ahi,
    -- a car that left later than its place ahead became free had only just finished
    greatest(e.flo, e.alo, CASE WHEN e.dlo > g.ghi THEN e.dlo END) AS flo,
    CASE WHEN e.flo >= inf() THEN e.fhi ELSE least(e.fhi, e.dhi) END AS fhi,
    greatest(e.dlo, e.flo, fr.dlo,
      CASE WHEN bk.dlo > bk.fhi AND bk.dlo < inf() AND e.c = 0 THEN bk.dlo END,
      CASE WHEN getvariable('cal') AND dn.alo < inf() AND dn.c = 0 THEN bwd(dn.alo, 6000) END,
      CASE WHEN getvariable('cal') AND dn.alo < inf() AND dn.c > 0 AND bwd(dn.alo, 6000) > coalesce(fr2.dhi, 0) THEN bwd(dn.alo, 12000) END) AS dlo,
    CASE WHEN e.dlo >= inf() THEN e.dhi ELSE least(e.dhi, nc.ahi - 2000, dn.ahi - 2000, greatest(e.fhi, g.ghi),
      CASE WHEN e.c = 0 OR bk.k IS NOT NULL THEN bk.dhi END) END AS dhi
  FROM ev e
  LEFT JOIN ev pd ON pd.s = e.s AND pd.k = e.k - 1
  LEFT JOIN ev nc ON nc.s = e.s AND nc.k = e.k + 1
  LEFT JOIN ev up ON up.s = e.s - 1 AND up.k = e.k
  LEFT JOIN ev dn ON dn.s = e.s + 1 AND dn.k = e.k
  LEFT JOIN st nx ON nx.s = e.s + 1
  LEFT JOIN ev fr ON fr.s = e.s + 1 AND fr.k = e.k - 1 - nx.c          -- must have left before e.k can go ahead
  LEFT JOIN ev fr2 ON fr2.s = e.s + 1 AND fr2.k = e.k - 1
  LEFT JOIN ev fx ON fx.s = e.s + 1 AND fx.k = e.k - nx.c              -- its arrival frees a buffer place
  LEFT JOIN ev bk ON bk.s = e.s - 1 AND bk.k = e.k + 1 + e.c           -- the car that needs e.k gone
  CROSS JOIN LATERAL (SELECT CASE WHEN nx.s IS NULL THEN 0 WHEN nx.c = 0 THEN coalesce(fr.dhi, 0)
    WHEN fx.ahi >= inf() THEN inf() ELSE coalesce(fx.ahi - 2000, 0) END AS ghi) g
) n
WHERE ev.s = n.s AND ev.k = n.k;

EXECUTE tighten;
EXECUTE tighten;
EXECUTE tighten;
UPDATE ev SET ahi = least(ahi, n.hi), flo = greatest(flo, n.until) FROM (
  SELECT x.s, min(e.k) AS k, min(x.hi) AS hi, max(x.until) AS until
  FROM exec x JOIN ev e ON e.s = x.s AND e.alo <= x.hi AND e.fhi >= x.until
  GROUP BY x.s, x.lo HAVING count(*) = 1) n
WHERE ev.s = n.s AND ev.k = n.k AND ev.fhi < inf();
EXECUTE tighten;
EXECUTE tighten;
EXECUTE tighten;

-- ---------------------------------------------------------------------------------------------- 2 moments
CREATE TABLE a_moment AS
WITH q AS (SELECT momentId, s, "at" AS t FROM moments JOIN st USING (station)
), c AS (                                                     -- what the cars allow
  SELECT momentId, any_value(t) AS t, any_value(q.s) AS s,
    NOT coalesce(bool_or(ahi <= t AND dlo > t), false) AS can_empty,
    coalesce(bool_or(alo <= t AND fhi > t), false) AS can_work,
    coalesce(bool_or(flo <= t AND dhi > t), false) AS can_wait
  FROM q LEFT JOIN ev ON ev.s = q.s AND alo <= t AND dhi > t GROUP BY momentId
), z AS (                                                     -- what the states allow
  SELECT momentId, coalesce(bool_or(o), true) AS oos, coalesce(bool_or(x), true) AS exe, coalesce(bool_or(i), true) AS idle
  FROM (
    SELECT momentId, m.state IS NULL OR m.state = 'OutOfService' AS o, m.state IS NULL OR m.state = 'Executing' AS x,
           m.state IS NULL OR m.state = 'NotExecuting' AS i
    FROM c LEFT JOIN sg ON sg.s = c.s AND sg.lo <= t AND sg.nhi > t
    LEFT JOIN mean m ON m.code = sg.code AND m.p <= t + 1000 AND m.q > t - 1000)
  GROUP BY momentId
), r AS (
  SELECT momentId, can_empty AND (oos OR idle) AS e, can_work AND (exe OR idle) AS w, can_wait AND (oos OR idle) AS o, can_work AND oos AS d
  FROM c JOIN z USING (momentId)
)
SELECT momentId AS question,
  CASE WHEN e::INT + w::INT + o::INT + d::INT <> 1 THEN 'unknown' WHEN e THEN 'empty' WHEN w THEN 'working' WHEN o THEN 'waiting-out' ELSE 'down' END AS answer,
  concat_ws(' ', 'possible:', CASE WHEN e THEN 'empty' END, CASE WHEN w THEN 'working' END, CASE WHEN o THEN 'waiting-out' END, CASE WHEN d THEN 'down' END) AS reason
FROM r;

-- ---------------------------------------------------------------------------------------------- 3 replay
-- Point times. Everything is put on the mes clock: a finish is moved by the usual distance (local median) between the
-- two clocks, measured where both write the same instant (arrival = start, last station: departure = finish). While
-- mes is unsynced and plc is not, plc time is kept instead.
CREATE TABLE gapx AS
SELECT x, median(d) OVER (ORDER BY x RANGE BETWEEN 90000 PRECEDING AND 90000 FOLLOWING) AS d
FROM (SELECT sa AS x, ws - sa AS d FROM ev WHERE sa IS NOT NULL AND ws IS NOT NULL
      UNION ALL SELECT sd, wf - sd FROM ev WHERE s = smax AND sd IS NOT NULL AND wf IS NOT NULL);
CREATE TABLE gapy AS SELECT x + d AS x, d FROM gapx;

CREATE TABLE pr AS
SELECT 'm' || odd AS what, s, k,
  x + CASE WHEN e > 1000 AND er(getvariable('u_plc'), x + d) = 1000 THEN d ELSE 0 END AS t
FROM (SELECT sr.*, coalesce(g.d, 0) AS d FROM sr ASOF LEFT JOIN gapx g ON sr.x >= g.x)
UNION ALL
SELECT 'p' || odd, s, k, x - CASE WHEN e = 1000 AND er(getvariable('u_mes'), x - d) > 1000 THEN 0 ELSE d END
FROM (SELECT wr.*, coalesce(g.d, 0) AS d FROM wr ASOF LEFT JOIN gapy g ON wr.x >= g.x);

CREATE MACRO clip(x, lo, hi) AS CASE WHEN lo >= inf() THEN inf() WHEN lo > hi THEN x ELSE least(hi, greatest(lo, x)) END;
CREATE MACRO mid(lo, hi) AS CASE WHEN hi >= inf() THEN lo + 5000 ELSE (lo + hi) / 2 END;

CREATE TABLE p0 AS
SELECT ev.*, m1.t AS a0, m0.t AS d0, q1.t AS w0, q0.t AS f0 FROM ev
LEFT JOIN pr m1 ON m1.what = 'm1' AND m1.s = ev.s AND m1.k = ev.k LEFT JOIN pr m0 ON m0.what = 'm0' AND m0.s = ev.s AND m0.k = ev.k
LEFT JOIN pr q1 ON q1.what = 'p1' AND q1.s = ev.s AND q1.k = ev.k LEFT JOIN pr q0 ON q0.what = 'p0' AND q0.s = ev.s AND q0.k = ev.k;

CREATE TABLE p1 AS
SELECT e.s, e.k, e.c, e.smax, e.flo, e.fhi, e.rel, e.f0,
  clip(coalesce(e.a0, e.w0, greatest(up.d0, pd.d0) + 4000, mid(e.alo, e.ahi)), e.alo, e.ahi)::DOUBLE AS a,
  clip(coalesce(e.d0, CASE WHEN e.s = e.smax THEN e.f0 WHEN dn.c = 0 THEN coalesce(dn.a0, dn.w0) - 4000 END, mid(e.dlo, e.dhi)), e.dlo, e.dhi)::DOUBLE AS d
FROM p0 e LEFT JOIN p0 pd ON pd.s = e.s AND pd.k = e.k - 1 LEFT JOIN p0 up ON up.s = e.s - 1 AND up.k = e.k
LEFT JOIN p0 dn ON dn.s = e.s + 1 AND dn.k = e.k;

-- free: when the place ahead became free; x: when the car left the buffer before this station
CREATE TABLE p2 AS
SELECT e.*, CASE WHEN nx.s IS NULL THEN 0 WHEN nx.c = 0 THEN coalesce(fr.d, 0) ELSE coalesce(greatest(b.d, fb.d), b.d, 0) END AS free
FROM p1 e LEFT JOIN st nx ON nx.s = e.s + 1
LEFT JOIN p1 fr ON fr.s = e.s + 1 AND fr.k = e.k - 1
LEFT JOIN p1 b ON b.s = e.s AND b.k = e.k - nx.c
LEFT JOIN p1 fb ON fb.s = e.s + 1 AND fb.k = e.k - nx.c - 1;

-- Finish: written; else the departure if nothing was in the way; else the arrival plus the usual time of the cars
-- around it that were not held up. Those are the slow ones (the quick ones finished early and had to wait), so with a
-- share p of cars not held up, a lower rank than the median is taken, and up to 15% off.
CREATE TABLE usual AS
SELECT e.s, e.k, list_sort(list(o.d - o.a))[1 + floor((count(*) - 1) * 0.5 * e.p)::BIGINT] * (1 - 0.15 * (1 - e.p)) AS dur
FROM (SELECT x.*, avg(CASE WHEN d - free > 1500 THEN 1.0 ELSE 0 END) OVER (PARTITION BY s ORDER BY k ROWS BETWEEN 40 PRECEDING AND 40 FOLLOWING) AS p FROM p2 x) e
JOIN p2 o ON o.s = e.s AND o.k BETWEEN e.k - 40 AND e.k + 40 AND o.d < inf() AND o.d - o.free > 1500
WHERE e.f0 IS NULL AND e.d - e.free <= 1500 GROUP BY e.s, e.k, e.p;
CREATE TABLE usual_all AS SELECT s, median(d - a) AS dur FROM p2 WHERE d < inf() AND d - free > 1500 GROUP BY s;

CREATE TABLE p3 AS
SELECT p.s, p.k, a, d, rel, least(d, greatest(a, CASE
    WHEN s = smax THEN d WHEN f0 IS NOT NULL THEN clip(f0, flo, fhi) WHEN d >= inf() THEN inf() WHEN d - free > 1500 THEN d
    ELSE clip(a + coalesce(u.dur, z.dur, (d - a) * 0.85), flo, fhi) END)) AS f
FROM p2 p LEFT JOIN usual u USING (s, k) LEFT JOIN usual_all z USING (s);

-- One row per car: times a/f/d, work w and move m at each of the five stations (S3 has 3 places before it, S5 has 2).
CREATE TABLE wide AS
SELECT k, any_value(rel) AS rel,
  max(a) FILTER (s = 1) AS a1, max(a) FILTER (s = 2) AS a2, max(a) FILTER (s = 3) AS a3, max(a) FILTER (s = 4) AS a4, max(a) FILTER (s = 5) AS a5,
  max(f) FILTER (s = 1) AS f1, max(f) FILTER (s = 2) AS f2, max(f) FILTER (s = 3) AS f3, max(f) FILTER (s = 4) AS f4, max(f) FILTER (s = 5) AS f5,
  max(d) FILTER (s = 1) AS d1, max(d) FILTER (s = 2) AS d2, max(d) FILTER (s = 3) AS d3, max(d) FILTER (s = 4) AS d4, max(d) FILTER (s = 5) AS d5
FROM p3 GROUP BY k;

CREATE TABLE lc AS
WITH l AS (
  SELECT *, lag(d1, 1, 0) OVER o AS q1, lag(d2, 1, 0) OVER o AS q2, lag(d3, 1, 0) OVER o AS q3, lag(d4, 1, 0) OVER o AS q4, lag(d5, 1, 0) OVER o AS q5
  FROM wide WINDOW o AS (ORDER BY k)
), r AS (
  -- Release: written, or, when the car came later than a move takes, whatever held it back stays where it was.
  SELECT *, CASE WHEN a1 - q1 <= 7000 THEN CASE WHEN rel < a1 THEN rel ELSE 0 END ELSE least(coalesce(rel, a1 - 4000), a1 - 2000) END AS r1 FROM l
)
SELECT k, r1, d1, d2, d3, d4, d5, greatest(d2, q3) AS x3, greatest(d4, q5) AS x5,
  f1 - a1 AS w1, f2 - a2 AS w2, f3 - a3 AS w3, f4 - a4 AS w4, f5 - a5 AS w5,
  greatest(0, a1 - greatest(q1, r1)) AS m1, greatest(0, a2 - greatest(d1, q2)) AS m2, greatest(0, a3 - greatest(d2, q3)) AS m3,
  greatest(0, a4 - greatest(d3, q4)) AS m4, greatest(0, a5 - greatest(d4, q5)) AS m5
FROM r WHERE d5 < inf();

-- When w ms of work started at a are done, if the station runs v times as fast in [p, q)
CREATE MACRO fin(a, w, fast, p, q, v) AS CASE
  WHEN NOT fast OR a >= q OR a + w <= p THEN a + w
  WHEN w - greatest(p - a, 0) <= (q - greatest(a, p)) * v THEN greatest(a, p) + (w - greatest(p - a, 0)) / v
  ELSE q + w - greatest(p - a, 0) - (q - greatest(a, p)) * v END;

CREATE TABLE scen AS
SELECT windowId AS id, "from"::DOUBLE AS p, "to"::DOUBLE AS q, "to" + 900000.0 AS e, s, v,
  (SELECT coalesce(min(k), 1) FROM lc WHERE d5 >= "from") AS k0,
  (SELECT coalesce(max(k), 0) + 3 FROM lc WHERE d5 < "to" + 900000) AS k1
FROM windows, (SELECT 0 AS s, 1.0::DOUBLE AS v UNION ALL SELECT s, v FROM generate_series(1, 5) a(s), (VALUES (1 / 0.95::DOUBLE), (1 / 0.9::DOUBLE)) b(v));

CREATE TABLE sim AS
WITH RECURSIVE z AS (
  SELECT id, p, q, e, scen.s, v, k1, k0 - 1 AS k, coalesce(o1.d1, 0) AS d1, coalesce(o1.d2, 0) AS d2, coalesce(o1.d3, 0) AS d3,
    coalesce(o1.d4, 0) AS d4, coalesce(o1.d5, 0) AS d5, coalesce(o1.x3, 0) AS x31, coalesce(o2.x3, 0) AS x32, coalesce(o3.x3, 0) AS x33,
    coalesce(o1.x5, 0) AS x51, coalesce(o2.x5, 0) AS x52, 0::DOUBLE AS own
  FROM scen LEFT JOIN lc o1 ON o1.k = k0 - 1 LEFT JOIN lc o2 ON o2.k = k0 - 2 LEFT JOIN lc o3 ON o3.k = k0 - 3
  UNION ALL
  SELECT id, p, q, e, s, v, k1, k, n1, n2, n3, n4, g5, y3, x31, x32, y5, x51,
    CASE s WHEN 1 THEN w1 - g1 + b1 WHEN 2 THEN w2 - g2 + b2 WHEN 3 THEN w3 - g3 + b3 WHEN 4 THEN w4 - g4 + b4 WHEN 5 THEN w5 - g5 + b5 ELSE 0 END
  FROM (SELECT *, fin(b5, w5, s = 5, p, q, v) AS g5 FROM
   (SELECT *, y5 + m5 AS b5 FROM
    (SELECT *, greatest(n4, d5) AS y5 FROM
     (SELECT *, greatest(g4, x52) AS n4 FROM
      (SELECT *, fin(b4, w4, s = 4, p, q, v) AS g4 FROM
       (SELECT *, greatest(n3, d4) + m4 AS b4 FROM
        (SELECT *, greatest(g3, d4) AS n3 FROM
         (SELECT *, fin(b3, w3, s = 3, p, q, v) AS g3 FROM
          (SELECT *, y3 + m3 AS b3 FROM
           (SELECT *, greatest(n2, d3) AS y3 FROM
            (SELECT *, greatest(g2, x33) AS n2 FROM
             (SELECT *, fin(b2, w2, s = 2, p, q, v) AS g2 FROM
              (SELECT *, greatest(n1, d2) + m2 AS b2 FROM
               (SELECT *, greatest(g1, d2) AS n1 FROM
                (SELECT *, fin(b1, w1, s = 1, p, q, v) AS g1 FROM
                 (SELECT id, p, q, e, s, v, k1, lc.k, z.d1, z.d2, z.d3, z.d4, z.d5, x31, x32, x33, x51, x52,
                    w1, w2, w3, w4, w5, m2, m3, m4, m5, greatest(z.d1, r1) + m1 AS b1
                  FROM z JOIN lc ON lc.k = z.k + 1 WHERE z.k < k1))))))))))))))))
)
SELECT id, s, v, k, least(d5, e) AS o, own FROM z;

-- What the cars behind got out of it, in car-seconds
CREATE TABLE gain AS
SELECT x.id, x.s, round(x.v, 2) AS v, sum(greatest(0, b.o - x.o - greatest(x.own, 0))) / 1000 AS g
FROM sim x JOIN sim b ON b.id = x.id AND b.s = 0 AND b.k = x.k WHERE x.s > 0 GROUP BY ALL;

CREATE TABLE win AS
WITH r AS (
  -- both speeds in one number: 5% counts double, so the limit is 60 car-seconds for each
  SELECT id, s, sum(CASE WHEN v < 1.08 THEN 2 * g ELSE g END) / 2 AS g FROM gain GROUP BY id, s
), t AS (
  SELECT id, max(g) AS g1, arg_max(s, g) AS s1, list_extract(max(g, 2), 2) AS g2, list(round(g) ORDER BY s) AS gs FROM r GROUP BY id
)
SELECT w.windowId AS id, w."from" AS p, w."to" AS q, coalesce(g1, 0) AS g1, coalesce(g2, 0) AS g2, station AS top, gs,
  CASE WHEN gs IS NULL THEN 'unknown' WHEN g1 <= 60 THEN 'none' WHEN g2 >= g1 / 2 THEN 'shared' ELSE station END AS answer
FROM windows w LEFT JOIN t ON t.id = w.windowId LEFT JOIN st ON st.s = t.s1;

-- Shift: the split "X before, Y after" that agrees with most windows, taken only if it beats "X all along" by three.
CREATE TABLE lab AS SELECT row_number() OVER (ORDER BY p) AS i, p, q, answer AS x FROM win WHERE answer NOT IN ('shared', 'unknown');
CREATE TABLE a_shift AS
WITH stay AS (
  SELECT x, count(*) AS n FROM lab WHERE x <> 'none' GROUP BY x ORDER BY n DESC, x LIMIT 1
), move AS (
  SELECT c.i, a.station AS x, b.station AS y,
    count(*) FILTER (l.i <= c.i AND l.x = a.station) AS nx, count(*) FILTER (l.i > c.i AND l.x = b.station) AS ny,
    max(l.p) FILTER (l.i <= c.i AND l.x = a.station) AS after, min(l.q) FILTER (l.i > c.i AND l.x = b.station) AS before
  FROM lab c, st a, st b, lab l WHERE a.s <> b.s GROUP BY ALL HAVING nx >= 3 AND ny >= 3
  ORDER BY nx + ny DESC, before - after, c.i, x, y LIMIT 1
), r AS (
  SELECT stay.x AS sx, stay.n, m.*, m.nx + m.ny >= stay.n + 3 AS moved, (after + before) // 2 AS c, (SELECT count(*) FROM lab) AS total
  FROM stay LEFT JOIN move m ON true
)
SELECT shiftId AS question,
  CASE WHEN moved THEN 'moved' WHEN n >= 3 AND n * 2 >= total THEN 'stayed' ELSE 'unknown' END AS answer,
  CASE WHEN moved THEN x ELSE '' END AS "from", CASE WHEN moved THEN y ELSE '' END AS "to",
  CASE WHEN moved THEN iso(greatest(after, c - 1800000)) ELSE '' END AS "after",
  CASE WHEN moved THEN iso(least(before, c + 1800000)) ELSE '' END AS "before",
  format('{} windows {}, split {}+{} of {}', n, sx, coalesce(nx, 0), coalesce(ny, 0), total) AS reason
FROM shifts LEFT JOIN r ON true;

-- ---------------------------------------------------------------------------------------------- 4 comparisons
-- Section 2 (4): what decides is more than 3 minutes away from every edge. So a thing known only to lie in (lo, hi) can be
-- inside [p, q) only if the stretch reaches 3 minutes into it, and outside only if it reaches 3 minutes out of it.
CREATE MACRO inside(lo, hi, p, q) AS hi > p + 175000 AND lo < q - 175000;
CREATE MACRO outside(lo, hi, p, q) AS lo < p - 175000 OR hi > q + 175000;

CREATE TABLE cq AS SELECT comparisonId AS id, changeId, beforeFrom AS p1, beforeTo AS q1, afterFrom AS p2, afterTo AS q2 FROM comparisons;
CREATE TABLE side AS SELECT id, 1 AS half, p1 AS p, q1 AS q FROM cq UNION ALL SELECT id, 2, p2, q2 FROM cq;

CREATE TABLE cr AS SELECT changeNumber AS n, changeId, event, s, "at" AS t, "at" - 3000 - er(getvariable('u_gw'), "at") AS lo, "at" + er(getvariable('u_gw'), "at") AS hi
FROM changes LEFT JOIN st USING (station);
-- empty change numbers, and the changes each could be the application of
CREATE TABLE vac AS
SELECT n, coalesce((SELECT max(lo) FROM cr WHERE cr.n < g.n), 0) AS lo, coalesce((SELECT min(hi) FROM cr WHERE cr.n > g.n), inf()) AS hi
FROM (SELECT unnest(generate_series(1, (SELECT max(last) FROM change_totals))) AS n) g WHERE n NOT IN (SELECT n FROM cr);
CREATE TABLE cand AS
WITH c AS (
  SELECT v.n, v.lo, v.hi, r.changeId, r.s, count(*) OVER (PARTITION BY v.n) AS ways FROM vac v JOIN cr r ON r.event = 'registered' AND r.n < v.n
  WHERE r.changeId NOT IN (SELECT changeId FROM cr WHERE event = 'applied')
)                                                            -- a change that another empty number must be is not this one
SELECT n, lo, hi, changeId, s FROM c WHERE NOT EXISTS (FROM c o WHERE o.ways = 1 AND o.n <> c.n AND o.changeId = c.changeId);

-- Stretches between setting readings. A reading so near an application that their order is open is left out.
-- extra: steps that no applied row explains; NULL where nothing was read.
CREATE TABLE rd AS
SELECT x.s, t, n FROM (SELECT s, "at" AS t, count AS n, er(getvariable('u_plc'), "at") AS e FROM settings JOIN st USING (station)) x
WHERE NOT EXISTS (FROM cr WHERE cr.event = 'applied' AND cr.s = x.s AND cr.lo <= x.t + x.e AND cr.hi >= x.t - x.e);
CREATE TABLE iv AS
SELECT s, row_number() OVER () AS iv, t1, t2,
  d - (SELECT count(*) FROM cr WHERE cr.event = 'applied' AND cr.s = y.s AND cr.t > t1 AND cr.t < t2) AS extra
FROM (
  SELECT s, t AS t1, coalesce(lead(t) OVER w, inf()) AS t2, lead(n) OVER w - n AS d FROM rd WINDOW w AS (PARTITION BY s ORDER BY t, n)
  UNION ALL SELECT st.s, 0, coalesce(min(t), inf()), NULL FROM st LEFT JOIN rd ON rd.s = st.s GROUP BY st.s) y;
-- where an empty number can have been applied, as which change. `can`/`must`: empty numbers that may / must lie in a stretch
CREATE TABLE vl AS
SELECT c.n, c.changeId, c.s, iv, greatest(c.lo, t1 - 2000) AS lo, least(c.hi, t2 + 2000) AS hi
FROM cand c JOIN iv ON iv.s = c.s AND (extra > 0 OR extra IS NULL) AND t1 < c.hi + 2000 AND t2 > c.lo - 2000;
CREATE TABLE only_iv AS SELECT n, min(iv) AS iv FROM vl GROUP BY n HAVING min(iv) = max(iv);
CREATE TABLE ex AS
SELECT x.*, (SELECT count(DISTINCT n) FROM vl WHERE vl.iv = x.iv) AS can, (SELECT count(*) FROM only_iv o WHERE o.iv = x.iv) AS must
FROM iv x WHERE extra IS NULL OR extra > 0;

-- cars out of the last station, per interval and model: certain, possible
CREATE TABLE outs AS
SELECT id, half, model, count(*) FILTER (sure) AS n, count(*) FILTER (NOT sure) AS u
FROM (SELECT id, half, model, CASE WHEN sd IS NOT NULL THEN true ELSE dlo >= p AND dhi <= q END AS sure
      FROM side JOIN ev ON s = smax AND dlo < inf() AND CASE WHEN sd IS NOT NULL THEN sd >= p AND sd < q ELSE dhi > p AND dlo < q END)
GROUP BY ALL;
CREATE TABLE total AS SELECT id, half, coalesce(sum(n), 0) AS n, coalesce(sum(u), 0) AS u, coalesce(sum(n + u) FILTER (model IS NULL), 0) AS nomodel
FROM side LEFT JOIN outs USING (id, half) GROUP BY ALL;
CREATE TABLE share AS
SELECT t.id, t.half, m.model, 100.0 * coalesce(o.n, 0) / greatest(1, t.n + t.u - coalesce(o.u, 0)) AS lo,
  100.0 * (coalesce(o.n, 0) + coalesce(o.u, 0)) / greatest(1, t.n + coalesce(o.u, 0)) AS hi
FROM total t CROSS JOIN (SELECT DISTINCT model FROM orders) m LEFT JOIN outs o ON o.id = t.id AND o.half = t.half AND o.model = m.model;

-- time out of service, per interval and station: certain, possible. Stretches between the rows that are there.
CREATE TABLE seg AS
WITH r AS (
  SELECT s, stateNumber AS n, code, quality, "at" AS t, last,
    lead(stateNumber) OVER w AS nn, lead("at") OVER w AS nt
  FROM states JOIN st USING (station) JOIN state_totals USING (station) WINDOW w AS (PARTITION BY s ORDER BY stateNumber)
), g AS (
  SELECT s, t, coalesce(nt, inf()) AS nt, quality = 'good' AND coalesce(nn = n + 1, n = last) AS known, code FROM r
  UNION ALL SELECT st.s, 0, coalesce(min(r.t), inf()), false, NULL FROM st LEFT JOIN r ON r.s = st.s GROUP BY st.s
)
SELECT s, greatest(t, coalesce(m.p, 0)) AS t, least(nt, coalesce(m.q, inf())) AS nt, CASE WHEN known THEN m.state END AS state
FROM g LEFT JOIN mean m ON known AND m.code = g.code AND m.p < nt AND m.q > t;
CREATE TABLE oos AS
SELECT id, half, seg.s, coalesce(sum(len - 2000) FILTER (state = 'OutOfService' AND len > 2000), 0) AS lo,
  coalesce(sum(len + 2000) FILTER (state IS NULL OR state = 'OutOfService'), 0) AS hi
FROM (SELECT id, half, s, state, least(nt, q) - greatest(t, p) AS len FROM side JOIN seg ON nt > p AND t < q) seg GROUP BY ALL;

CREATE TABLE a_comp AS
WITH f AS (                                                  -- sure: the reason holds; maybe: it cannot be ruled out
  SELECT id, 'overlap' AS code,
    EXISTS (FROM cr WHERE event = 'applied' AND changeId <> cq.changeId AND t - 1500 >= p1 AND t - 1500 < q2)
      OR EXISTS (SELECT n FROM vl GROUP BY n HAVING bool_and(vl.changeId <> cq.changeId AND NOT outside(vl.lo, vl.hi, p1, q2))) AS sure,
    EXISTS (FROM vl WHERE changeId <> cq.changeId AND inside(lo, hi, p1, q2)) AS maybe
  FROM cq
  UNION ALL
  SELECT id, 'not-applied',                                  -- no row and any empty number: not settled (section 2, 4)
    CASE WHEN EXISTS (FROM cr WHERE event = 'applied' AND changeId = cq.changeId)
      THEN NOT EXISTS (FROM cr WHERE event = 'applied' AND changeId = cq.changeId AND t >= q1 AND t - 3000 < p2)
      ELSE NOT EXISTS (FROM vac) END,
    NOT EXISTS (FROM cr WHERE event = 'applied' AND changeId = cq.changeId)
  FROM cq
  UNION ALL
  SELECT id, 'untracked', EXISTS (FROM ex WHERE extra > can AND NOT outside(t1, t2, p1, q2)),
    NOT has('settings') OR EXISTS (FROM ex WHERE (extra IS NULL OR extra > must) AND inside(t1, t2, p1, q2))
  FROM cq
  UNION ALL
  SELECT id, 'mix',                                          -- the true difference is below 6 or above 14 points
    has('orders') AND a.nomodel + b.nomodel = 0 AND a.n > 0 AND b.n > 0
      AND (SELECT max(greatest(x.lo - y.hi, y.lo - x.hi)) > 6 FROM share x JOIN share y USING (id, model) WHERE x.id = cq.id AND x.half = 1 AND y.half = 2),
    NOT has('orders') OR a.nomodel + b.nomodel > 0
      OR coalesce((SELECT max(greatest(x.hi - y.lo, y.hi - x.lo)) >= 14 FROM share x JOIN share y USING (id, model) WHERE x.id = cq.id AND x.half = 1 AND y.half = 2), true)
  FROM cq JOIN total a USING (id) JOIN total b USING (id) WHERE a.half = 1 AND b.half = 2
  UNION ALL
  SELECT id, 'calendar', EXISTS (FROM calendar k WHERE (k."from" < q1 AND k."to" > p1) OR (k."from" < q2 AND k."to" > p2)), NOT has('calendar') FROM cq
  UNION ALL
  SELECT cq.id, 'down', has('states') AND max(greatest(x.lo - y.hi, y.lo - x.hi)) > 20000, NOT has('states') OR max(greatest(x.hi - y.lo, y.hi - x.lo)) > 120000
  FROM cq LEFT JOIN oos x ON x.id = cq.id AND x.half = 1 LEFT JOIN oos y ON y.id = cq.id AND y.half = 2 AND y.s = x.s GROUP BY cq.id
  UNION ALL
  SELECT id, 'short', min(n + u) < 35, min(n) <= 25 FROM total GROUP BY id
  UNION ALL
  SELECT id, 'gaps', coalesce(bool_or(NOT outside(m.lo, m.hi, p, q)), false), count(m.lo) > 0
  FROM side LEFT JOIN (SELECT alo AS lo, ahi AS hi FROM ev WHERE sa IS NULL AND alo < inf() UNION ALL SELECT dlo, dhi FROM ev WHERE sd IS NULL AND dlo < inf()) m
    ON inside(m.lo, m.hi, p, q) GROUP BY id
  UNION ALL
  SELECT id, 'meaning', EXISTS (FROM mean m WHERE m.was <> m.state AND m.p >= p1 AND m.p < q2), NOT has('codes') FROM cq
), r AS (
  SELECT id, coalesce(string_agg(code, ' ' ORDER BY code) FILTER (sure), '') AS yes,
    coalesce(string_agg(code, ' ' ORDER BY code) FILTER (maybe AND NOT coalesce(sure, false)), '') AS open FROM f GROUP BY id
)
SELECT id AS question, CASE WHEN yes <> '' THEN 'refused' WHEN open <> '' THEN 'unverifiable' ELSE 'comparable' END AS answer,
  CASE WHEN yes <> '' THEN yes ELSE open END AS codes, CASE WHEN yes <> '' AND open <> '' THEN 'open: ' || open ELSE '' END AS reason
FROM r;

-- ---------------------------------------------------------------------------------------------- answers
SELECT question, answer, '' AS "from", '' AS "to", '' AS "after", '' AS "before", '' AS codes, reason FROM a_moment
UNION ALL SELECT id, answer, '', '', '', '', '', coalesce('gain S1..S5 ' || gs::VARCHAR, 'no departures') FROM win
UNION ALL SELECT question, answer, "from", "to", "after", "before", '', coalesce(reason, 'no windows') FROM a_shift
UNION ALL SELECT question, answer, '', '', '', '', codes, reason FROM a_comp
ORDER BY 1;
