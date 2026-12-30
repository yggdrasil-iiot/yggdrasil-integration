# Examiner notes for revision 2

Distribute SPEC.md and public shift folders only. Keep this file, code and
sealed histories private. Use a fresh root for each dataset. Python 3.13,
standard library, one process. The random stream is seeded once. Physical
times are integer milliseconds from 2026-03-02 06:00 UTC. Files use UTF-8
and LF. The physical history precedes the observation plan and publication.

## Practice results

Run `python plant.py --seed practice-2 --incidents 400 --out practice`.
There are 20 shifts, 200 incidents of each kind and five distinct units per
incident. Actual exposure totals 354 pairs. The four right columns count
incident and unit pairs.

| Class | Incidents | Share | affected | not-affected | either | unproven |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ordinary | 134 | 33.5% | 200 | 457 | 0 | 13 |
| handoff | 34 | 8.5% | 9 | 88 | 13 | 60 |
| edge | 33 | 8.25% | 0 | 128 | 33 | 4 |
| revisit | 33 | 8.25% | 33 | 132 | 0 | 0 |
| blackout | 34 | 8.5% | 0 | 0 | 68 | 102 |
| burst | 32 | 8% | 16 | 144 | 0 | 0 |
| idle | 32 | 8% | 0 | 160 | 0 | 0 |
| revision | 34 | 8.5% | 17 | 153 | 0 | 0 |
| withdrawal | 34 | 8.5% | 0 | 170 | 0 | 0 |
| Total | 400 | 100% | 275 | 1432 | 114 | 179 |

Kinds alternate from a random first kind. Each kind draws independently
from shuffled decks of twelve with four ordinary cards and one of each other
class. A shift lasts 121 minutes plus five minutes for closure, even with a
partial incident deck. Six vehicles per six-minute block include returns.
The second station normally follows by 54 seconds. Arrivals vary by up to
1.5 seconds around a minute cadence. Ordinary stays range from 47 to 52
seconds and gaps from 5 to 16 seconds. Each tool starts 4.4 to 11.4 seconds
after arrival, makes one to four starts with 1.8 to 3.2 seconds between
them and finishes over four seconds before departure. Runs start 1.2 seconds
before the first start and finish 1.4 seconds after the last. Work takes
250 ms. IDs for units are random, while local session and incident IDs recur.

## Incident and background mix

* Ordinary checks extend by 63 seconds at each end independently with
  probability one half. Ordinary program incidents use a named command or
  panel discovery with equal probability.
* Handoff leaves 200 ms between cars and places work near arrival. The
  first check is 50 ms either side of a start. Program cases name a command.
  Departure messages can trail subsequent arrivals by over a minute.
* Edge also puts work near arrival. A check ends at the start or 1 ms to
  either side. A command takes effect 100 ms before work, followed by a
  same-program panel choice 50 ms before or after work and confirmation
  300 ms after the start. Bad running values invert the reading.
* Revisit sends the third car back through both stations. An early
  departure is cancelled and a competing command refused.
* Blackout loses both scans for two cars at both stations. An approved
  order takes effect without confirmation and a panel change reverses it.
  Whole readings and some interior results disappear.
* Burst duplicates arrivals, buffers and duplicates odd results at 55
  and 79 seconds and omits some counter cells. An approved order has no
  effect or confirmation. In program cases the named choice ends in a
  same-value selection, another value and a return in 200 ms.
* Idle puts the check or the discovered epoch between runs.
* Revision replaces a wrong unit and early time, then corrects the time
  again. Earlier incident revisions arrive last. The corrected check ends
  2.8 seconds before work. Program cases name the change.
* Withdrawal retains the physical events but the highest revision withdraws
  the report. The earlier closed revision arrives later.

Independent background edits near block ends and beginnings include late,
missing, duplicate, corrected and cancelled scans, bad, missing, partial
and delayed polls, and lost and duplicate results. A return of the first
car has probability 1/9 outside revisit. The first block and a third of
other blocks on average add orders at both stations, independently refused,
approved without effect or confirmed with three more panel selections
within 300 ms. This includes the same program selected from both sources.
Requests arrive after approvals, refusals or confirmations. Result delivery
normally takes 900 ms, scan delivery 400 to 2599 ms and signal delivery
80 to 400 ms per tool, with delayed readings at 4.9 seconds.

Observed counts below give rates as fractions with their own denominators.
Effects overlap. A replacement chain can account for two correction rows.

| Observation | Practice frequency |
| --- | --- |
| Lost real scans | 617 / 9600 real edges |
| Additional duplicate scans | 543 / 9600 real edges |
| Scans delayed over 30 seconds | 1062 / 9600 real edges |
| Correction rows | 1032 / 9600 real edges |
| Cancelled spurious numbers | 539 / 10139 allocated numbers |
| Rework visits | 126 / 4800 visits |
| Bad Running, whole missing, counter missing, delayed polls | 3361, 2367, 3382, 3379 / 580800 polls each |
| Lost, double results | 521, 1718 / 23937 starts each |
| Confirmed, refused, unconfirmed applied, unconfirmed ineffective orders | 187, 122, 34, 133 / 476 orders |
| Session restarts | 80 / 80 tool shifts, including 20 lost endings |
| Unsynced gateway | 180 / 7260 seconds per shift, all 20 shifts |

