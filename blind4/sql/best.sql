-- best.sql  (DuckDB; several statements, the last one returns the answers)
-- Uses only the SPEC section 3 guarantees (plus section 1: one car per station, a car is in one place).
-- Readings of a tool are numbered k in their true order.  A run can only be where the readings allow one: a seen
-- group of "running" readings, or a hole between two readings that is long enough ("hidden").  Everything else is
-- an interval of possible true times.  See NOTES.md.

-- ================================================================ clocks
CREATE TEMP TABLE needclock AS
  SELECT DISTINCT shift, signalClock AS clock FROM equipment
  UNION SELECT DISTINCT shift, resultClock FROM equipment
  UNION SELECT DISTINCT shift, 'mes' FROM equipment;
-- spans (own time of the clock) where a stamp can be off by 30 s.  Rows of a clock less than 60 s apart may have
-- happened in the other order: after such a cluster the state is known only if all its rows say "synced".  Every
-- span is padded by 60 s, because the stamp of the change and the stamp in question can each be off by 30 s.
CREATE TEMP TABLE unsync AS
  WITH c1 AS (
    SELECT shift, clock, status, "at", CASE WHEN "at" - LAG("at") OVER w <= 61000 THEN 0 ELSE 1 END AS nw
    FROM clock WHERE "at" IS NOT NULL WINDOW w AS (PARTITION BY shift, clock ORDER BY "at")
  ), c2 AS (SELECT *, SUM(nw) OVER (PARTITION BY shift, clock ORDER BY "at" ROWS UNBOUNDED PRECEDING) AS cl FROM c1),
  c3 AS (SELECT shift, clock, cl, MIN("at") AS lo, MAX("at") AS hi, COALESCE(BOOL_AND(status = 'synced'), FALSE) AS ok
         FROM c2 GROUP BY shift, clock, cl)
  SELECT c.shift, c.clock, c.lo - 61000 AS lo,
         COALESCE((SELECT MIN(n.hi) FROM c3 n WHERE n.shift = c.shift AND n.clock = c.clock AND n.ok AND n.cl > c.cl),
                  4000000000000000) + 61000 AS hi
  FROM c3 c WHERE NOT c.ok
  UNION ALL
  -- before its first row nothing is known of a clock, and the first row is a change like any other
  SELECT n.shift, n.clock, -4000000000000000, COALESCE(MIN(c."at") + 61000, 4000000000000000)
  FROM needclock n LEFT JOIN clock c ON c.shift = n.shift AND c.clock = n.clock AND c."at" IS NOT NULL
  GROUP BY n.shift, n.clock
  UNION ALL
  SELECT DISTINCT shift, clock, -4000000000000000, 4000000000000000 FROM clock WHERE "at" IS NULL OR status IS NULL;

-- ================================================================ readings (bad rows say nothing, not even a time)
CREATE TEMP TABLE smp0 AS
  WITH r AS (
    SELECT shift, tool, session, sequence, sourceTime, receivedAt, TRY_CAST(value AS DOUBLE) AS run, NULL::BIGINT AS cyc
    FROM signals WHERE quality = 'good' AND sequence IS NOT NULL AND sourceTime IS NOT NULL
    UNION ALL
    SELECT shift, tool, session, sequence, sourceTime, receivedAt, NULL, cycles
    FROM cyc WHERE quality = 'good' AND sequence IS NOT NULL AND sourceTime IS NOT NULL AND cycles IS NOT NULL
  )
  SELECT shift, tool, session, sequence AS seq, MIN(sourceTime) AS src, MIN(receivedAt) AS rcv,
         CASE WHEN MIN(run) = MAX(run) AND MIN(run) IN (0, 1) THEN MIN(run)::INTEGER END AS run,
         CASE WHEN MIN(cyc) = MAX(cyc) THEN MIN(cyc) END AS cyc
  FROM r GROUP BY shift, tool, session, sequence;
-- readings are one period apart, so while the stamps advance by whole periods the offset of the clock is constant
-- and receivedAt (0..5 s after the reading while the session is up) pins it.
-- mhi: the latest end of all spans that begin at or before this one (a stamp is inside a span iff it is at or
-- before the mhi of the last span beginning at or before it)
CREATE TEMP TABLE unsyncm AS
  SELECT shift, clock, lo, MAX(hi) OVER (PARTITION BY shift, clock ORDER BY lo ROWS UNBOUNDED PRECEDING) AS mhi FROM unsync;
CREATE TEMP TABLE smp1 AS
  WITH s0 AS (
    SELECT s.*, e.periodMs, e.signalClock, COALESCE(s.src - e.periodMs * s.seq, -3000000000000000 + s.seq) AS okey, COALESCE(l.lost_rcv, 4000000000000000) AS lost_rcv
    FROM smp0 s JOIN equipment e ON e.shift = s.shift AND e.tool = s.tool
    LEFT JOIN (SELECT shift, tool, session, MIN(receivedAt) AS lost_rcv FROM sessions WHERE event = 'lost' GROUP BY ALL) l
      ON l.shift = s.shift AND l.tool = s.tool AND l.session = s.session
  ), a AS (
    SELECT s.* EXCLUDE (signalClock), CASE WHEN s.src <= u.mhi THEN 30000 ELSE 1000 END AS err
    FROM s0 s ASOF LEFT JOIN unsyncm u ON u.shift = s.shift AND u.clock = s.signalClock AND s.src >= u.lo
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
  SELECT shift, tool, session, seq, periodMs, run, cyc,
         MAX(t0) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS UNBOUNDED PRECEDING) AS tlo,
         MIN(t1) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS thi
  FROM c;

