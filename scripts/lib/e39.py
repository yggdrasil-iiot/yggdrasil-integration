"""E39: ten incidents on the running products, asked with the same tool that sat the exam of blind/.

    python scripts/lib/e39.py --src work/src --python <interpreter with the oracle> --out work/e39
        [--broker-port 1924] [--telemetry-port 1925] [--sim-port 48444] [--kafka-port 9125]
    python scripts/lib/e39.py --recording <folder> --out work/e39    # the checks alone, on a recording there is already

The stack and the tool are those of E25. Nine cars make ten visits (scenarios/e39.json); the tool starts with TP-10 selected:

  visit 1   car 1    worked with TP-10
  visit 2   car 2    TP-10 at first; while the tool runs, a command with Sindri's permit selects TP-17
  visit 3   car 3    TP-17. After it, somebody selects TP-10 at the panel
  visit 4   car 4    TP-10
  visit 5   car 5    stands there, the tool does not run
  visit 6   car 6    TP-10 at first; while the tool runs, a second command selects TP-17. After it, somebody selects TP-17 at the panel once more
  visit 7   car 7    TP-17, the panel's. After it, somebody selects TP-10 at the panel
  visit 8   car 1    is back for rework, TP-10
  visit 9   car 8    TP-10
  visit 10  car 9    stands there, the tool does not run

Five incidents are failed tool checks, which Forseti judges as well; one of them is narrowed and one withdrawn afterwards. Five ask for the cars
worked on in one selection: of the first command, of the second, and of the panel as seen during visits 4, 7 and 9.
scripts/lib/livefeed.py brings the recording into the files of blind/SPEC.md and lib/inquiry.py answers. On copies with records lost or a clock
adrift no answer may be wrong, and the cars that the lost record told apart have to be held."""

import argparse
import csv
import json
import pathlib
import shutil
import sys
import time

import e15
import e25
import inquiry
import livefeed
from e15 import now, read_lines
from e21 import digest
from e25 import load, write

ROOT = pathlib.Path(__file__).parents[2]
UNITS = [f"UNIT{n:013d}" for n in range(1, 10)]
NOTICED = {"panel-4": ("V4", e15.BEFORE), "panel-7": ("V7", e15.ORDERED), "panel-9": ("V9", e15.BEFORE)}
WORD = {"affected-candidate": "affected", "not-affected-within-scope": "not-affected"}


class E39(e25.E25):
    units, commands = UNITS, ("first", "second")

    def order(self, name, visit, unit):
        """A command for the car that stands there, ten seconds after it came."""
        self.follow(f"{visit}-arrive", self.driver)
        time.sleep(10)
        self.visit = visit
        self.steps[f"{name}CmdId"] = self.send(name, self.permit(unit, f"-{name}"), "sindri")
        self.follow(f"{visit}-depart", self.driver)

    def pass_by(self, visit):
        for step in ("arrive", "depart"):
            self.follow(f"{visit}-{step}", self.driver)

    def line(self, drive):
        self.driver = drive
        self.pass_by("V1")
        self.order("first", "V2", UNITS[1])
        self.pass_by("V3")
        self.steps["panelAfter3"] = self.panel(e15.BEFORE)
        for visit in ("V4", "V5"):
            self.pass_by(visit)
        self.order("second", "V6", UNITS[5])
        self.steps["panelAfter6"] = self.panel(e15.ORDERED)
        self.pass_by("V7")
        self.steps["panelAfter7"] = self.panel(e15.BEFORE)
        for visit in ("V8", "V9", "V10"):
            self.pass_by(visit)
        self.steps["lineEmpty"] = now()


# -- the checks, which read the recording alone --------------------------------------------------------


def questions(recording):
    """The five incidents about a wrong program, as rows of incidents.csv."""
    steps, sent = load(recording / "steps.json"), {e["eventId"]: e["eventTime"] for x in read_lines(recording / "drive.jsonl") for e in x["sent"] if "bizStep" in e}
    end = livefeed.iso(max(sent.values()) + 5000)
    rows = [(f"{name}-command", 1, "wrong-program", livefeed.TOOL, "", "", steps[f"{name}CmdId"], e15.ORDERED, "", "closed", end) for name in E39.commands]
    return rows + [(name, 1, "wrong-program", livefeed.TOOL, "", "", "", program, livefeed.iso(sent[f"{visit}-arrive"] + 8000), "closed", end) for name, (visit, program) in NOTICED.items()]


def asked(folder, without=()):
    shift = inquiry.Shift(folder, without)
    return {i: {u: a for u, (a, _) in shift.answers(i).items()} for i in sorted(shift.incidents)}


def judged(recording):
    """What Forseti said last of each car of each tool check."""
    return {(k["incidentId"], k["unitId"]): b["status"] for k, b in e25.journal(recording, "forseti.affected")}


