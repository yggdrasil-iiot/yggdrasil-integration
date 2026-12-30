-- best.sql  (DuckDB; several statements, the last one returns the answers)
-- Uses only the SPEC section 3 guarantees (plus section 1: one car per station, a car is in one place).
-- Time is cut into cells: cell k of a tool lies between its good readings k and k+1.  Everything the plc says
-- (running, selection count, pull count) is compared by cell, i.e. free of clock error; every other stamp is an
-- interval of possible true times laid over the cells.  See NOTES.md.

-- ================================================================ clocks
CREATE TEMP TABLE needclock AS
  SELECT DISTINCT shift, signalClock AS clock FROM equipment
  UNION SELECT DISTINCT shift, resultClock FROM equipment
  UNION SELECT DISTINCT shift, 'mes' FROM equipment
  UNION SELECT DISTINCT shift, 'gateway' FROM equipment;
-- spans (own time of the clock) where a stamp can be off by 30 s; padded, because the stamp itself can be off
CREATE TEMP TABLE unsync AS
  SELECT c.shift, c.clock, c."at" - 31000 AS lo,
         COALESCE((SELECT MIN(c2."at") FROM clock c2
                   WHERE c2.shift = c.shift AND c2.clock = c.clock AND c2.status = 'synced' AND c2."at" >= c."at"),
                  4000000000000000) + 31000 AS hi
  FROM clock c WHERE c.status <> 'synced'
  UNION ALL
  SELECT n.shift, n.clock, -4000000000000000, COALESCE(MIN(c."at") - 1, 4000000000000000)
  FROM needclock n LEFT JOIN clock c ON c.shift = n.shift AND c.clock = n.clock
  GROUP BY n.shift, n.clock;

-- ================================================================ readings (bad rows say nothing, not even a time)
CREATE TEMP TABLE smp0 AS
  WITH r AS (
    SELECT shift, tool, session, sequence, sourceTime, receivedAt,
           CASE WHEN signal = 'Running' THEN TRY_CAST(value AS DOUBLE) END AS run,
           CASE WHEN signal = 'SelectionCount' THEN TRY_CAST(value AS DOUBLE) END AS cnt,
           CASE WHEN signal = 'Program' AND value <> '' THEN value END AS prog,
           CASE WHEN signal = 'Torque' THEN TRY_CAST(value AS DOUBLE) END AS tq,
           NULL::BIGINT AS pul
    FROM signals WHERE quality = 'good' AND sequence IS NOT NULL AND sourceTime IS NOT NULL
    UNION ALL
    SELECT shift, tool, session, sequence, sourceTime, receivedAt, NULL, NULL, NULL, NULL, "count"
    FROM pulls WHERE quality = 'good' AND sequence IS NOT NULL AND sourceTime IS NOT NULL
  )
  SELECT shift, tool, session, sequence AS seq, MIN(sourceTime) AS src, MIN(receivedAt) AS rcv,
         CASE WHEN MIN(run) = MAX(run) THEN MIN(run)::INTEGER END AS run,
         CASE WHEN MIN(cnt) = MAX(cnt) THEN MIN(cnt)::BIGINT END AS cnt,
         CASE WHEN MIN(prog) = MAX(prog) THEN MIN(prog) END AS prog,
         MAX(tq) AS tq,
         CASE WHEN MIN(pul) = MAX(pul) THEN MIN(pul) END AS pul
  FROM r GROUP BY shift, tool, session, sequence;
-- readings are one period apart, so while the stamps advance by whole periods the offset of the clock is constant
-- and receivedAt (0..5 s after the reading while the session is up) pins it.
CREATE TEMP TABLE smp1 AS
  WITH a AS (
    SELECT s.*, e.periodMs, s.src - e.periodMs * s.seq AS okey,
           CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = s.shift AND u.clock = e.signalClock
                                                    AND s.src BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err,
           COALESCE((SELECT MIN(l.receivedAt) FROM sessions l WHERE l.shift = s.shift AND l.tool = s.tool
                       AND l.session = s.session AND l.event = 'lost'), 4000000000000000) AS lost_rcv
    FROM smp0 s JOIN equipment e ON e.shift = s.shift AND e.tool = s.tool
  ), b AS (
    SELECT *,
           GREATEST(COALESCE(MAX(CASE WHEN rcv <= lost_rcv THEN rcv - src - 5000 END) OVER w, -4000000000000000),
                    -MIN(err) OVER w) AS dlo,
           LEAST(COALESCE(MIN(rcv - src) OVER w, 4000000000000000), MIN(err) OVER w) AS dhi
    FROM a WINDOW w AS (PARTITION BY shift, tool, session, okey)
  ), c AS (
    SELECT *, CASE WHEN dlo <= dhi THEN src + dlo ELSE src - err END AS t0,
              CASE WHEN dlo <= dhi THEN src + dhi ELSE LEAST(src + err, COALESCE(rcv, src + err)) END AS t1
    FROM b
  )
  SELECT shift, tool, session, seq, periodMs, run, cnt, prog, tq, pul,
         MAX(t0) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS UNBOUNDED PRECEDING) AS tlo,
         MIN(t1) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS thi
  FROM c;

-- ================================================================ tool sessions
CREATE TEMP TABLE sess1 AS
  WITH ids AS (
    SELECT shift, tool, session FROM sessions UNION SELECT shift, tool, session FROM smp1
    UNION SELECT shift, tool, session FROM tightenings
  ), ev AS (
    SELECT s.shift, s.tool, s.session, s.event, s.sourceTime AS t, COALESCE(s.receivedAt, 4000000000000000) AS rcv,
           CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = s.shift AND u.clock = e.signalClock
                                                    AND s.sourceTime BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err
    FROM sessions s JOIN equipment e ON e.shift = s.shift AND e.tool = s.tool WHERE s.sourceTime IS NOT NULL
  ), evg AS (
    SELECT shift, tool, session, MIN(t - err) FILTER (WHERE event = 'start') AS st_lo,
           MAX(LEAST(t + err, rcv)) FILTER (WHERE event = 'start') AS st_hi,
           MAX(LEAST(t + err, rcv)) FILTER (WHERE event = 'end') AS end_hi,
           MIN(t - err) FILTER (WHERE event <> 'start') AS any_en
    FROM ev GROUP BY ALL
  ), ms AS (SELECT shift, tool, session, MIN(tlo) AS f_lo, MIN(thi) AS f_hi, MAX(tlo) AS l_lo FROM smp1 GROUP BY ALL),
  ts AS (SELECT shift, tool, session, MIN(startedAt) AS g_first FROM tightenings GROUP BY ALL)
  SELECT i.*, v.st_lo, v.st_hi, v.end_hi, m.f_lo, m.f_hi, m.l_lo,
         ROW_NUMBER() OVER (PARTITION BY i.shift, i.tool
             ORDER BY COALESCE(v.st_lo, m.f_lo, t.g_first - 30000, v.any_en), i.session) AS sno
  FROM ids i
  LEFT JOIN evg v ON v.shift = i.shift AND v.tool = i.tool AND v.session = i.session
  LEFT JOIN ms m ON m.shift = i.shift AND m.tool = i.tool AND m.session = i.session
  LEFT JOIN ts t ON t.shift = i.shift AND t.tool = i.tool AND t.session = i.session;
-- a session is current until the next one starts (nothing says the tool rests after "end" or "lost")
CREATE TEMP TABLE sess2 AS
  SELECT shift, tool, session, sno, end_hi,
         GREATEST(COALESCE(st_lo, -4000000000000000), COALESCE(MAX(l_lo) OVER p, -4000000000000000)) AS st_lo,
         LEAST(COALESCE(st_hi, 4000000000000000), COALESCE(f_hi, 4000000000000000)) AS st_hi,
         COALESCE(MIN(LEAST(COALESCE(st_hi, 4000000000000000), COALESCE(f_hi, 4000000000000000))) OVER n,
                  4000000000000000) AS en_hi
  FROM sess1
  WINDOW p AS (PARTITION BY shift, tool ORDER BY sno ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),
         n AS (PARTITION BY shift, tool ORDER BY sno ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING);

