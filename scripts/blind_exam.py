"""The hidden-truth exam of blind/SPEC.md, in steps that leave no room for tuning on its answers.

  python scripts/blind_exam.py freeze --round-in 20            writes blind/frozen.json: the digest of every file that asks, answers or scores, and a
                                                               round of the public random beacon drand that lies that many minutes ahead
  python scripts/blind_exam.py sit <work folder> [options]     refuses unless the files are still the frozen ones; takes the randomness of that round,
                                                               makes the seed of it, writes the shifts, answers them, writes the digests of the answers,
                                                               and only then opens the truth
  python scripts/blind_exam.py again <work folder> [options]   sits the published exam once more from its seed: everything must come out as in blind/exam.json,
                                                               the checks that the exam failed included
  python scripts/blind_exam.py check <work folder> --seed S --incidents N [options]    the same with a seed of your own: a check, not an exam

Options: --forseti, --registry as in blind_answers.py, --jobs."""

import argparse
import collections
import csv
import hashlib
import json
import math
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent.parent
CHAIN, GENESIS, PERIOD = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971", 1692803367, 3  # drand quicknet
FROZEN = ROOT / "blind/frozen.json"
MAIN, BROKEN = 1000, 100


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def files():
    own = [ROOT / "scripts" / n for n in ("blind_exam.py", "blind_answers.py", "lib/inquiry.py", "lib/blindfeed.py", "lib/line4.py")]
    asked = [p for p in (ROOT / "blind").rglob("*") if p.suffix in (".py", ".sql", ".md") and "__pycache__" not in p.parts]
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(own + asked)}


