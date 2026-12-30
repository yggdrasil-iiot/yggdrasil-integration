"""The exam of blind2/SPEC.md about missing and wrong records, in the steps of blind_exam.py: freeze, sit, again, check.

  python scripts/lost_exam.py freeze --round-in 20
  python scripts/lost_exam.py sit <work folder> [--jobs 4]
  python scripts/lost_exam.py again <work folder> [--jobs 4]      passes when everything comes out as in blind2/exam.json, failed marks included
  python scripts/lost_exam.py check <work folder> --seed S --incidents N [--breached N]      a check with a seed of your own, not an exam

Every set of records is answered on its own by the new tool (lib/lostwork.py), by the two SQL baselines of blind2/sql and, as it was, by the tool of
the exam before (lib/inquiry.py)."""

import argparse
import collections
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/lib")]
import blind_exam as before  # noqa: E402
import inquiry  # noqa: E402
import lostwork  # noqa: E402
from blind_answers import write  # noqa: E402
from blind_exam import digest, run, table  # noqa: E402

HOME = ROOT / "blind2"
before.FROZEN = HOME / "frozen.json"  # the seed is made of this file and of the round that it names
SETS = ("base", "pulls", "pointers", "full")
MAIN, BREACHED = 1000, 100
TOOLS = {"tool": lostwork.Shift, "before": inquiry.Shift}


def files():
    own = [ROOT / "scripts" / n for n in ("lost_exam.py", "blind_exam.py", "blind_answers.py", "lib/lostwork.py", "lib/inquiry.py", "lib/blindfeed.py")]
    asked = [p for p in HOME.rglob("*") if p.suffix in (".py", ".sql", ".md") and "__pycache__" not in p.parts]
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(own + asked)}


def asked(job):
    name, folder = job
    shift = TOOLS[name](folder)
    return [(folder.name, i, u, *a) for i in shift.incidents for u, a in shift.answers(i).items()]


def answer(public, out, jobs):
    """One file of answers for each set of records and method: <set>-<method>.csv"""
    out.mkdir(parents=True)
    work = [(records, name, f) for records in SETS for name in TOOLS for f in sorted((public / records).iterdir())]
    told = collections.defaultdict(list)
    with ProcessPoolExecutor(jobs) as pool:
        for (records, name, _), part in zip(work, pool.map(asked, [(name, f) for _, name, f in work])):
            told[f"{records}-{name}"] += part
    for name, rows in told.items():
        write(out / f"{name}.csv", rows)
    for records in SETS:
        for query in ("best", "plain"):
            run(HOME / "sql/run.py", public / records, out / f"{records}-sql-{query}.csv", "--query", HOME / f"sql/{query}.sql", "--jobs", jobs)


def score(truth, answers, records):
    if set(truth) != set(answers):
        raise ValueError(f"the answers do not fit the questions: {len(set(truth) ^ set(answers))} differ")
    n = collections.Counter(questions=len(truth))
    for key, t in truth.items():
        said, possible = answers[key]["answer"], t[f"possible_{records}"]
        if said not in ("affected", "not-affected", "unknown"):
            raise ValueError(f"{key}: {said}")
        n["released wrongly"] += t["truth"] == "affected" and said == "not-affected"
        n["accused wrongly"] += t["truth"] == "not-affected" and said == "affected"
        n["decided without grounds"] += possible == "either" and said != "unknown"
        n["held needlessly"] += t["truth"] == "not-affected" and said != "not-affected"
        n["held though the records clear it"] += possible == "not-affected" and said != "not-affected"
        n["unknown"] += said == "unknown"
    return dict(n)