-- ================================================================ readings numbered per tool, and the cells
CREATE TEMP TABLE smp AS
  SELECT s.*, z.sno, ROW_NUMBER() OVER (PARTITION BY s.shift, s.tool ORDER BY z.sno, s.seq) AS k
  FROM smp1 s JOIN sess2 z ON z.shift = s.shift AND z.tool = s.tool AND z.session = s.session;
CREATE TEMP TABLE sess AS
  WITH a AS (SELECT z.*, m.lr FROM sess2 z
             LEFT JOIN (SELECT shift, tool, sno, MAX(k) AS lr FROM smp GROUP BY ALL) m
               ON m.shift = z.shift AND m.tool = z.tool AND m.sno = z.sno)
  SELECT * EXCLUDE (lr),
         COALESCE(MAX(lr) OVER (PARTITION BY shift, tool ORDER BY sno ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS c_st,
         COALESCE(MAX(lr) OVER (PARTITION BY shift, tool ORDER BY sno ROWS UNBOUNDED PRECEDING), 0) AS c_en
  FROM a;
CREATE TEMP TABLE haspulls AS SELECT DISTINCT shift, tool FROM pulls;
-- cell k = (reading k, reading k+1]; run_ok: the tool can run in it; cnt_ok: a pull can start in it
CREATE TEMP TABLE cell AS
  WITH r AS (
    SELECT shift, tool, k, tlo, sno,
           LEAD(thi) OVER w AS nthi, LEAD(sno) OVER w AS nsno,
           LAST_VALUE(CASE WHEN run IS NOT NULL THEN {'v': run, 'sno': sno, 'seq': seq, 't': tlo} END IGNORE NULLS) OVER b AS r0,
           FIRST_VALUE(CASE WHEN run IS NOT NULL THEN {'v': run, 'sno': sno, 'seq': seq, 't': thi} END IGNORE NULLS) OVER a AS r1,
           LAST_VALUE(CASE WHEN pul IS NOT NULL THEN {'v': pul, 'sno': sno} END IGNORE NULLS) OVER b AS p0,
           FIRST_VALUE(CASE WHEN pul IS NOT NULL THEN {'v': pul, 'sno': sno} END IGNORE NULLS) OVER a AS p1,
           periodMs
    FROM smp
    WINDOW w AS (PARTITION BY shift, tool ORDER BY k),
           b AS (PARTITION BY shift, tool ORDER BY k ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW),
           a AS (PARTITION BY shift, tool ORDER BY k ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING)
  ), x AS (
    SELECT shift, tool, k, tlo AS lo, COALESCE(nthi, 4000000000000000) AS hi,
           -- a run lasts 2 s or more: two "stopped" readings at most 2 s apart leave no room for one
           NOT COALESCE(r0.v = 0 AND r1.v = 0
                        AND CASE WHEN r0.sno = r1.sno THEN (r1.seq - r0.seq) * periodMs <= 2000 ELSE r1.t - r0.t <= 2000 END, FALSE) AS run_ok,
           NOT COALESCE((p0.sno = p1.sno AND p0.v = p1.v)
                        OR (p1.v = 0 AND p1.sno = sno AND nsno = sno), FALSE) AS cnt_ok
    FROM r
    UNION ALL
    SELECT e.shift, e.tool, 0, -4000000000000000, COALESCE(s.thi, 4000000000000000), TRUE, TRUE
    FROM equipment e LEFT JOIN smp s ON s.shift = e.shift AND s.tool = e.tool AND s.k = 1
  )
  SELECT x.*, e.station, (run_ok AND cnt_ok) AS ok FROM x JOIN equipment e ON e.shift = x.shift AND e.tool = x.tool;

-- ================================================================ numbered tightenings: 1..highest received number
CREATE TEMP TABLE tg0 AS
  WITH g AS (
    SELECT t.shift, t.tool, t.session, t.sequence AS seq, MIN(t.startedAt) AS s0, MAX(t.startedAt) AS s1,
           MIN(t.receivedAt) AS rcv, COUNT(*) FILTER (WHERE t.startedAt IS NULL) AS n_null,
           CASE WHEN COUNT(DISTINCT t.program) = 1 AND MIN(t.program) <> '' THEN MIN(t.program) END AS program
    FROM tightenings t WHERE t.sequence >= 1 GROUP BY t.shift, t.tool, t.session, t.sequence
  ), h AS (
    SELECT g.*, CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = g.shift AND u.clock = e.resultClock
                                    AND (g.s0 BETWEEN u.lo AND u.hi OR g.s1 BETWEEN u.lo AND u.hi)) THEN 30000 ELSE 1000 END AS err
    FROM g JOIN equipment e ON e.shift = g.shift AND e.tool = g.tool
  )
  SELECT h.shift, h.tool, h.session, z.sno, h.seq, h.program,
         GREATEST(CASE WHEN n_null > 0 THEN -4000000000000000 ELSE s0 - err END, z.st_lo) AS lo0,
         LEAST(CASE WHEN n_null > 0 THEN 4000000000000000 ELSE s1 + err END, COALESCE(rcv, 4000000000000000),
               z.en_hi, COALESCE(z.end_hi, 4000000000000000)) AS hi0
  FROM h JOIN sess z ON z.shift = h.shift AND z.tool = h.tool AND z.session = h.session;
CREATE TEMP TABLE seqs AS
  WITH m AS (SELECT shift, tool, sno, MAX(seq) AS n FROM tg0 GROUP BY shift, tool, sno),
  n AS (SELECT shift, tool, sno, UNNEST(RANGE(1, n + 1)) AS seq FROM m),
  j AS (
    SELECT n.*, (t.seq IS NOT NULL) AS rec, t.program, COALESCE(t.lo0, z.st_lo) AS lo0, COALESCE(t.hi0, z.en_hi) AS hi0
    FROM n JOIN sess z ON z.shift = n.shift AND z.tool = n.tool AND z.sno = n.sno
    LEFT JOIN tg0 t ON t.shift = n.shift AND t.tool = n.tool AND t.sno = n.sno AND t.seq = n.seq
  ), p AS (
    -- number order is time order, starts are 1.5 s or more apart
    SELECT *, MAX(lo0 - 1500 * seq) OVER (PARTITION BY shift, tool, sno ORDER BY seq ROWS UNBOUNDED PRECEDING) + 1500 * seq AS lo1,
              MIN(hi0 - 1500 * seq) OVER (PARTITION BY shift, tool, sno ORDER BY seq ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) + 1500 * seq AS hi1
    FROM j
  )
  SELECT shift, tool, sno, seq, rec, program,
         CASE WHEN lo1 <= hi1 THEN lo1 ELSE lo0 END AS lo, CASE WHEN lo1 <= hi1 THEN hi1 ELSE hi0 END AS hi
  FROM p;

-- ================================================================ pulls: number p started between the readings around it
CREATE TEMP TABLE pr AS
  SELECT s.shift, s.tool, s.sno, s.k, s.pul, s.tlo, s.thi,
         LAG(s.pul) OVER w AS pp, LAG(s.k) OVER w AS pk, LAG(s.tlo) OVER w AS pt
  FROM smp s WHERE s.pul IS NOT NULL
  WINDOW w AS (PARTITION BY s.shift, s.tool, s.sno ORDER BY s.k);
CREATE TEMP TABLE pull0 AS
  WITH d AS (
    SELECT p.shift, p.tool, p.sno, UNNEST(RANGE(COALESCE(p.pp, 0) + 1, p.pul + 1)) AS p,
           COALESCE(p.pk, z.c_st) AS ka, p.k - 1 AS kb,
           GREATEST(COALESCE(p.pt, -4000000000000000), z.st_lo) AS lo0, LEAST(p.thi, z.en_hi) AS hi0
    FROM pr p JOIN sess z ON z.shift = p.shift AND z.tool = p.tool AND z.sno = p.sno
    WHERE p.pul > COALESCE(p.pp, 0)
  ), q AS (
    SELECT *, MAX(lo0 - 1500 * p) OVER (PARTITION BY shift, tool, sno ORDER BY p ROWS UNBOUNDED PRECEDING) + 1500 * p AS lo1,
              MIN(hi0 - 1500 * p) OVER (PARTITION BY shift, tool, sno ORDER BY p ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) + 1500 * p AS hi1
    FROM d
  )
  SELECT shift, tool, sno, p, ka, kb, CASE WHEN lo1 <= hi1 THEN lo1 ELSE lo0 END AS lo,
         CASE WHEN lo1 <= hi1 THEN hi1 ELSE hi0 END AS hi FROM q;
-- per session: highest count read and where nothing more is known
CREATE TEMP TABLE ptail AS
  SELECT z.shift, z.tool, z.sno, COALESCE(m.cmax, 0) AS cmax, COALESCE(m.lk, z.c_st) AS ka, z.c_en AS kb,
         GREATEST(COALESCE(m.lt, -4000000000000000), z.st_lo) AS lo, z.en_hi AS hi
  FROM sess z JOIN haspulls h ON h.shift = z.shift AND h.tool = z.tool
  LEFT JOIN (SELECT shift, tool, sno, MAX(pul) AS cmax, MAX(k) AS lk, MAX(tlo) AS lt FROM pr GROUP BY ALL) m
    ON m.shift = z.shift AND m.tool = z.tool AND m.sno = z.sno;
-- which pull can each number be?  both run in the same order, so bounds propagate along the chain exactly
CREATE TEMP TABLE mapb AS
  WITH dom AS (
    SELECT s.shift, s.tool, s.sno, s.seq, s.lo, s.hi, s.rec, s.program,
           COALESCE(MIN(p.p) FILTER (WHERE p.hi >= s.lo), MAX(t.cmax) + 1) AS dlo,
           CASE WHEN s.hi >= MAX(t.lo) THEN 1000000000 ELSE COALESCE(MAX(p.p) FILTER (WHERE p.lo <= s.hi), 0) END AS dhi
    FROM seqs s JOIN ptail t ON t.shift = s.shift AND t.tool = s.tool AND t.sno = s.sno
    LEFT JOIN pull0 p ON p.shift = s.shift AND p.tool = s.tool AND p.sno = s.sno
    GROUP BY s.shift, s.tool, s.sno, s.seq, s.lo, s.hi, s.rec, s.program
  ), b AS (
    SELECT *, GREATEST(seq, MAX(dlo - seq) OVER (PARTITION BY shift, tool, sno ORDER BY seq ROWS UNBOUNDED PRECEDING) + seq) AS plo,
              MIN(dhi - seq) OVER (PARTITION BY shift, tool, sno ORDER BY seq ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) + seq AS phi
    FROM dom
  )
  SELECT *, BOOL_AND(plo <= phi) OVER (PARTITION BY shift, tool, sno) AS fits FROM b;
-- per pull: is it certainly a numbered one, and with which programs
CREATE TEMP TABLE pulli AS
  WITH c AS (
    SELECT p.shift, p.tool, p.sno, p.p,
           COALESCE(BOOL_AND(m.fits), TRUE) AS fits,
           COUNT(*) FILTER (WHERE m.plo < p.p) AS kk, COUNT(m.seq) AS nn,
           MIN(m.lo) FILTER (WHERE p.p BETWEEN m.plo AND m.phi) AS clo, MAX(m.hi) FILTER (WHERE p.p BETWEEN m.plo AND m.phi) AS chi,
           BOOL_OR(m.program IS NULL) FILTER (WHERE p.p BETWEEN m.plo AND m.phi) AS unk,
           LIST(DISTINCT m.program ORDER BY m.program) FILTER (WHERE m.program IS NOT NULL AND p.p BETWEEN m.plo AND m.phi) AS progs
    FROM pull0 p LEFT JOIN mapb m ON m.shift = p.shift AND m.tool = p.tool AND m.sno = p.sno
    GROUP BY p.shift, p.tool, p.sno, p.p
  ), d AS (
    -- p can be left out of the numbering unless number kk+1 must be at p or before
    SELECT c.*, COALESCE(c.fits AND c.kk < c.nn AND m.phi <= c.p AND c.clo IS NOT NULL, FALSE) AS numbered
    FROM c LEFT JOIN mapb m ON m.shift = c.shift AND m.tool = c.tool AND m.sno = c.sno AND m.seq = c.kk + 1
  ), e AS (
    SELECT p.*, d.unk, d.progs, d.clo, d.chi, d.numbered AND GREATEST(p.lo, d.clo) <= LEAST(p.hi, d.chi) AS sure
    FROM pull0 p JOIN d ON d.shift = p.shift AND d.tool = p.tool AND d.sno = p.sno AND d.p = p.p
  )
  SELECT shift, tool, sno, p, ka, kb, CASE WHEN sure THEN GREATEST(lo, clo) ELSE lo END AS lo,
         CASE WHEN sure THEN LEAST(hi, chi) ELSE hi END AS hi,
         CASE WHEN sure AND NOT COALESCE(unk, TRUE) THEN progs END AS progs
  FROM e;
CREATE TEMP TABLE seqi AS
  WITH j AS (
    SELECT s.*, GREATEST(s.lo, COALESCE(a.lo, s.lo)) AS l2, LEAST(s.hi, COALESCE(b.hi, s.hi)) AS h2, COALESCE(m.fits, FALSE) AS fits
    FROM seqs s
    LEFT JOIN mapb m ON m.shift = s.shift AND m.tool = s.tool AND m.sno = s.sno AND m.seq = s.seq
    LEFT JOIN pull0 a ON a.shift = s.shift AND a.tool = s.tool AND a.sno = s.sno AND a.p = m.plo
    LEFT JOIN pull0 b ON b.shift = s.shift AND b.tool = s.tool AND b.sno = s.sno AND b.p = m.phi
  )
  SELECT shift, tool, sno, seq, rec, program, CASE WHEN fits AND l2 <= h2 THEN l2 ELSE lo END AS lo,
         CASE WHEN fits AND l2 <= h2 THEN h2 ELSE hi END AS hi FROM j;

-- ================================================================ selection states (one per SelectionCount value)
-- possible cells [ca,cb], certain cells [fa,la]; start in [s_lo,s_hi], end in [e_lo,e_hi]
CREATE TEMP TABLE states AS
  WITH g AS (
    SELECT shift, tool, sno, cnt, MIN(k) AS f, MAX(k) AS l, MIN(thi) AS f_thi, MAX(tlo) AS l_tlo,
           CASE WHEN MIN(prog) = MAX(prog) THEN MIN(prog) END AS prog
    FROM smp WHERE cnt IS NOT NULL GROUP BY shift, tool, sno, cnt
  ), c AS (
    SELECT g.*, z.st_lo, z.st_hi, z.en_hi, z.c_st, z.c_en,
           LAG(g.cnt) OVER w AS pc, LAG(g.l) OVER w AS pl, LAG(g.l_tlo) OVER w AS pt,
           LEAD(g.cnt) OVER w AS nc, LEAD(g.f) OVER w AS nf, LEAD(g.f_thi) OVER w AS nt
    FROM g JOIN sess z ON z.shift = g.shift AND z.tool = g.tool AND z.sno = g.sno
    WINDOW w AS (PARTITION BY g.shift, g.tool, g.sno ORDER BY g.cnt)
  ), u AS (
    SELECT shift, tool, sno, cnt AS c_lo, cnt AS c_hi, 'obs' AS kind, prog,
           COALESCE(pl, c_st) AS ca, COALESCE(nf - 1, c_en) AS cb,
           CASE WHEN pc IS NULL AND cnt = 0 THEN c_st + 1 ELSE f END AS fa, l - 1 AS la,
           COALESCE(pt, st_lo) AS s_lo, CASE WHEN pc IS NULL AND cnt = 0 THEN st_hi ELSE f_thi END AS s_hi,
           l_tlo AS e_lo, COALESCE(nt, en_hi) AS e_hi, (pc IS NULL AND cnt = 0) AS is0, (nc IS NULL) AS islast
    FROM c
    UNION ALL
    SELECT shift, tool, sno, cnt + 1, nc - 1, 'mid', NULL, l, nf - 1, 1, 0, l_tlo, nt, l_tlo, nt, FALSE, FALSE FROM c WHERE nc - cnt >= 2
    UNION ALL
    SELECT shift, tool, sno, 0, cnt - 1, 'head', NULL, c_st, f - 1, 1, 0, st_lo, f_thi, st_lo, f_thi, TRUE, FALSE FROM c WHERE pc IS NULL AND cnt > 0
    UNION ALL
    SELECT shift, tool, sno, cnt + 1, 1000000000, 'tail', NULL, l, c_en, 1, 0, l_tlo, en_hi, l_tlo, en_hi, FALSE, TRUE FROM c WHERE nc IS NULL
    UNION ALL
    SELECT z.shift, z.tool, z.sno, 0, 1000000000, 'head', NULL, z.c_st, z.c_en, 1, 0, z.st_lo, z.en_hi, z.st_lo, z.en_hi, TRUE, TRUE
    FROM sess z WHERE NOT EXISTS (SELECT 1 FROM g WHERE g.shift = z.shift AND g.tool = z.tool AND g.sno = z.sno)
  )
  SELECT ROW_NUMBER() OVER () AS sid, * FROM u;

-- ================================================================ who was in the station
CREATE TEMP TABLE occ AS SELECT DISTINCT * FROM occupancy;
CREATE TEMP TABLE bogus AS
  SELECT DISTINCT shift, station, scanNumber AS num FROM occ WHERE step = 'cancel' AND scanNumber IS NOT NULL;
CREATE TEMP TABLE marks AS
  WITH fin AS (
    SELECT o.shift, o.station, o.scanNumber AS num, o.unit, o.step, o.scannedAt AS t, COALESCE(o.receivedAt, 4000000000000000) AS rcv
    FROM occ o
    WHERE o.step IN ('arrive', 'depart') AND o.scanNumber IS NOT NULL AND o.scannedAt IS NOT NULL AND o.unit <> ''
      AND NOT EXISTS (SELECT 1 FROM occ r WHERE r.shift = o.shift AND r.replaces = o.eventId AND r.replaces <> '')
      AND NOT EXISTS (SELECT 1 FROM bogus b WHERE b.shift = o.shift AND b.station = o.station AND b.num = o.scanNumber)
  ), kn AS (
    SELECT shift, station, num, MIN(unit) AS unit, MIN(step) AS step, MIN(t) AS t, MIN(rcv) AS rcv
    FROM fin GROUP BY shift, station, num
    HAVING COUNT(DISTINCT unit) = 1 AND COUNT(DISTINCT step) = 1 AND COUNT(DISTINCT t) = 1
  ), k1 AS (
    SELECT k.*, CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = k.shift AND u.clock = 'mes' AND k.t BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err,
           (SELECT COUNT(*) FROM bogus b WHERE b.shift = k.shift AND b.station = k.station AND b.num < k.num) AS nb
    FROM kn k
  ), st AS (SELECT DISTINCT shift, station FROM equipment)
  SELECT shift, station, num, unit, step, nb,
         MAX(t - err) OVER (PARTITION BY shift, station ORDER BY num ROWS UNBOUNDED PRECEDING) AS lo,
         MIN(LEAST(t + err, rcv)) OVER (PARTITION BY shift, station ORDER BY num ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS hi
  FROM k1
  UNION ALL
  SELECT shift, station, 0, NULL, 'START', 0, -4000000000000000, -4000000000000000 FROM st
  UNION ALL
  SELECT s.shift, s.station, COALESCE(MIN(t.last), 1000000000) + 1, NULL, 'END',
         (SELECT COUNT(*) FROM bogus b WHERE b.shift = s.shift AND b.station = s.station), 4000000000000000, 4000000000000000
  FROM st s LEFT JOIN scan_totals t ON t.shift = s.shift AND t.station = s.station GROUP BY s.shift, s.station;
-- stretch between two known scans; g = real scans missing in it.
-- cls: 'empty' nobody; 'only' nobody but u1/u2; 'any' a whole unseen visit fits
CREATE TEMP TABLE seg AS
  WITH s0 AS (
    SELECT shift, station, num AS pnum, unit AS punit, step AS pstep, lo AS seg_lo, hi AS p_hi,
           LEAD(unit) OVER w AS qunit, LEAD(step) OVER w AS qstep, LEAD(hi) OVER w AS seg_hi, LEAD(lo) OVER w AS q_lo,
           LEAD(num) OVER w - num - 1 - (LEAD(nb) OVER w - nb) AS g
    FROM marks WINDOW w AS (PARTITION BY shift, station ORDER BY num, CASE step WHEN 'START' THEN 0 WHEN 'END' THEN 2 ELSE 1 END)
  )
  SELECT ROW_NUMBER() OVER () AS gid, shift, station, seg_lo, seg_hi, p_hi, q_lo, g, pstep, qstep, punit, qunit,
         CASE
           WHEN pstep = 'arrive' AND qstep = 'depart' THEN CASE WHEN g BETWEEN 2 AND 3 OR (g <= 1 AND punit = qunit) THEN 'only' ELSE 'any' END
           WHEN pstep = 'arrive' AND qstep = 'arrive' THEN CASE WHEN g BETWEEN 1 AND 2 THEN 'only' ELSE 'any' END
           WHEN pstep = 'depart' AND qstep = 'arrive' THEN CASE WHEN g <= 1 THEN 'empty' ELSE 'any' END
           WHEN pstep = 'depart' AND qstep = 'depart' THEN CASE WHEN g BETWEEN 1 AND 2 THEN 'only' ELSE 'any' END
           WHEN pstep = 'START' AND qstep = 'arrive' THEN CASE WHEN g <= 0 THEN 'empty' ELSE 'any' END
           WHEN pstep = 'START' AND qstep = 'depart' THEN CASE WHEN g <= 1 THEN 'only' ELSE 'any' END
           WHEN pstep = 'arrive' AND qstep = 'END' THEN CASE WHEN g <= 1 THEN 'only' ELSE 'any' END
           WHEN pstep = 'depart' AND qstep = 'END' THEN CASE WHEN g <= 0 THEN 'empty' ELSE 'any' END
           ELSE 'any' END AS cls,
         CASE WHEN pstep = 'arrive' THEN punit ELSE qunit END AS u1,
         CASE WHEN qstep = 'depart' THEN qunit ELSE punit END AS u2
  FROM s0 WHERE qstep IS NOT NULL;
-- times at which a unit was certainly at a station
CREATE TEMP TABLE atst AS
  SELECT shift, station, punit AS unit, p_hi AS lo, q_lo AS hi FROM seg
  WHERE pstep = 'arrive' AND g = 0 AND ((qstep = 'depart' AND punit = qunit) OR qstep = 'END') AND p_hi < q_lo;

-- ================================================================ items: things that can be, or are, a start
-- ex: at least one tightening certainly started in it.  hold: counts when asking whether a start is possible
CREATE TEMP TABLE item AS
  WITH u AS (
    -- no pull counter: an unrecorded tightening can start wherever the tool can run
    SELECT e.shift, e.tool, 'anon' AS typ, NULL::BIGINT AS sno, NULL::BIGINT AS num, -4000000000000000 AS lo, 4000000000000000 AS hi,
           0 AS ka, 1000000000 AS kb, FALSE AS ex, TRUE AS hold, NULL::VARCHAR[] AS progs
    FROM equipment e WHERE NOT EXISTS (SELECT 1 FROM haspulls h WHERE h.shift = e.shift AND h.tool = e.tool)
    UNION ALL SELECT shift, tool, 'pull', sno, p, lo, hi, ka, kb, TRUE, TRUE, progs FROM pulli
    UNION ALL SELECT shift, tool, 'ptail', sno, cmax, lo, hi, ka, kb, FALSE, TRUE, NULL FROM ptail
    UNION ALL
    SELECT s.shift, s.tool, CASE WHEN s.rec THEN 'rec' ELSE 'lost' END, s.sno, s.seq, s.lo, s.hi, z.c_st, z.c_en, TRUE, s.rec,
           CASE WHEN s.program IS NOT NULL THEN [s.program] END
    FROM seqi s JOIN sess z ON z.shift = s.shift AND z.tool = s.tool AND z.sno = s.sno
    UNION ALL
    -- numbers after the last received one: exist only if a pointer says so
    SELECT z.shift, z.tool, 'ltail', z.sno, COALESCE(m.n, 0), COALESCE(m.lo + 1500, z.st_lo), z.en_hi, z.c_st, z.c_en, FALSE, FALSE, NULL
    FROM sess z LEFT JOIN (SELECT shift, tool, sno, MAX(seq) AS n, MAX(lo) AS lo FROM seqi GROUP BY ALL) m
      ON m.shift = z.shift AND m.tool = z.tool AND m.sno = z.sno
    WHERE EXISTS (SELECT 1 FROM pointers p WHERE p.shift = z.shift)
    UNION ALL
    -- torque above 5 N.m: a tightening is under way and started in this very run
    SELECT shift, tool, 'torq', sno, k, tlo0, thi, k0, k - 1, TRUE, FALSE, NULL
    FROM (SELECT shift, tool, sno, k, tq, run, thi,
                 COALESCE(MAX(CASE WHEN run = 0 THEN k END) OVER w, 0) AS k0,
                 COALESCE(MAX(CASE WHEN run = 0 THEN tlo END) OVER w, -4000000000000000) AS tlo0
          FROM smp WINDOW w AS (PARTITION BY shift, tool ORDER BY k ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING))
    WHERE tq > 5 AND COALESCE(run, 1) = 1
  )
  SELECT ROW_NUMBER() OVER () AS iid, u.*, e.station FROM u JOIN equipment e ON e.shift = u.shift AND e.tool = u.tool;
-- pieces: cell x stretch in which the item can have started
CREATE TEMP TABLE ic AS
  SELECT i.iid, i.shift, i.station, c.k, GREATEST(i.lo, c.lo) AS lo, LEAST(i.hi, c.hi) AS hi, c.ok
  FROM item i JOIN cell c ON c.shift = i.shift AND c.tool = i.tool AND c.k BETWEEN i.ka AND i.kb AND c.lo <= i.hi AND c.hi >= i.lo
  WHERE c.ok OR i.typ IN ('rec', 'pull');
CREATE TEMP TABLE pc0 AS
  WITH f AS (SELECT iid, BOOL_OR(ok) AS any_ok FROM ic GROUP BY iid)
  SELECT ROW_NUMBER() OVER () AS pid, i.iid, i.k, s.gid, s.cls, s.u1, s.u2, f.any_ok,
         GREATEST(i.lo, s.seg_lo) AS lo, LEAST(i.hi, s.seg_hi) AS hi
  FROM ic i JOIN f ON f.iid = i.iid
  JOIN seg s ON s.shift = i.shift AND s.station = i.station AND s.cls <> 'empty' AND s.seg_lo <= i.hi AND s.seg_hi >= i.lo
  -- the readings contradict the record: keep it possible everywhere it is stamped, certain nowhere
  WHERE i.ok OR NOT f.any_ok;
-- a received tightening can only have started while its program can have been selected
CREATE TEMP TABLE piece AS
  WITH t AS (
    SELECT p.*, i.shift, i.tool, i.typ, i.sno, i.num, i.hold, i.progs,
           (i.ex AND p.any_ok) AS ex0,
           CASE WHEN i.typ <> 'rec' OR i.progs IS NULL THEN TRUE
                ELSE EXISTS (SELECT 1 FROM states y WHERE y.shift = i.shift AND y.tool = i.tool AND p.k BETWEEN y.ca AND y.cb
                             AND y.s_lo <= p.hi AND y.e_hi >= p.lo AND (y.prog IS NULL OR y.prog = i.progs[1])) END AS fit
    FROM pc0 p JOIN item i ON i.iid = p.iid
  ), v AS (SELECT *, BOOL_OR(fit) OVER (PARTITION BY iid) AS anyfit FROM t)
  SELECT * EXCLUDE (fit, anyfit, ex0, any_ok), (ex0 AND anyfit) AS ex, COUNT(*) OVER (PARTITION BY iid) AS npc
  FROM v WHERE fit OR NOT anyfit;

-- ================================================================ incidents (highest revision only)
CREATE TEMP TABLE inc AS
  SELECT i.*, e.station, COALESCE(i.receivedAt, 4000000000000000) AS rcv
  FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY shift, incidentId ORDER BY revision DESC NULLS LAST, receivedAt DESC NULLS LAST, status, kind, tool, program, changeId, suspectFrom, suspectTo, noticedAt) AS rn FROM incidents) i
  LEFT JOIN equipment e ON e.shift = i.shift AND e.tool = i.tool
  WHERE i.rn = 1;