def freeze(args):
    number = math.ceil((time.time() + args.round_in * 60 - GENESIS) / PERIOD) + 1
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(GENESIS + (number - 1) * PERIOD))
    FROZEN.write_text(json.dumps({"beacon": {"chain": CHAIN, "round": number, "at": at}, "incidents": MAIN, "withBrokenGuarantees": BROKEN, "files": files()}, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"frozen {len(files())} files; the seed comes from round {number}, due {at}")


def seed_of(frozen):
    number = frozen["beacon"]["round"]
    if time.time() < GENESIS + (number - 1) * PERIOD:
        sys.exit("the round has not come yet")
    with urllib.request.urlopen(f"https://api.drand.sh/{CHAIN}/public/{number}", timeout=30) as r:
        said = json.load(r)
    if said["round"] != number or hashlib.sha256(bytes.fromhex(said["signature"])).hexdigest() != said["randomness"]:
        sys.exit("the beacon's answer does not fit the round")
    return hashlib.sha256((said["randomness"] + digest(FROZEN)).encode()).hexdigest(), said


def run(*argv):
    subprocess.run([sys.executable, *map(str, argv)], check=True)


def answer(public, out, args, controls):
    """One file of answers per method."""
    extra = ["--forseti", args.forseti, "--registry", args.registry,] if args.forseti else []
    run(ROOT / "scripts/blind_answers.py", public, out, "--jobs", args.jobs, *extra, *(["--controls"] if controls else []))
    for query in ("best", "assume", "plain"):
        run(ROOT / "blind/sql/run.py", public, out / f"sql-{query}.csv", "--query", ROOT / f"blind/sql/{query}.sql")
    with open(out / "hold-all.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(("shift", "incidentId", "unit", "answer", "reason"))
        for shift in sorted(public.iterdir()):
            with open(shift / "scope.csv", encoding="utf-8", newline="") as s:
                w.writerows((shift.name, r["incidentId"], r["unit"], "unknown", "every car near the incident is held") for r in csv.DictReader(s))


def table(path):
    with open(path, encoding="utf-8", newline="") as f:
        return {(r["shift"], r["incidentId"], r["unit"]): r for r in csv.DictReader(f)}


def score(truth, answers, partial=False):
    if set(truth) != set(answers) and not (partial and set(answers) <= set(truth)):
        raise ValueError(f"the answers do not fit the questions: {len(set(truth) ^ set(answers))} differ")
    n = collections.Counter(questions=len(answers))
    for key, a in answers.items():
        t, said = truth[key], a["answer"]
        if said not in ("affected", "not-affected", "unknown"):
            raise ValueError(f"{key}: {said}")
        n["released wrongly"] += t["truth"] == "affected" and said == "not-affected"
        n["accused wrongly"] += t["truth"] == "not-affected" and said == "affected"
        n["decided without grounds"] += t["possible"] == "either" and said != "unknown"
        n["held needlessly"] += t["truth"] == "not-affected" and said != "not-affected"
        n["held though the records clear it"] += t["possible"] == "not-affected" and said != "not-affected"
        n["unknown"] += said == "unknown"
    return dict(n)


def sit(args, seed, main, broken, beacon=None):
    work = args.work
    if work.exists():
        sys.exit(f"{work} exists")
    report = {"seed": seed, "beacon": beacon, "frozen": digest(FROZEN) if FROZEN.exists() else None, "sets": {}}
    sets = [("main", main, [])] + ([("broken", broken, ["--violations"])] if broken else [])
    for name, count, more in sets:
        run(ROOT / "blind/plant/plant.py", "--seed", f"{seed}-{name}", "--incidents", count, "--out", work / name, *more)
        answer(work / name / "public", work / f"answers-{name}", args, name == "main")
    committed = {p.relative_to(work).as_posix(): digest(p) for p in sorted(work.glob("answers-*/*.csv"))}
    (work / "answers.sha256.json").write_text(json.dumps(committed, indent=1) + "\n", encoding="utf-8", newline="\n")
    for name, *_ in sets:  # from here on the truth is open
        truth = table(work / name / "sealed/truth.csv")
        methods = {p.stem: score(truth, table(p), partial=p.stem == "forseti") for p in sorted((work / f"answers-{name}").glob("*.csv"))}
        report["sets"][name] = {"truthSha256": digest(work / name / "sealed/truth.csv"), "possible": dict(collections.Counter(r["possible"] for r in truth.values())),
                                "truth": dict(collections.Counter(r["truth"] for r in truth.values())), "methods": methods}
        print(f"\n{name}: {len(truth)} questions, {report['sets'][name]['truth']}, provable {report['sets'][name]['possible']}")
        for m, n in methods.items():
            print(f"  {m:22s} " + "  ".join(f"{k} {v}" for k, v in n.items()))
    report["answers"] = committed
    product = "product" if args.forseti else "inquiry"
    methods = report["sets"]["main"]["methods"]
    of, without = methods[product], methods["inquiry"]
    sql = min((n for m, n in methods.items() if m.startswith("sql-") and not n["released wrongly"] + n["decided without grounds"]), key=lambda n: n["held needlessly"], default=None)
    harm = lambda n: n["released wrongly"] + n["accused wrongly"] + n["decided without grounds"] + n["held needlessly"]
    report["checks"] = {"no affected car released": of["released wrongly"] == 0, "nothing decided without grounds": of["decided without grounds"] == 0,
                        "fewer cars held needlessly than with the best SQL that makes no such mistake": sql is None or of["held needlessly"] < sql["held needlessly"],
                        "worse without the ledger": harm(methods["without-ledger"]) > harm(without), "worse without the signals": harm(methods["without-signals"]) > harm(without)}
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
    p.add_argument("--broken", type=int, default=0)
    p.add_argument("--forseti", type=Path)
    p.add_argument("--registry", type=Path)
    p.add_argument("--jobs", type=int, default=3)
    args = p.parse_args()
    if args.step == "freeze":
        return freeze(args)
    if args.step == "again":
        told = json.loads((ROOT / "blind/exam.json").read_text(encoding="utf-8"))
        sit(args, told["seed"], MAIN, BROKEN, told["beacon"])
        came = json.loads((args.work / "report.json").read_text(encoding="utf-8"))
        differ = [f"{name} {what}" for name in told["sets"] for what in told["sets"][name] if came["sets"][name][what] != told["sets"][name][what]]
        differ += [name for name in told["answers"] if came["answers"].get(name) != told["answers"][name]]
        print(f"{'FAIL' if differ else 'PASS'}  the same questions, answers and score as published" + (": not " + ", ".join(differ) if differ else ""))
        return 1 if differ else 0
    if args.step == "check":
        return sit(args, args.seed, args.incidents, args.broken)
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    if files() != frozen["files"]:
        sys.exit("the files are not the frozen ones: " + ", ".join(k for k in set(files()) | set(frozen["files"]) if files().get(k) != frozen["files"].get(k)))
    seed, beacon = seed_of(frozen)
    return sit(args, seed, frozen["incidents"], frozen["withBrokenGuarantees"], beacon)


if __name__ == "__main__":
    sys.exit(main())