-- ================================================================ tool sessions
-- up: some moment of the session is not later than this; dn: some moment of it is not earlier than this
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
           MIN(t - err) FILTER (WHERE event = 'end') AS end_lo
    FROM ev GROUP BY ALL
  ), ms AS (SELECT shift, tool, session, MIN(thi) AS f_hi, MAX(tlo) AS l_lo FROM smp1 GROUP BY ALL)
  SELECT i.*, v.st_lo, v.st_hi, v.end_hi, m.f_hi, m.l_lo, (m.session IS NOT NULL) AS hasr,
         LEAST(COALESCE(v.st_hi, 4000000000000000), COALESCE(m.f_hi, 4000000000000000), COALESCE(v.end_hi, 4000000000000000)) AS up,
         GREATEST(COALESCE(v.st_lo, -4000000000000000), COALESCE(m.l_lo, -4000000000000000), COALESCE(v.end_lo, -4000000000000000)) AS dn
  FROM ids i
  LEFT JOIN evg v ON v.shift = i.shift AND v.tool = i.tool AND v.session = i.session
  LEFT JOIN ms m ON m.shift = i.shift AND m.tool = i.tool AND m.session = i.session;
-- One session at a time, each current until the next one starts (nothing says the tool rests after "end" or "lost").
-- Session a is before session b only when the records prove it: a moment of a certainly before a moment of b.
-- sno orders the readings; a session whose place among the others is not proven gets none and its readings are not
-- used (what they covered becomes a hole).
CREATE TEMP TABLE sess AS
  WITH pr AS (
    SELECT a.shift, a.tool, a.session, a.hasr AND b.hasr AS two, a.up < b.dn AS ab, b.up < a.dn AS ba, b.l_lo AS b_l_lo,
           LEAST(COALESCE(b.st_hi, 4000000000000000), COALESCE(b.f_hi, 4000000000000000)) AS b_st
    FROM sess1 a JOIN sess1 b ON b.shift = a.shift AND b.tool = a.tool AND b.session <> a.session
  ), ag AS (
    SELECT shift, tool, session, MAX(b_l_lo) FILTER (WHERE ba AND NOT ab) AS p_lo, MIN(b_st) FILTER (WHERE ab AND NOT ba) AS n_hi,
           COUNT(*) FILTER (WHERE two AND ba AND NOT ab) AS nbef, COUNT(*) FILTER (WHERE two AND ab = ba) AS nodd
    FROM pr GROUP BY shift, tool, session
  )
  SELECT s.shift, s.tool, s.session, s.end_hi,
         CASE WHEN s.hasr AND COALESCE(g.nodd, 0) = 0 THEN COALESCE(g.nbef, 0) + 1 END AS sno,
         GREATEST(COALESCE(s.st_lo, -4000000000000000), COALESCE(g.p_lo, -4000000000000000)) AS st_lo,
         COALESCE(g.n_hi, 4000000000000000) AS en_hi
  FROM sess1 s LEFT JOIN ag g ON g.shift = s.shift AND g.tool = s.tool AND g.session = s.session;

-- ================================================================ readings in order; where a run can be
CREATE TEMP TABLE smp AS
  SELECT s.*, z.sno, ROW_NUMBER() OVER (PARTITION BY s.shift, s.tool ORDER BY z.sno, s.seq) AS k
  FROM smp1 s JOIN sess z ON z.shift = s.shift AND z.tool = s.tool AND z.session = s.session AND z.sno IS NOT NULL;
CREATE TEMP TABLE rr AS
  SELECT shift, tool, k, sno, seq, periodMs, run, tlo, thi,
         LAG(k) OVER w AS pk, LAG(run) OVER w AS prun, LAG(tlo) OVER w AS ptlo, LAG(sno) OVER w AS psno, LAG(seq) OVER w AS pseq,
         LEAD(k) OVER w AS nk, LEAD(run) OVER w AS nrun, LEAD(thi) OVER w AS nthi
  FROM smp WHERE run IS NOT NULL
  WINDOW w AS (PARTITION BY shift, tool ORDER BY k);
-- seen group: "running" readings with no "stopped" reading between them.  k0 = the reading before it (0 = none).
-- The group began after reading k0 and not after reading k1; all of it lies in [lo, hi].
CREATE TEMP TABLE grp AS
  WITH m AS (SELECT *, SUM(CASE WHEN run = 1 AND COALESCE(prun, 0) = 0 THEN 1 ELSE 0 END)
                       OVER (PARTITION BY shift, tool ORDER BY k) AS g FROM rr)
  SELECT shift, tool, g, MIN(k) AS k1, MAX(k) AS k2,
         COALESCE(MAX(pk) FILTER (WHERE COALESCE(prun, 0) = 0), 0) AS k0,
         COALESCE(MAX(ptlo) FILTER (WHERE COALESCE(prun, 0) = 0), -4000000000000000) AS lo,
         COALESCE(MAX(nthi) FILTER (WHERE COALESCE(nrun, 0) = 0), 4000000000000000) AS hi
  FROM m WHERE run = 1 GROUP BY shift, tool, g;
-- hidden: a hole between two readings in which a run can start that no reading shows.  Runs and stops last 2 s or
-- more: between equal readings the hole must be longer than 2 s, between different ones longer than 4 s.
CREATE TEMP TABLE hid AS
  SELECT shift, tool, pk AS ka, k AS kb, ptlo AS lo, thi AS hi
  FROM rr
  WHERE pk IS NOT NULL
    AND CASE WHEN psno = sno AND periodMs IS NOT NULL THEN (seq - pseq) * periodMs ELSE thi - ptlo END > CASE WHEN prun = run THEN 2000 ELSE 4000 END
  UNION ALL
  SELECT e.shift, e.tool, 0, COALESCE(MIN(r.k), 1000000000), -4000000000000000,
         COALESCE(MIN(r.thi) FILTER (WHERE r.pk IS NULL), 4000000000000000)
  FROM equipment e LEFT JOIN rr r ON r.shift = e.shift AND r.tool = e.tool GROUP BY e.shift, e.tool
  UNION ALL
  SELECT shift, tool, k, 1000000000, tlo, 4000000000000000 FROM rr WHERE nk IS NULL;
-- plo..phi orders the places: a group by its readings, a hole half a step after its first reading
CREATE TEMP TABLE place AS
  SELECT ROW_NUMBER() OVER () AS pid, * FROM (
    SELECT shift, tool, 'g' AS typ, k1::DOUBLE AS plo, k2::DOUBLE AS phi, k1 AS ka, k2 AS kb, k0, lo, hi FROM grp
    UNION ALL
    SELECT shift, tool, 'h', ka + 0.5, ka + 0.5, ka, kb, NULL, lo, hi FROM hid);

