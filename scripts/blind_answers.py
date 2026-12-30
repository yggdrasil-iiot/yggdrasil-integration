"""Answers a folder of shifts of blind/SPEC.md, one file of answers per method.

  python scripts/blind_answers.py <public folder> <out folder> [--forseti <forseti.jar> --registry <registry>] [--controls] [--jobs 3]

inquiry.csv is what lib/inquiry.py answers from all the records. With --forseti, Forseti judges every tool check from a recording of the same
records under the approved rule: forseti.csv holds its word alone, and product.csv holds the inquiry's answer unless Forseti says the opposite,
which nobody may settle by picking one: the car is held. --controls answers again with one kind of record left out each time."""

import argparse
import csv
import json
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "lib"))
import blindfeed  # noqa: E402
import inquiry  # noqa: E402
import line4  # noqa: E402

CONTROLS = ("signals", "results", "program", "numbers", "selections", "ledger", "scan-numbers")
MODEL = "b2f844b8e2e590c46894d9a25771f188fafba3918b4e0f9a9e5936cf77cd8e4a"  # sha256 of the approved definition of a tool, tool-model 1.0.0
STATUS = {"affected-candidate": "affected", "not-affected-within-scope": "not-affected"}


def asked(job):
    folder, without = job
    shift = inquiry.Shift(folder, without)
    return [(folder.name, i, u, *a) for i in shift.incidents for u, a in shift.answers(i).items()]


def judged(folder, incident, args, work):
    """{unit: status} as Forseti says it for one tool check."""
    at = work / folder.name / incident["incidentId"]
    blindfeed.convert(folder, at / "recording", MODEL, incident)

    def forseti(*argv):
        done = subprocess.run(["java", "-Xmx1g", "-jar", str(args.forseti), *map(str, argv)], capture_output=True, text=True, encoding="utf-8")
        if done.returncode:
            raise RuntimeError(f"{folder.name} {incident['incidentId']}: {done.stdout}{done.stderr}")
        return done.stdout

    generation = json.loads(forseti("generation", "new", "--state", at / "state", "--mappings", args.registry / "mappings", "--trusted-keys", args.registry / "identity/authorized-keys.jsonl",
                                    "--stream", line4.STREAM, "--rule", f"{line4.RULES['attribution-rule']}@{line4.RELEASE[1]}", "--recording", at / "recording"))["generation"]
    forseti("run", "--engine", "core", "--recording", at / "recording", "--registry", args.registry, "--state", at / "state", "--generation", generation, "--out", at / "judged")
    said = {}
    for path in sorted((at / "judged/journals/forseti.affected").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("key") and row.get("value") and "body" in row["value"]:
                said[row["key"]["unitId"]] = (row["value"]["body"]["status"], row["value"]["body"].get("reason") or "")
    shutil.rmtree(at)
    return said


def write(path, table):
    with open(path, "w", encoding="utf-8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(("shift", "incidentId", "unit", "answer", "reason"))
        out.writerows(sorted(table))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("public", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--forseti", type=Path)
    p.add_argument("--registry", type=Path)
    p.add_argument("--controls", action="store_true")
    p.add_argument("--jobs", type=int, default=3)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    folders = sorted(f for f in args.public.iterdir() if f.is_dir())
    with ProcessPoolExecutor(args.jobs) as pool:
        for name, without in [("inquiry", ())] + [(f"without-{c}", (c,)) for c in CONTROLS if args.controls]:
            table = [r for part in pool.map(asked, [(f, without) for f in folders]) for r in part]
            write(args.out / f"{name}.csv", table)
            if not without:
                answers = table
    if args.forseti:
        jobs, said = [], {}
        for f in folders:
            last = {}
            for r in blindfeed.rows(f, "incidents.csv"):
                if r["incidentId"] not in last or int(r["revision"]) > int(last[r["incidentId"]]["revision"]):
                    last[r["incidentId"]] = r
            jobs += [(f, r) for r in last.values() if r["kind"] == "tool-check" and r["status"] == "closed"]
        with ThreadPoolExecutor(args.jobs) as pool:
            for (f, r), units in zip(jobs, pool.map(lambda j: judged(*j, args, args.out / "work"), jobs)):
                said[f.name, r["incidentId"]] = units
        alone, product = [], []
        for shift, incident, unit, answer, reason in answers:
            units = said.get((shift, incident))
            if units is None:
                product.append((shift, incident, unit, answer, reason))
                continue
            status, why = units.get(unit, ("no row", "Forseti saw no visit of this car near the incident"))
            word = STATUS.get(status, "unknown")
            alone.append((shift, incident, unit, word, f"{status}: {why}"))
            clash = {word, answer} == {"affected", "not-affected"}
            product.append((shift, incident, unit, "unknown" if clash else answer, f"Forseti says {status}, the other records {answer}" if clash else reason))
        write(args.out / "forseti.csv", alone)
        write(args.out / "product.csv", product)
    print(f"answered {len(answers)} questions of {len(folders)} shifts")


if __name__ == "__main__":
    main()