-- ================================================================ tool-check: the two check moments
-- qms times are typed by hand: 30 s whatever clock.csv says
CREATE TEMP TABLE tc0 AS
  SELECT i.shift, i.incidentId, i.tool,
         i.suspectFrom - 30000 AS f_lo, LEAST(i.suspectFrom + 30000, i.suspectTo + 30000, i.rcv) AS f_hi,
         GREATEST(i.suspectTo - 30000, i.suspectFrom - 30000) AS t_lo, LEAST(i.suspectTo + 30000, i.rcv) AS t_hi,
         zf.sno AS fs, zt.sno AS ts, p.fromSequence AS fq, p.toSequence AS tq, p.fromPulls AS fp, p.toPulls AS tp,
         zf.st_lo AS fs_lo, zf.en_hi AS fs_hi, zt.st_lo AS ts_lo, zt.en_hi AS ts_hi, zf.c_st AS kf, zt.c_en AS kt,
         (zf.sno IS NOT NULL AND zt.sno IS NOT NULL AND p.fromSequence IS NOT NULL AND p.toSequence IS NOT NULL) AS hasq,
         (zf.sno IS NOT NULL AND zt.sno IS NOT NULL AND p.fromPulls IS NOT NULL AND p.toPulls IS NOT NULL
          AND EXISTS (SELECT 1 FROM haspulls h WHERE h.shift = i.shift AND h.tool = i.tool)) AS hasp
  FROM inc i
  LEFT JOIN pointers p ON p.shift = i.shift AND p.incidentId = i.incidentId
  LEFT JOIN sess zf ON zf.shift = i.shift AND zf.tool = i.tool AND zf.session = p.fromSession
  LEFT JOIN sess zt ON zt.shift = i.shift AND zt.tool = i.tool AND zt.session = p.toSession
  WHERE i.kind = 'tool-check' AND i.status <> 'withdrawn' AND i.suspectFrom IS NOT NULL AND i.suspectTo IS NOT NULL;
