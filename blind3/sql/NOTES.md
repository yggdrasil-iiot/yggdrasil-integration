# NOTES: best.sql / plain.sql

`python run.py <public/bundle> <out.csv> --query best.sql [--jobs 4]`. The loader only turns ISO times into
milliseconds; a missing file becomes an empty table (`files` lists those that exist). The same SQL runs on all three
bundles. Tests: `python -m unittest test_sql`.

## How best.sql reasons
1. **Bounds.** Scan number 2k-1 / 2k is the arrival / departure of the k-th car at every station, work number 2k-1 / 2k
   its start / finish. Each instant gets an interval (1 s, or 30 s while `unsynced`), missing rows an open one. The
   intervals are tightened by the rules of the line: start = arrival, last finish = departure, moves of at least 2 s,
   buffer sizes, a car leaves as soon as it is done and its place ahead is free. With the calendar also: moves of at
   most 6 s. An `Executing` row is the work of one car.
2. **Moments** (proof). List what the cars and the states still allow; answer only if one is left.
3. **Windows** (estimate). Point times on one clock, then the line is replayed from the window on: once as it was and
   ten times with one station 1/0.95 or 1/0.9 times as fast inside the window. Gains and limits as in section 2 (2).
   Failures count as part of the car's work. Without `work.csv` the finish of a car that was held up is guessed from
   cars that were not. This replaces the active period method; it follows the definition of the answer itself.
4. **Shifts** (estimate). The split "X, then Y" that agrees with most windows, if it beats the best single station by 3.
5. **Comparisons** (proof). Each reason is certain, open or excluded. Empty change numbers, setting counts and the
   3-minute distance from the edges decide `overlap` and `untracked`.

## Readings of the spec
- A clock may jump when its status changes, so written times within 60 s of an unsynced stretch also count as 30 s off.
  Reading the status literally by written time would settle a few more moments.
- `not-applied`: no `applied` row and any empty change number is "not confirmed", even where the setting count shows it.
- A change could be applied after the last setting reading (under a minute); then an unexplained step stays open.
- In `scans` and `work` a move may be longer than 6 s, because the calendar is not there.
- A change is applied at most once.
- Tuned on practice data: how early a held-up car is taken to have finished (`usual`), only used without `work.csv`.

`plain.sql` takes written times at face value, never says `unknown`, `down` or `shared`; `none` only without departures.
