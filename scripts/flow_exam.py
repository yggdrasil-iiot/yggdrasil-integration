"""The exam of blind3/SPEC.md about what stations did, which one held the line, and which comparisons are refused. Steps as in blind_exam.py.

  python scripts/flow_exam.py freeze --round-in 20
  python scripts/flow_exam.py sit <work folder> [--jobs 4]
  python scripts/flow_exam.py again <work folder> [--jobs 4]      passes when everything comes out as in blind3/exam.json, failed marks included
  python scripts/flow_exam.py check <work folder> --seed S --shifts N [--breached N]      a check with a seed of your own, not an exam
  python scripts/flow_exam.py controls <work folder>      takes one guard of the tool away at a time: the exam must notice each

Every set of records is answered on its own by the tool (lib/flow.py) and by the two SQL baselines of blind3/sql."""

import argparse
import csv
import json
import math
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/lib")]
import blind_exam as before  # noqa: E402
import flow  # noqa: E402
from blind_exam import digest, run  # noqa: E402

HOME = ROOT / "blind3"
before.FROZEN = HOME / "frozen.json"  # the seed is made of this file and of the round that it names
SETS = ("scans", "work", "context")
MAIN, BREACHED = 200, 50
GUARDS = {"numbers": "the numbers of missing rows", "clock": "the errors of the clocks", "meaning": "the versions of the codes",
          "waiting": "the end of a period when a station waits", "line": "changes at other stations"}
HEAD = ("shift", "question", "answer", "from", "to", "after", "before", "codes", "reason")


def files():
    own = [ROOT / "scripts" / n for n in ("flow_exam.py", "blind_exam.py", "lib/flow.py")]
    asked = [p for p in HOME.rglob("*") if p.suffix in (".py", ".sql", ".md") and "__pycache__" not in p.parts]
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(own + asked)}


def asked(job):
    folder, without = job
    return [(folder.name, *a) for a in flow.Shift(folder, without).answers()]