-- true time of the moment "number n was the last": after start n, before start n+1
CREATE TEMP TABLE bnd AS
  WITH q AS (
    SELECT shift, incidentId, tool, 'q' AS w, 'f' AS e, fs AS sno, fq AS n, fs_lo AS z_lo, fs_hi AS z_hi FROM tc0 WHERE hasq
    UNION ALL SELECT shift, incidentId, tool, 'q', 't', ts, tq, ts_lo, ts_hi FROM tc0 WHERE hasq
    UNION ALL SELECT shift, incidentId, tool, 'p', 'f', fs, fp, fs_lo, fs_hi FROM tc0 WHERE hasp
    UNION ALL SELECT shift, incidentId, tool, 'p', 't', ts, tp, ts_lo, ts_hi FROM tc0 WHERE hasp
  ), n AS (
    SELECT 'q' AS w, shift, tool, sno, seq AS n, lo, hi FROM seqi
    UNION ALL SELECT 'p', shift, tool, sno, p, lo, hi FROM pulli
  )
  SELECT q.shift, q.incidentId, q.w, q.e,
         GREATEST(q.z_lo, COALESCE(MAX(n.lo + 1500 * (q.n - n.n)) FILTER (WHERE n.n <= q.n), -4000000000000000)) AS lo,
         LEAST(q.z_hi, COALESCE(MIN(n.hi - 1500 * (n.n - q.n - 1)) FILTER (WHERE n.n > q.n), 4000000000000000)) AS hi,
         COALESCE(BOOL_OR(n.n > q.n), FALSE) AS has_next, (q.n > 0) AS has_last
  FROM q LEFT JOIN n ON n.w = q.w AND n.shift = q.shift AND n.tool = q.tool AND n.sno = q.sno
  GROUP BY q.shift, q.incidentId, q.w, q.e, q.n, q.z_lo, q.z_hi;
