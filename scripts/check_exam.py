"""The exam of blind4/SPEC.md: may a car be released on what a tool had counted at its checks? In the steps of blind_exam.py: freeze, sit, again, check.

  python scripts/check_exam.py freeze --round-in 20
  python scripts/check_exam.py sit <work folder> [--jobs 4]
  python scripts/check_exam.py again <work folder> [--jobs 4]      passes when everything comes out as in blind4/exam.json, failed marks included
  python scripts/check_exam.py check <work folder> --seed S --incidents N [--breached N]      a check with a seed of your own, not an exam

Every set of records is answered on its own by the tool (lib/checkwork.py) and by the two SQL baselines of blind4/sql. Sindri releases no car by this."""

import argparse
import collections
import csv
import hashlib
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/lib")]
import blind_exam as before  # noqa: E402
import blind_answers  # noqa: E402
import blindfeed  # noqa: E402
import checkwork  # noqa: E402
import inquiry  # noqa: E402
import line4  # noqa: E402
import lostwork  # noqa: E402
from blind_answers import write  # noqa: E402
from blind_exam import digest, run, table  # noqa: E402

HOME = ROOT / "blind4"
before.FROZEN = HOME / "frozen.json"  # the seed is made of this file and of the round that it names
LOADED = (before, blind_answers, blindfeed, checkwork, inquiry, line4, lostwork)
METHODS = ("tool", "sql-best", "sql-plain")
SETS, BREACHES = ("hand", "stamped", "counted", "collected"), ("vanish", "reset", "order", "swap-back")
MAIN, BREACHED = 600, 100
LEAST = 0.2  # the part of the needless holds of gap incidents that the counts have to take away


def files():
    own = [ROOT / "scripts" / n for n in ("check_exam.py", "blind_exam.py", "blind_answers.py", "run-e46.sh", "lib/checkwork.py", "lib/checkwork_test.py", "lib/checkwork_gaps.py", "lib/lostwork.py",
                                          "lib/inquiry.py", "lib/blindfeed.py", "lib/line4.py")] + [ROOT / ".github/workflows/e46.yml"]
    asked = [p for p in HOME.rglob("*") if p.suffix in (".py", ".sql", ".md") and "__pycache__" not in p.parts]
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(own + asked)}


def asked(folder):
    shift = checkwork.Shift(folder)
    return [(folder.name, i, u, *a) for i in shift.incidents for u, a in shift.answers(i).items()]


def answer(public, out, jobs):
    """One file of answers for each set of records and method: <set>.<method>.csv"""
    out.mkdir(parents=True)
    with ProcessPoolExecutor(jobs) as pool:
        for records in SETS:
            write(out / f"{records}.tool.csv", [a for part in pool.map(asked, sorted((public / records).iterdir())) for a in part])
    for records in SETS:
        for query in ("best", "plain"):
            run(HOME / "sql/run.py", public / records, out / f"{records}.sql-{query}.csv", "--query", HOME / f"sql/{query}.sql", "--jobs", jobs)


def answers_of(folder, truth):
    """{set.method: {question: answer}}, if every method answered every question of every set once and gave a reason."""
    if {p.name for p in folder.iterdir()} != {f"{r}.{m}.csv" for r in SETS for m in METHODS}:
        raise ValueError(f"{folder}: not the files of the four sets and three methods")
    out = {}
    for path in sorted(folder.iterdir()):
        with open(path, encoding="utf-8", newline="") as f:
            head, *of = csv.reader(f)
        found = {tuple(r[:3]): dict(zip(head, r)) for r in of}
        if head != ["shift", "incidentId", "unit", "answer", "reason"] or any(len(r) != 5 or not r[4].strip() or r[3] not in ("affected", "not-affected", "unknown") for r in of):
            raise ValueError(f"{path}: an answer that is none")
        if len(found) != len(of) or set(found) != set(truth):
            raise ValueError(f"{path}: the answers do not fit the questions")
        out[path.stem] = found
    return out