-- ================================================================ numbered tightenings: 1..highest received number
CREATE TEMP TABLE tg0 AS
  WITH g AS (
    SELECT t.shift, t.tool, t.session, t.sequence AS seq, MIN(t.startedAt) AS s0, MAX(t.startedAt) AS s1,
           MIN(t.receivedAt) AS rcv, COUNT(*) FILTER (WHERE t.startedAt IS NULL) AS n_null
    FROM tightenings t WHERE t.sequence >= 1 GROUP BY t.shift, t.tool, t.session, t.sequence
  ), h AS (
    SELECT g.*, CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = g.shift AND u.clock = e.resultClock
                                    AND (g.s0 BETWEEN u.lo AND u.hi OR g.s1 BETWEEN u.lo AND u.hi)) THEN 30000 ELSE 1000 END AS err
    FROM g JOIN equipment e ON e.shift = g.shift AND e.tool = g.tool
  )
  SELECT h.shift, h.tool, h.session, h.seq,
         GREATEST(CASE WHEN n_null > 0 THEN -4000000000000000 ELSE s0 - err END, z.st_lo) AS lo0,
         LEAST(CASE WHEN n_null > 0 THEN 4000000000000000 ELSE s1 + err END, COALESCE(rcv, 4000000000000000),
               z.en_hi, COALESCE(z.end_hi, 4000000000000000)) AS hi0
  FROM h JOIN sess z ON z.shift = h.shift AND z.tool = h.tool AND z.session = h.session;
CREATE TEMP TABLE item AS
  WITH m AS (SELECT shift, tool, session, MAX(seq) AS n FROM tg0 GROUP BY shift, tool, session),
  n AS (SELECT shift, tool, session, UNNEST(RANGE(1, n + 1)) AS seq FROM m),
  j AS (
    SELECT n.*, (t.seq IS NOT NULL) AS rec, COALESCE(t.lo0, z.st_lo) AS lo0, COALESCE(t.hi0, z.en_hi) AS hi0
    FROM n JOIN sess z ON z.shift = n.shift AND z.tool = n.tool AND z.session = n.session
    LEFT JOIN tg0 t ON t.shift = n.shift AND t.tool = n.tool AND t.session = n.session AND t.seq = n.seq
  ), p AS (
    -- number order is time order, starts are 1.5 s or more apart
    SELECT *, MAX(lo0 - 1500 * seq) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS UNBOUNDED PRECEDING) + 1500 * seq AS lo1,
              MIN(hi0 - 1500 * seq) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) + 1500 * seq AS hi1
    FROM j
  )
  SELECT ROW_NUMBER() OVER () AS iid, p.shift, p.tool, e.station, CASE WHEN rec THEN 'rec' ELSE 'lost' END AS typ,
         CASE WHEN lo1 <= hi1 THEN lo1 ELSE lo0 END AS lo, CASE WHEN lo1 <= hi1 THEN hi1 ELSE hi0 END AS hi
  FROM p JOIN equipment e ON e.shift = p.shift AND e.tool = p.tool;
-- the places a numbered tightening can lie in (pid NULL: the readings leave it no place; time alone is used)
CREATE TEMP TABLE ip AS
  -- a run begins after the reading before its place and ends before the reading after it: where the place gives
  -- the bound (olo, ohi), the bound itself is not a possible time
  WITH j AS (SELECT i.iid, p.pid, GREATEST(i.lo, p.lo) AS lo, LEAST(i.hi, p.hi) AS hi, p.lo >= i.lo AS olo, p.hi <= i.hi AS ohi
             FROM item i JOIN place p ON p.shift = i.shift AND p.tool = i.tool AND p.lo < i.hi AND p.hi > i.lo)
  SELECT * FROM j
  UNION ALL SELECT i.iid, NULL, i.lo, i.hi, FALSE, FALSE FROM item i WHERE NOT EXISTS (SELECT 1 FROM j WHERE j.iid = i.iid);

-- ================================================================ who was in the station
-- Rows of one station with the same scanNumber are one scan.  The row that counts is the last of its chain of
-- corrections, whatever order the rows came in: not a row that another row replaces, and not an original
-- (no "replaces") when a correction of the same scan is there.
CREATE TEMP TABLE occ AS
  SELECT o.* FROM (SELECT DISTINCT * FROM occupancy) o
  WHERE NOT EXISTS (SELECT 1 FROM occupancy r WHERE r.shift = o.shift AND r.replaces = o.eventId AND r.replaces <> '')
    AND NOT (COALESCE(o.replaces, '') = '' AND EXISTS (SELECT 1 FROM occupancy r WHERE r.shift = o.shift AND r.station = o.station
                                           AND r.scanNumber = o.scanNumber AND r.replaces <> ''));
CREATE TEMP TABLE bogus AS
  SELECT DISTINCT shift, station, scanNumber AS num FROM occ WHERE step = 'cancel' AND scanNumber IS NOT NULL;
