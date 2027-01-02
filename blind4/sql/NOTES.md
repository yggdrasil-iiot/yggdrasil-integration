# NOTES: best.sql / plain.sql

`python run.py <public/set> <answers.csv> [--query best.sql] [--jobs N]` (at most 3 processes). The loader only turns
ISO times into milliseconds and reads a missing file as an empty table; `cycles.csv` becomes table `cyc`. The same SQL
runs on all four sets: an empty column or a missing file simply switches a deduction off.
Tests: `python -m unittest test_sql` (`SQL_SEEDS=120 SQL_FIRST=100`, `SQL_SHAPED=12` for more random worlds).

## How best.sql reasons
1. **Places.** The good readings of a tool are put in their true order (session, sequence). Session a is before
   session b only when a moment of a is certainly before a moment of b (start and end events, and readings, whose
   receive times pin them within 5 s); a session whose place among the others is not proven gives no readings, so
   what it covered becomes a hole. A run that goes on across a session start is one group. A run can only be in a
   *seen group* (running readings with no stopped reading between) or in a *hole* between two readings that is long
   enough: over 2 s between equal readings, over 4 s between different ones, since runs and stops last 2 s or more.
   Every other stamp is an interval of possible true times: 1 s, 30 s while the clock is not known to be `synced`
   (60 s around each change of state), 30 s for written check times, never later than its receive time.
2. **Checks.** True start and end of a check are boxed by the written times, its length of 10 to 60 s, `recordedAt`,
   and `observedAt` (a pass starts after its reading, a failed check ends before it). The rig run of a check is one
   of the places that overlap that box, are not car work (a group holding a numbered tightening is car work) and
   leave 10 s free of numbered tightenings. Car work of the window lies after the rig run of the prior pass P and
   before the rig run of the failed check F, so places before every candidate of P or after every candidate of F are
   out, and a check with one candidate makes that group a rig run.
3. **Count at the checks.** `cycles(F) - cycles(P)` is the number of runs begun between the two `cyclesAt`. From it are
   taken: the groups certainly begun in between, one run for every check whose rig run no reading shows, and the runs
   that numbered tightenings prove inside holes (one per car that certainly owns one). If nothing is left, no other
   run began in any hole in between: those holes hold no car work. Used only when both readings are `good`, name the
   same non-empty `productInstanceUri`, serial numbers agree, both count times lie inside the proven stay of that
   component, and no reported, not withdrawn reset of the tool or asset can lie in between. Equal stamps of count and
   reading prove nothing (the clock may jump inside its error): the two count times are always `cyclesAt` with its
   error. The component must be named by a reading of an earlier check that is certainly before the pass count. A
   hidden rig run is taken from the difference only if it certainly began before the failed count: the latest
   possible end of its check less 2 s is before it, or every place the run can be in is. If the failed count is not
   certainly later than the pass count, the difference is not used (it is no contradiction).
4. **Collected counts.** For each hole the nearest counts read before and after it are compared in the same way, if
   both lie between two check readings naming the same component and away from every reported reset.
5. **Cars.** Missing `scanNumber`s decide each stretch: nobody, only this car, or any car (an unseen visit). A seen
   single run with a tightening that can only be one car's belongs to that car alone.
6. `affected`: a numbered tightening (received, or a missing number) that can only be this car's and lies in the
   window in every place it can be. `not-affected`: no place that can hold car work of the window overlaps a time the
   car can have been in the station. Otherwise `unknown`.
7. **Hold everything** (`unknown` for all cars of the incident): the boxes of the checks are empty, more runs are
   certain than the count difference, a check has no place left for its rig run, collected counts fall short of the
   runs seen, or the check/incident rows cannot be read as promised.

## Where the SPEC had to be interpreted
- **3.10, component.** Two readings at a tool naming the same `productInstanceUri` are read as: that component counted
  every run of that position in between. The text only says a removed component is not used again; a whole tool taken
  away and put back is not mentioned. Without this reading no count could ever release a car.
- **3.8, pass count.** Identity is true at `observedAt`, the count at `cyclesAt`, and the two may be different moments
  even when the stamps are equal. The pass count is used only when a reading of an earlier check already names that
  component; otherwise the component may have been put in between. So the first pass of a component never gives a
  count: this holds more than a lenient reading would.
- **3.8.** A count is not newer than the reading that returns it (true time); rows with `cyclesAt > observedAt` are
  not used. With this, P's own rig run is after the pass count and the component is still there at the failed count.
- **3.7 / 3.9, rig run.** The rig run lies inside its check and lasts 2 s or more, so it begins 2 s or more before
  the check ends.
- **3.1, clock.** Before the first row of a clock, and for 60 s after it, the clock counts as `unsynced`. Rows of a
  clock 60 s or less apart (chained) are one cluster whose order is unknown: after it the clock is `synced` only if
  every row of the cluster says so, and stays unknown until a later cluster that does. (Rows are state changes, so
  with a known state before the cluster the state after it would follow from the number of rows; this is not used.)
- **3.1 / 3.2, sessions.** One session at a time; nothing else is assumed about their order (see step 1).
- **3.5, corrections.** Rows of one station with the same `scanNumber` are one scan. The row that counts is the one
  no received row replaces, in whatever order they arrived; an original (empty `replaces`) loses against any
  correction of the same scan even if a link of the chain is missing. If the rows left still disagree, the scan is
  treated as a missing one. A `cancel` that is itself replaced cancels nothing.
- **Empty cells.** A row says only what its filled cells say: no `observedAt` means no identity time and no use of
  its count; a clock row without time makes that clock `unsynced` throughout.
- **3.2.** Readings of a session are exactly `periodMs` apart (sequence difference = time difference). This gives the
  2 s / 4 s hole rule and pins the clock offset with the 5 s arrival limit.
- **3.3 / 3.9.** No upper limit for a run: two results of one car inside a hole prove one run, not two.
- **3.7.** "Does not work on cars during a check" is used as: car work of the window starts after the end of P and
  before the start of F. Withdrawn checks say nothing at all: not as prior pass, not as a check in between, and
  their rig runs are not assumed.
- **Section 2, shift start.** No file gives it; every record of the folder is taken to lie in the shift (3.5: the
  stations are empty at the start).
- **3.11.** A reset report is matched by `tool` or by `asset`; an empty `happenedFrom`/`happenedTo` is open-ended.
- **3.13.** An incident whose highest revision is not unique, or whose check is missing, withdrawn, not `failed` or
  of another tool, gets `unknown`.
- **3.2.** A run begins after the reading before its place and ends before the reading after it, so where a place
  gives the bound of a possible time, the bound itself is excluded (a car that left exactly then is not held).
- On a contradiction even cars with a received result get `unknown`, not `affected`.
- Not detected: a vanished run, and broken guarantees that still leave a history (the `near` cases). Contradictions
  are searched only where a deduction leans on them; the search is not complete.
- Not used: counts of other checks than P and F (so nothing from counts when there is no prior pass, except the
  collected counts), the 1.5 s spacing between unnumbered starts.

`plain.sql` is the rule of section 5 with stamps at face value; in addition a withdrawn incident is `not-affected`
(3.13), withdrawn checks are left out when the prior pass is looked up, and a stay is an arrival up to the same
unit's next departure; if the unit's next scan there is not a departure, the stay ends just before the next arrival
at that station.
