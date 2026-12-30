-- best.sql  (DuckDB, one statement)
-- Every recorded time becomes an interval of possible true times; sequence numbers give order.
-- A car is "affected" only if some received tightening is certainly inside the epoch and certainly on that car;
-- "not-affected" only if no tightening (received or lost) can be inside the epoch while the car can be there.
WITH
-- one_car_per_run: "one run lies inside one visit" is NOT among the SPEC 3 guarantees (the plant's author confirmed
-- a run can span a car change), so it is off here.  assume.sql is this file with the rule on.
opts AS (SELECT FALSE AS one_car_per_run),
-- ---------------------------------------------------------------- clocks
needclock AS (
  SELECT DISTINCT shift, signalClock AS clock FROM equipment
  UNION SELECT DISTINCT shift, resultClock FROM equipment
  UNION SELECT DISTINCT shift, 'mes' FROM scope
  UNION SELECT DISTINCT shift, 'gateway' FROM scope
  UNION SELECT DISTINCT shift, 'qms' FROM scope
),
-- spans (in the clock's own time) in which a stamp may be off by 30 s; padded because the stamp itself can be off
unsync AS MATERIALIZED (
  SELECT c.shift, c.clock, c."at" - 31000 AS lo,
         COALESCE((SELECT MIN(c2."at") FROM clock c2
                   WHERE c2.shift = c.shift AND c2.clock = c.clock AND c2.status = 'synced' AND c2."at" >= c."at"),
                  4000000000000000) + 31000 AS hi
  FROM clock c WHERE c.status <> 'synced'
  UNION ALL
  SELECT n.shift, n.clock, -4000000000000000, COALESCE(MIN(c."at") - 1, 4000000000000000)
  FROM needclock n LEFT JOIN clock c ON c.shift = n.shift AND c.clock = n.clock
  GROUP BY n.shift, n.clock
),
-- ---------------------------------------------------------------- signals: one row per reading
smp0 AS (
  SELECT shift, tool, session, sequence AS seq,
         MIN(sourceTime) AS src, MIN(receivedAt) AS rcv_min, MAX(receivedAt) AS rcv_max,
         MAX(CASE WHEN signal = 'Running' AND quality = 'good' THEN TRY_CAST(value AS INTEGER) END) AS run,
         MAX(CASE WHEN signal = 'SelectionCount' AND quality = 'good' THEN TRY_CAST(value AS BIGINT) END) AS cnt,
         MAX(CASE WHEN signal = 'Program' AND quality = 'good' THEN value END) AS prog,
         COUNT(DISTINCT CASE WHEN signal = 'Program' AND quality = 'good' THEN value END) AS nprog
  FROM signals
  WHERE sequence IS NOT NULL AND sourceTime IS NOT NULL
  GROUP BY shift, tool, session, sequence
),
smp1 AS (
  SELECT s.shift, s.tool, s.session, s.seq, s.src, s.rcv_min, s.rcv_max, s.run, s.cnt,
         CASE WHEN s.nprog = 1 THEN s.prog END AS prog,
         e.periodMs,
         s.src - e.periodMs * s.seq AS okey,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = s.shift AND u.clock = e.signalClock
                                                  AND s.src BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err
  FROM smp0 s JOIN equipment e ON e.shift = s.shift AND e.tool = s.tool
),
-- readings are exactly one period apart in true time, so while the stamps also advance by exactly one period
-- the clock offset is constant; receivedAt (true clock, 0..5 s after the reading) then pins that offset.
smp2 AS (
  SELECT *,
         GREATEST(MAX(rcv_max - src) OVER w - 5000, -MIN(err) OVER w) AS dlo,
         LEAST(MIN(rcv_min - src) OVER w, MIN(err) OVER w) AS dhi
  FROM smp1
  WINDOW w AS (PARTITION BY shift, tool, session, okey)
),
smp AS MATERIALIZED (
  SELECT shift, tool, session, seq, src, run, cnt, prog,
         CASE WHEN dlo <= dhi THEN src + dlo ELSE GREATEST(src - err, rcv_max - 5000 - 2 * err) END AS tlo,
         CASE WHEN dlo <= dhi THEN src + dhi ELSE LEAST(src + err, rcv_min) END AS thi,
         -- count for readings whose SelectionCount row is missing/bad, when both neighbours agree
         COALESCE(cnt, CASE WHEN LAST_VALUE(cnt IGNORE NULLS) OVER (PARTITION BY shift, tool, session ORDER BY seq
                                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
                               = FIRST_VALUE(cnt IGNORE NULLS) OVER (PARTITION BY shift, tool, session ORDER BY seq
                                        ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING)
                            THEN LAST_VALUE(cnt IGNORE NULLS) OVER (PARTITION BY shift, tool, session ORDER BY seq
                                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) END) AS cntf
  FROM smp2
),
-- ---------------------------------------------------------------- tool sessions
sess_ids AS (
  SELECT shift, tool, session FROM sessions
  UNION SELECT shift, tool, session FROM smp0
  UNION SELECT shift, tool, session FROM tightenings
),
sess_ev AS (
  SELECT s.shift, s.tool, s.session, s.event, s.sourceTime AS t, s.receivedAt AS rcv,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = s.shift AND u.clock = e.signalClock
                                                  AND s.sourceTime BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err
  FROM sessions s JOIN equipment e ON e.shift = s.shift AND e.tool = s.tool
  WHERE s.sourceTime IS NOT NULL
),
sess_evg AS (
  SELECT shift, tool, session,
         MIN(t - err) FILTER (WHERE event = 'start') AS st_lo,
         MAX(LEAST(t + err, rcv)) FILTER (WHERE event = 'start') AS st_hi,
         MIN(t - err) FILTER (WHERE event <> 'start') AS en_lo,
         MAX(LEAST(t + err, rcv)) FILTER (WHERE event <> 'start') AS en_hi
  FROM sess_ev GROUP BY shift, tool, session
),
smp_sess AS (
  SELECT shift, tool, session, MIN(tlo) AS first_lo, MIN(thi) AS first_hi, MAX(tlo) AS last_lo, MAX(thi) AS last_hi
  FROM smp GROUP BY shift, tool, session
),
tg_sess AS (
  SELECT shift, tool, session, MIN(startedAt) AS tg_first FROM tightenings GROUP BY shift, tool, session
),
sess1 AS (
  SELECT i.shift, i.tool, i.session, v.st_lo, v.st_hi, v.en_lo, v.en_hi,
         m.first_lo, m.first_hi, m.last_lo, m.last_hi, g.tg_first
  FROM sess_ids i
  LEFT JOIN sess_evg v ON v.shift = i.shift AND v.tool = i.tool AND v.session = i.session
  LEFT JOIN smp_sess m ON m.shift = i.shift AND m.tool = i.tool AND m.session = i.session
  LEFT JOIN tg_sess g ON g.shift = i.shift AND g.tool = i.tool AND g.session = i.session
),
sess2 AS (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY shift, tool
                               ORDER BY COALESCE(st_lo, first_lo, tg_first - 30000, en_lo), session) AS sno
  FROM sess1
),
sess AS MATERIALIZED (
  SELECT shift, tool, session, sno,
         COALESCE(st_lo, LAG(last_lo) OVER w, -4000000000000000) AS st_lo,
         LEAST(COALESCE(st_hi, 4000000000000000), COALESCE(first_hi, 4000000000000000)) AS st_hi,
         GREATEST(COALESCE(en_lo, -4000000000000000), COALESCE(last_lo, -4000000000000000),
                  COALESCE(st_lo, -4000000000000000)) AS en_lo,
         COALESCE(en_hi, LEAD(first_hi) OVER w, LEAD(st_hi) OVER w, 4000000000000000) AS en_hi
  FROM sess2
  WINDOW w AS (PARTITION BY shift, tool ORDER BY sno)
),
-- ---------------------------------------------------------------- tightenings
tg0 AS (
  SELECT t.shift, t.tool, t.session, t.sequence AS seq,
         MIN(t.startedAt) AS st_min, MAX(t.startedAt) AS st_max, MIN(t.receivedAt) AS rcv,
         CASE WHEN COUNT(DISTINCT t.program) = 1 AND MIN(t.program) <> '' THEN MIN(t.program) END AS program,
         COUNT(*) FILTER (WHERE t.startedAt IS NULL) AS n_null
  FROM tightenings t
  WHERE t.sequence IS NOT NULL
  GROUP BY t.shift, t.tool, t.session, t.sequence
),
tg1 AS (
  SELECT g.*, e.station,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = g.shift AND u.clock = e.resultClock
                                                  AND (g.st_min BETWEEN u.lo AND u.hi OR g.st_max BETWEEN u.lo AND u.hi))
              THEN 30000 ELSE 1000 END AS err
  FROM tg0 g JOIN equipment e ON e.shift = g.shift AND e.tool = g.tool
),
tg2 AS (
  SELECT g.shift, g.tool, g.session, g.seq, g.program, g.station,
         GREATEST(CASE WHEN g.n_null > 0 OR g.st_min IS NULL THEN -4000000000000000 ELSE g.st_min - g.err END, s.st_lo) AS lo0,
         LEAST(CASE WHEN g.n_null > 0 OR g.st_max IS NULL THEN 4000000000000000 ELSE g.st_max + g.err END,
               COALESCE(g.rcv, 4000000000000000), s.en_hi) AS hi0
  FROM tg1 g JOIN sess s ON s.shift = g.shift AND s.tool = g.tool AND s.session = g.session
),
-- sequence order is true order
tg AS MATERIALIZED (
  SELECT shift, tool, session, seq, program, station,
         MAX(lo0) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS lo,
         MIN(hi0) OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS hi,
         LEAD(seq) OVER (PARTITION BY shift, tool, session ORDER BY seq) AS nseq,
         LAG(seq) OVER (PARTITION BY shift, tool, session ORDER BY seq) AS pseq
  FROM tg2
),
-- intervals in which a tightening whose row never arrived can have started
gap0 AS (
  SELECT a.shift, a.tool, a.session, a.lo AS glo, b.hi AS ghi
  FROM tg a JOIN tg b ON b.shift = a.shift AND b.tool = a.tool AND b.session = a.session AND b.seq = a.nseq
  WHERE a.nseq - a.seq > 1
  UNION ALL
  SELECT a.shift, a.tool, a.session, s.st_lo, a.hi
  FROM tg a JOIN sess s ON s.shift = a.shift AND s.tool = a.tool AND s.session = a.session
  WHERE a.pseq IS NULL AND a.seq > 1
  UNION ALL
  SELECT a.shift, a.tool, a.session, a.lo, s.en_hi
  FROM tg a JOIN sess s ON s.shift = a.shift AND s.tool = a.tool AND s.session = a.session
  WHERE a.nseq IS NULL
  UNION ALL
  SELECT s.shift, s.tool, s.session, s.st_lo, s.en_hi
  FROM sess s
  WHERE NOT EXISTS (SELECT 1 FROM tg a WHERE a.shift = s.shift AND a.tool = s.tool AND a.session = s.session)
),
-- pieces of time in which the tool can have been running (a run lasts >= 2 s, so two good "stopped"
-- readings at most two periods apart leave no room for one)
runsmp0 AS (
  SELECT shift, tool, session, seq, run, tlo, thi,
         LEAD(run) OVER w AS nrun, LEAD(seq) OVER w AS nseq, LEAD(thi) OVER w AS nthi,
         LAG(run) OVER w AS prun, LAG(seq) OVER w AS pseq,
         ROW_NUMBER() OVER w AS rn, COUNT(*) OVER (PARTITION BY shift, tool, session) AS n
  FROM smp WHERE run IS NOT NULL
  WINDOW w AS (PARTITION BY shift, tool, session ORDER BY seq)
),
-- chain = good "running" readings at most two periods apart: certainly one and the same run
runsmp AS MATERIALIZED (
  SELECT *, SUM(CASE WHEN run = 1 AND NOT (COALESCE(prun, 0) = 1 AND seq - pseq <= 2) THEN 1 ELSE 0 END)
              OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS chain_here,
            SUM(CASE WHEN run = 1 AND NOT (COALESCE(prun, 0) = 1 AND seq - pseq <= 2) THEN 1 ELSE 0 END)
              OVER (PARTITION BY shift, tool, session ORDER BY seq ROWS BETWEEN UNBOUNDED PRECEDING AND 1 FOLLOWING) AS chain_next
  FROM runsmp0
),
chains AS MATERIALIZED (
  SELECT shift, tool, session, chain_here AS chain, ARG_MIN(thi, seq) AS f_thi, ARG_MAX(tlo, seq) AS l_tlo
  FROM runsmp WHERE run = 1 GROUP BY shift, tool, session, chain_here
),
-- chain is NULL where readings are missing, so that more than one run can hide in the piece
runpiece AS MATERIALIZED (
  SELECT shift, tool, session, tlo AS plo, nthi AS phi,
         CASE WHEN nseq - seq > 2 THEN NULL WHEN run = 1 THEN chain_here ELSE chain_next END AS chain
  FROM runsmp WHERE nseq IS NOT NULL AND NOT (run = 0 AND nrun = 0 AND nseq - seq <= 2)
  UNION ALL
  SELECT r.shift, r.tool, r.session, s.st_lo, r.thi, NULL
  FROM runsmp r JOIN sess s ON s.shift = r.shift AND s.tool = r.tool AND s.session = r.session
  WHERE r.rn = 1 AND s.st_lo < r.thi
  UNION ALL
  SELECT r.shift, r.tool, r.session, r.tlo, s.en_hi, NULL
  FROM runsmp r JOIN sess s ON s.shift = r.shift AND s.tool = r.tool AND s.session = r.session
  WHERE r.rn = r.n AND r.tlo < s.en_hi
  UNION ALL
  SELECT s.shift, s.tool, s.session, s.st_lo, s.en_hi, NULL
  FROM sess s
  WHERE NOT EXISTS (SELECT 1 FROM runsmp r WHERE r.shift = s.shift AND r.tool = s.tool AND r.session = s.session)
),
phantom AS MATERIALIZED (
  SELECT DISTINCT g.shift, g.tool, g.session, GREATEST(g.glo, p.plo) AS lo, LEAST(g.ghi, p.phi) AS hi
  FROM gap0 g JOIN runpiece p ON p.shift = g.shift AND p.tool = g.tool AND p.session = g.session
                             AND p.plo <= g.ghi AND p.phi >= g.glo
),
-- the run a received tightening belongs to, when the readings leave only one: its car was there for the whole
-- run, i.e. arrived before need_lo_max and left after need_hi_min
tgrun AS MATERIALIZED (
  SELECT g.shift, g.tool, g.session, g.seq, MIN(c.f_thi) AS need_lo_max, MAX(c.l_tlo) AS need_hi_min
  FROM tg g
  JOIN runpiece p ON p.shift = g.shift AND p.tool = g.tool AND p.session = g.session AND p.plo <= g.hi AND p.phi >= g.lo
  LEFT JOIN chains c ON c.shift = p.shift AND c.tool = p.tool AND c.session = p.session AND c.chain = p.chain
  GROUP BY g.shift, g.tool, g.session, g.seq
  HAVING COUNT(*) FILTER (WHERE c.chain IS NULL) = 0 AND COUNT(DISTINCT c.chain) = 1
),
-- ---------------------------------------------------------------- selection states (one per SelectionCount value)
cgrp AS (
  SELECT shift, tool, session, cntf AS cnt,
         ARG_MIN(thi, seq) FILTER (WHERE cnt IS NOT NULL) AS f_thi,
         ARG_MAX(tlo, seq) FILTER (WHERE cnt IS NOT NULL) AS l_tlo,
         CASE WHEN COUNT(DISTINCT prog) = 1 THEN MIN(prog) END AS prog
  FROM smp WHERE cntf IS NOT NULL
  GROUP BY shift, tool, session, cntf
  HAVING COUNT(*) FILTER (WHERE cnt IS NOT NULL) > 0
),
cg2 AS (
  SELECT c.*, s.sno, s.st_lo, s.st_hi, s.en_lo, s.en_hi,
         LAG(c.cnt) OVER w AS pcnt, LAG(c.l_tlo) OVER w AS p_ltlo,
         LEAD(c.cnt) OVER w AS ncnt, LEAD(c.f_thi) OVER w AS n_fthi
  FROM cgrp c JOIN sess s ON s.shift = c.shift AND s.tool = c.tool AND s.session = c.session
  WINDOW w AS (PARTITION BY c.shift, c.tool, c.session ORDER BY c.cnt)
),
-- kind: 'obs' seen in a good reading; 'mid' selections hidden between two readings; 'head' before the first
-- reading of the session; 'tail' after the last one.  is0 = holds the state the session started in.
states AS MATERIALIZED (
  SELECT shift, tool, session, sno, cnt AS c_lo, cnt AS c_hi, 'obs' AS kind, prog,
         CASE WHEN pcnt IS NULL THEN st_lo ELSE p_ltlo END AS s_lo,
         CASE WHEN pcnt IS NULL AND cnt = 0 THEN st_hi ELSE f_thi END AS s_hi,
         l_tlo AS e_lo, COALESCE(n_fthi, en_hi) AS e_hi,
         (pcnt IS NULL AND cnt = 0) AS is0, (ncnt IS NULL) AS islast
  FROM cg2
  UNION ALL
  SELECT shift, tool, session, sno, cnt + 1, ncnt - 1, 'mid', NULL, l_tlo, n_fthi, l_tlo, n_fthi, FALSE, FALSE
  FROM cg2 WHERE ncnt - cnt >= 2
  UNION ALL
  SELECT shift, tool, session, sno, 0, cnt - 1, 'head', NULL, st_lo, f_thi, st_lo, f_thi, TRUE, FALSE
  FROM cg2 WHERE pcnt IS NULL AND cnt > 0
  UNION ALL
  SELECT shift, tool, session, sno, cnt + 1, 1000000000, 'tail', NULL, l_tlo, en_hi, l_tlo, en_hi, FALSE, TRUE
  FROM cg2 WHERE ncnt IS NULL AND l_tlo <= en_hi
  UNION ALL
  SELECT s.shift, s.tool, s.session, s.sno, 0, 1000000000, 'head', NULL, s.st_lo, s.en_hi, s.st_lo, s.en_hi, TRUE, TRUE
  FROM sess s
  WHERE NOT EXISTS (SELECT 1 FROM cgrp c WHERE c.shift = s.shift AND c.tool = s.tool AND c.session = s.session)
),
-- ---------------------------------------------------------------- incidents (highest revision only)
inc0 AS (
  SELECT * FROM (
    SELECT i.*, ROW_NUMBER() OVER (PARTITION BY shift, incidentId ORDER BY revision DESC NULLS LAST, receivedAt DESC) AS rn
    FROM incidents i) WHERE rn = 1
),
inc AS MATERIALIZED (
  SELECT i.shift, i.incidentId, i.kind, i.tool, i.status, i.changeId, i.program, e.station,
         i.suspectFrom, i.suspectTo, i.noticedAt, COALESCE(i.receivedAt, 4000000000000000) AS rcv,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = i.shift AND u.clock = 'qms' AND i.suspectFrom BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS e_from,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = i.shift AND u.clock = 'qms' AND i.suspectTo BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS e_to,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = i.shift AND u.clock = 'qms' AND i.noticedAt BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS e_nt
  FROM inc0 i LEFT JOIN equipment e ON e.shift = i.shift AND e.tool = i.tool
),
-- ---------------------------------------------------------------- wrong-program: which selection state is the epoch
cmd AS (
  SELECT c.shift, c.changeId, c.commandId, c.event, c."at" AS t, COALESCE(c.receivedAt, 4000000000000000) AS rcv,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = c.shift AND u.clock = 'gateway' AND c."at" BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err
  FROM commands c WHERE c.changeId <> ''
),
appl AS (
  SELECT shift, changeId, MIN(t - 3000 - err) AS a_lo, MAX(LEAST(t + err, rcv)) AS a_hi
  FROM cmd WHERE event = 'applied' AND t IS NOT NULL GROUP BY shift, changeId
),
wp AS (
  SELECT i.*, a.a_lo, a.a_hi,
         CASE WHEN i.changeId <> '' AND a.a_lo IS NOT NULL THEN 'cmd'
              WHEN i.changeId <> '' THEN 'cmd-unconfirmed'
              WHEN i.noticedAt IS NOT NULL THEN 'noticed'
              ELSE 'none' END AS mode
  FROM inc i LEFT JOIN appl a ON a.shift = i.shift AND a.changeId = i.changeId
  WHERE i.kind = 'wrong-program' AND i.status <> 'withdrawn'
),
-- states that can be the epoch
cand AS (
  SELECT w.shift, w.incidentId, w.mode, s.session, s.sno, s.c_lo, s.kind, s.s_lo, s.e_hi, s.is0, s.islast
  FROM wp w JOIN states s ON s.shift = w.shift AND s.tool = w.tool
  WHERE (s.prog = w.program OR s.prog IS NULL)
    AND CASE w.mode
          WHEN 'cmd' THEN s.c_hi >= 1 AND s.s_lo <= w.a_hi AND s.s_hi >= w.a_lo
          WHEN 'noticed' THEN s.s_lo <= LEAST(w.noticedAt + w.e_nt, w.rcv) AND s.e_hi >= w.noticedAt - w.e_nt
          ELSE TRUE END
),
candn AS (
  SELECT shift, incidentId, COUNT(*) AS n, COUNT(*) FILTER (WHERE kind <> 'obs') AS n_hidden
  FROM cand GROUP BY shift, incidentId
),
-- first/last session (by order) after/before which a selection was certainly seen
brk AS (
  SELECT shift, tool, sno FROM states WHERE kind = 'obs' AND NOT is0 GROUP BY shift, tool, sno
),
-- the epoch can run on over a session restart (the counter restarts, the selection stays), and a
-- noticed epoch can have begun before the restart: those states are possible, never certain
ext AS (
  SELECT c.shift, c.incidentId, s.session, s.sno, s.c_lo, s.kind, s.s_lo, s.e_hi
  FROM cand c JOIN wp w ON w.shift = c.shift AND w.incidentId = c.incidentId
       JOIN states s ON s.shift = w.shift AND s.tool = w.tool
  WHERE c.mode IN ('cmd', 'noticed') AND (s.prog = w.program OR s.prog IS NULL)
    AND ( (c.islast AND ( (s.sno = c.sno AND s.kind = 'tail' AND c.kind <> 'tail')
                          OR (s.sno > c.sno
                              AND s.sno <= COALESCE((SELECT MIN(b.sno) FROM brk b WHERE b.shift = s.shift AND b.tool = s.tool AND b.sno > c.sno), 1000000000)
                              AND (s.is0 OR s.kind <> 'obs'
                                   OR s.sno < COALESCE((SELECT MIN(b.sno) FROM brk b WHERE b.shift = s.shift AND b.tool = s.tool AND b.sno > c.sno), 1000000000))) ))
       OR (c.is0 AND c.mode = 'noticed'
                 AND s.sno < c.sno
                 AND s.sno >= COALESCE((SELECT MAX(b.sno) FROM brk b WHERE b.shift = s.shift AND b.tool = s.tool AND b.sno < c.sno), -1)
                 AND (s.islast OR s.sno > COALESCE((SELECT MAX(b.sno) FROM brk b WHERE b.shift = s.shift AND b.tool = s.tool AND b.sno < c.sno), -1))) )
),
epoch AS MATERIALIZED (
  SELECT shift, incidentId, session, c_lo, kind, MIN(s_lo) AS s_lo, MAX(e_hi) AS e_hi, BOOL_OR(certain) AS certain
  FROM (
    SELECT c.shift, c.incidentId, c.session, c.c_lo, c.kind, c.s_lo, c.e_hi,
           (c.mode IN ('cmd', 'noticed') AND n.n = 1 AND n.n_hidden = 0) AS certain
    FROM cand c JOIN candn n ON n.shift = c.shift AND n.incidentId = c.incidentId
    UNION ALL
    SELECT shift, incidentId, session, c_lo, kind, s_lo, e_hi, FALSE FROM ext
    UNION ALL
    -- nothing in the signals matches the incident: every state with that program stays possible
    SELECT w.shift, w.incidentId, s.session, s.c_lo, s.kind, s.s_lo, s.e_hi, FALSE
    FROM wp w JOIN states s ON s.shift = w.shift AND s.tool = w.tool
    WHERE (s.prog = w.program OR s.prog IS NULL)
      AND NOT EXISTS (SELECT 1 FROM cand c WHERE c.shift = w.shift AND c.incidentId = w.incidentId)
  )
  GROUP BY shift, incidentId, session, c_lo, kind
),
-- ---------------------------------------------------------------- hits: a tightening that can be inside the epoch
-- [lo,hi] = the true times at which it can have started if it is inside
hit_wp_real AS (
  SELECT w.shift, w.incidentId, w.station, g.session, g.seq,
         GREATEST(g.lo, ep.s_lo) AS lo, LEAST(g.hi, ep.e_hi) AS hi,
         (ep.certain AND g.program IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM states y WHERE y.shift = g.shift AND y.tool = g.tool AND y.session = g.session
                          AND (y.prog = g.program OR y.prog IS NULL) AND y.s_lo <= g.hi AND y.e_hi >= g.lo
                          AND NOT (y.c_lo = ep.c_lo AND y.kind = ep.kind))) AS certain,
         FALSE AS lost
  FROM wp w
  JOIN epoch ep ON ep.shift = w.shift AND ep.incidentId = w.incidentId
  JOIN tg g ON g.shift = w.shift AND g.tool = w.tool AND g.session = ep.session
           AND (g.program = w.program OR g.program IS NULL) AND g.lo <= ep.e_hi AND g.hi >= ep.s_lo
),
hit_wp_lost AS (
  SELECT w.shift, w.incidentId, w.station, p.session, NULL::BIGINT AS seq,
         GREATEST(p.lo, ep.s_lo) AS lo, LEAST(p.hi, ep.e_hi) AS hi, FALSE AS certain, TRUE AS lost
  FROM wp w
  JOIN epoch ep ON ep.shift = w.shift AND ep.incidentId = w.incidentId
  JOIN phantom p ON p.shift = w.shift AND p.tool = w.tool AND p.session = ep.session
                AND p.lo <= ep.e_hi AND p.hi >= ep.s_lo
),
tc AS (
  SELECT i.*, i.suspectFrom - i.e_from AS f_lo, LEAST(i.suspectFrom + i.e_from, i.rcv) AS f_hi,
         i.suspectTo - i.e_to AS t_lo, LEAST(i.suspectTo + i.e_to, i.rcv) AS t_hi
  FROM inc i WHERE i.kind = 'tool-check' AND i.status <> 'withdrawn'
    AND i.suspectFrom IS NOT NULL AND i.suspectTo IS NOT NULL
),
hit_tc_real AS (
  SELECT c.shift, c.incidentId, c.station, g.session, g.seq,
         GREATEST(g.lo, c.f_lo) AS lo, LEAST(g.hi, c.t_hi) AS hi,
         (g.lo >= c.f_hi AND g.hi <= c.t_lo) AS certain, FALSE AS lost
  FROM tc c JOIN tg g ON g.shift = c.shift AND g.tool = c.tool AND g.lo <= c.t_hi AND g.hi >= c.f_lo
),
hit_tc_lost AS (
  SELECT c.shift, c.incidentId, c.station, p.session, NULL::BIGINT AS seq,
         GREATEST(p.lo, c.f_lo) AS lo, LEAST(p.hi, c.t_hi) AS hi, FALSE AS certain, TRUE AS lost
  FROM tc c JOIN phantom p ON p.shift = c.shift AND p.tool = c.tool AND p.lo <= c.t_hi AND p.hi >= c.f_lo
),
hits AS MATERIALIZED (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY shift, incidentId ORDER BY lo, hi, seq) AS hid
  FROM (SELECT * FROM hit_wp_real UNION ALL SELECT * FROM hit_wp_lost
        UNION ALL SELECT * FROM hit_tc_real UNION ALL SELECT * FROM hit_tc_lost)
  WHERE lo <= hi
),
-- ---------------------------------------------------------------- who was in the station
occ AS (
  SELECT DISTINCT shift, eventId, unit, station, step, scannedAt, receivedAt, replaces, scanNumber FROM occupancy
),
bogus AS (
  SELECT DISTINCT shift, station, scanNumber AS num FROM occ WHERE step = 'cancel' AND scanNumber IS NOT NULL
),
fin AS (
  SELECT o.shift, o.station, o.scanNumber AS num, o.unit, o.step, o.scannedAt AS t, o.receivedAt AS rcv
  FROM occ o
  WHERE o.step IN ('arrive', 'depart') AND o.scanNumber IS NOT NULL AND o.scannedAt IS NOT NULL AND o.unit <> ''
    AND NOT EXISTS (SELECT 1 FROM occ r WHERE r.shift = o.shift AND r.replaces = o.eventId AND r.replaces <> '')
    AND NOT EXISTS (SELECT 1 FROM bogus b WHERE b.shift = o.shift AND b.station = o.station AND b.num = o.scanNumber)
),
known0 AS (
  SELECT shift, station, num, MIN(unit) AS unit, MIN(step) AS step, MIN(t) AS t, MIN(COALESCE(rcv, 4000000000000000)) AS rcv
  FROM fin GROUP BY shift, station, num
  HAVING COUNT(DISTINCT unit) = 1 AND COUNT(DISTINCT step) = 1 AND COUNT(DISTINCT t) = 1
),
known1 AS (
  SELECT k.*,
         CASE WHEN EXISTS (SELECT 1 FROM unsync u WHERE u.shift = k.shift AND u.clock = 'mes' AND k.t BETWEEN u.lo AND u.hi) THEN 30000 ELSE 1000 END AS err,
         (SELECT COUNT(*) FROM bogus b WHERE b.shift = k.shift AND b.station = k.station AND b.num < k.num) AS nb
  FROM known0 k
),
stations AS (SELECT DISTINCT shift, station FROM equipment),
marks AS (
  SELECT shift, station, num, unit, step, nb,
         MAX(t - err) OVER (PARTITION BY shift, station ORDER BY num ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS lo,
         MIN(LEAST(t + err, rcv)) OVER (PARTITION BY shift, station ORDER BY num ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS hi
  FROM known1
  UNION ALL
  SELECT shift, station, 0, NULL, 'START', 0, -4000000000000000, -4000000000000000 FROM stations
  UNION ALL
  SELECT s.shift, s.station, COALESCE(MIN(t.last), 1000000000) + 1, NULL, 'END',
         (SELECT COUNT(*) FROM bogus b WHERE b.shift = s.shift AND b.station = s.station),
         4000000000000000, 4000000000000000
  FROM stations s LEFT JOIN scan_totals t ON t.shift = s.shift AND t.station = s.station
  GROUP BY s.shift, s.station
),
seg0 AS (
  SELECT shift, station, num AS pnum, unit AS punit, step AS pstep, lo AS seg_lo,
         LEAD(num) OVER w AS qnum, LEAD(unit) OVER w AS qunit, LEAD(step) OVER w AS qstep, LEAD(hi) OVER w AS seg_hi,
         LEAD(num) OVER w - num - 1 - (LEAD(nb) OVER w - nb) AS g
  FROM marks
  WINDOW w AS (PARTITION BY shift, station ORDER BY num, CASE step WHEN 'START' THEN 0 WHEN 'END' THEN 2 ELSE 1 END)
),
-- cls: 'empty' nobody can be there; 'only' nobody but u1/u2 can be there; 'any' numbers are missing, anybody can
seg AS MATERIALIZED (
  SELECT shift, station, pnum, qnum, seg_lo, seg_hi, g,
         CASE
           WHEN pstep = 'arrive' AND qstep = 'depart' THEN CASE WHEN g <= 3 AND (g >= 2 OR punit = qunit) THEN 'only' ELSE 'any' END
           WHEN pstep = 'arrive' AND qstep = 'arrive' THEN CASE WHEN g BETWEEN 1 AND 2 THEN 'only' ELSE 'any' END
           WHEN pstep = 'depart' AND qstep = 'arrive' THEN CASE WHEN g <= 1 THEN 'empty' ELSE 'any' END
           WHEN pstep = 'depart' AND qstep = 'depart' THEN CASE WHEN g BETWEEN 1 AND 2 THEN 'only' ELSE 'any' END
           WHEN pstep = 'START' AND qstep = 'arrive' THEN CASE WHEN g <= 0 THEN 'empty' ELSE 'any' END
           WHEN pstep = 'START' AND qstep = 'depart' THEN CASE WHEN g <= 1 THEN 'only' ELSE 'any' END
           WHEN pstep = 'arrive' AND qstep = 'END' THEN CASE WHEN g <= 1 THEN 'only' ELSE 'any' END
           WHEN pstep = 'depart' AND qstep = 'END' THEN CASE WHEN g <= 0 THEN 'empty' ELSE 'any' END
           WHEN pstep = 'START' AND qstep = 'END' THEN CASE WHEN g <= 0 THEN 'empty' ELSE 'any' END
           ELSE 'any' END AS cls,
         CASE WHEN pstep = 'arrive' THEN punit ELSE qunit END AS u1,
         CASE WHEN qstep = 'depart' THEN qunit ELSE punit END AS u2
  FROM seg0 WHERE qstep IS NOT NULL
),
-- ---------------------------------------------------------------- per (incident, unit, hit)
-- use the run only when it leaves some visit that can hold the tightening (else the records disagree)
hits2 AS MATERIALIZED (
  SELECT h.*, r.need_lo_max, r.need_hi_min,
         (o.one_car_per_run AND r.seq IS NOT NULL
          AND EXISTS (SELECT 1 FROM seg s WHERE s.shift = h.shift AND s.station = h.station
                      AND s.seg_lo <= h.hi AND s.seg_hi >= h.lo AND s.cls <> 'empty'
                      AND s.seg_lo <= r.need_lo_max AND s.seg_hi >= r.need_hi_min)) AS use_run
  FROM hits h CROSS JOIN opts o
  JOIN inc i ON i.shift = h.shift AND i.incidentId = h.incidentId
  LEFT JOIN tgrun r ON r.shift = h.shift AND r.tool = i.tool AND r.session = h.session AND r.seq = h.seq
),
uh AS (
  SELECT sc.shift, sc.incidentId, sc.unit, h.hid, h.certain, h.lost, h.session, h.seq,
         BOOL_OR(s.cls = 'any' OR (s.cls = 'only' AND (s.u1 = sc.unit OR s.u2 = sc.unit))) AS poss,
         BOOL_AND(s.cls = 'empty' OR (s.cls = 'only' AND s.u1 = sc.unit AND s.u2 = sc.unit))
           AND BOOL_OR(s.cls = 'only') AS only_u,
         BOOL_OR(s.cls = 'any') AS hole
  FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
  JOIN hits2 h ON h.shift = sc.shift AND h.incidentId = sc.incidentId
  JOIN seg s ON s.shift = h.shift AND s.station = h.station AND s.seg_lo <= h.hi AND s.seg_hi >= h.lo
            AND (NOT h.use_run OR (s.seg_lo <= h.need_lo_max AND s.seg_hi >= h.need_hi_min))
  GROUP BY sc.shift, sc.incidentId, sc.unit, h.hid, h.certain, h.lost, h.session, h.seq
),
verdict AS (
  SELECT shift, incidentId, unit,
         BOOL_OR(certain AND only_u) AS aff,
         BOOL_OR(poss) AS poss,
         MIN(CASE WHEN certain AND only_u THEN session || '/' || seq END) AS aff_by,
         BOOL_OR(poss AND lost) AS by_lost,
         BOOL_OR(poss AND hole AND NOT only_u) AS by_hole,
         BOOL_OR(poss AND NOT lost AND NOT certain) AS by_edge,
         BOOL_OR(poss AND NOT lost AND certain AND NOT only_u AND NOT hole) AS by_handoff,
         STRING_AGG(DISTINCT CASE WHEN poss AND NOT lost THEN session || '/' || seq END, ',') AS poss_by
  FROM uh GROUP BY shift, incidentId, unit
)
SELECT sc.shift, sc.incidentId, sc.unit,
       CASE WHEN i.incidentId IS NULL THEN 'unknown'
            WHEN i.status = 'withdrawn' THEN 'not-affected'
            WHEN i.kind NOT IN ('tool-check', 'wrong-program') THEN 'unknown'
            WHEN i.kind = 'tool-check' AND (i.suspectFrom IS NULL OR i.suspectTo IS NULL) THEN 'unknown'
            WHEN i.station IS NULL THEN 'unknown'
            WHEN v.aff THEN 'affected'
            WHEN COALESCE(v.poss, FALSE) THEN 'unknown'
            ELSE 'not-affected' END AS answer,
       CASE WHEN i.incidentId IS NULL THEN 'incident not in the records'
            WHEN i.status = 'withdrawn' THEN 'highest revision is withdrawn'
            WHEN i.kind NOT IN ('tool-check', 'wrong-program') OR i.station IS NULL
                 OR (i.kind = 'tool-check' AND (i.suspectFrom IS NULL OR i.suspectTo IS NULL)) THEN 'incident record incomplete'
            WHEN v.aff THEN 'tightening ' || i.tool || '/' || v.aff_by || ' certainly started in the epoch and only this unit can have been in ' || i.station
            WHEN COALESCE(v.poss, FALSE) THEN 'cannot settle:'
                 || CASE WHEN v.by_edge THEN ' tightening ' || COALESCE(v.poss_by, '') || ' within clock error of the epoch boundary or selection not pinned;' ELSE '' END
                 || CASE WHEN v.by_handoff THEN ' tightening ' || COALESCE(v.poss_by, '') || ' within clock error of a car change;' ELSE '' END
                 || CASE WHEN v.by_lost THEN ' a tightening row is missing where the tool can have run;' ELSE '' END
                 || CASE WHEN v.by_hole THEN ' scan numbers missing at ' || i.station || ';' ELSE '' END
            ELSE 'no tightening, received or missing, can have started in the epoch while this unit can have been in ' || i.station END AS reason
FROM scope sc
LEFT JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
LEFT JOIN verdict v ON v.shift = sc.shift AND v.incidentId = sc.incidentId AND v.unit = sc.unit
ORDER BY sc.shift, sc.incidentId, sc.unit
