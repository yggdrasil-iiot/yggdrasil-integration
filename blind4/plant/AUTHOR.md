# Examiner notes

With Python 3.13, run `python plant.py --seed 20260302 --incidents 200 --out DIR`.
Use a separate output directory for each exam. Add `--breach reset` or another
breach name for a stress test. Run `python -m unittest -v` in this directory.
Score one CSV with `python score.py --truth DIR/sealed/truth.csv --set counted --answers counted.csv`.
The function accepts iterables of CSV dictionaries. It requires a reason for
every answer and an exact cover of truth keys. For breaches report only false
releases by difficulty. The other counters are diagnostics.

## Construction and audit

Run from this directory. The CLI seed is a string. Generation uses a single
process. Each shift forks separate seeded streams for identifiers and
additional receipt delays without advancing the traffic stream. Public
names use 96 random bits each. A component keeps its URI and serial
across reads. The equipment and clock codes are fixed by the plant.
Check numbers interleave tools randomly while preserving order within
each tool and asset. Session blocks sort by opaque name, samples by
sequence within each block. Other rows use public keys or timestamps
with public tie breakers.
Breach names qualify the seed so separate exams draw different shifts.
Use 600 incidents for the full main run and 40 per breach for the sample below.
Use the main labels only for establishing the proof coverage threshold.

Shifts are balanced batches of at most 12 incidents. Each group of cars
visits S1 then S2. A pass and a failure bracket 2 to 12 visits with independent
20 to 70 second stays and 1 to 15 seconds between cars. Two neighbors on
each side complete the scope. Recovery precedes work on the following cars.
For asset conflicts the nominal pass still defines traffic and scope, while
truth and proofs go back to shift start. Only the final revision counts.
A withdrawn incident has no affected cars.

Each passing car draws work (75%), an independent idle run (10%) and,
if worked, loss (10%). Work has one or two runs of one to four bolts.
Run placements share the space left after reserving two-second stops.
Runs are half open, bolts take 250 ms and question endpoints are inclusive.
The 30% gap allocation is shuffled before the traffic draws. Every incident
has room for any gap length, even with just two short stays. A uniform
20 to 120 second hole starts uniformly among fitting sample positions.
The gap removes signals and paired cycles only. Human errors are independent
integer seconds in [-30,30]. Read delays are uniform integer draws in
[0,60] with zero represented by 1 ms to preserve strict ordering.

Challenges are allocated across the whole exam. Tags come from events,
including incidental ones. Plain means no other tag. If necessary to reach
3%, an extra edge bolt can be placed on the preceding neighbor, or a
recorded bolt already inside a gap can lose its sequence and result.
If plain incidents fall short, optional work on neighboring cars can be
omitted. These supplements preserve gap locations and passing-car work
decisions. No proof, answer or score selects a history. The auditor
reconstructs runs, visits, scope, checks, tags and bytes, and checks the
full-exam quotas.
For random shares it allows four binomial standard deviations plus one
car. For uniform draws it checks both sides of the empirical distribution
against the expected CDF with tolerance 2/sqrt(n). Very small trials
cannot meet all quotas. Difficulty and proof thresholds apply from 100.

## Clocks, arrivals and traps

Each shift has a private start. Initial clock observations come 3 to 10
seconds later, before the first sessions. Final sessions close at least
8 seconds before the shift ends. The auditor checks event and receipt
bounds, session coverage, shift length and incident count. All generated
shifts meet the two-hour minimum, including the final one.

Each clock draws a fresh error per second from the integers in [-1,1]
or [-30,30]. All observations at the same instant share that clock's
error. Each signal and its paired cycle row share a receipt within five
seconds of the reading. Session delays are independent draws from 0 to 5
seconds. Scan and main check delays range from 0 to 120 seconds.
Most result delays are 1 to 8 seconds, with a longer random tail and
scheduled late results. Breach check receipts allow time for the repaired
check too. Replay keeps the draws fixed across candidate histories.

Trap locations are drawn before traffic. A short failure read delay lets
a sample before the last jig run and the read share a stamp within the wide error band.
For longer delays the pass count and read straddle an exchange at opposite
synced errors. Clock flips use two transitions 15 seconds apart with
randomized errors constrained to reverse half the pairs. Two close session
starts straddle the start of a pass jig during a clock change. The second
session boundary cuts the run. Late originals use one or two corrections
arriving in reverse chain order with random delays. Evidence follows the
replacement links. The auditor checks that every link keeps both the
station and the scan number. Break reports use randomized bounds and
report delays. Incident receipts follow the failed check record after a
random delay.

Checks draw 10 to 60 seconds and one to three two-second jig runs.
Sorted random offsets distribute spare time around the runs and stops.
Withdrawn passes and intervening failures follow a randomly chosen
departure with room for the check. Prefer a slot after work and before
another car. A shorter check can fit a tight slot. If necessary the last
departure is eligible. Checks can overlap stays while the tool is free.
Half the asset conflicts move the same asset to the other tool at that
station. The rest check another asset on the original tool. Random
numbering chooses among checks whose tool and asset predecessors have
both been numbered.

Stale failure samples split between a time before the nominal pass and
a time between checks with subsequent work. If a group has no passing
work, another eligible stale incident takes the later sample.
Part swaps include exchanges after the pass count sample through the
failure read, including exchanges before the pass read. The larger-count
test uses all those incidents as its denominator. Only two good samples
with a strictly larger failure count qualify for the numerator.
For swaps and reported resets separately, a shuffled third get an
adjustment of 1 to 3 above the uninterrupted counter. The rest move
40 to 80 counts up or down. Half of each population, rounded down,
gets a downward change. The auditor checks the difference against
actual starts between samples, including every jig run.