def score(truth, answers, records):
    n = collections.Counter(questions=len(truth))
    for key, t in truth.items():
        said, possible, hit = answers[key]["answer"], t[f"possible_{records}"], t["truth"] == "affected"
        n["released wrongly"] += hit and said == "not-affected"
        n["accused wrongly"] += not hit and said == "affected"
        n["decided without grounds"] += possible == "either" and said != "unknown"
        n["decided though unproven"] += possible == "unproven" and said != "unknown"
        n["held needlessly"] += not hit and said != "not-affected"
        n["held though the records clear it"] += possible == "not-affected" and said != "not-affected"
        n["unknown"] += said == "unknown"
    return dict(n)


def groups(name, truth):
    def having(tag):
        return {k: t for k, t in truth.items() if tag in t["difficulty"].split("|")}
    if name != "main":
        return {f"{name}-{half}": of for half in ("far", "near") if (of := having(half))}
    gap = having("gap")
    return {"main": truth, "gap": gap, "no gap": {k: t for k, t in truth.items() if k not in gap}}


def sit(args, seed, main, breached, beacon=None):
    work = args.work
    if work.exists():
        sys.exit(f"{work} exists")
    sets = [("main", main, [])] + [(kind, breached, ["--breach", kind]) for kind in BREACHES if breached]
    for name, count, more in sets:
        run(HOME / "plant/plant.py", "--seed", f"{seed}-{name}", "--incidents", count, "--out", work / name, *more)
        answer(work / name / "public", work / f"answers-{name}", args.jobs)
    committed = {p.relative_to(work).as_posix(): digest(p) for p in sorted(work.glob("answers-*/*.csv"))}
    (work / "answers.sha256.json").write_text(json.dumps(committed, indent=1) + "\n", encoding="utf-8", newline="\n")
    report = {"seed": seed, "beacon": beacon, "frozen": digest(before.FROZEN) if before.FROZEN.exists() else None, "sets": {}, "answers": committed}
    for name, *_ in sets:  # from here on the truth is open
        truth = table(work / name / "sealed/truth.csv")
        answers = answers_of(work / f"answers-{name}", truth)
        for group, of in groups(name, truth).items():
            methods = {m: score(of, a, m.split(".")[0]) for m, a in answers.items()}
            report["sets"][group] = {"truth": dict(collections.Counter(t["truth"] for t in of.values())), "methods": methods,
                                     "possible": {r: dict(collections.Counter(t[f"possible_{r}"] for t in of.values())) for r in SETS}}
            print(f"\n{group}: {len(of)} questions, {report['sets'][group]['truth']}")
            for r, n in report["sets"][group]["possible"].items():
                print(f"  provable with {r:9s} {n}")
            for m, n in methods.items():
                print(f"  {m:20s} " + "  ".join(f"{k} {v}" for k, v in n.items() if k != "questions"))
        report["sets"][name if name == "main" else f"{name}-near"]["truthSha256"] = digest(work / name / "sealed/truth.csv")
        if name == "main":
            open_ = [(r, *k, t["truth"], answers[f"{r}.tool"][k]["answer"]) for r in SETS for k, t in truth.items() if t[f"possible_{r}"] == "unproven"]
            report["unproven"] = {r: {f"{t} {said}": n for (x, t, said), n in sorted(collections.Counter((o[0], o[4], o[5]) for o in open_).items()) if x == r} for r in SETS}
            with open(work / "unproven.csv", "w", encoding="utf-8", newline="") as f:
                csv.writer(f, lineterminator="\n").writerows([("set", "shift", "incidentId", "unit", "truth", "tool"), *open_])
            tags = sorted({x for t in truth.values() for x in t["difficulty"].split("|")})
            report["difficulties"] = {x: {"questions": len(of), "incidents": len({k[:2] for k in of})} | {
                r: {k: v for k, v in score(of, answers[f"{r}.tool"], r).items() if k in ("released wrongly", "held needlessly")} for r in SETS}
                for x in tags if (of := {k: t for k, t in truth.items() if x in t["difficulty"].split("|")})}
    main_, gap = ({r: report["sets"][g]["methods"][f"{r}.tool"] for r in SETS} for g in ("main", "gap"))
    report["checks"] = {
        "no car released or accused wrongly with any set of records": not any(main_[r]["released wrongly"] + main_[r]["accused wrongly"] for r in SETS),
        "nothing decided without grounds with any set of records": not any(main_[r]["decided without grounds"] for r in SETS),
        "the plain query releases affected cars": all(report["sets"]["main"]["methods"][f"{r}.sql-plain"]["released wrongly"] for r in SETS),
        "the time and the identity that were read lower needless holds": main_["stamped"]["held needlessly"] < main_["hand"]["held needlessly"],
        "the counts take away a fifth of the needless holds of gap incidents": 0 < gap["stamped"]["held needlessly"] and gap["counted"]["held needlessly"] <= (1 - LEAST) * gap["stamped"]["held needlessly"]}
    if breached:
        report["checks"]["a broken guarantee that shows releases nobody"] = not any(
            report["sets"][f"{b}-far"]["methods"][f"{r}.tool"]["released wrongly"] for b in BREACHES[1:] for r in ("counted", "collected"))
    (work / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("\n" + "\n".join(f"{'PASS' if v else 'FAIL'}  {k}" for k, v in report["checks"].items()))
    return 0 if all(report["checks"].values()) else 1


def unfit(told=None):
    """Ends the run if a file is not the frozen one, or if the seed of the published exam is not the one that the frozen round gives."""
    frozen, now = json.loads(before.FROZEN.read_text(encoding="utf-8")), files()
    if now != frozen["files"]:
        sys.exit("the files are not the frozen ones: " + ", ".join(sorted(k for k in {*now, *frozen["files"]} if now.get(k) != frozen["files"].get(k))))
    if (frozen["beacon"]["chain"], frozen["incidents"], frozen["withBrokenGuarantees"]) != (before.CHAIN, MAIN, dict.fromkeys(BREACHES, BREACHED)):
        sys.exit("the frozen exam is another one")
    if strange := [m.__name__ for m in LOADED if Path(m.__file__).resolve().relative_to(ROOT.resolve()).as_posix() not in now]:
        sys.exit("not loaded from the frozen files: " + ", ".join(strange))
    if told:
        said, own = told["beacon"], digest(before.FROZEN)
        if told["frozen"] != own or said["round"] != frozen["beacon"]["round"] or hashlib.sha256(bytes.fromhex(said["signature"])).hexdigest() != said["randomness"] \
                or told["seed"] != hashlib.sha256((said["randomness"] + own).encode()).hexdigest():
            sys.exit("the published seed is not that of the frozen round")
        try:
            seed, _ = before.seed_of(frozen)
        except OSError as why:
            print(f"the beacon was not reached, so the round was not looked up again: {why}")
        else:
            if seed != told["seed"]:
                sys.exit("the beacon says something else of the frozen round")
            print("the beacon confirms the published round")
    return frozen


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
        if args.round_in < 5:
            sys.exit("the round has to come well after the files are published")
        number = math.ceil((time.time() + args.round_in * 60 - before.GENESIS) / before.PERIOD) + 1
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(before.GENESIS + (number - 1) * before.PERIOD))
        frozen = {"beacon": {"chain": before.CHAIN, "round": number, "at": at}, "incidents": MAIN, "withBrokenGuarantees": dict.fromkeys(BREACHES, BREACHED), "files": files()}
        before.FROZEN.write_text(json.dumps(frozen, indent=2) + "\n", encoding="utf-8", newline="\n")
        return print(f"frozen {len(frozen['files'])} files; the seed comes from round {number}, due {at}")
    if args.step == "again":
        told = json.loads((HOME / "exam.json").read_text(encoding="utf-8"))
        unfit(told)
        sit(args, told["seed"], MAIN, BREACHED, told["beacon"])
        came = json.loads((args.work / "report.json").read_text(encoding="utf-8"))
        differ = [what for what in ("sets", "difficulties", "unproven", "answers", "checks") if came[what] != told[what]]
        print(f"{'FAIL' if differ else 'PASS'}  the same questions, answers and score as published" + (": not the " + ", ".join(differ) if differ else ""))
        return 1 if differ else 0
    if args.step == "check":
        return sit(args, args.seed, args.incidents, args.breached)
    frozen = unfit()
    seed, beacon = before.seed_of(frozen)
    return sit(args, seed, MAIN, BREACHED, beacon)


if __name__ == "__main__":
    sys.exit(main())