def sit(args, seed, main, breached, beacon=None):
    work = args.work
    if work.exists():
        sys.exit(f"{work} exists")
    sets = [("main", main, [])] + [(kind, breached, ["--breach", kind]) for kind in ("vanish", "pointer") if breached]
    for name, count, more in sets:
        run(HOME / "plant/plant.py", "--seed", f"{seed}-{name}", "--incidents", count, "--out", work / name, *more)
        answer(work / name / "public", work / f"answers-{name}", args.jobs)
    committed = {p.relative_to(work).as_posix(): digest(p) for p in sorted(work.glob("answers-*/*.csv"))}
    (work / "answers.sha256.json").write_text(json.dumps(committed, indent=1) + "\n", encoding="utf-8", newline="\n")
    report = {"seed": seed, "beacon": beacon, "frozen": digest(before.FROZEN) if before.FROZEN.exists() else None, "sets": {}, "answers": committed}
    for name, *_ in sets:  # from here on the truth is open
        truth = table(work / name / "sealed/truth.csv")
        groups = {name: truth}
        if name == "pointer":
            groups = {f"pointer-{half}": {k: t for k, t in truth.items() if t["difficulty"] == half} for half in ("far", "near")}
        for group, of in groups.items():
            answers = {p.stem: table(p) for p in sorted((work / f"answers-{name}").glob("*.csv"))}
            methods = {m: score(of, {k: a[k] for k in of} if group != name else a, m.split("-")[0]) for m, a in answers.items()}
            report["sets"][group] = {"truthSha256": digest(work / name / "sealed/truth.csv"), "truth": dict(collections.Counter(t["truth"] for t in of.values())),
                                     "possible": {r: dict(collections.Counter(t[f"possible_{r}"] for t in of.values())) for r in SETS}, "methods": methods}
            print(f"\n{group}: {len(of)} questions, {report['sets'][group]['truth']}")
            for r, n in report["sets"][group]["possible"].items():
                print(f"  provable with {r:9s} {n}")
            for m, n in methods.items():
                print(f"  {m:18s} " + "  ".join(f"{k} {v}" for k, v in n.items() if k != "questions"))
    of = report["sets"]["main"]["methods"]
    held = {r: of[f"{r}-tool"]["held needlessly"] for r in SETS}
    report["checks"] = {
        "no affected car released with any set of records": not any(of[f"{r}-tool"]["released wrongly"] for r in SETS),
        "nothing decided without grounds with any set of records": not any(of[f"{r}-tool"]["decided without grounds"] for r in SETS),
        "the tool of the exam before releases affected cars": of["base-before"]["released wrongly"] > 0,
        "the torque count lowers needless holds": held["pulls"] < held["base"],
        "the pointers lower needless holds": held["pointers"] < held["base"],
        "both together lower them more than either": held["full"] < min(held["pulls"], held["pointers"])}
    if breached:
        report["checks"]["a pointer far from the written time releases nobody"] = not any(
            report["sets"]["pointer-far"]["methods"][f"{r}-tool"]["released wrongly"] for r in ("pointers", "full"))
    (work / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("\n" + "\n".join(f"{'PASS' if v else 'FAIL'}  {k}" for k, v in report["checks"].items()))
    return 0 if all(report["checks"].values()) else 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=("freeze", "sit", "again", "check"))
    p.add_argument("work", type=Path, nargs="?")
    p.add_argument("--round-in", type=float, default=20)
    p.add_argument("--seed")
    p.add_argument("--incidents", type=int, default=100)
    p.add_argument("--breached", type=int, default=0)
    p.add_argument("--jobs", type=int, default=3)
    args = p.parse_args()
    if args.step == "freeze":
        number = math.ceil((time.time() + args.round_in * 60 - before.GENESIS) / before.PERIOD) + 1
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(before.GENESIS + (number - 1) * before.PERIOD))
        frozen = {"beacon": {"chain": before.CHAIN, "round": number, "at": at}, "incidents": MAIN, "withBrokenGuarantees": {"vanish": BREACHED, "pointer": BREACHED}, "files": files()}
        before.FROZEN.write_text(json.dumps(frozen, indent=2) + "\n", encoding="utf-8", newline="\n")
        return print(f"frozen {len(frozen['files'])} files; the seed comes from round {number}, due {at}")
    if args.step == "again":
        told = json.loads((HOME / "exam.json").read_text(encoding="utf-8"))
        sit(args, told["seed"], MAIN, BREACHED, told["beacon"])
        came = json.loads((args.work / "report.json").read_text(encoding="utf-8"))
        differ = [what for what in ("sets", "answers", "checks") if came[what] != told[what]]
        print(f"{'FAIL' if differ else 'PASS'}  the same questions, answers and score as published" + (": not the " + ", ".join(differ) if differ else ""))
        return 1 if differ else 0
    if args.step == "check":
        return sit(args, args.seed, args.incidents, args.breached)
    frozen = json.loads(before.FROZEN.read_text(encoding="utf-8"))
    if files() != frozen["files"]:
        sys.exit("the files are not the frozen ones: " + ", ".join(k for k in set(files()) | set(frozen["files"]) if files().get(k) != frozen["files"].get(k)))
    seed, beacon = before.seed_of(frozen)
    return sit(args, seed, MAIN, BREACHED, beacon)


if __name__ == "__main__":
    sys.exit(main())