CREATE TEMP TABLE marks AS
  WITH fin AS (
    SELECT o.shift, o.station, o.scanNumber AS num, o.unit, o.step, o.scannedAt AS t, COALESCE(o.receivedAt, 4000000000000000) AS rcv
    FROM occ o
    WHERE o.step IN ('arrive', 'depart') AND o.scanNumber IS NOT NULL AND o.scannedAt IS NOT NULL AND o.unit <> ''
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

-- ================================================================ numbered tightenings and cars
CREATE TEMP TABLE ipc AS
  SELECT x.iid, x.pid, s.gid, s.cls, s.u1, s.u2, GREATEST(x.lo, s.seg_lo) AS lo, LEAST(x.hi, s.seg_hi) AS hi
  FROM ip x JOIN item i ON i.iid = x.iid
  JOIN seg s ON s.shift = i.shift AND s.station = i.station AND s.cls <> 'empty' AND s.seg_lo <= x.hi AND s.seg_hi >= x.lo
   AND NOT (x.olo AND s.seg_hi = x.lo) AND NOT (x.ohi AND s.seg_lo = x.hi);
-- tightenings that can only be one car's
CREATE TEMP TABLE iown AS
  SELECT iid, MIN(u1) AS unit FROM ipc GROUP BY iid
  HAVING BOOL_AND(cls = 'only') AND MIN(u1) = MAX(u1) AND MIN(u2) = MAX(u2) AND MIN(u1) = MIN(u2);
-- tightenings that can only lie in one seen group: that group is car work (a rig run leaves no number)
CREATE TEMP TABLE iuniq AS
  SELECT u.iid, u.pid, p.typ
  FROM (SELECT x.iid, MIN(x.pid) AS pid FROM ip x GROUP BY x.iid HAVING COUNT(*) = 1 AND MIN(x.pid) IS NOT NULL) u
  JOIN place p ON p.pid = u.pid;
-- a hole that certainly holds numbered tightenings hides e runs or more: one for each car that certainly owns one
CREATE TEMP TABLE hev AS
  SELECT p.pid, p.shift, p.tool, p.ka, p.kb, GREATEST(1, COUNT(DISTINCT o.unit)) AS e
  FROM iuniq u JOIN place p ON p.pid = u.pid AND p.typ = 'h' LEFT JOIN iown o ON o.iid = u.iid
  GROUP BY p.pid, p.shift, p.tool, p.ka, p.kb;
-- mlo/mhi: a check before this group ends after mhi... (see cc); owner: the one car of the run, when the group is
-- certainly a single run (no hole inside it) and one of its tightenings can only be that car's
CREATE TEMP TABLE gcar AS
  WITH a AS (
    SELECT u.pid, MAX(i.lo) AS mlo, MIN(i.hi) AS mhi, COUNT(DISTINCT o.unit) AS nown, MIN(o.unit) AS unit
    FROM iuniq u JOIN item i ON i.iid = u.iid LEFT JOIN iown o ON o.iid = u.iid WHERE u.typ = 'g' GROUP BY u.pid)
  SELECT a.pid, p.shift, p.tool, p.plo, p.phi, a.mlo, a.mhi,
         CASE WHEN a.nown = 1 AND NOT EXISTS (SELECT 1 FROM place h WHERE h.shift = p.shift AND h.tool = p.tool AND h.typ = 'h'
                                                AND h.ka >= p.ka AND h.kb <= p.kb) THEN a.unit END AS owner
  FROM a JOIN place p ON p.pid = a.pid;

-- ================================================================ checks
CREATE TEMP TABLE chk0 AS
  WITH d AS (SELECT DISTINCT * FROM checks WHERE checkId <> ''),
  g AS (SELECT shift, checkId, COUNT(*) AS n, BOOL_OR(withdrawnAt <> '') AS wd FROM d GROUP BY shift, checkId)
  SELECT d.*, g.n FROM d JOIN g ON g.shift = d.shift AND g.checkId = d.checkId WHERE NOT g.wd;
-- tools whose check rows cannot be read as the SPEC promises: nothing is settled for them
CREATE TEMP TABLE badtool AS
  SELECT DISTINCT shift, tool FROM chk0
  WHERE n > 1 OR checkNumber IS NULL OR outcome NOT IN ('passed', 'failed') OR tool = '' OR asset = ''
  UNION
  SELECT shift, tool FROM chk0 GROUP BY shift, tool, checkNumber HAVING COUNT(*) > 1;
-- true start in [cs_lo, cs_hi], true end in [ce_lo, ce_hi].  Written times are 30 s off at most, a check lasts 10..60 s,
-- it is over when the record is received, a passed check starts after its reading and a failed one ends before it.
CREATE TEMP TABLE chk AS
  WITH a AS (
    SELECT c.shift, c.checkId, c.checkNumber AS num, c.tool, c.asset, c.outcome, c.startedAt, c.endedAt,
           COALESCE(c.recordedAt, 4000000000000000) AS rec, c.observedAt, c.cycles, c.cyclesAt, c.quality,
           c.productInstanceUri AS uri, c.serialNumber AS serial,
           CASE WHEN e.tool IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unsync u WHERE u.shift = c.shift AND u.clock = e.signalClock
                       AND c.observedAt BETWEEN u.lo AND u.hi) THEN 1000 ELSE 30000 END AS oerr,
           CASE WHEN e.tool IS NOT NULL AND NOT EXISTS (SELECT 1 FROM unsync u WHERE u.shift = c.shift AND u.clock = e.signalClock
                       AND c.cyclesAt BETWEEN u.lo AND u.hi) THEN 1000 ELSE 30000 END AS cerr
    FROM chk0 c LEFT JOIN equipment e ON e.shift = c.shift AND e.tool = c.tool
    WHERE c.n = 1 AND c.checkNumber IS NOT NULL
  ), b AS (
    SELECT *, COALESCE(startedAt - 30000, -4000000000000000) AS s_lo, COALESCE(startedAt + 30000, 4000000000000000) AS s_hi,
           COALESCE(endedAt - 30000, -4000000000000000) AS e_lo, LEAST(COALESCE(endedAt + 30000, 4000000000000000), rec) AS e_hi,
           observedAt - oerr AS o_lo, observedAt + oerr AS o_hi
    FROM a
  )
  SELECT *,
         GREATEST(s_lo, e_lo - 60000, CASE WHEN outcome = 'passed' THEN COALESCE(o_lo, -4000000000000000) ELSE -4000000000000000 END) AS cs_lo,
         LEAST(s_hi, e_hi - 10000, CASE WHEN outcome = 'failed' THEN COALESCE(o_hi, 4000000000000000) - 10000 ELSE 4000000000000000 END) AS cs_hi,
         GREATEST(e_lo, s_lo + 10000, CASE WHEN outcome = 'passed' THEN COALESCE(o_lo, -4000000000000000) + 10000 ELSE -4000000000000000 END) AS ce_lo,
         LEAST(e_hi, s_hi + 60000, CASE WHEN outcome = 'failed' THEN COALESCE(o_hi, 4000000000000000) ELSE 4000000000000000 END) AS ce_hi
  FROM b;