def ask(public, out, jobs, without=()):
    """The answers of the tool for one set of records."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(jobs) as pool, open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(HEAD)
        for part in pool.map(asked, [(s, without) for s in sorted(public.iterdir()) if s.is_dir()]):
            w.writerows(part)


def score(truth, answers, records, plain):
    done = subprocess.run([sys.executable, str(HOME / "plant/score.py"), "--truth", str(truth), "--answers", str(answers), "--bundle", records, "--plain", str(plain)],
                          capture_output=True, text=True, encoding="utf-8")
    if not done.stdout.strip():
        sys.exit(done.stderr)
    return json.loads(done.stdout)


def sit(args, seed, main, breached, beacon=None):
    work = args.work
    if work.exists():
        sys.exit(f"{work} exists")
    run(HOME / "plant/plant.py", "--seed", seed, "--shifts", main, "--breached", breached, "--out", work, "--jobs", args.jobs)
    sets = {"main": work} | ({"breached": work / "breached"} if breached else {})
    for name, root in sets.items():
        for records in SETS:
            ask(root / "public" / records, work / f"answers-{name}/{records}-tool.csv", args.jobs)
            for query in ("best", "plain"):
                run(HOME / "sql/run.py", root / "public" / records, work / f"answers-{name}/{records}-{query}.csv", "--query", HOME / f"sql/{query}.sql", "--jobs", args.jobs)
    committed = {p.relative_to(work).as_posix(): digest(p) for p in sorted(work.glob("answers-*/*.csv"))}
    report = {"seed": seed, "beacon": beacon, "frozen": digest(before.FROZEN) if before.FROZEN.exists() else None, "answers": committed, "truthSha256": {}, "sets": {}}
    for name, root in sets.items():  # from here on the truth is open
        truth = root / "sealed/truth.csv"
        report["truthSha256"][name] = digest(truth)
        report["sets"][name] = {m: score(truth, work / f"answers-{name}/{m}.csv", m.split("-")[0], work / f"answers-{name}/{m.split('-')[0]}-plain.csv")
                                for m in (f"{r}-{q}" for r in SETS for q in ("tool", "best", "plain"))}
    (work / "answers.sha256.json").write_text(json.dumps(committed, indent=1) + "\n", encoding="utf-8", newline="\n")
    (work / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    told, good = report["sets"]["main"], True
    for m, s in told.items():
        print(f"\n{m}")
        for part in ("criteria", "side"):
            print("  " + "  ".join(f"{k} {v['count']}/{v['of']}" for k, v in s[part].items() if v.get("count") is not None))
    print()
    for name, v in told["context-tool"]["validity"].items():
        good &= bool(v["holds"])
        print(f"{'PASS' if v['holds'] else 'FAIL'}  the exam is valid: {name} {v['count']}/{v['of']} {v['limit']}")
    for records in SETS:
        for name, v in told[f"{records}-tool"]["criteria"].items():
            if v["applies"]:
                good &= bool(v["passed"])
                print(f"{'PASS' if v['passed'] else 'FAIL'}  {records}: {name} {v['count']}/{v['of']} {v['limit']}")
    return 0 if good else 1


def controls(args):
    work, base = args.work, None
    run(HOME / "plant/plant.py", "--seed", "controls", "--shifts", 60, "--breached", 0, "--out", work, "--jobs", args.jobs)
    truth, good = work / "sealed/truth.csv", True
    for guard in ("", *GUARDS):
        ask(work / "public/context", work / f"without-{guard or 'nothing'}.csv", args.jobs, (guard,) if guard else ())
        s = score(truth, work / f"without-{guard or 'nothing'}.csv", "context", work / "without-nothing.csv")
        failed = {k for k, v in s["criteria"].items() if v["applies"] and not v["passed"]}
        ok = not failed if not guard else bool(failed)
        good &= ok
        print(f"{'PASS' if ok else 'FAIL'}  without {GUARDS.get(guard, 'nothing')}: " + (", ".join(f"{k} {s['criteria'][k]['count']}/{s['criteria'][k]['of']}" for k in sorted(failed)) or "every mark reached"))
    return 0 if good else 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=("freeze", "sit", "again", "check", "controls"))
    p.add_argument("work", type=Path, nargs="?")
    p.add_argument("--round-in", type=float, default=20)
    p.add_argument("--seed")
    p.add_argument("--shifts", type=int, default=60)
    p.add_argument("--breached", type=int, default=0)
    p.add_argument("--jobs", type=int, default=4)
    args = p.parse_args()
    if args.step == "controls":
        return controls(args)
    if args.step == "check":
        return sit(args, args.seed, args.shifts, args.breached)
    if args.step == "freeze":
        number = math.ceil((time.time() + args.round_in * 60 - before.GENESIS) / before.PERIOD) + 1
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(before.GENESIS + (number - 1) * before.PERIOD))
        frozen = {"beacon": {"chain": before.CHAIN, "round": number, "at": at}, "shifts": MAIN, "breached": BREACHED, "files": files()}
        before.FROZEN.write_text(json.dumps(frozen, indent=2) + "\n", encoding="utf-8", newline="\n")
        return print(f"frozen {len(frozen['files'])} files; the seed comes from round {number}, due {at}")
    if args.step == "again":
        told = json.loads((HOME / "exam.json").read_text(encoding="utf-8"))
        sit(args, told["seed"], MAIN, BREACHED, told["beacon"])
        came = json.loads((args.work / "report.json").read_text(encoding="utf-8"))
        differ = [what for what in ("truthSha256", "answers", "sets") if came[what] != told[what]]
        print(f"{'FAIL' if differ else 'PASS'}  the same questions, answers and score as published" + (": not the " + ", ".join(differ) if differ else ""))
        return 1 if differ else 0
    frozen = json.loads(before.FROZEN.read_text(encoding="utf-8"))
    if files() != frozen["files"]:
        sys.exit("the files are not the frozen ones: " + ", ".join(k for k in set(files()) | set(frozen["files"]) if files().get(k) != frozen["files"].get(k)))
    seed, beacon = before.seed_of(frozen)
    return sit(args, seed, MAIN, BREACHED, beacon)


if __name__ == "__main__":
    sys.exit(main())