CREATE TEMP TABLE bn AS
  SELECT shift, incidentId, w,
         MAX(lo) FILTER (WHERE e = 'f') AS f_lo, MAX(hi) FILTER (WHERE e = 'f') AS f_hi,
         MAX(lo) FILTER (WHERE e = 't') AS t_lo, MAX(hi) FILTER (WHERE e = 't') AS t_hi,
         -- the window is (from, to]: a start inside it is 1.5 s away from the last one before and the first one after it
         MAX(lo + CASE WHEN has_last THEN 1500 ELSE 0 END) FILTER (WHERE e = 'f') AS x_lo,
         MAX(hi - CASE WHEN has_next THEN 1500 ELSE 0 END) FILTER (WHERE e = 't') AS x_hi
  FROM bnd GROUP BY shift, incidentId, w;
CREATE TEMP TABLE tc1 AS
  SELECT t.*, q.f_lo AS qf_lo, q.f_hi AS qf_hi, q.t_lo AS qt_lo, q.t_hi AS qt_hi, q.x_lo AS qx_lo, q.x_hi AS qx_hi,
         p.f_lo AS pf_lo, p.f_hi AS pf_hi, p.t_lo AS pt_lo, p.t_hi AS pt_hi, p.x_lo AS px_lo, p.x_hi AS px_hi,
         GREATEST(t.f_lo, COALESCE(q.f_lo, t.f_lo), COALESCE(p.f_lo, t.f_lo)) AS af_lo,
         LEAST(t.f_hi, COALESCE(q.f_hi, t.f_hi), COALESCE(p.f_hi, t.f_hi)) AS af_hi,
         GREATEST(t.t_lo, COALESCE(q.t_lo, t.t_lo), COALESCE(p.t_lo, t.t_lo)) AS at_lo,
         LEAST(t.t_hi, COALESCE(q.t_hi, t.t_hi), COALESCE(p.t_hi, t.t_hi)) AS at_hi,
         -- numbers and pull counts must agree with each other too
         COALESCE((t.hasq AND (t.fs > t.ts OR (t.fs = t.ts AND t.fq > t.tq)))
         OR (t.hasp AND (t.fs > t.ts OR (t.fs = t.ts AND t.fp > t.tp)))
         OR (t.hasq AND t.hasp AND (t.fp < t.fq OR t.tp < t.tq OR (t.fs = t.ts AND t.tp - t.fp < t.tq - t.fq)
             OR EXISTS (SELECT 1 FROM mapb m WHERE m.shift = t.shift AND m.tool = t.tool AND m.fits AND (
                    (m.sno = t.fs AND m.seq = t.fq AND m.plo > t.fp) OR (m.sno = t.fs AND m.seq = t.fq + 1 AND m.phi <= t.fp)
                 OR (m.sno = t.ts AND m.seq = t.tq AND m.plo > t.tp) OR (m.sno = t.ts AND m.seq = t.tq + 1 AND m.phi <= t.tp))))), FALSE) AS bad
  FROM tc0 t LEFT JOIN bn q ON q.shift = t.shift AND q.incidentId = t.incidentId AND q.w = 'q'
             LEFT JOIN bn p ON p.shift = t.shift AND p.incidentId = t.incidentId AND p.w = 'p';
