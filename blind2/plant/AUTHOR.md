# Examiner notes for revision 6

Distribute SPEC.md and the public folders only. Keep the code, this file
and sealed data private. Use a fresh directory per run. Python 3.13 uses
one seeded random stream and one process. Time is in integer milliseconds
from 2026-03-02 06:00 UTC. Output is UTF-8 with LF. Each shift's physical
history is fixed before any observations. One line in sealed/history.jsonl
holds that shift, including the observation plan and breach mode. A null
last field in a bolt means the tool never allocated a result number.

## Practice results

Use seed `practice-6` for all three runs. Run
`python plant.py --seed practice-6 --incidents 200 --out run6-200`.
For each breach use 40 incidents, add `--breach vanish` or
`--breach pointer` and set the output to run6-vanish or run6-pointer.
Earlier directories retain their original rules and proof recipes.

The main set has 100 checks and 100 program incidents. Five units per
incident give 1,000 pairs per bundle, including 163 actual exposures.
Breach labels below assume valid public records and can contradict truth.

| Run | Bundle | affected | not-affected | either | unproven |
| --- | --- | ---: | ---: | ---: | ---: |
| Main | base | 53 | 671 | 173 | 103 |
| Main | pulls | 67 | 684 | 162 | 87 |
| Main | pointers | 111 | 671 | 59 | 159 |
| Main | full | 134 | 728 | 42 | 96 |
| Vanish | base | 0 | 197 | 0 | 3 |
| Vanish | pulls | 0 | 200 | 0 | 0 |
| Vanish | pointers | 0 | 197 | 0 | 3 |
| Vanish | full | 0 | 200 | 0 | 0 |
| Pointer | base | 10 | 141 | 0 | 49 |
| Pointer | pulls | 10 | 147 | 0 | 43 |
| Pointer | pointers | 0 | 114 | 0 | 86 |
| Pointer | full | 0 | 145 | 0 | 55 |

Main profiles include 68 ordinary incidents, 18 revisions, 17 blackouts,
17 bursts and 16 each of edge, revisit, idle, handoff and withdrawal.
Overlapping tags include far-time (33.5%), idle-run (24%), lost-part
(14.5%) and lost-whole (14.5%).

## Incident and background mix

Kinds alternate from a random first kind. Each kind independently shuffles
a deck of twelve with four ordinary cards and one of each other primary
profile. Each shift has twenty six-minute blocks plus a final minute, even
for a partial deck. Closure allows five further minutes. Six visits per
block at each station include returns. S2 usually follows S1 by 54 seconds.
Arrival jitter is up to 1.5 seconds. Ordinary visits last 47 to 52 seconds.
A working run has one to four starts 1.8 to 3.2 seconds apart, with
250 ms of work per start. A torque pulse lasts for that work. Most pulses
fall between readings. Every start advances the independent pull counter.

* Ordinary checks can extend 63 seconds on either side independently.
  Ordinary program incidents choose between a command and discovery.
* Handoff leaves 200 ms between units. Edge puts a check boundary within
  1 ms of a start or a same-value reselection within 50 ms of work.
* Revisit returns the third unit, cancels a spurious departure and
  refuses a competing order. Blackout hides two routes and includes
  an unconfirmed application followed by a panel change.
* Burst duplicates scans and results, drops counter cells and can put
  three choices within 200 ms. Idle places the incident between jobs.
* Revision corrects scans twice. Revision and withdrawal deliver the
  lower incident revision last.
* Ordinary, blackout and revisit targets draw whole loss, partial loss
  or neither with probabilities 1/4, 1/4 and 1/2. Partial loss suppresses
  the first start and keeps at least one numbered start. An independent
  coin adds an empty run inside the suspect interval. Other tool visits
  independently draw loss and empty operation with probability 1/10 each.
* One third of main incidents draw independent signed QMS errors of
  15 to 29 seconds per field. Others use up to 950 ms. Reported check
  times are sorted if crossed. If that would erase the large error,
  the two endpoints move outward by 15 seconds instead. Earlier revisions are superseded claims.
  PLC, MES and tool offsets are within 350 ms. The gateway steps to
  -12 or +15 seconds for three minutes. Sessions restart after 8 to 12
  blocks. PLC time dates session events, including lost-link detection.

Background edits include lost, delayed, duplicate, corrected and cancelled
scans, missing and bad signal cells, delayed polls, missing numbered
results and buffered copies. Numbered losses leave holes. A suppressed
start leaves none. Panel choices exist only in the physical history.

## Interpretation and certificates

A check covers starts strictly after suspectFrom and at or before
suspectTo. A simultaneous start increments counters before the pointer
is read. Equal check times give an empty interval. A choice is effective at its timestamp up to
but excluding the next selection, even for the same value. A named
incident points to the original command selection, including when another
selection precedes discovery. Discovery without an ID uses the choice
active at notice. A session resets counters. Scans allocate a slot for
each real edge and for each cancelled mistake. Corrections keep that slot.
The last allocated number includes losses at the tail.

