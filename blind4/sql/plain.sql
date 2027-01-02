-- plain.sql  (DuckDB, one statement)
-- The rule of SPEC section 5, the same for all four sets: every stamp at face value.  In the scans, after
-- corrections and cancellations, while the unit stayed: a result row of this tool with startedAt between the written
-- startedAt of the prior pass and the written endedAt of the failed check -> affected, otherwise not-affected.
WITH
inc AS (
  SELECT * FROM (SELECT i.*, ROW_NUMBER() OVER (PARTITION BY shift, incidentId ORDER BY revision DESC NULLS LAST, receivedAt DESC NULLS LAST, status, tool, failedCheck) AS rn FROM incidents i)
  WHERE rn = 1
),
chk AS (SELECT DISTINCT shift, checkId, checkNumber, tool, asset, outcome, startedAt, endedAt FROM checks WHERE withdrawnAt = ''),
f AS (
  SELECT i.shift, i.incidentId, c.tool, c.asset, c.checkNumber AS fnum, c.endedAt AS w_to
  FROM inc i JOIN chk c ON c.shift = i.shift AND c.checkId = i.failedCheck
  WHERE i.status <> 'withdrawn'
),
-- prior pass: the last passed check of the same tool and asset before the failed one; none if a check of the same
-- tool with another asset, or of the same asset at another tool, lies between
pn AS (
  SELECT f.shift, f.incidentId, MAX(c.checkNumber) AS pnum
  FROM f JOIN chk c ON c.shift = f.shift AND c.tool = f.tool AND c.asset = f.asset AND c.outcome = 'passed' AND c.checkNumber < f.fnum
  GROUP BY f.shift, f.incidentId
),
win AS (
  SELECT f.*, (SELECT MIN(p.startedAt) FROM chk p
               WHERE p.shift = f.shift AND p.tool = f.tool AND p.asset = f.asset AND p.outcome = 'passed' AND p.checkNumber = pn.pnum
                 AND NOT EXISTS (SELECT 1 FROM chk x WHERE x.shift = f.shift AND x.checkNumber > pn.pnum AND x.checkNumber < f.fnum
                                   AND ((x.tool = f.tool AND x.asset <> f.asset) OR (x.asset = f.asset AND x.tool <> f.tool)))) AS w_from
  FROM f LEFT JOIN pn ON pn.shift = f.shift AND pn.incidentId = f.incidentId
),
occ AS (
  SELECT DISTINCT o.shift, o.station, o.unit, o.step, o.scannedAt AS t
  FROM occupancy o
  WHERE o.step IN ('arrive', 'depart')
    AND NOT EXISTS (SELECT 1 FROM occupancy r WHERE r.shift = o.shift AND r.replaces = o.eventId)
),
-- a visit: an arrival and the same unit's next departure at that station; when that departure is missing, the visit
-- ends just before the next arrival at the station
visits AS (
  SELECT shift, station, unit, t AS arr,
         COALESCE(CASE WHEN nstep = 'depart' THEN nt END,
                  (SELECT MIN(a.t) - 1 FROM occ a WHERE a.shift = o.shift AND a.station = o.station AND a.step = 'arrive' AND a.t > o.t),
                  4000000000000000) AS dep
  FROM (SELECT o.*, LEAD(t) OVER w AS nt, LEAD(step) OVER w AS nstep FROM occ o
        WINDOW w AS (PARTITION BY shift, station, unit ORDER BY t, step DESC)) o
  WHERE step = 'arrive'
),
hit AS (
  SELECT DISTINCT w.shift, w.incidentId, v.unit
  FROM win w JOIN tightenings g ON g.shift = w.shift AND g.tool = w.tool
   AND g.startedAt >= COALESCE(w.w_from, -4000000000000000) AND g.startedAt <= w.w_to
  JOIN equipment e ON e.shift = w.shift AND e.tool = w.tool
  JOIN visits v ON v.shift = w.shift AND v.station = e.station AND g.startedAt BETWEEN v.arr AND v.dep
)
SELECT sc.shift, sc.incidentId, sc.unit,
       CASE WHEN h.unit IS NOT NULL THEN 'affected' ELSE 'not-affected' END AS answer,
       CASE WHEN i.status = 'withdrawn' THEN 'incident withdrawn'
            WHEN h.unit IS NOT NULL THEN 'a result row of the window falls in a recorded visit of this unit'
            ELSE 'no result row of the window falls in a recorded visit of this unit' END AS reason
FROM (SELECT DISTINCT shift, incidentId, unit FROM scope) sc
LEFT JOIN inc i ON i.shift = sc.shift AND i.incidentId = sc.incidentId
LEFT JOIN hit h ON h.shift = sc.shift AND h.incidentId = sc.incidentId AND h.unit = sc.unit
ORDER BY sc.shift, sc.incidentId, sc.unit;