-- one variant normally ('a': time and pointer together).  When they cannot all be true: one variant each, a car is
-- released only if every variant releases it and affected only if every variant says so.
CREATE TEMP TABLE tw AS
  WITH c AS (SELECT *, ((hasq OR hasp) AND (bad OR af_lo > af_hi OR at_lo > at_hi OR af_lo > at_hi)) AS clash,
                    COALESCE(bad OR qf_lo > pf_hi OR pf_lo > qf_hi OR qt_lo > pt_hi OR pt_lo > qt_hi, FALSE) AS bad2 FROM tc1)
  SELECT shift, incidentId, tool, 'a' AS v, af_lo AS f_lo, af_hi AS f_hi, at_lo AS t_lo, at_hi AS t_hi,
         GREATEST(af_lo, COALESCE(qx_lo, af_lo), COALESCE(px_lo, af_lo)) AS x_lo,
         LEAST(at_hi, COALESCE(qx_hi, at_hi), COALESCE(px_hi, at_hi)) AS x_hi,
         hasq AS useq, hasp AS usep, fs, ts, fq, tq, fp, tp,
         CASE WHEN hasq OR hasp THEN kf ELSE 0 END AS kf, CASE WHEN hasq OR hasp THEN kt ELSE 1000000000 END AS kt, FALSE AS clash
  FROM c WHERE NOT clash
  UNION ALL
  SELECT shift, incidentId, tool, 't', f_lo, f_hi, t_lo, t_hi, f_lo, t_hi, FALSE, FALSE, fs, ts, fq, tq, fp, tp, 0, 1000000000, TRUE FROM c WHERE clash
  UNION ALL
  -- the pointer without the written time at the end(s) where they clash; both numbers together if they agree
  SELECT shift, incidentId, tool, w, CASE WHEN fok THEN GREATEST(f_lo, bf_lo) ELSE bf_lo END, CASE WHEN fok THEN LEAST(f_hi, bf_hi) ELSE bf_hi END,
         CASE WHEN tok THEN GREATEST(t_lo, bt_lo) ELSE bt_lo END, CASE WHEN tok THEN LEAST(t_hi, bt_hi) ELSE bt_hi END,
         CASE WHEN fok THEN GREATEST(f_lo, bx_lo) ELSE bx_lo END, CASE WHEN tok THEN LEAST(t_hi, bx_hi) ELSE bx_hi END,
         w <> 'p' AND hasq, w <> 'q' AND hasp, fs, ts, fq, tq, fp, tp, kf, kt, TRUE
  FROM (SELECT *, bf_lo <= f_hi AND bf_hi >= f_lo AS fok, bt_lo <= t_hi AND bt_hi >= t_lo AS tok FROM (
          SELECT *, 'b' AS w, GREATEST(COALESCE(qf_lo, pf_lo), COALESCE(pf_lo, qf_lo)) AS bf_lo, LEAST(COALESCE(qf_hi, pf_hi), COALESCE(pf_hi, qf_hi)) AS bf_hi,
                 GREATEST(COALESCE(qt_lo, pt_lo), COALESCE(pt_lo, qt_lo)) AS bt_lo, LEAST(COALESCE(qt_hi, pt_hi), COALESCE(pt_hi, qt_hi)) AS bt_hi,
                 GREATEST(COALESCE(qx_lo, px_lo), COALESCE(px_lo, qx_lo)) AS bx_lo, LEAST(COALESCE(qx_hi, px_hi), COALESCE(px_hi, qx_hi)) AS bx_hi
          FROM c WHERE clash AND NOT bad2
          UNION ALL SELECT *, 'q', qf_lo, qf_hi, qt_lo, qt_hi, qx_lo, qx_hi FROM c WHERE clash AND bad2 AND hasq
          UNION ALL SELECT *, 'p', pf_lo, pf_hi, pt_lo, pt_hi, px_lo, px_hi FROM c WHERE clash AND bad2 AND hasp));
CREATE TEMP TABLE hit_tc AS
  WITH j AS (
    SELECT w.shift, w.incidentId, w.v, p.pid, p.iid, p.typ, p.npc, p.gid, p.cls, p.u1, p.u2, p.lo, p.hi, p.hold, p.ex, p.k,
           w.x_lo, w.x_hi, w.kf, w.kt, (p.lo > w.f_hi AND p.hi <= w.t_lo) AS tin,
           -- number-exact membership: TRUE / FALSE, NULL when only time can tell
           CASE WHEN p.typ IN ('rec', 'lost') AND w.useq THEN (p.sno > w.fs OR (p.sno = w.fs AND p.num > w.fq)) AND (p.sno < w.ts OR (p.sno = w.ts AND p.num <= w.tq))
                WHEN p.typ = 'pull' AND w.usep THEN (p.sno > w.fs OR (p.sno = w.fs AND p.num > w.fp)) AND (p.sno < w.ts OR (p.sno = w.ts AND p.num <= w.tp))
                WHEN p.typ = 'ptail' AND w.usep THEN
                  CASE WHEN p.sno < w.fs OR p.sno > w.ts THEN FALSE
                       WHEN p.sno = w.ts THEN w.tp > GREATEST(p.num, CASE WHEN w.fs = w.ts THEN w.fp ELSE 0 END) END
                WHEN p.typ = 'ltail' THEN
                  w.useq AND p.sno = w.ts AND w.tq > GREATEST(p.num, CASE WHEN w.fs = w.ts THEN w.fq ELSE 0 END)
           END AS exact
    FROM tw w JOIN piece p ON p.shift = w.shift AND p.tool = w.tool
  ), m AS (
    SELECT *, (hi >= x_lo AND lo <= x_hi AND k BETWEEN kf AND kt) AS ov FROM j
    WHERE exact IS DISTINCT FROM FALSE AND (typ <> 'ltail' OR exact)
  ), h AS (SELECT *, BOOL_OR(ov) OVER (PARTITION BY shift, incidentId, v, iid) AS anyov FROM m)
  SELECT shift, incidentId, v, iid, typ, npc, gid, cls, u1, u2, hold,
         CASE WHEN ov THEN GREATEST(lo, x_lo) ELSE lo END AS lo, CASE WHEN ov THEN LEAST(hi, x_hi) ELSE hi END AS hi,
         COALESCE(exact, FALSE) AS exact, (ex OR (typ IN ('ptail', 'ltail') AND COALESCE(exact, FALSE))) AND anyov AS ex,
         (COALESCE(exact, FALSE) OR tin) AS cert
  FROM h WHERE ov OR (exact AND NOT anyov);

