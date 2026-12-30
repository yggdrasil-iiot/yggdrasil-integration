# Examiner notes

Hand out `SPEC.md` and the `public` folders only. Keep this folder and
`sealed` private. Standard library, Python 3.11 or later.

    python plant.py --seed S --shifts 200 --breached 50 --out DIR --jobs 4
    python score.py --truth DIR/sealed/truth.csv --answers A.csv --bundle context [--plain P.csv]
    python -m unittest test_plant

| File | Role |
|---|---|
| `physics.py` | The line, the rerun of the day, the truth of windows and shifts |
| `plan.py` | What happens in a shift and where the comparisons sit |
| `records.py` | Clocks, rows, lost rows, files |
| `possible.py` | Proofs from the public files, and twin worlds |
| `plant.py` | Questions, sealed files, command line |
| `score.py` | Section 6 as JSON |

## How it works

* The line runs in production time: real time without the planned stops.
  Work and move times hang on (seed, shift, car, station). A rerun changes
  the speed of one station in one window and nothing else.
* A deck, shuffled by the seed, gives each shift a kind and two wished sets
  of reasons. A shift is planned again until both comparisons hold what was
  wished and stay clear of the limits of section 2. Whether a bottleneck
  moved is never a ground to plan again.
* `either` always rests on a world that was run and checked against every
  row of the bundle. A single answer rests on bounds that use the public
  files only. The tests also look for twins of settled moments and must
  find none. In `scans` and `work` the bounds allow for unseen planned stops.
* One shift in ten belongs to a pair: same arrivals and departures, slow
  work in one, failures in the other. Dates, ids and lost rows differ.
* Besides `truth.csv`, `sealed` holds `windows.csv` (all 16 windows, why one
  was left out, the truth with 5 and 30 minutes, gains in car-seconds) and
  `shifts.csv` (kind, pair key, planning attempts).

## Readings of the specification

1. A seat in a buffer is free when its car starts to move on.
2. "Time the car saved itself" is measured from its true arrival at the
   station, with and without the higher speed.
3. "All windows" in the rule for `stayed` means all windows asked,
   `shared` and `none` included. A `none` window ends a run.
4. With no `applied` row and any number missing, `not-applied` counts as
   not verifiable, even where the settings would tell.
5. Work, state and change numbers start at 1 in each shift. The first row
   of each of them is never lost.
6. A row belongs to a loose clock when its own stamp lies in the loose time.
7. Changes in a cut connection take no number. The `bad` row and the next
   `good` row do. The code of a `bad` row is empty.
8. For a comparison `truth` is `comparable` or `refused`, never `unverifiable`.

## Practice set

`--seed practice-1 --shifts 60 --breached 10`, in `work/blind3-practice`.

| Moments (1,200) | empty | working | waiting-out | down |
|---|---:|---:|---:|---:|
| True answer | 255 | 347 | 272 | 326 |
| Settled by `scans` | 232 | 0 | 0 | 0 |
| Settled by `work` | 254 | 0 | 256 | 0 |
| Settled by `context` | 254 | 293 | 256 | 265 |
| Unproven in `scans`, `work`, `context` | 0, 0, 0 | 0, 0, 4 | 0, 0, 0 | 0, 0, 0 |

The rest is `either`. Difficulty tags of moments, which may overlap: plain
794, lost-state 119, loose-mes 86, by-hand 86, loose-plc 60, lost-work 56,
lost-scan 43, bad-quality 24, pair 15.

| Windows (859) | S1 | S2 | S3 | S4 | S5 | shared | none |
|---|---:|---:|---:|---:|---:|---:|---:|
| True answer | 112 | 135 | 168 | 183 | 194 | 40 | 27 |

Left out of 960: 95 for a planned stop, 6 because the two speeds disagree.
A failure longer than a minute touches 176 windows and thin orders touch 50.
With 5 minutes instead of 15 the truth changes in 31 windows (3.6%), with
30 minutes in 17 (2.0%). A window whose two speeds disagree at the other
length counts as changed (12 and 6 of them).

| Kind of shift | Shifts | moved | stayed | left out |
|---|---:|---:|---:|---:|
| slower station | 17 | 16 | 1 | 0 |
| faster station | 7 | 7 | 0 | 0 |
| model mix | 7 | 7 | 0 | 0 |
| plain, blocked | 14 | 0 | 14 | 0 |
| short failure, swing | 6 | 0 | 6 | 0 |
| thin orders | 6 | 0 | 4 | 2 |
| equal stations | 3 | 0 | 1 | 2 |

| Comparisons (120) | comparable | refused |
|---|---:|---:|
| All codes settled by `context` | 39 | 37 |
| Some code not settled | 21 | 23 |

Reasons: not-applied 10, calendar 9, gaps 9, meaning 9, overlap 9, short 8,
untracked 8, down 7, mix 7. Sixteen of the 60 refused ones have two.
All ten comparisons with an untraced adjustment look clean in `context`.

A practice set of 60 cannot meet the counts of section 6 (100 clear
comparisons, 60 moved, 60 stayed). The tests check them on 200 shifts with
seed `test-1`: 130 clear comparisons, 93 moved, 87 stayed, 0.4% unproven in
`context`, and the station with the longest mean stay is wrong in 56% of
the windows that have one station.
