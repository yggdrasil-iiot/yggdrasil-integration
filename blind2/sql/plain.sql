-- plain.sql  (DuckDB, one statement)
-- What most plants run: take every stamp at face value and join.  No clock error, no missing rows, no unrecorded
-- tightenings, never "unknown".  If pointers.csv is there, pick by session and number instead of by time.
WITH
inc AS (
  SELECT * FROM (SELECT i.*, ROW_NUMBER() OVER (PARTITION BY shift, incidentId ORDER BY revision DESC NULLS LAST, receivedAt DESC NULLS LAST, status, kind, tool, program, changeId, suspectFrom, suspectTo, noticedAt) AS rn FROM incidents i)
  WHERE rn = 1
),
occ AS (
  SELECT DISTINCT o.shift, o.station, o.unit, o.step, o.scannedAt AS t
  FROM occupancy o
  WHERE o.step IN ('arrive', 'depart')
    AND NOT EXISTS (SELECT 1 FROM occupancy r WHERE r.shift = o.shift AND r.replaces = o.eventId)
),
-- a visit: an arrival and the same unit's next departure at that station
visits AS (
  SELECT shift, station, unit, t AS arr, COALESCE(nt, 4000000000000000) AS dep
  FROM (SELECT o.*, LEAD(t) OVER (PARTITION BY shift, station, unit ORDER BY t, step DESC) AS nt FROM occ o)
  WHERE step = 'arrive'
),
tg AS (SELECT DISTINCT shift, tool, session, sequence, startedAt, program FROM tightenings),
ses AS (SELECT shift, tool, session, MIN(sourceTime) AS t FROM sessions WHERE event = 'start' GROUP BY ALL),
sig AS (
  SELECT shift, tool, session, sourceTime AS t, MAX(CASE WHEN signal = 'Program' THEN value END) AS program,
         MAX(CASE WHEN signal = 'SelectionCount' THEN TRY_CAST(value AS BIGINT) END) AS cnt
  FROM signals WHERE quality = 'good' AND signal IN ('Program', 'SelectionCount')
  GROUP BY shift, tool, session, sourceTime
),
chg AS (
  SELECT * FROM (SELECT s.*, LAG(program) OVER w AS pp, LAG(cnt) OVER w AS pc, LAG(session) OVER w AS ps
                 FROM sig s WHERE program IS NOT NULL AND cnt IS NOT NULL WINDOW w AS (PARTITION BY shift, tool ORDER BY t, session))
  WHERE ps IS NULL OR program <> pp OR (session = ps AND cnt <> pc) OR (session <> ps AND cnt > 0)
),
appl AS (SELECT shift, changeId, MIN("at") AS t FROM commands WHERE event = 'applied' GROUP BY shift, changeId),
seen AS (SELECT shift, tool, session, cnt, MIN(t) AS t FROM sig GROUP BY shift, tool, session, cnt),
wfrom AS (
  SELECT i.shift, i.incidentId, i.tool, i.program, i.status,
         COALESCE(s.t, CASE WHEN i.changeId <> '' THEN a.t
                            ELSE (SELECT MAX(c.t) FROM chg c WHERE c.shift = i.shift AND c.tool = i.tool AND c.t <= i.noticedAt) END) AS w_from
  FROM inc i LEFT JOIN appl a ON a.shift = i.shift AND a.changeId = i.changeId
  LEFT JOIN pointers p ON p.shift = i.shift AND p.incidentId = i.incidentId AND p.selectionCount IS NOT NULL
  LEFT JOIN seen s ON s.shift = i.shift AND s.tool = i.tool AND s.session = p.session AND s.cnt = p.selectionCount
  WHERE i.kind = 'wrong-program'
),
wwin AS (
  -- the change itself shows in the signals within a few seconds of the confirmation; the next one closes the window
  SELECT w.*, COALESCE((SELECT MIN(c.t) FROM chg c WHERE c.shift = w.shift AND c.tool = w.tool AND c.t > w.w_from + 3000), 4000000000000000) AS w_to
  FROM wfrom w
),
picked AS (
  SELECT w.shift, w.incidentId, g.tool, g.startedAt FROM wwin w
  JOIN tg g ON g.shift = w.shift AND g.tool = w.tool AND g.program = w.program AND g.startedAt BETWEEN w.w_from AND w.w_to
  WHERE w.status <> 'withdrawn'
  UNION
  SELECT i.shift, i.incidentId, g.tool, g.startedAt
  FROM inc i JOIN tg g ON g.shift = i.shift AND g.tool = i.tool
  LEFT JOIN pointers p ON p.shift = i.shift AND p.incidentId = i.incidentId AND p.fromSequence IS NOT NULL AND p.toSequence IS NOT NULL
  LEFT JOIN ses sg ON sg.shift = g.shift AND sg.tool = g.tool AND sg.session = g.session
  LEFT JOIN ses sf ON sf.shift = g.shift AND sf.tool = g.tool AND sf.session = p.fromSession
  LEFT JOIN ses st ON st.shift = g.shift AND st.tool = g.tool AND st.session = p.toSession
  WHERE i.kind = 'tool-check' AND i.status <> 'withdrawn'
    AND CASE WHEN p.incidentId IS NULL THEN g.startedAt > i.suspectFrom AND g.startedAt <= i.suspectTo
             ELSE (g.session = p.fromSession OR sg.t > sf.t) AND (g.session = p.toSession OR sg.t < st.t)
                  AND (g.session <> p.fromSession OR g.sequence > p.fromSequence)
                  AND (g.session <> p.toSession OR g.sequence <= p.toSequence) END
),
hit AS (
  SELECT DISTINCT k.shift, k.incidentId, v.unit
  FROM picked k JOIN equipment e ON e.shift = k.shift AND e.tool = k.tool
  JOIN visits v ON v.shift = k.shift AND v.station = e.station AND k.startedAt BETWEEN v.arr AND v.dep
)
SELECT sc.shift, sc.incidentId, sc.unit,
       CASE WHEN h.unit IS NOT NULL THEN 'affected' ELSE 'not-affected' END AS answer,
       CASE WHEN i.status = 'withdrawn' THEN 'incident withdrawn'
            WHEN h.unit IS NOT NULL THEN 'a recorded tightening of the window falls in a recorded visit of this unit'
            ELSE 'no recorded tightening of the window falls in a recorded visit of this unit' END AS reason
FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
LEFT JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
LEFT JOIN hit h ON h.shift = sc.shift AND h.incidentId = sc.incidentId AND h.unit = sc.unit
ORDER BY sc.shift, sc.incidentId, sc.unit;
