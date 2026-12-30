-- plain.sql  (DuckDB, one statement)
-- What most plants run today: take every stamp at face value.  Incident window against the visit times as
-- recorded; no clock error, no missing rows, no scan numbers.  It never answers "unknown".
WITH
inc AS (
  SELECT * FROM (
    SELECT i.*, ROW_NUMBER() OVER (PARTITION BY shift, incidentId ORDER BY revision DESC) AS rn FROM incidents i)
  WHERE rn = 1
),
-- visits: an arrival and the same unit's next departure at that station (corrected / cancelled rows dropped)
occ AS (
  SELECT DISTINCT o.shift, o.station, o.unit, o.step, o.scannedAt AS t
  FROM occupancy o
  WHERE o.step IN ('arrive', 'depart')
    AND NOT EXISTS (SELECT 1 FROM occupancy r WHERE r.shift = o.shift AND r.replaces = o.eventId)
),
visits AS (
  SELECT shift, station, unit, t AS arr, COALESCE(nt, 4000000000000000) AS dep
  FROM (SELECT o.*, LEAD(t) OVER w AS nt, LEAD(step) OVER w AS nstep
        FROM occ o WINDOW w AS (PARTITION BY shift, station, unit ORDER BY t, step DESC))
  WHERE step = 'arrive'
),
tg AS (
  SELECT DISTINCT shift, tool, session, sequence, startedAt, program FROM tightenings
),
-- program as the signal shows it
prog AS (
  SELECT shift, tool, sourceTime AS t, value AS program,
         LAG(value) OVER (PARTITION BY shift, tool ORDER BY sourceTime) AS prev
  FROM signals WHERE signal = 'Program' AND quality = 'good'
),
chg AS (SELECT shift, tool, t, program FROM prog WHERE prev IS DISTINCT FROM program),
appl AS (SELECT shift, changeId, MIN("at") AS t FROM commands WHERE event = 'applied' GROUP BY shift, changeId),
win AS (
  SELECT i.shift, i.incidentId, i.tool, i.kind, i.program, i.status,
         CASE WHEN i.kind = 'tool-check' THEN i.suspectFrom
              WHEN i.changeId <> '' THEN a.t
              ELSE (SELECT MAX(c.t) FROM chg c WHERE c.shift = i.shift AND c.tool = i.tool AND c.t <= i.noticedAt) END AS w_from,
         CASE WHEN i.kind = 'tool-check' THEN i.suspectTo
              ELSE COALESCE((SELECT MIN(c.t) FROM chg c WHERE c.shift = i.shift AND c.tool = i.tool
                             AND c.program <> i.program
                             AND c.t > CASE WHEN i.changeId <> '' THEN a.t ELSE i.noticedAt END), 4000000000000000) END AS w_to
  FROM inc i LEFT JOIN appl a ON a.shift = i.shift AND a.changeId = i.changeId
),
hit AS (
  SELECT DISTINCT w.shift, w.incidentId, v.unit
  FROM win w
  JOIN equipment e ON e.shift = w.shift AND e.tool = w.tool
  JOIN tg g ON g.shift = w.shift AND g.tool = w.tool AND g.startedAt BETWEEN w.w_from AND w.w_to
           AND (w.kind = 'tool-check' OR g.program = w.program)
  JOIN visits v ON v.shift = w.shift AND v.station = e.station AND g.startedAt BETWEEN v.arr AND v.dep
  WHERE w.status <> 'withdrawn'
)
SELECT sc.shift, sc.incidentId, sc.unit,
       CASE WHEN h.unit IS NOT NULL THEN 'affected' ELSE 'not-affected' END AS answer,
       CASE WHEN i.status = 'withdrawn' THEN 'incident withdrawn'
            WHEN h.unit IS NOT NULL THEN 'a tightening stamped inside the window falls in a recorded visit of this unit'
            ELSE 'no tightening stamped inside the window falls in a recorded visit of this unit' END AS reason
FROM scope sc
LEFT JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
LEFT JOIN hit h ON h.shift = sc.shift AND h.incidentId = sc.incidentId AND h.unit = sc.unit
ORDER BY sc.shift, sc.incidentId, sc.unit
