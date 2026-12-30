"""E41: every check of a tool on record, with what the tool had counted, and what that says once the tool fails a check.

    python scripts/lib/e41.py --src work/src --out work/e41 [--broker-port 1917] [--telemetry-port 1918] [--sim-port 48437] [--kafka-port 9118]
    python scripts/lib/e41.py --recording <folder> --out work/e41    # the checks alone, on a recording there is already

Runs with an interpreter that has Sindri installed. The stack is that of E25; nobody sends a command, and Forseti judges nothing.

  1. Nutrunner 1 passes its check. The checking station reads the tool's OperationCycleCounter first, and Sindri records both.
  2. Four cars go through (scenarios/e41.json). The tool runs on the first and on the fourth and sends a result each time. On the second it
     runs too, but too short for a tightening to end, so there is no result. On the third it stands still.
  3. The tool fails its check, and its count is read after that. Quality reports the incident and links the failed check.
  4. The incident is revised; another tool turns out to have been checked in that place in between; that is withdrawn; the good check is
     withdrawn. Each time the link has to end, and Sindri's exports are kept.

scripts/tool_checks.py answers from the files alone and has to come to scenarios/e41-answers.json, which was written by hand.
"""

import argparse
import concurrent.futures
import hashlib
import json
import pathlib
import shutil
import sys
import time

import e15
import e25
from e15 import now, read_lines
from e21 import digest
from e25 import load, write

ROOT = pathlib.Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import tool_checks  # noqa: E402

UNITS = [f"UNIT000000000000{n}" for n in (1, 2, 3, 4)]
SOURCE, INCIDENT = "qms-line2", "inc-check"
ASSET, OTHER = "NR-0117", "NR-0200"
RECORDS = ("genealogy", "incidents", "occupancy", "incident-checks")


class E41(e25.E25):
    units, commands = UNITS, ()

    def count(self):
        """What the tool has counted, read of the tool itself. The line is kept as it came, and the check names it by its digest."""
        line = self.run("java", "-cp", self.jar["heimdall"], pathlib.Path(__file__).with_name("ToolCounter.java"), self.opcua, e15.MEMBER).stdout.splitlines()[-1]
        with open(self.recording / "samples/counter.jsonl", "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")
        value = json.loads(line)["values"][e15.MEMBER + tool_checks.CYCLES]
        return {"operationCycles": value["value"], "readAt": milliseconds(value["sourceTime"]), "quality": "good" if value["good"] else "bad",
                "source": "urn:sha256:" + hashlib.sha256(line.encode()).hexdigest()}

    def check_tool(self, name, began, ended, torque, counter, asset=ASSET):
        """Returns the id Sindri gave the check."""
        self.tell("check-tool", f"-{name}", startedAt=began, happenedAt=ended, equipment=e15.DEVICE, asset=asset, gauge="TG-3", procedure="TC-12.2", counter=counter,
                  results=[{"characteristic": "torque", "value": torque, "uom": "NU", "min": 42, "max": 48}])
        self.sindri("export", "--out", self.work / "records-all")
        return [e["data"]["eventID"] for e in read_lines(self.work / "records-all/genealogy.jsonl") if tool_checks.CHECK in e["data"]][-1]

    def line(self, drive):
        for visit in (1, 2, 3, 4):
            for step in ("arrive", "depart"):
                self.follow(f"V{visit}-{step}", drive)

    def stage(self, name):
        """What Sindri exports and answers now."""
        folder = self.recording / "records" / name
        folder.mkdir(parents=True)
        self.sindri("export", "--out", self.work / "records-all")
        for file in RECORDS:
            path = self.work / f"records-all/{file}.jsonl"
            if path.exists():
                shutil.copyfile(path, folder / path.name)
        write(folder / "said.json", {verb: json.loads(self.sindri(verb, INCIDENT).stdout) for verb in ("hold", "checks")})

    def link(self, name, failed, revision, why):
        self.tell("link-check", f"-{name}", source=SOURCE, incidentId=INCIDENT, revision=revision, failedCheck=failed, linkedBy="quality", why=why)

    def story(self):
        steps = self.steps = {"begun": now()}
        (self.recording / "samples").mkdir()
        self.orders(*self.units)
        counted, began = self.count(), now()
        time.sleep(1)
        good = self.check_tool("good", began, now(), 45.2, counted)
        self.drive(self.recording / "drive.jsonl")
        began = now()
        time.sleep(1)
        ended = now()
        time.sleep(1)  # the count is one of a scan after the check
        failed = self.check_tool("failed", began, ended, 39.5, self.count())
        for bridge in ("bridge", "bridge-joining"):
            self.stop_bridge(bridge)
        (self.recording / "samples/ot.messages.jsonl").write_text(self.consumed("ot.messages"), encoding="utf-8", newline="\n")

        suspect = lambda earlier: milliseconds_of(tool_checks.unix(counted["readAt"]) - earlier)
        self.tell("report-incident", incidentId=INCIDENT, source=SOURCE, equipment=e15.DEVICE, kind="tool-check-failed", detectedAt=ended, suspectFrom=suspect(0), suspectTo=ended,
                  evidenceRef="urn:line2:qms:inc-check")
        self.stage("reported")
        self.link("1", failed, 1, "this check found it")
        self.stage("linked")
        self.tell("revise-incident", incidentId=INCIDENT, suspectFrom=suspect(1000), suspectTo=ended)
        self.stage("revised")
        self.link("2", failed, 2, "the interval begins a second earlier")
        self.stage("linked-again")
        driven = [e for x in read_lines(self.recording / "drive.jsonl") for e in x["sent"] if e.get("eventId") == "V3-arrive"][0]["eventTime"]
        exchanged = self.check_tool("other-tool", milliseconds_of(driven), milliseconds_of(driven + 1000), 45.0, None, OTHER)
        self.stage("tool-exchanged")
        self.link("3", failed, 2, "another tool stood here in between")
        self.stage("exchanged-and-linked")
        self.tell("withdraw-check", "-other-tool", eventId=exchanged, withdrawnBy="maintenance", why="the check was of another station")
        self.stage("exchange-withdrawn")
        self.link("4", failed, 2, "no other tool stood here")
        self.stage("back-to-the-good-check")
        self.tell("withdraw-check", "-good", eventId=good, withdrawnBy="gauge-lab", why="the gauge was out of its limits that day")
        self.stage("good-check-withdrawn")
        steps.update(ended=now(), good=good, failed=failed)
        write(self.recording / "steps.json", steps)