Each call to possible.solve opens just one public shift directory. It
uses the highest numeric revision, expands QMS fields independently by
30 seconds and caps observed event bounds by receipt. It allows clock
uncertainty on both gateway transitions and events. Approval and
confirmation bound named applications. Different programs bound discovery
epochs. Good selection counts can end an epoch even if the value returns.
Equal counts enclosing a start and discovery establish a common choice.
For commands the one allowed increment must be the confirmed application.
Pointers also identify a choice directly between matching reads.

The scan proof brackets the entire interval by definitely earlier and later
edges. A missing slot in the slice defeats exclusion. A unique possible
occupant owns any proven start. A recorded start within the inner check
bounds or strictly above the lower sequence and at most the upper sequence
can prove exposure. Consecutive result numbers cannot exclude hidden work.
Consecutive stopped polls spanning the window exclude a two-second run.
For pulls, every start between two good reads belongs to an interval
with an increment. If all such intervals exclude a unit it can be released.
A rise wholly inside the check can establish exposure. In one session the eligible pull indices run from fromPulls + 1
through toPulls. Equal sequence and pull snapshots exclude all starts for
every unit. Equal sequence numbers alone cannot exclude unnumbered work.
Counts from separate sessions cannot be subtracted.


A numbered result at or below the left pointer bounds the check from
below. A result above the right pointer bounds it from above. Subtract
only the guaranteed interiors of continuous stopped stretches before
testing occupancy. For unnamed discoveries, bracket the notice window
by selection counts in one session. Exclude counts observed with another
program. A unique remaining count identifies the epoch. A pull rise
enclosed in a proven epoch can establish exposure without a result row.

## Paired histories

The public solver still sees only one folder. The examiner separately
uses the original history as one witness for an existential proof.
For every mode in a sealed line's proofs dictionary, reconstruct the
second history with `witnesses.candidate(w, mode)`. Each claim lists
bundle, incident ID and unit. Changes for several incidents share one
second history. Both answers are recomputed from the complete histories.

* routes validates against full. Exchange two complete routes with no
  visible scans. Shift starts across nearby same-value
  reselections within a poll gap, preserving the result timestamp with
  an instantaneous tool clock offset and preserving receipt by adjusting
  the delay. Missing results can move without an offset.
* wide and narrow validate against pulls. Use the outer check endpoints
  or the shortest interval, including a single instant when the bounds
  overlap. Wide also tries another matching selection at discovery.
* hidden validates against pointers. Remove unnumbered work between polls
  or insert a 250 ms pulse inside a run and visit, preserving spacing.
  Pull counts may differ. No published torque sample may differ.

twins.validate checks the original full history and each proposed
alternative against the strongest applicable folder. Re-rendering must
reproduce every byte. Removing optional files and blanking pull fields
are deterministic projections, so each proof also covers the indicated
weaker bundles. The replay test checks their bytes separately. A changed
answer conflicting with a definite proof aborts generation. No search
runs on breach data. The solver assumes section 3 there and may disagree
with reality.

The search is incomplete. It keeps the poll grid fixed and does not
enumerate all clock offsets, missing scans, start placements or combined
edits. Failure to find a twin gives no proof of uniqueness. Remaining
pairs stay unproven.

## Scoring and verification

Run `python -m unittest test_plant`. Run
`python score.py --main run6-200 --answers replies` with one CSV per
bundle in replies, named base.csv, pulls.csv, pointers.csv and full.csv.
Use a separate invocation for each dataset and entrant. Each file must
cover the scope exactly. Holds require a reason. Counts include overall,
kind, individual tag and kind by tag. Overlapping tag counts do not sum
to the overall total. No product, previous entrant or SQL was consulted.

The independent checker verifies physical routes, exclusion, run lengths,
spacing, containment, program latching, sessions, sample values and times,
counter resets, scan chains, totals, command applications, report bounds,
scope and closure. It checks the full records once, verifies the reduced
pointer columns separately and checks the bytes of each projection.
Generation rejects any definite main label that contradicts real exposure.

Use `--breach vanish` or `--breach pointer` with 100 incidents per run.
Vanish hides a single-start run that alone exposed a scoped unit. Its
start was unnumbered. The observed controller omits the run and its pull
increment everywhere, including later full pointers. The checker validates
that consistent alternative and the original physical history separately.
Pointer changes only the counter snapshot. For checks the lower snapshot
moves forward, including the pull field. For discoveries a later selection
of the same value is substituted. Half move one increment within the QMS
tolerance. Half require an increment over 30 seconds beyond reported time.
The wrong interval must exclude an actually exposed unit. Reconstruct the
observation input from a sealed line with plant.observed_world(w,w["breach"]).

### Measured runs

Python 3.13.17 on Windows. Generation including writes and verification
took 29.23 s for the main set, 2.65 s for vanish and 2.63 s for pointer.
All 13 tests passed in 13.27 s. A separate replay verified all 436 main
claims across ten shifts in 24.44 s. All three outputs use LF.

In full, 26 main checks had identical snapshots in one session. All
130 pairs were proven clear. Among eight edge checks, four ended 1 ms
before the first start and had no exposure. Two ended exactly at the
start and two ended 1 ms later. Each of these four exposed one unit.
The pointer run had 20 far and 20 near incidents. All ten near checks
advanced both lower counters by one. The ten near program incidents
advanced the selection count by one.