-- a component seen twice at a tool was there all the time between (SPEC 3.10): [r_lo, r_hi].
-- Dropped when the serial number changes or another component shows up in between.
CREATE TEMP TABLE reg AS
  WITH r AS (
    SELECT shift, tool, uri, MIN(o_hi) AS r_lo, MAX(o_lo) AS r_hi, MIN(o_lo) AS x_lo, MAX(o_hi) AS x_hi,
           COUNT(DISTINCT NULLIF(serial, '')) AS nser
    FROM chk WHERE uri <> '' AND observedAt IS NOT NULL GROUP BY shift, tool, uri)
  SELECT r.* FROM r
  WHERE r.nser <= 1
    AND NOT EXISTS (SELECT 1 FROM chk x WHERE x.shift = r.shift AND x.tool = r.tool AND x.uri <> '' AND x.uri <> r.uri
                      AND x.observedAt IS NOT NULL AND x.o_hi >= r.x_lo AND x.o_lo <= r.x_hi);
-- reported count resets that were not withdrawn
CREATE TEMP TABLE brk AS
  SELECT shift, breakId, MIN(tool) AS tool, MIN(asset) AS asset, COUNT(DISTINCT tool) + COUNT(DISTINCT asset) > 2 AS wide,
         CASE WHEN COUNT(*) = COUNT(happenedFrom) THEN MIN(happenedFrom) ELSE -4000000000000000 END AS lo,
         CASE WHEN COUNT(*) = COUNT(happenedTo) THEN MAX(happenedTo) ELSE 4000000000000000 END AS hi
  FROM breaks GROUP BY shift, breakId HAVING NOT COALESCE(BOOL_OR(status = 'withdrawn'), FALSE);

-- ================================================================ collected counts (cycles.csv): hole by hole
-- For a hole, the nearest counts read before and after it.  Inside one component's stay and away from every reported
-- reset, the difference is the number of runs begun between the two readings.  If the seen groups use it up, no run
-- began in the hole.
CREATE TEMP TABLE hloc AS
  WITH s AS (
    SELECT h.pid, h.shift, h.tool,
           (SELECT MAX(c.k) FROM smp c WHERE c.shift = h.shift AND c.tool = h.tool AND c.cyc IS NOT NULL AND c.k <= h.ka) AS s1,
           (SELECT MIN(c.k) FROM smp c WHERE c.shift = h.shift AND c.tool = h.tool AND c.cyc IS NOT NULL AND c.k >= h.kb) AS s2
    FROM place h WHERE h.typ = 'h' AND h.ka >= 1 AND h.kb < 1000000000
  ), t AS (
    SELECT s.pid, s.shift, s.tool, a.tlo AS lo, b.thi AS hi, b.cyc - a.cyc AS d,
           (SELECT COUNT(*) FROM grp g WHERE g.shift = s.shift AND g.tool = s.tool AND g.k0 >= s.s1 AND g.k1 <= s.s2)
           + (SELECT COALESCE(SUM(v.e), 0) FROM hev v WHERE v.shift = s.shift AND v.tool = s.tool AND v.ka >= s.s1 AND v.kb <= s.s2) AS lg
    FROM s JOIN smp a ON a.shift = s.shift AND a.tool = s.tool AND a.k = s.s1
           JOIN smp b ON b.shift = s.shift AND b.tool = s.tool AND b.k = s.s2
  )
  SELECT t.* FROM t
  WHERE EXISTS (SELECT 1 FROM reg r WHERE r.shift = t.shift AND r.tool = t.tool AND r.r_lo <= t.lo AND r.r_hi >= t.hi)
    AND NOT EXISTS (SELECT 1 FROM brk b WHERE b.shift = t.shift AND b.lo <= t.hi AND b.hi >= t.lo
                      AND (b.wide OR b.tool = t.tool OR b.tool = ''
                           OR EXISTS (SELECT 1 FROM chk c WHERE c.shift = t.shift AND c.tool = t.tool AND c.asset = b.asset)));
CREATE TEMP TABLE lclean AS SELECT pid FROM hloc WHERE d = lg;

-- ================================================================ incidents (highest revision only)
CREATE TEMP TABLE inc AS
  WITH r AS (SELECT *, RANK() OVER (PARTITION BY shift, incidentId ORDER BY revision DESC NULLS LAST) AS rn FROM incidents)
  SELECT r.shift, r.incidentId, MIN(r.status) AS status, MIN(r.tool) AS tool, MIN(r.failedCheck) AS failedCheck,
         COUNT(DISTINCT r.status) + COUNT(DISTINCT r.tool) + COUNT(DISTINCT r.failedCheck) > 3 AS amb
  FROM r WHERE r.rn = 1 GROUP BY r.shift, r.incidentId;
-- the failed check F and the prior pass P (none: the window starts with the shift)
CREATE TEMP TABLE iw AS
  WITH f AS (
    SELECT i.shift, i.incidentId, i.tool, e.station, c.checkId AS fid, c.num AS fnum, c.asset
    FROM inc i JOIN equipment e ON e.shift = i.shift AND e.tool = i.tool
    JOIN chk c ON c.shift = i.shift AND c.checkId = i.failedCheck AND c.tool = i.tool AND c.outcome = 'failed'
    WHERE i.status = 'closed' AND NOT i.amb
      AND NOT EXISTS (SELECT 1 FROM badtool b WHERE b.shift = i.shift AND b.tool = i.tool)
  ), pn AS (
    SELECT f.shift, f.incidentId, MAX(c.num) AS pnum
    FROM f JOIN chk c ON c.shift = f.shift AND c.tool = f.tool AND c.asset = f.asset AND c.outcome = 'passed' AND c.num < f.fnum
    GROUP BY f.shift, f.incidentId
  ), v AS (
    SELECT f.*, CASE WHEN NOT EXISTS (SELECT 1 FROM chk x WHERE x.shift = f.shift AND x.num > pn.pnum AND x.num < f.fnum
                                        AND ((x.tool = f.tool AND x.asset <> f.asset) OR (x.asset = f.asset AND x.tool <> f.tool)))
                     THEN pn.pnum END AS pnum
    FROM f LEFT JOIN pn ON pn.shift = f.shift AND pn.incidentId = f.incidentId
  )
  SELECT v.*, p.checkId AS pcheck,
         p.cs_lo AS p_cs_lo, CASE WHEN p.checkId IS NOT NULL THEN LEAST(p.cs_hi, c.cs_hi - 10000) END AS p_cs_hi,
         p.ce_lo AS p_ce_lo, CASE WHEN p.checkId IS NOT NULL THEN LEAST(p.ce_hi, c.cs_hi) END AS p_ce_hi,
         GREATEST(c.cs_lo, COALESCE(p.ce_lo, -4000000000000000)) AS f_cs_lo, c.cs_hi AS f_cs_hi,
         GREATEST(c.ce_lo, COALESCE(p.ce_lo + 10000, -4000000000000000)) AS f_ce_lo, c.ce_hi AS f_ce_hi
  FROM v JOIN chk c ON c.shift = v.shift AND c.checkId = v.fid
  LEFT JOIN chk p ON p.shift = v.shift AND p.tool = v.tool AND p.asset = v.asset AND p.num = v.pnum AND p.outcome = 'passed';