def milliseconds(text):
    return milliseconds_of(tool_checks.unix(text))


def milliseconds_of(at):
    return tool_checks.datetime.datetime.fromtimestamp(at / 1000, tool_checks.datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# -- the checks ----------------------------------------------------------------------------------------


def said(a):
    """What an answer comes down to, in the words of the answers file."""
    return {"cycles": a["cycles"], "runs": [{"units": r["units"], "results": len(r["results"])} for r in a["runs"]], "unexplained": a["unexplained"]}


def check(recording):
    wanted, before = load(ROOT / "scenarios/e41-answers.json"), {p: digest(p) for p in recording.rglob("*") if p.is_file()}
    answers = {s: tool_checks.answer(recording / "records" / s, recording, SOURCE, INCIDENT) for s in wanted["stages"]}
    told = {s: load(recording / f"records/{s}/said.json") for s in wanted["stages"]}
    linked, steps = answers["linked"], load(recording / "steps.json")
    checks = {e["data"]["eventID"]: e["data"] for e in read_lines(recording / "records/linked/genealogy.jsonl") if tool_checks.CHECK in e["data"]}
    good, failed = checks[steps["good"]], checks[steps["failed"]]
    still = [json.loads(x)["values"][e15.MEMBER + ".Running"]["value"] for x in (recording / "samples/counter.jsonl").read_text(encoding="utf-8").splitlines()]
    holds = {s: {k: v for k, v in t["hold"].items() if k != "incident"} for s, t in told.items()}
    return linked, {
        "both-checks-are-on-record": (good["disposition"], failed["disposition"]) == ("conformant", "non_conformant") and good["epcList"] == failed["epcList"],
        "the-count-was-read-while-the-tool-stood-still": still == [False, False] and good["sindri:counter"]["readAt"] <= good["sindri:startTime"] and failed["sindri:counter"]["readAt"] >= failed["eventTime"],
        "the-files-give-the-answers-written-by-hand": {k: wanted[k] for k in ("cycles", "runs", "unexplained")} == said(linked) or said(linked),
        "the-signal-shows-as-many-runs-as-the-tool-counted": linked["runsNotSeen"] == 0,
        "a-link-ends-with-what-it-rests-on": {s: [a.get("why"), a["cycles"]] for s, a in answers.items()} == wanted["stages"] or {s: [a.get("why"), a["cycles"]] for s, a in answers.items()},
        "sindri-says-the-same": {s: t["checks"].get("operationCycles") for s, t in told.items()} == {s: a["cycles"] for s, a in answers.items()},
        "nothing-contradicts-the-incident": all(t["checks"].get("contradictions", []) == [] for t in told.values()),
        "the-same-cars-are-held-before-and-after-the-link": all(h == holds["reported"] for h in holds.values()) and set(UNITS) <= set(holds["reported"]["units"]),
        "the-same-files-give-the-same-answer": linked == tool_checks.answer(recording / "records/linked", recording, SOURCE, INCIDENT),
        "reading-changes-nothing": before == {p: digest(p) for p in recording.rglob("*") if p.is_file()},
    }


def controls(recording, out):
    """On a copy with one thing changed the answer has to say so."""
    whole = tool_checks.answer(recording / "records/linked", recording, SOURCE, INCIDENT)
    first = whole["runs"][0]
    records, messages, counted = "records/linked", "samples/ot.messages.jsonl", "samples/counter.jsonl"

    def lines(name, keep):
        def damage(folder):
            path = folder / name
            old = path.read_bytes().splitlines(keepends=True)
            new = [x for raw in old for x in (keep(json.loads(raw), raw),) if x]
            if new == old:
                raise RuntimeError(f"{name}: the control changes nothing")
            path.write_bytes(b"".join(new))
        return damage

    def without(name, test):
        return lines(name, lambda e, raw: None if test(e) else raw)

    def edit(name, test, change):
        def one(e, raw):
            if not test(e):
                return raw
            change(e)
            return json.dumps(e).encode() + b"\n"
        return lines(name, one)

    is_check = lambda disposition: lambda e: tool_checks.CHECK in e["data"] and e["data"]["disposition"] == disposition
    member = lambda m, name: next((x for x in m["members"] if x["metric"] == name), None)
    result = lambda m: m.get("recordKind") == "joining-result" and member(m, "ResultId")["value"] in first["results"]

    def stood_still(m):
        """The signal of the second run lost, as if the tool had not run."""
        x = member(m, "Running") if m.get("device") == e15.DEVICE else None
        return bool(x) and x["value"] is True and whole["runs"][1]["from"] <= x["sourceTs"] <= whole["runs"][1]["to"]

    unsure = lambda why: lambda a: (a["cycles"], a.get("why")) == (None, why)
    cases = {
        "a-result-is-gone": (without(messages, result), lambda a: a["unexplained"] == 2 and a["runs"][0]["results"] == []),
        "a-run-is-gone-from-the-signal": (without(messages, stood_still), lambda a: (a["cycles"], a["unexplained"], a["runsNotSeen"]) == (3, 1, 1)),
        "the-check-says-another-count": (edit(f"{records}/genealogy.jsonl", is_check("non_conformant"), lambda e: e["data"]["sindri:counter"].update(operationCycles=1)),
                                         unsure("the reading says something else than the check")),
        "the-reading-is-another": (edit(counted, lambda e: e["values"][e15.MEMBER + tool_checks.CYCLES]["value"] == 3, lambda e: e["values"][e15.MEMBER + tool_checks.CYCLES].update(value=1)),
                                   unsure("the reading that the check names is not there")),
        "the-good-check-is-gone": (without(f"{records}/genealogy.jsonl", is_check("conformant")), unsure("another check is the last good one now")),
        "the-link-is-gone": (without(f"{records}/incident-checks.jsonl", lambda e: True), unsure("no failed check is linked")),
        "the-count-was-not-read": (edit(f"{records}/genealogy.jsonl", is_check("conformant"), lambda e: e["data"].pop("sindri:counter")), unsure("the count was not read")),
    }

    def run(name):
        damage, seen = cases[name]
        copy = out / name
        shutil.copytree(recording, copy, ignore=shutil.ignore_patterns("registry", "definitions"))
        damage(copy)
        a = tool_checks.answer(copy / records, copy, SOURCE, INCIDENT)
        shutil.rmtree(copy)
        return f"control-{name}", bool(seen(a))

    shutil.rmtree(out, ignore_errors=True)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return dict(pool.map(run, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--recording", type=pathlib.Path)
    p.add_argument("--broker-port", type=int, default=1917)
    p.add_argument("--telemetry-port", type=int, default=1918)
    p.add_argument("--sim-port", type=int, default=48437)
    p.add_argument("--kafka-port", type=int, default=9118)
    a = p.parse_args()
    a.out, recording, jars = a.out.resolve(), a.recording, {}
    if not recording:
        a.src = a.src.resolve()
        stack = E41(a)
        try:
            stack.up()
            stack.story()
        finally:
            stack.down()
        recording, jars = stack.recording, {n: digest(j) for n, j in stack.jar.items() if j.exists()}
        files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
        write(recording / "recording.json", {"id": "E41", "files": files})
    a.out.mkdir(parents=True, exist_ok=True)
    answer, cases = check(recording)
    write(a.out / "answer.json", answer)
    cases |= controls(recording, a.out / "controls")
    outcome = all(v is True for v in cases.values())
    report = {"id": "E41", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "answer": answer, "jarSha256": jars}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
