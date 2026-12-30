# NOTES: best.sql / plain.sql

`python run.py <public/bundle> <answers.csv> --query best.sql [--jobs N] [--threads N]`. The loader only turns ISO
times into milliseconds and reads a missing file as an empty table. The same SQL runs on all four bundles.
Tests: `python -m unittest test_sql` (`SQL_SEEDS=200 SQL_FIRST=0` for more random worlds).

## How best.sql reasons
1. **Cells.** Cell k of a tool lies between its good readings k and k+1. Running, `SelectionCount` and pull count are
   compared by cell, so clock error does not matter between them. Other stamps are intervals: 1 s, 30 s while
   `unsynced`, always 30 s for qms, never later than `receivedAt`.
2. **Where a start is possible.** Only in cells where the tool can run (two "stopped" readings at most 2 s apart rule
   a run out). Without pulls, every such cell can hold an unrecorded tightening. With pulls, only cells where the
   count can rise.
3. **Pull p** lies between the last reading below p and the first at p or above. Numbers and pulls run in the same
   order, so the possible pulls of each number are propagated along the chain, with starts 1.5 s or more apart. A pull
   that must be a numbered one gets that number's time and program.
4. **Certain starts**: received rows, missing numbers, pulls, numbers or pulls a pointer proves, torque above 5 N.m.
5. **Pointer.** tool-check: membership by number, checked against the written time (30 s) and numbers against pulls.
   wrong-program: the selection named, checked against command or notice time and program. If they cannot all be true,
   time and pointer are kept as separate readings: a car is released, or called affected, only if all of them agree.
6. **Cars.** Missing `scanNumber`s decide each stretch: nobody, only this car, or any car (a whole unseen visit). A car
   certainly at the other station is not the unseen one.
7. `affected`: a certain start whose every possible place is in the window with only this car there. `not-affected`:
   no possible start in the window while the car can be there. Otherwise `unknown`.

## Assumptions and choices
- The tool-check window is (from, to]: a start at the very moment of the first check is out, at the last check in, so
  membership by number is exactly `from < n <= to`.
- A tool session lasts until the next one starts; tightenings after `end`/`lost` are not ruled out.
- The selection can live on over a session restart (count 0): possible, never certain.
- Readings are exactly `periodMs` apart; with the 5 s arrival limit this pins the plc offset.
- A named change without `applied`/`refused` stays `unknown` unless the pointer names the selection. If every command
  of the change is refused, nobody is affected.
- A pointer is used only for its own incident. Rows with quality `bad` are ignored, their time included.
- Not detected: a pointer that is wrong but fits the times, and a run that vanished from all records.
- Not used: the 1.5 s spacing between an unrecorded start and a recorded one in base/pointers (except next to the check moments).
- Output is byte-stable: lists are sorted, rows ordered by shift, incident, unit; internal ids never reach the output.

`plain.sql` takes stamps at face value, picks by number when `pointers.csv` exists, ignores `pulls.csv` and never says
`unknown`.
