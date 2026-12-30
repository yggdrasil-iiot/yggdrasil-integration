# NOTES — best.sql / plain.sql

Run: `python run.py <public folder> answers.csv [--query best.sql]` (DuckDB; times to ms in the loader, all reasoning in SQL).

## How best.sql reasons
1. Every stamp becomes an interval of possible true times: ±1 s, ±30 s inside (padded) `unsynced` spans or for a clock
   without a status row; never later than `receivedAt`. Readings are exactly one period apart, so while the stamps
   also step by one period the plc offset is constant and `receivedAt` (0..5 s after the reading) pins it.
2. Order from numbers: tightening `sequence` per session and `scanNumber` per station tighten those intervals.
3. Scans: corrected rows dropped, cancelled numbers are not scans, duplicates merged. Between two known scans the
   count of unaccounted numbers decides the stretch: `empty`, `only` this unit, or `any` (enough numbers missing for an
   unseen visit; also before the first / after the last number, using `scan-totals`).
4. Lost tightenings: a gap in `sequence`, before the first or after the last received one in a session, can hide a
   start anywhere the `Running` readings do not rule a run out (two good "stopped" readings ≤ 2 periods apart do).
5. Epoch. tool-check: [suspectFrom, suspectTo] with qms error. wrong-program: one state per `SelectionCount` value
   (plus hidden states where the count jumps or readings are missing). A command is matched to the selection whose
   time fits [applied−3 s−err, applied+err] with that program; a noticed incident to the state holding `noticedAt`.
   A received tightening is in the epoch by its own `program` and by which states its time can fall in, so a
   reselected same program, a burst of selections or an unsynced gateway do not blur it. Over a session restart the
   epoch is only "possibly" continued.
6. Car: a tightening is put on a unit only through the scan stretches its start time can fall in. Nothing is
   inferred from the run it belongs to (best.sql is §3-only; `one_car_per_run` is FALSE).
7. Answer: `affected` if one received tightening is certainly in the epoch and every stretch it can fall in is
   `only` this unit; `not-affected` if no received or lost tightening can be in the epoch while the unit can be
   there; else `unknown`. Withdrawn incidents: `not-affected`.

## What it holds back on (answers `unknown`)
- a tightening within clock error (≤ 2 s) of a tool-check boundary; a car change inside one run's clock error;
- runs of ≥ 2 (≥ 3, ≥ 4 by parity) missing scan numbers overlapping a possible tightening: any scope unit can be there;
- lost tightening rows where the tool can have run in the epoch; selection not unique (two same-program
  selections inside the applied window, hidden selections); command without `applied` row.

## What it cannot do / assumptions
- `assume.sql` = best.sql with `one_car_per_run` TRUE (a run lies inside one visit). Not a §3 guarantee and the
  plant's author says it can fail in the exam; in practice it saves ~33 needless holds per 2,000 pairs with no
  wrong answer, but it can release an affected car where a run spans a car change. Do not use it for the exam.
- Readings exactly `periodMs` apart and signals received within 5 s are used to pin the plc offset.
- A unit seen elsewhere is not excluded from a scan hole (a revisit is allowed); no use of the other station.
- Only gateway is ever unsynced in practice; ±30 s on other clocks is coded and smoke-tested, not scored.
- Guarantee violations without a trace are not detected. plain.sql takes stamps at face value and never says unknown.
