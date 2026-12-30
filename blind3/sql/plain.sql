-- plain.sql: the everyday query. Written times at face value, no clock bounds, no missing rows, never "unknown".
-- Output: question, answer, from, to, after, before, codes, reason   (run.py puts the shift in front)

CREATE MACRO iso(ms) AS strftime(make_timestamp(ms * 1000), '%Y-%m-%dT%H:%M:%S.%gZ');

-- one row per car and station: how long it stayed
CREATE TABLE stay AS
SELECT unit, station, min(scannedAt) FILTER (step = 'arrive') AS a, max(scannedAt) FILTER (step = 'depart') AS d
FROM scans GROUP BY ALL HAVING a IS NOT NULL AND d IS NOT NULL;

CREATE TABLE halves AS
SELECT 1 AS half, min(scannedAt) AS p, (min(scannedAt) + max(scannedAt)) // 2 AS q FROM scans
UNION ALL SELECT 2, (min(scannedAt) + max(scannedAt)) // 2, max(scannedAt) + 1 FROM scans;

CREATE TABLE half_top AS
SELECT half, p, arg_max(station, m ORDER BY station) AS station
FROM (SELECT half, p, station, avg(d - a) AS m FROM halves JOIN stay ON d >= p AND d < q GROUP BY ALL)
GROUP BY ALL;

WITH moment AS (
  SELECT m.momentId AS question,
    CASE WHEN s.step IS DISTINCT FROM 'arrive' THEN 'empty'
         WHEN w.step = 'finish' AND w."at" >= s.scannedAt THEN 'waiting-out' ELSE 'working' END AS answer
  FROM moments m
  ASOF LEFT JOIN scans s ON s.station = m.station AND m."at" >= s.scannedAt
  ASOF LEFT JOIN work w ON w.station = m.station AND m."at" >= w."at"
), win AS (
  SELECT w.windowId AS question, x.station AS answer
  FROM windows w LEFT JOIN (
    SELECT windowId, arg_max(station, m ORDER BY station) AS station
    FROM (SELECT windowId, station, avg(d - a) AS m FROM windows JOIN stay ON d >= "from" AND d < "to" GROUP BY ALL)
    GROUP BY ALL) x USING (windowId)
), comp AS (
  SELECT c.comparisonId AS question,
    EXISTS (FROM changes x WHERE x.event = 'applied' AND x.changeId <> c.changeId
            AND x."at" >= c.beforeFrom AND x."at" < c.afterTo) AS overlap,
    EXISTS (FROM calendar k WHERE (k."from" < c.beforeTo AND k."to" > c.beforeFrom)
            OR (k."from" < c.afterTo AND k."to" > c.afterFrom)) AS cal
  FROM comparisons c
)
SELECT question, answer, '' AS "from", '' AS "to", '' AS "after", '' AS "before", '' AS codes, 'latest row' AS reason FROM moment
UNION ALL
SELECT question, coalesce(answer, 'none'), '', '', '', '', '', 'longest average stay' FROM win
UNION ALL
SELECT shiftId, CASE WHEN x.station <> y.station THEN 'moved' ELSE 'stayed' END,
  CASE WHEN x.station <> y.station THEN x.station ELSE '' END, CASE WHEN x.station <> y.station THEN y.station ELSE '' END,
  CASE WHEN x.station <> y.station THEN iso(y.p - 1800000) ELSE '' END,
  CASE WHEN x.station <> y.station THEN iso(y.p + 1800000) ELSE '' END, '', 'longest average stay by half'
FROM shifts LEFT JOIN half_top x ON x.half = 1 LEFT JOIN half_top y ON y.half = 2
UNION ALL
SELECT question, CASE WHEN overlap OR cal THEN 'refused' ELSE 'comparable' END, '', '', '', '',
  concat_ws(' ', CASE WHEN cal THEN 'calendar' END, CASE WHEN overlap THEN 'overlap' END), 'written times' FROM comp
ORDER BY 1;