## Certificates

Only public records enter Evidence. Every clock starts with a wide bound.
A synced row narrows it only beyond the 60-second guard on both sides
of recorded changes and when the latest state is unambiguous. An isolated
later sync can restore precision. For each session, subtract the signal
sequence in seconds from each receipt and intersect the five-second
windows to bound the session origin. Compare the resulting intervals
across sessions. Neither file order nor session names establish order.

Final scan numbers bound occupancy.
A missing departure between arrivals extends the possible visit. A result
proves work only inside both the guaranteed visit and the question.
Closely spaced stopped observations exclude a two-second run. Neither
scope construction nor the traffic distribution is a proof premise.

An earlier matching URI brackets the first sample. Non-reuse, matching
identities and exclusion of possible resets protect the difference.
Equal stamps alone never establish freshness.
The earliest possible last sample must reach the latest possible failure
end minus the two-second minimum jig duration. The read and human times
supply independent upper bounds on that end. A car tightening in the
question must be after the pass jig and before the failure jig. Count distinct runs
using ordered running samples and results, separated by certain stops
or assigned to different cars by complete scans. A zero after the first
count fences off pre-existing runs. Each charged run must exclude the
candidate by its car or a temporal fence. A second bound counts one mandatory jig and visible runs strictly
outside that check within the sample interval. A third adds both
mandatory jigs to runs strictly between the outer check bounds.
For each interval, including the entire span strictly between counts,
also count observed zero-to-one transitions independently. A later
result can replace a running sample and hide the stop before the next
run in the mixed proof. A rise excludes the car if its zero is after
the possible visit in the question, or its one precedes a definite
stop before that visit. Use the stronger bound without adding the two
counts, since they can describe the same starts.

An either certificate edits a complete compliant history and checks
opposite truth and physical validity. Edits include toggling an idle
or unsequenced run, shifting an unscanned departure, moving a pass to
an alternate jig and inserting or moving work inside a signal hole.
Every small file is re-rendered and compared byte for byte. Stream
equality follows from unchanged run intervals or edits wholly inside
one hole without counter changes there. Collected also requires equal
numbers of starts across the hole. Tests compare full renders. A failed
search yields unproven. Collected uses the counted deductions and
requires stronger twin equality. It has no additional release rule.

Each breach batch has one proof type. Shuffle batches before assigning
shift times and identifiers, rejecting two solid blocks when mixing is
possible. Randomize the target visit among passing cars. An order breach
requires proximity to its check, with room for an optional intervening car. Near order checks on the violated side last at most 44 seconds so
the same human times can describe a ten-second replacement check.
Breach reads normally leave at least eight seconds of margin around
checks to separate visible starts. The pass read and count are no
earlier than the end of the preceding check. Otherwise two short
neighbor visits and a long read delay can put a prior jig start
inside the count interval but too close to its boundary to prove.
This timing constraint uses only the schedule. No draw is skipped or
repeated based on a proof. The target counts toward the 2 to 12 cars.
The violation and its masking
interval are constructed separately from the random main gaps. Near
repairs remove the target start and any discontinuity, or transfer
the check to an alternate jig and leave the target run idle. Complete
collected bytes must match. Far reset and swap-back exceed the public
budget with a visible extra start. Far order contradicts the allowed
human times and read ordering. Inconsistent projections have no compliant
history, so all their pairs are unproven. Weaker projections are checked
against a repaired history. Actual truth always uses the violating history.

## Measurements

All 22 tests passed on Python 3.13.17. The swap-back regressions use
`4-swap-back` (shift index 5) and `review-` (index 2). Reset regressions
cover the near case in `5-reset` and the far case in `38-reset`.

The sweep used base seeds 0 through 39 with suffixes `-main` (600
incidents), `-vanish`, `-reset`, `-order` and `-swap-back` (100 each).
At most three processes ran full generation, audit and publication.
The original proof was evaluated alongside the new proof on the same
draws. Before the fixes, 17 of 200 exams across 14 base seeds failed
(nine swap-back and eight reset). The rise proof alone left two reset
failures. After rerunning all seven exams whose timing changed, all
200 passed. The separate `review-` regression is outside these totals.

For seed 20260302 with one generator process, the original 600-incident
repeat took 42.00 seconds including publication. Its 6,717 pairs had
the following coverage.

| Bundle | Unproven pairs | Share |
|---|---:|---:|
| hand | 356 | 5.30% |
| stamped | 321 | 4.78% |
| counted | 352 | 5.24% |
| collected | 352 | 5.24% |

The 200-incident sample spans 17 shifts and 2,270 pairs. Of 1,470 passing
cars, 1,087 received work, 145 had idle runs and 113 worked cars had loss.
There were 60 gaps, including eight with unrecorded work. All 16 intervening
withdrawn or failed checks followed car work. Four of eight stale samples
fell between checks and four of eight asset conflicts used another tool.
Three of ten swaps and three of eight reported resets were within three
counts of uninterrupted operation. Five swaps increased the count.

The 600 run spans 50 shifts with 180 gaps. Of 4,317 passing cars, 3,212
received work, 438 had idle runs and 324 worked cars had loss. Nine of
27 swaps and eight of 24 resets were close. Fourteen swaps increased
the count. Each new trap appeared 12 times.

All 40 vanish incidents were near. Reset, order and swap-back each had
20 near and 20 far. Order split evenly between wrong pass and failure
reads. These figures cover generation and certificates only. They
exclude external answers and SQL scores.