-- ================================================================ wrong-program: which selection
CREATE TEMP TABLE wp AS
  WITH cmd AS (
    SELECT c.shift, c.changeId, c.commandId, c.event, c."at" AS t, COALESCE(c.receivedAt, 4000000000000000) AS rcv,
           CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = c.shift AND u.clock = 'gateway' AND c."at" BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err
    FROM commands c WHERE c.changeId <> '' AND c."at" IS NOT NULL
  ), a AS (
    SELECT shift, changeId, MIN(t - 3000 - err) FILTER (WHERE event = 'applied') AS a_lo,
           MAX(LEAST(t + err, rcv)) FILTER (WHERE event = 'applied') AS a_hi,
           COALESCE(MIN(t - err) FILTER (WHERE event = 'approved'), MIN(t - err) FILTER (WHERE event = 'requested')) AS ap_lo,
           COUNT(DISTINCT commandId) = COUNT(DISTINCT CASE WHEN event = 'refused' THEN commandId END) AS allref
    FROM cmd GROUP BY shift, changeId
  )
  SELECT i.shift, i.incidentId, i.tool, i.program, a.a_lo, a.a_hi, a.ap_lo,
         i.noticedAt - 30000 AS n_lo, LEAST(i.noticedAt + 30000, i.rcv) AS n_hi,
         CASE WHEN i.changeId <> '' AND a.a_lo IS NOT NULL THEN 'cmd'
              WHEN i.changeId <> '' AND COALESCE(a.allref, FALSE) THEN 'refused'
              WHEN i.changeId <> '' THEN 'unconfirmed'
              WHEN i.noticedAt IS NOT NULL THEN 'noticed' ELSE 'none' END AS mode,
         z.sno AS ps, p.selectionCount AS pc
  FROM inc i LEFT JOIN a ON a.shift = i.shift AND a.changeId = i.changeId
  LEFT JOIN pointers p ON p.shift = i.shift AND p.incidentId = i.incidentId AND p.selectionCount IS NOT NULL
  LEFT JOIN sess z ON z.shift = i.shift AND z.tool = i.tool AND z.session = p.session
  WHERE i.kind = 'wrong-program' AND i.status <> 'withdrawn';
-- does the state fit what the incident and the command records say about time
CREATE TEMP TABLE wst AS
  SELECT w.shift, w.incidentId, w.mode, w.program, s.* EXCLUDE (shift),
         CASE w.mode WHEN 'cmd' THEN s.c_hi >= 1 AND s.s_lo <= w.a_hi AND s.s_hi >= w.a_lo
                     WHEN 'noticed' THEN s.s_lo <= w.n_hi AND s.e_hi >= w.n_lo
                     WHEN 'unconfirmed' THEN s.c_hi >= 1 AND s.s_hi >= COALESCE(w.ap_lo, s.s_hi)
                     WHEN 'refused' THEN FALSE ELSE TRUE END AS tfit,
         (s.prog IS NULL OR s.prog = w.program) AS pfit,
         COALESCE(w.ps = s.sno AND w.pc BETWEEN s.c_lo AND s.c_hi, FALSE) AS ptr,
         w.a_lo, w.a_hi, w.ap_lo, w.n_lo, w.n_hi
  FROM wp w JOIN states s ON s.shift = w.shift AND s.tool = w.tool;
CREATE TEMP TABLE cand AS
  SELECT 't' AS v, * FROM wst WHERE tfit AND pfit
  UNION ALL SELECT 'p', * FROM wst WHERE ptr
  UNION ALL
  -- nothing fits: every state with that program stays possible
  SELECT 't', w.* FROM wst w WHERE w.pfit AND w.mode <> 'refused'
    AND NOT EXISTS (SELECT 1 FROM wst x WHERE x.shift = w.shift AND x.incidentId = w.incidentId AND x.tfit AND x.pfit);
-- the counter restarts with a session, the selection does not: the epoch can run on into the next session's count 0,
-- and a state with count 0 can have begun in the session before.  Possible, never certain.
CREATE TEMP TABLE sbrk AS
  SELECT w.shift, w.incidentId, s.sno,
         COALESCE(BOOL_OR(s.kind = 'obs' AND (s.c_lo >= 1 OR s.prog <> w.program)), FALSE) AS brk
  FROM wp w JOIN states s ON s.shift = w.shift AND s.tool = w.tool GROUP BY w.shift, w.incidentId, s.sno;
CREATE TEMP TABLE ep AS
  WITH n AS (SELECT shift, incidentId, v, COUNT(*) AS n, BOOL_AND(kind = 'obs') AS seen, BOOL_AND(tfit) AS tf FROM cand GROUP BY shift, incidentId, v),
  x AS (
    SELECT c.shift, c.incidentId, c.v, c.sid, c.ca, c.cb, c.fa, c.la, c.pfit, c.tfit,
           (n.n = 1 AND n.seen AND c.mode <> 'refused' AND (c.v = 'p' OR (n.tf AND c.mode IN ('cmd', 'noticed')))) AS certain,
           CASE WHEN c.tfit AND c.mode = 'cmd' THEN GREATEST(c.s_lo, c.a_lo) WHEN c.tfit AND c.mode = 'unconfirmed' THEN GREATEST(c.s_lo, COALESCE(c.ap_lo, c.s_lo)) ELSE c.s_lo END AS s_lo,
           CASE WHEN c.tfit AND c.mode = 'cmd' THEN LEAST(c.s_hi, c.a_hi) WHEN c.v = 't' AND c.tfit AND c.mode = 'noticed' THEN LEAST(c.s_hi, c.n_hi) ELSE c.s_hi END AS s_hi,
           CASE WHEN c.v = 't' AND c.tfit AND c.mode = 'noticed' THEN GREATEST(c.e_lo, c.n_lo) ELSE c.e_lo END AS e_lo, c.e_hi
    FROM cand c JOIN n ON n.shift = c.shift AND n.incidentId = c.incidentId AND n.v = c.v
    UNION ALL
    SELECT c.shift, c.incidentId, c.v, s.sid, s.ca, s.cb, s.fa, s.la, TRUE, s.tfit, FALSE, s.s_lo, s.s_hi, s.e_lo, s.e_hi
    FROM cand c JOIN wst s ON s.shift = c.shift AND s.incidentId = c.incidentId AND s.pfit
    WHERE (c.islast AND s.is0 AND s.sno > c.sno
           AND NOT EXISTS (SELECT 1 FROM sbrk b WHERE b.shift = c.shift AND b.incidentId = c.incidentId AND b.brk AND b.sno > c.sno AND b.sno < s.sno))
       OR (c.is0 AND (c.mode = 'noticed' OR c.v = 'p') AND s.islast AND s.sno < c.sno
           AND NOT EXISTS (SELECT 1 FROM sbrk b WHERE b.shift = c.shift AND b.incidentId = c.incidentId AND b.brk AND b.sno < c.sno AND b.sno > s.sno))
  )
  SELECT shift, incidentId, v, sid, ca, cb, fa, la, BOOL_OR(certain) AS certain, BOOL_OR(tfit) AS tfit, BOOL_AND(pfit) AS pfit,
         MIN(s_lo) AS s_lo, MIN(s_hi) AS s_hi, MAX(e_lo) AS e_lo, MAX(e_hi) AS e_hi
  FROM x GROUP BY shift, incidentId, v, sid, ca, cb, fa, la;