def by_time_alone(folder):
    """Every car that stood there between the two checks."""
    shift = inquiry.Shift(folder)
    rows = [r for r in inquiry.rows(folder, "occupancy.csv")]
    out = {}
    for name, i in shift.incidents.items():
        if i["kind"] == "tool-check" and i["status"] != "withdrawn":
            a, b = inquiry.ms(i["suspectFrom"]), inquiry.ms(i["suspectTo"])
            out[name] = sorted({r["unit"] for r in rows if a <= inquiry.ms(r["scannedAt"]) <= b})
    return out


def wrong(answers, truth):
    return sorted(f"{i} {u} {a}" for i, cars in answers.items() for u, a in cars.items() if a not in ("unknown", truth[i][u]))


def check(recording, out):
    folder = out / "shift"
    livefeed.convert(recording, folder, questions(recording))
    affected = load(ROOT / "scenarios/e39-answers.json")["affected"]
    truth = {i: {u: "affected" if u in cars else "not-affected" for u in UNITS} for i, cars in affected.items()}
    answers, said, compared = asked(folder), judged(recording), load(recording / "compare.json")
    word = {k: WORD.get(v) for k, v in said.items()}
    alone = by_time_alone(folder)
    write(out / "answers.json", answers)
    cases = {
        "every-car-of-the-ten-incidents-has-the-answer-written-by-hand": True if answers == truth else {i: {u: a for u, a in cars.items() if a != truth[i][u]} for i, cars in answers.items() if cars != truth[i]},
        "forseti-never-says-the-opposite": all(w in (None, truth[i][u]) for (i, u), w in word.items()) and len({i for i, _ in said}) >= 4,
        "forseti-names-the-same-cars": all(word.get((i, u)) == "affected" for i, cars in affected.items() if i.startswith("check") for u in cars),
        "the-oracle-agrees": (compared["outcome"], compared["differences"]) == ("equal", 0),
        "time-alone-names-a-car-the-tool-never-touched": UNITS[4] in alone["check-2"] and affected["check-2"] == [],
    }

    def damaged(name, file, keep=None, change=None):
        copy = out / name
        shutil.copytree(folder, copy)
        rows = inquiry.rows(copy, file)
        left = [change(dict(r)) if change else r for r in rows if keep is None or keep(r)]
        if left == rows:
            raise RuntimeError(f"{name}: the control changes nothing")
        with open(copy / file, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(left)
        return asked(copy)

    held = lambda a: {(i, u) for i, cars in a.items() for u, x in cars.items() if x == "unknown"}
    third, fourth = UNITS[2], UNITS[3]
    runs = {
        "two-scans-between-the-third-car-and-the-fourth-are-lost": (damaged("scans-lost", "occupancy.csv", keep=lambda r: r["scanNumber"] not in ("6", "7")), {("panel-4", third), ("panel-4", fourth)}),
        "the-results-of-the-second-visit-are-lost": (damaged("results-lost", "tightenings.csv", keep=lambda r: int(r["sequence"]) not in range(3, 9)), None),
        "the-clock-of-the-scans-is-adrift": (damaged("clock-adrift", "clock.csv", change=lambda r: r | {"status": "unsynced"} if r["clock"] == "mes" else r), {("panel-7", UNITS[6])}),
        "the-ledger-is-gone": (asked(folder, ("ledger",)), {("first-command", UNITS[5]), ("second-command", UNITS[5])}),
    }
    for name, (got, must) in runs.items():
        cases[f"{name}-and-no-answer-is-wrong"] = wrong(got, truth) or True
        cases[f"{name}-and-the-cars-it-told-apart-are-held"] = bool(held(got)) and (must is None or must <= held(got))
    return cases


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path)
    p.add_argument("--python")
    p.add_argument("--recording", type=pathlib.Path)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--broker-port", type=int, default=1924)
    p.add_argument("--telemetry-port", type=int, default=1925)
    p.add_argument("--sim-port", type=int, default=48444)
    p.add_argument("--kafka-port", type=int, default=9125)
    a = p.parse_args()
    a.out, recording = a.out.resolve(), a.recording
    if not recording:
        a.src = a.src.resolve()
        stack = E39(a)
        try:
            stack.up()
            stack.story()
        finally:
            stack.down()
        recording = stack.recording
        write(recording / "recording.json", {"id": "E39", "files": {f.relative_to(recording).as_posix(): digest(f) for f in sorted(recording.rglob("*")) if f.is_file()}})
    cases = check(recording, a.out / "checks")
    outcome = all(v is True for v in cases.values())
    report = {"id": "E39", "outcome": "PASS" if outcome else "FAIL", "cases": cases}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