-- the checks of the incident: P, F and every check of the tool between them
CREATE TEMP TABLE ci AS
  SELECT shift, incidentId, tool, 'P' AS role, pcheck AS checkId, p_cs_lo AS lo, p_ce_hi AS hi FROM iw WHERE pnum IS NOT NULL
  UNION ALL SELECT shift, incidentId, tool, 'F', fid, f_cs_lo, f_ce_hi FROM iw
  UNION ALL
  SELECT w.shift, w.incidentId, w.tool, 'M', c.checkId, GREATEST(c.cs_lo, COALESCE(w.p_ce_lo, -4000000000000000)), LEAST(c.ce_hi, w.f_cs_hi)
  FROM iw w JOIN chk c ON c.shift = w.shift AND c.tool = w.tool AND c.num < w.fnum AND c.num > COALESCE(w.pnum, -1);
-- where the rig run of a check can be: a seen group that is not car work, or a hole.  The check needs 10 s around it
-- between the last numbered tightening before and the first one after.
CREATE TEMP TABLE cc AS
  WITH j AS (
    SELECT c.shift, c.incidentId, c.checkId, p.pid, p.typ, p.plo, p.phi, p.ka, p.kb, p.lo, p.hi,
           GREATEST(c.lo, COALESCE((SELECT MAX(x.mlo) FROM gcar x WHERE x.shift = p.shift AND x.tool = p.tool AND x.phi < p.plo), -4000000000000000)) AS flo,
           LEAST(c.hi, COALESCE((SELECT MIN(x.mhi) FROM gcar x WHERE x.shift = p.shift AND x.tool = p.tool AND x.plo > p.phi), 4000000000000000)) AS fhi
    FROM ci c JOIN place p ON p.shift = c.shift AND p.tool = c.tool AND p.lo <= c.hi AND p.hi >= c.lo
    WHERE NOT EXISTS (SELECT 1 FROM gcar g WHERE g.pid = p.pid) AND NOT EXISTS (SELECT 1 FROM lclean l WHERE l.pid = p.pid)
  )
  SELECT * FROM j WHERE fhi - flo >= 10000 AND lo <= fhi AND hi >= flo;

-- ================================================================ counts read at the two checks
-- cycles(F) - cycles(P) = runs begun in (a, b], a and b the true times of the two cyclesAt.  Usable when two readings
-- are good, name the same component, two lie inside that component's proven stay and no reported reset is near.
-- The two stamps of a reading being equal does not make the count as new as the reading (the clock may jump inside
-- its error), so a and b are always the stamps with their error; the component must be proven there at a by a
-- reading of an earlier check (r_lo <= a_lo); it is there at b because a count is not newer than its reading.
CREATE TEMP TABLE gc0 AS
  WITH x AS (
    SELECT w.shift, w.incidentId, w.tool, w.asset, f.cycles - p.cycles AS d,
           p.cyclesAt - p.cerr AS a_lo, p.cyclesAt + p.cerr AS a_hi, f.cyclesAt - f.cerr AS b_lo, f.cyclesAt + f.cerr AS b_hi, p.uri
    FROM iw w JOIN chk p ON p.shift = w.shift AND p.checkId = w.pcheck JOIN chk f ON f.shift = w.shift AND f.checkId = w.fid
    WHERE p.quality = 'good' AND f.quality = 'good' AND p.cycles IS NOT NULL AND f.cycles IS NOT NULL
      AND p.cyclesAt IS NOT NULL AND f.cyclesAt IS NOT NULL AND p.observedAt IS NOT NULL AND f.observedAt IS NOT NULL
      AND p.uri <> '' AND p.uri = f.uri AND p.cyclesAt <= p.observedAt AND f.cyclesAt <= f.observedAt
  )
  SELECT x.*,
         COALESCE((SELECT MAX(s.k) FROM smp s WHERE s.shift = x.shift AND s.tool = x.tool AND s.tlo < x.a_hi), 0) + 1 AS a_khi,
         COALESCE((SELECT MIN(s.k) FROM smp s WHERE s.shift = x.shift AND s.tool = x.tool AND s.thi > x.b_lo) - 1,
                  (SELECT MAX(s.k) FROM smp s WHERE s.shift = x.shift AND s.tool = x.tool), 0) AS b_klo
  FROM x JOIN reg r ON r.shift = x.shift AND r.tool = x.tool AND r.uri = x.uri
  -- a stale failed count can be older than the pass count: then the difference says nothing about the window
  WHERE x.b_lo >= x.a_hi AND r.r_lo <= x.a_lo
    AND NOT EXISTS (SELECT 1 FROM brk b WHERE b.shift = x.shift AND b.lo <= x.b_hi AND b.hi >= x.a_lo
                      AND (b.wide OR b.tool = x.tool OR b.tool = '' OR b.asset = x.asset
                           OR EXISTS (SELECT 1 FROM chk c WHERE c.shift = x.shift AND c.tool = x.tool AND c.asset = b.asset)));
-- checks whose rig run no reading shows and that the count certainly includes.  Every check of the incident is after
-- a (P starts after its reading, which is not older than its count).  The rig run begins 2 s or more before the
-- check ends: it is before b when the latest possible end less 2 s is, or when every place it can be in is.
CREATE TEMP TABLE gr AS
  SELECT g.shift, g.incidentId, c.checkId
  FROM gc0 g JOIN ci c ON c.shift = g.shift AND c.incidentId = g.incidentId
  LEFT JOIN cc x ON x.shift = c.shift AND x.incidentId = c.incidentId AND x.checkId = c.checkId
  GROUP BY g.shift, g.incidentId, c.checkId, c.hi, g.b_lo, g.b_klo
  HAVING COUNT(*) FILTER (WHERE x.typ = 'g') = 0 AND (c.hi - 2000 <= g.b_lo OR COALESCE(MAX(x.kb) <= g.b_klo, FALSE));