CREATE TEMP TABLE epoch AS
  WITH f AS (
    SELECT shift, incidentId, BOOL_OR(v = 'p') AS hasp, COALESCE(BOOL_OR(tfit) FILTER (WHERE v = 'p'), FALSE)
           AND COALESCE(BOOL_AND(pfit) FILTER (WHERE v = 'p'), FALSE) AS agree
    FROM ep GROUP BY shift, incidentId)
  SELECT ep.*, (f.hasp AND NOT f.agree) AS clash FROM ep JOIN f ON f.shift = ep.shift AND f.incidentId = ep.incidentId
  WHERE CASE WHEN NOT f.hasp THEN TRUE WHEN f.agree THEN ep.v = 'p' ELSE TRUE END;
CREATE TEMP TABLE hit_wp AS
  WITH j AS (
    SELECT w.shift, w.incidentId, e.v, p.pid, p.iid, p.typ, p.npc, p.gid, p.cls, p.u1, p.u2, p.hold, p.ex,
           GREATEST(p.lo, e.s_lo) AS lo, LEAST(p.hi, e.e_hi) AS hi,
           (e.certain AND (
              ((p.k >= e.fa OR p.lo >= e.s_hi) AND (p.k <= e.la OR p.hi <= e.e_lo))
              OR (p.typ = 'rec' AND p.progs IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM states y WHERE y.shift = p.shift AND y.tool = p.tool AND y.sid <> e.sid
                                  AND p.k BETWEEN y.ca AND y.cb AND y.s_lo <= p.hi AND y.e_hi >= p.lo
                                  AND (y.prog IS NULL OR y.prog = p.progs[1]))))) AS cert
    FROM wp w JOIN epoch e ON e.shift = w.shift AND e.incidentId = w.incidentId
    JOIN piece p ON p.shift = w.shift AND p.tool = w.tool AND p.typ <> 'ltail' AND p.k BETWEEN e.ca AND e.cb AND p.lo <= e.e_hi AND p.hi >= e.s_lo
    WHERE p.progs IS NULL OR LIST_CONTAINS(p.progs, w.program) OR NOT e.pfit
  )
  SELECT shift, incidentId, v, iid, typ, npc, gid, cls, u1, u2, hold, MIN(lo) AS lo, MAX(hi) AS hi, FALSE AS exact, ex, BOOL_OR(cert) AS cert
  FROM j GROUP BY shift, incidentId, v, pid, iid, typ, npc, gid, cls, u1, u2, hold, ex;

-- ================================================================ per unit
CREATE TEMP TABLE hits AS SELECT * FROM hit_tc UNION ALL SELECT * FROM hit_wp;
-- a certain start: every piece it can be in is inside the window and leaves the same single car
CREATE TEMP TABLE affv AS
  SELECT shift, incidentId, v, MIN(u1) AS unit, typ, iid
  FROM hits WHERE ex
  GROUP BY shift, incidentId, v, typ, iid, npc, exact
  HAVING BOOL_AND(cert) AND (exact OR COUNT(*) = npc) AND BOOL_AND(cls = 'only') AND MIN(u1) = MAX(u1) AND MIN(u2) = MAX(u2) AND MIN(u1) = MIN(u2);
CREATE TEMP TABLE vars AS
  SELECT shift, incidentId, v, BOOL_OR(clash) AS clash
  FROM (SELECT shift, incidentId, v, clash FROM tw UNION ALL SELECT shift, incidentId, v, clash FROM epoch) GROUP BY shift, incidentId, v;
CREATE TEMP TABLE uaff AS
  WITH a AS (SELECT shift, incidentId, unit, COUNT(DISTINCT v) AS nv, STRING_AGG(DISTINCT typ, ',' ORDER BY typ) AS how FROM affv GROUP BY shift, incidentId, unit),
  x AS (SELECT shift, incidentId, COUNT(*) AS nv FROM vars GROUP BY shift, incidentId)
  SELECT a.* FROM a JOIN x ON x.shift = a.shift AND x.incidentId = a.incidentId AND x.nv = a.nv;
CREATE TEMP TABLE holdseg AS
  SELECT DISTINCT shift, incidentId, gid, cls, u1, u2, lo, hi, typ, cert FROM hits WHERE hold AND lo <= hi;
CREATE TEMP TABLE uposs AS
  SELECT sc.shift, sc.incidentId, sc.unit, BOOL_OR(h.cls = 'any') AS hole, BOOL_OR(h.typ = 'anon') AS unrec,
         BOOL_OR(h.typ = 'ptail') AS tail, BOOL_OR(h.typ = 'rec') AS rec, BOOL_OR(h.typ = 'pull') AS pull,
         BOOL_OR(h.typ IN ('rec', 'pull') AND NOT h.cert) AS edge
  FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
  JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
  JOIN holdseg h ON h.shift = sc.shift AND h.incidentId = sc.incidentId
  WHERE (h.cls = 'only' AND (h.u1 = sc.unit OR h.u2 = sc.unit))
     OR (h.cls = 'any'
         -- a car certainly at the other station all that time is not the unseen one
         AND NOT EXISTS (SELECT 1 FROM atst a WHERE a.shift = sc.shift AND a.unit = sc.unit AND a.station <> i.station
                         AND a.lo <= h.lo AND a.hi >= h.hi))
  GROUP BY sc.shift, sc.incidentId, sc.unit;

SELECT sc.shift, sc.incidentId, sc.unit,
       CASE WHEN i.incidentId IS NULL THEN 'unknown'
            WHEN i.status = 'withdrawn' THEN 'not-affected'
            WHEN i.station IS NULL OR i.kind NOT IN ('tool-check', 'wrong-program')
                 OR (i.kind = 'tool-check' AND (i.suspectFrom IS NULL OR i.suspectTo IS NULL)) THEN 'unknown'
            WHEN a.unit IS NOT NULL THEN 'affected'
            WHEN p.unit IS NOT NULL THEN 'unknown'
            ELSE 'not-affected' END AS answer,
       CASE WHEN i.incidentId IS NULL THEN 'incident not in the records'
            WHEN i.status = 'withdrawn' THEN 'highest revision is withdrawn'
            WHEN i.station IS NULL OR i.kind NOT IN ('tool-check', 'wrong-program')
                 OR (i.kind = 'tool-check' AND (i.suspectFrom IS NULL OR i.suspectTo IS NULL)) THEN 'incident record incomplete'
            WHEN a.unit IS NOT NULL THEN 'a tightening certainly started in the epoch with only this unit in ' || i.station || ' (' || a.how || ')'
            WHEN p.unit IS NOT NULL THEN 'cannot settle:'
                 || CASE WHEN COALESCE(c.clash, FALSE) THEN ' pointer contradicts the other records;' ELSE '' END
                 || CASE WHEN p.edge THEN ' a tightening is within clock error of the epoch boundary or the selection is not pinned;' ELSE '' END
                 || CASE WHEN (p.rec OR p.pull) AND NOT p.edge THEN ' a tightening is near a car change;' ELSE '' END
                 || CASE WHEN p.unrec THEN ' the tool can have run and an unrecorded tightening cannot be ruled out;' ELSE '' END
                 || CASE WHEN p.tail THEN ' pull count not read for part of the time;' ELSE '' END
                 || CASE WHEN p.hole THEN ' scan numbers missing at ' || i.station || ';' ELSE '' END
            ELSE 'no tightening can have started in the epoch while this unit can have been in ' || i.station END AS reason
FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
LEFT JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
LEFT JOIN uaff a ON a.shift = sc.shift AND a.incidentId = sc.incidentId AND a.unit = sc.unit
LEFT JOIN uposs p ON p.shift = sc.shift AND p.incidentId = sc.incidentId AND p.unit = sc.unit
LEFT JOIN (SELECT shift, incidentId, BOOL_OR(clash) AS clash FROM vars GROUP BY shift, incidentId) c ON c.shift = sc.shift AND c.incidentId = sc.incidentId
ORDER BY sc.shift, sc.incidentId, sc.unit;
