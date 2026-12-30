"""Would the exam of blind2/ notice a tool that is less careful? Takes one guard of lib/lostwork.py away at a time and scores the rest of it.

  python scripts/lost_controls.py <work folder>      passes when the whole tool makes no mistake and every lesser one does"""

import collections
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import lost_exam as exam
from inquiry import ANYONE
from lostwork import Shift


class WrittenTimesAreExact(Shift):
    def span(self, clock, at, received=None):
        return (at, at) if clock == "qms" else super().span(clock, at, received)


class EveryTighteningIsNumbered(Shift):
    def read_works(self, tool, table):
        return [w for w in super().read_works(tool, table) if w.number is not None]


class PointersNeedNoTime(Shift):
    def span(self, clock, at, received=None):
        a, b = super().span(clock, at, received)
        return (a - 3_600_000, b + 3_600_000) if clock == "qms" and self.pointers else (a, b)


class NoVisitGoesUnseen(Shift):
    def who(self, tool, spans):
        return super().who(tool, spans) - {ANYONE}

    def elsewhere(self, unit, tool, gaps):
        return True


GUARDS = {"nothing": Shift, "the half minute of a written time": WrittenTimesAreExact, "tightenings without a number": EveryTighteningIsNumbered,
          "the time as a check on the pointer": PointersNeedNoTime, "visits without a scan": NoVisitGoesUnseen}


def asked(job):
    guard, folder = job
    shift = GUARDS[guard](folder)
    return [((folder.name, i, u), a) for i in shift.incidents for u, (a, _) in shift.answers(i).items()]


def main():
    work, wrong = Path(sys.argv[1]), collections.Counter()
    for name, count, more in (("main", 100, []), ("pointer", 20, ["--breach", "pointer"])):
        exam.run(exam.HOME / "plant/plant.py", "--seed", f"controls-{name}", "--incidents", count, "--out", work / name, *more)
        truth = exam.table(work / name / "sealed/truth.csv")
        jobs = [(g, r, f) for g in GUARDS for r in exam.SETS for f in sorted((work / name / "public" / r).iterdir())]
        with ProcessPoolExecutor(4) as pool:
            for (guard, records, _), told in zip(jobs, pool.map(asked, [(g, f) for g, _, f in jobs])):
                for key, said in told:
                    t = truth[key]
                    if t["difficulty"] != "near":  # a pointer that is off by one fools every tool
                        wrong[guard] += said == "not-affected" and t["truth"] == "affected" or said != "unknown" and t[f"possible_{records}"] == "either"
    good = [not wrong[g] if g == "nothing" else wrong[g] > 0 for g in GUARDS]
    for g, ok in zip(GUARDS, good):
        print(f"{'PASS' if ok else 'FAIL'}  without {g}: {wrong[g]} mistakes")
    return 0 if all(good) else 1


if __name__ == "__main__":
    sys.exit(main())