Initial offsets range from -350 to +350 ms. The gateway steps to -12 or
+15 seconds during a random block and returns to a fresh synced offset.
All tools restart after a random 8 to 12 blocks. PLC time dates session
events. A lost ending records detection at the receiver. No deliveries
exist outside the frozen plan.

## Interpretation and certificates

A check includes both endpoints and uses only starts. A choice takes effect
at its instant and ends just before the next choice. The program stays
latched during work. A named change identifies the epoch even if discovery
was later. Rework never removes an exposure. The largest numeric incident
revision wins. Scans are instantaneous and replacements refer to event IDs.
The reader allocates one slot per physical edge plus one per spurious
cancelled scan. Corrected values inherit that slot. The final total includes
losses at the tail. A missing slot cannot be reused arbitrarily. The proof
does not assume a minimum visit or trip duration or a required job on each
visit. Session sequence numbers order starts within a contiguous session.
Clock state changes use the incoming offset.

The public procedure assumes consistent records. It never opens sealed data.
It bounds true times by clock errors and receipts. For the gateway it expands
the possible unsynced interval for transition error and event error. A named
application follows approval and lies within three seconds before confirmation.
Different good program readings bound a discovered epoch. A later counter
increment bounds its end even if the same value returns. No missing outcome
is treated as a refusal.

After deduplication and replacement, cancelled slots are consumed and holes
remain explicit. The solver brackets a time interval by a definitely earlier
and later edge. With no hole in that slice, only units arriving within the
slice, including the left edge, can be present. A singleton proves ownership
of a known start because a tool can work only on a present unit. A result
inside the inner check bounds proves a hit. Program proof also requires a
matching result and good counter readings bracketing the start and anchor
in one session. Discovery requires zero increments. For a named order the
start must follow all possible applications and the command must consume
the sole increment. Negatives follow from withdrawal, scan exclusion, an
empty fenced sequence interval, consecutive stopped polls excluding a
two-second run, or checking every intervening result between two same-session
sequence numbers. Any missing intervening result defeats that last proof.

For unresolved cases witness.py proposes whole histories from the public
rows. It tries minute-aligned transitions, constant offsets per state, one
run per tool per visit, interpolation of missing interior results, panel
choices for unexplained increments and the observed confirmations. It tries
two QMS offsets, swaps unobserved routes and varies within-poll reselections.
These guesses are used only for existence. Recreate the candidates with
`witness.reconstruct(path, possible.Evidence(path))` and `witness.vary` with
the evidence tracks and offsets -1000 and 1000. Only opposite outcomes that
both pass twins.validate with byte replay establish either. The checker
independently tests routes, exclusion, run and stop lengths, work containment,
latched values, all three counters, clock bounds, delivery times, good
readings, session coverage, scan chains and totals, applications, final
incident rows, scope and cutoff. It can reuse a signal check only with
identical public bytes, grid, clock parameters, observation edits and sampled
state transitions. Physical checks still run for every candidate.

The search is incomplete. In particular it does not enumerate arbitrary
returns in a gap, every timing permutation near handoffs or every clock
jump. Of 670 ordinary pairs, 657 are definite. The remaining 13 lack a
certificate. All 179 unresolved pairs remain unproven. Actual history is
checked against definite labels. Tests also alter actual histories for
both incident kinds, replay invisible route swaps and challenge definite
labels with 24 full-shift perturbations. No external solver, product,
SQL baseline or second operating system was used.

## Scoring and verification

Use `python -m unittest test_plant`. The 11 tests passed in 35.47 seconds.
Standalone practice generation took 63.66 seconds. Timings depend on load.
The original single-table interface remains available. For two datasets run

```
python score.py --main exam --violations broken
```

Each root contains public/, sealed/truth.csv and answers.csv. Override the
two answer paths with --answers and --violations-answers. JSON has separate
main and violations tables with overall, kind, class and joint groupings.
Unknown rates use all scoped pairs. Hold reasons must be nonempty. Their
content is not graded. Missing, duplicated and extra answers fail with code 2.

Generate the separate set with --violations. The reported QMS event is
20 seconds later than the actual event. For discovery a second real choice
makes that alternative feasible. The generator checks the honest replay of
the entire shift. A temporary 100-incident violations run gave 100 actual
positives and 500 public negative certificates. The two-table size test
repeated practice scopes and facts under distinct shift names for 1000
main incidents and used the separate 100 violations. It verified 5000 and
500 scored pairs with different answer policies. No exam data was retained.