-- lg: groups certainly begun in (a, b], plus the runs that numbered tightenings prove inside holes.  r: the checks of gr.
-- u = d - lg - r: runs nothing accounts for.  0: no other run began in (a, b].  Below 0: the records contradict.
CREATE TEMP TABLE gc AS
  SELECT g.*, g.d - lg - r AS u
  FROM (SELECT g.*,
               (SELECT COUNT(*) FROM grp x WHERE x.shift = g.shift AND x.tool = g.tool AND x.k0 >= g.a_khi AND x.k1 <= g.b_klo)
               + (SELECT COALESCE(SUM(v.e), 0) FROM hev v WHERE v.shift = g.shift AND v.tool = g.tool AND v.ka >= g.a_khi AND v.kb <= g.b_klo) AS lg,
               (SELECT COUNT(*) FROM gr n WHERE n.shift = g.shift AND n.incidentId = g.incidentId) AS r
        FROM gc0 g) g;
-- holes certainly inside (a, b] of an incident whose count is used up: no car work began in them
CREATE TEMP TABLE gclean AS
  SELECT g.shift, g.incidentId, h.pid
  FROM gc g JOIN place h ON h.shift = g.shift AND h.tool = g.tool AND h.typ = 'h' AND h.ka >= g.a_khi AND h.kb <= g.b_klo
  WHERE g.u = 0;
-- candidates that are left.  A hole emptied by the count stays a candidate only for a check that has no seen group
-- and was counted: its rig run is the one run the count gives that hole.
CREATE TEMP TABLE cf AS
  SELECT x.* FROM cc x
  WHERE x.typ = 'g'
     OR NOT EXISTS (SELECT 1 FROM gclean q WHERE q.shift = x.shift AND q.incidentId = x.incidentId AND q.pid = x.pid)
     OR EXISTS (SELECT 1 FROM gr n WHERE n.shift = x.shift AND n.incidentId = x.incidentId AND n.checkId = x.checkId);
CREATE TEMP TABLE cs AS
  SELECT c.shift, c.incidentId, c.checkId, c.role, COUNT(x.pid) FILTER (WHERE x.typ = 'g') AS n_seen,
         COUNT(x.pid) FILTER (WHERE x.typ = 'h') AS n_hid, MIN(x.plo) AS clo, MAX(x.phi) AS chi,
         MIN(x.pid) FILTER (WHERE x.typ = 'g') AS gpid
  FROM ci c LEFT JOIN cf x ON x.shift = c.shift AND x.incidentId = c.incidentId AND x.checkId = c.checkId
  GROUP BY c.shift, c.incidentId, c.checkId, c.role;
-- the only place a check's rig run can be, when that is one seen group with no hole inside: not car work
CREATE TEMP TABLE rig AS
  SELECT DISTINCT s.shift, s.incidentId, s.gpid AS pid
  FROM cs s JOIN place p ON p.pid = s.gpid
  WHERE s.n_seen = 1 AND s.n_hid = 0
    AND NOT EXISTS (SELECT 1 FROM place h WHERE h.shift = p.shift AND h.tool = p.tool AND h.typ = 'h' AND h.ka >= p.ka AND h.kb <= p.kb
                      AND NOT EXISTS (SELECT 1 FROM lclean l WHERE l.pid = h.pid)
                      AND NOT EXISTS (SELECT 1 FROM gclean q WHERE q.shift = s.shift AND q.incidentId = s.incidentId AND q.pid = h.pid));

-- ================================================================ records against the guarantees: hold everything
CREATE TEMP TABLE contra AS
  SELECT shift, incidentId, 'check times cannot all be true' AS why FROM iw
  WHERE COALESCE(p_cs_lo > p_cs_hi OR p_ce_lo > p_ce_hi, FALSE) OR f_cs_lo > f_cs_hi OR f_ce_lo > f_ce_hi
     OR (pnum IS NOT NULL AND pcheck IS NULL)
  UNION ALL SELECT shift, incidentId, 'more runs seen than the count difference allows' FROM gc WHERE u < 0
  UNION ALL SELECT shift, incidentId, 'no run can be the rig run of a check' FROM cs WHERE n_seen + n_hid = 0
  UNION ALL
  SELECT w.shift, w.incidentId, 'collected counts fall short of the runs seen'
  FROM iw w JOIN hloc h ON h.shift = w.shift AND h.tool = w.tool AND h.d < h.lg
   AND h.lo <= w.f_ce_hi AND h.hi >= COALESCE(w.p_cs_lo, -4000000000000000);

-- ================================================================ the window in places and in time
-- car work of the window lies after P's rig run and before F's; in time between the end of P and the start of F
CREATE TEMP TABLE win AS
  SELECT w.*, COALESCE(w.p_ce_lo, -4000000000000000) AS wlo, w.f_cs_hi AS whi,
         p.clo AS p_clo, p.chi AS p_chi, f.clo AS f_clo, f.chi AS f_chi
  FROM iw w
  LEFT JOIN cs p ON p.shift = w.shift AND p.incidentId = w.incidentId AND p.role = 'P'
  LEFT JOIN cs f ON f.shift = w.shift AND f.incidentId = w.incidentId AND f.role = 'F';
-- places where car work of the window can be
CREATE TEMP TABLE hp AS
  SELECT w.shift, w.incidentId, w.station, p.pid, p.typ, GREATEST(p.lo, w.wlo) AS lo, LEAST(p.hi, w.whi) AS hi, o.owner,
         p.lo >= w.wlo AS olo, p.hi <= w.whi AS ohi
  FROM win w JOIN place p ON p.shift = w.shift AND p.tool = w.tool AND p.lo < w.whi AND p.hi > w.wlo
  LEFT JOIN gcar o ON o.pid = p.pid
  WHERE NOT COALESCE(p.phi < w.p_clo, FALSE) AND NOT COALESCE(p.plo > w.f_chi, FALSE)
    AND NOT EXISTS (SELECT 1 FROM rig r WHERE r.shift = w.shift AND r.incidentId = w.incidentId AND r.pid = p.pid)
    AND NOT EXISTS (SELECT 1 FROM lclean l WHERE l.pid = p.pid)
    AND NOT EXISTS (SELECT 1 FROM gclean q WHERE q.shift = w.shift AND q.incidentId = w.incidentId AND q.pid = p.pid);
CREATE TEMP TABLE hold AS
  SELECT h.shift, h.incidentId, s.cls, s.u1, s.u2, GREATEST(h.lo, s.seg_lo) AS lo, LEAST(h.hi, s.seg_hi) AS hi, h.typ AS why
  FROM hp h JOIN seg s ON s.shift = h.shift AND s.station = h.station AND s.cls <> 'empty' AND s.seg_lo <= h.hi AND s.seg_hi >= h.lo
   AND NOT (h.olo AND s.seg_hi = h.lo) AND NOT (h.ohi AND s.seg_lo = h.hi)
  WHERE h.owner IS NULL
  UNION ALL
  SELECT shift, incidentId, 'only', owner, owner, lo, hi, typ FROM hp WHERE owner IS NOT NULL
  UNION ALL
  -- a numbered tightening holds its cars whatever the readings say about its place
  SELECT w.shift, w.incidentId, x.cls, x.u1, x.u2, GREATEST(x.lo, w.wlo), LEAST(x.hi, w.whi), 'i'
  FROM win w JOIN item i ON i.shift = w.shift AND i.tool = w.tool JOIN ipc x ON x.iid = i.iid
  LEFT JOIN place p ON p.pid = x.pid
  WHERE x.lo <= w.whi AND x.hi >= w.wlo AND NOT COALESCE(p.phi < w.p_clo, FALSE) AND NOT COALESCE(p.plo > w.f_chi, FALSE);
CREATE TEMP TABLE uposs AS
  SELECT sc.shift, sc.incidentId, sc.unit, BOOL_OR(h.cls = 'any') AS hole, BOOL_OR(h.why = 'g') AS seen,
         BOOL_OR(h.why = 'h') AS unseen, BOOL_OR(h.why = 'i') AS numbered
  FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
  JOIN iw i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
  JOIN hold h ON h.shift = sc.shift AND h.incidentId = sc.incidentId
  WHERE (h.cls = 'only' AND (h.u1 = sc.unit OR h.u2 = sc.unit))
     OR (h.cls = 'any'
         -- a car certainly at the other station all that time is not the unseen one
         AND NOT EXISTS (SELECT 1 FROM atst a WHERE a.shift = sc.shift AND a.unit = sc.unit AND a.station <> i.station
                         AND a.lo <= h.lo AND a.hi >= h.hi))
  GROUP BY sc.shift, sc.incidentId, sc.unit;
-- certain: a numbered tightening that can only be this car's, every place it can lie in after the start of P
-- (later than P can start, or in a place after every candidate of P's rig run) and not after the end of F
CREATE TEMP TABLE uaff AS
  SELECT DISTINCT w.shift, w.incidentId, o.unit
  FROM win w JOIN item i ON i.shift = w.shift AND i.tool = w.tool JOIN iown o ON o.iid = i.iid
  WHERE NOT EXISTS (
    SELECT 1 FROM ip x LEFT JOIN place p ON p.pid = x.pid
    WHERE x.iid = i.iid
      AND NOT COALESCE((w.pnum IS NULL OR COALESCE(x.lo > w.p_cs_hi, FALSE) OR COALESCE(p.plo > w.p_chi, FALSE))
                       AND (COALESCE(x.hi <= w.f_ce_lo, FALSE) OR COALESCE(p.phi < w.f_clo, FALSE)), FALSE));

SELECT sc.shift, sc.incidentId, sc.unit,
       CASE WHEN i.incidentId IS NULL THEN 'unknown'
            WHEN i.status = 'withdrawn' AND NOT i.amb THEN 'not-affected'
            WHEN w.incidentId IS NULL OR c.incidentId IS NOT NULL THEN 'unknown'
            WHEN a.unit IS NOT NULL THEN 'affected'
            WHEN p.unit IS NOT NULL THEN 'unknown'
            ELSE 'not-affected' END AS answer,
       CASE WHEN i.incidentId IS NULL THEN 'incident not in the records'
            WHEN i.status = 'withdrawn' AND NOT i.amb THEN 'highest revision is withdrawn'
            WHEN w.incidentId IS NULL THEN 'incident or check record cannot be read as the guarantees promise'
            WHEN c.incidentId IS NOT NULL THEN 'records contradict the guarantees: ' || c.why
            WHEN a.unit IS NOT NULL THEN 'a numbered tightening of this tool in the window can only be this unit''s'
            WHEN p.unit IS NOT NULL THEN 'cannot settle:'
                 || CASE WHEN p.numbered THEN ' a numbered tightening is near the window edge or a car change;' ELSE '' END
                 || CASE WHEN p.seen THEN ' the tool ran and the run may hold a tightening of this unit in the window;' ELSE '' END
                 || CASE WHEN p.unseen THEN ' signal missing and no count rules a run out;' ELSE '' END
                 || CASE WHEN p.hole THEN ' scan numbers missing at ' || w.station || ';' ELSE '' END
            ELSE 'no run of this tool can hold a tightening in the window while this unit can have been in ' || w.station END AS reason
FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
LEFT JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
LEFT JOIN iw w ON w.shift = sc.shift AND w.incidentId = sc.incidentId
LEFT JOIN (SELECT shift, incidentId, MIN(why) AS why FROM contra GROUP BY shift, incidentId) c ON c.shift = sc.shift AND c.incidentId = sc.incidentId
LEFT JOIN uaff a ON a.shift = sc.shift AND a.incidentId = sc.incidentId AND a.unit = sc.unit
LEFT JOIN uposs p ON p.shift = sc.shift AND p.incidentId = sc.incidentId AND p.unit = sc.unit
ORDER BY sc.shift, sc.incidentId, sc.unit;
