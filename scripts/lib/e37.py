"""E37: one number for a change at a tool, from the question that was asked to the cars that were worked on in that state.

    python scripts/lib/e37.py --src work/src --python <interpreter with the oracle> --out work/e37
        [--broker-port 1914] [--telemetry-port 1915] [--sim-port 48434] [--kafka-port 9115]
    python scripts/lib/e37.py --recording <folder> --out work/e37    # the checks alone, on a recording there is already

The line, the cars and the tool are those of E25. New is why the tool is changed:

  1. The SUVs have TP-10. Quality asks what to do about their loose bolts, and three options are proposed: another program, a
     new bit, or leaving the program and torquing again. Engineering adopts the program, says why not the others and how the
     effect is to be checked. Sindri then takes the new definition of the SUV, TP-17, with the number of the change.
  2. Orders, permit, command: as in E25. Nobody says which change the command belongs to.
  3. Somebody selects TP-10 at the panel. The tag history shows it afterwards, and maintenance records it as a change that
     was found: with its values and interval, without a reason, and never as approved. The failed tool check is linked to it.

scripts/change_trace.py gets the recording and one number, and has to come to scenarios/e37-answers.json for both. On a copy
of the recording with one link taken out or replaced it has to name that link.
"""

import argparse
import concurrent.futures
import json
import pathlib
import shutil
import sys

import e15
import e25
from e15 import read_lines
from e21 import digest
from e25 import load, write

ROOT = pathlib.Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import change_trace  # noqa: E402

DECIDED, FOUND = "CR-2026-014", "CR-2026-015"
INCIDENT = {"source": "qms-line2", "incidentId": "inc-tool-check"}
NEW_FILES = ("changes", "products", "orders", "attestations")


def why(tell):
    """The question, the options and the decision, and the definition that was revised for it. ``tell`` takes Sindri's commands."""
    for model in ("sedan", "suv"):
        tell("define-product", f"-{model}", model=model, operations=[{"equipment": e15.DEVICE, "joiningProcessId": e15.BEFORE}])
    tell("open-change", changeId=DECIDED, equipment=e15.DEVICE, question="Bolts of the SUV come loose after the road test. What do we change?", openedBy="quality",
         evidenceRef="urn:line2:qms:loose-bolts")
    for option, by, summary, because, measure, target in (
            ("longer-second-stage", "process-engineering", "Run TP-17, which turns longer in its second stage", "the joint settles between the two stages",
             "torque results below the limit", {"model": "suv", "joiningProcessId": e15.ORDERED}),
            ("new-bit", "maintenance", "Put a new bit into the tool", "the bit may slip", "torque results below the limit", None),
            ("keep-and-torque-again", "production", "Keep the program and torque again after the road test", "no change at the tool", "loose bolts after the road test", None)):
        tell("propose-option", f"-{option}", changeId=DECIDED, option=option, proposedBy=by, summary=summary, why=because, target=target,
             expected={"measure": measure, "direction": "down"})
    tell("decide-change", changeId=DECIDED, adopted="longer-second-stage", decidedBy="line-engineering", why="the settling was measured on three cars", noOtherOption=None,
         notAdopted={"new-bit": "the bit was measured and is within its limits", "keep-and-torque-again": "every car would be touched twice"},
         check={"compare": "SUVs before and after revision 2 at the same tool", "records": ["tightening results", "road test"], "passes": "fewer torque results below the limit",
                "refuseIf": ["the bit was exchanged in between", "the panel changed the program in between"]})
    tell("define-product", "-suv-2", model="suv", operations=[{"equipment": e15.DEVICE, "joiningProcessId": e15.ORDERED}], changeId=DECIDED)


def found(tell, recording):
    """Maintenance records what the tag history shows and no command explains, and links the failed tool check to it."""
    rows = [e["data"] for e in read_lines(recording / "history/history.jsonl") if e["type"] == "bifrost.tag-history.change"]
    tell("report-change", changeId=FOUND, equipment=e15.DEVICE, reportedBy="maintenance", why=None, evidenceRef="urn:bifrost:tag-history:line2",
         observed=[{k: c[k] for k in change_trace.KEY} for c in rows if c["verdict"] == "not-in-ledger"])
    tell("link-incident", changeId=FOUND, linkedBy="quality", why="the tool failed its check after this change", **INCIDENT)


class E37(e25.E25):
    def models(self):
        why(self.tell)

    def story(self):
        super().story()
        found(self.tell, self.recording)
        self.sindri("export", "--out", self.work / "records-all")
        for name in NEW_FILES:
            shutil.copyfile(self.work / f"records-all/{name}.jsonl", self.recording / f"sindri/{name}.jsonl")


# -- the checks ----------------------------------------------------------------------------------------


def said(t):
    """What the answers of the trace come down to, in the words of the answers file."""
    short = {"origin": t.get("origin"), "observed": [[c["tag"].rpartition(".")[2], c["from"], c["to"], c["verdict"]] for c in t["observed"]],
             "cars": {c["unitId"]: c["state"] for c in t["cars"]}, "incidents": {i["incidentId"]: i["cars"] for i in t["incidents"]}}
    if t.get("origin") == "planned":
        short |= {"options": sorted(o["option"] for o in t["options"]), "adopted": t["decision"]["adopted"], "notAdopted": sorted(t["decision"]["notAdopted"]),
                  "revision": t["definition"]["revision"], "orders": sorted(t["orders"].values()), "orderedWithoutIt": t["orderedWithoutIt"],
                  "commands": [[c["unitId"], *(e["outcome"] for e in c["ledger"])] for c in t["commands"]]}
    else:
        short |= {"approved": t.get("approved"), "why": t.get("why")}
    return short


def by_time_alone(recording, t):
    """The easy way: every car that stood at the tool after the change."""
    start = min(change_trace.instant(c["until"]) for c in t["observed"])
    rows = [x["data"] for x in read_lines(recording / "sindri/occupancy.jsonl")]
    return sorted({d["unitId"] for d in rows if d["bizStep"] == change_trace.DEPARTING and d["eventTime"] > start})


def check(recording):
    wanted, before = load(ROOT / "scenarios/e37-answers.json"), {p: digest(p) for p in recording.rglob("*") if p.is_file()}
    traces = {"decided": change_trace.trace(recording, DECIDED), "found": change_trace.trace(recording, FOUND)}
    t, compared = traces["decided"], load(recording / "compare.json")
    ordered = [t["options"][0]["at"]["line"], t["decision"]["at"]["line"]]
    return traces, {
        **{f"nothing-is-missing-of-the-{k}-change": v["missing"] == [] for k, v in traces.items()},
        **{f"the-{k}-change-has-the-answers-written-by-hand": True if said(v) == wanted[k] else said(v) for k, v in traces.items()},
        "each-option-has-its-reason-and-its-expected-effect": all(o["why"] and o["expected"]["direction"] == "down" for o in t["options"]) and all(t["decision"]["notAdopted"].values()),
        "how-to-check-it-was-said-before-the-command": bool(t["decision"]["check"]["refuseIf"]) and ordered == sorted(ordered),
        "time-alone-names-other-cars": {k: by_time_alone(recording, v) for k, v in traces.items()} == wanted["byTimeAlone"]
            and wanted["byTimeAlone"]["decided"] != [u for u, s in wanted["decided"]["cars"].items() if s == "worked"],
        "the-oracle-agrees": (compared["outcome"], compared["differences"]) == ("equal", 0),
        "the-same-recording-gives-the-same-trace": traces["found"] == change_trace.trace(recording, FOUND),
        "the-trace-changes-nothing": before == {p: digest(p) for p in recording.rglob("*") if p.is_file()},
        "an-unknown-number-is-not-answered": [m["step"] for m in change_trace.trace(recording, "CR-0")["missing"]] == ["change"],
    }


def controls(recording, out):
    """On a copy with one link damaged, the trace has to name that link, or come to another answer where nothing can be missing."""
    def lines(name, keep):
        def damage(folder):
            path = folder / name
            rows = path.read_bytes().splitlines(keepends=True)
            left = [new for raw in rows for new in (keep(json.loads(raw), raw),) if new]
            if left == rows:
                raise RuntimeError(f"{name}: the control changes nothing")
            path.write_bytes(b"".join(left))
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

    def everywhere(folder, name):
        return [p.relative_to(folder).as_posix() for p in sorted((folder / name).rglob("*.jsonl"))]

    changes = lambda event, change=DECIDED: lambda e: (e["data"]["event"], e["data"]["changeId"]) == (event, change)
    ordered = next(c for c in change_trace.trace(recording, DECIDED)["commands"])
    ledger, = everywhere(recording, "ledger/commands")
    explained = [e["data"] for e in read_lines(recording / "history/history.jsonl") if e["type"] == "bifrost.tag-history.change" and e["data"]["verdict"] == "explained"]

    def another_command(folder):
        shutil.copyfile(folder / "commands/mismatched.json", folder / ordered["file"])

    def bad_signature(folder):
        value = load(folder / ordered["file"])
        value["signatures"][1]["sig"] = value["signatures"][0]["sig"]
        write(folder / ordered["file"], value)

    def result_lost(folder):
        path, = [p for p in everywhere(folder, "judged/journals/forseti.joining-results") if b'"kind":"result"' in (folder / p).read_bytes()]
        last = max(int(m["value"]) for x in read_lines(folder / path) if x["key"] and x["key"]["kind"] == "result" for c in x["value"]["body"]["contents"] for m in c["members"] if m["name"] == "SequenceNumber")
        number = lambda e: [int(m["value"]) for c in e["value"]["body"].get("contents", []) for m in c["members"] if m["name"] == "SequenceNumber"] if e["key"] else []
        without(path, lambda e: last // 2 in number(e))(folder)

    def program_swapped(folder):
        path, = [p for p in everywhere(folder, "judged/journals/forseti.joining-results") if b'"kind":"result"' in (folder / p).read_bytes()]
        def other(e):
            for c in e["value"]["body"]["contents"]:
                for m in c["members"]:
                    if m["name"] == "ProgramId":
                        m["value"] = "TP-99"
        edit(path, lambda e: e["key"] and e["key"]["kind"] == "result" and any(m["value"] == e15.ORDERED for c in e["value"]["body"]["contents"] for m in c["members"]), other)(folder)

    def last_revision_lost(folder):
        path, = [p for p in everywhere(folder, "judged/journals/forseti.affected") if b'"revision":2' in (folder / p).read_bytes()]
        without(path, lambda e: e["key"] and "body" in e["value"] and e["value"]["body"]["incident"]["revision"] == 2)(folder)

    def visit_moved(folder):
        edit("sindri/occupancy.jsonl", lambda e: e["data"]["unitId"].endswith("3"), lambda e: e["data"].update(eventTime=e["data"]["eventTime"] + 1))(folder)

    def results_of_another_tool(folder):
        path, = [p for p in everywhere(folder, "judged/journals/forseti.joining-results") if b'"kind":"result"' in (folder / p).read_bytes()]
        edit(path, lambda e: e["key"], lambda e: e["key"].update(device=e["key"]["device"].replace("nutrunner1", "nutrunner2")))(folder)

    cases = {
        "the-decision-is-gone": (without("sindri/changes.jsonl", changes("decided")), DECIDED, "decision"),
        "an-option-is-gone": (without("sindri/changes.jsonl", lambda e: e["data"].get("option") == "new-bit"), DECIDED, "options"),
        "it-was-decided-afterwards": (edit("sindri/changes.jsonl", changes("decided"), lambda e: e["data"].update(at=e["data"]["at"] + 3_600_000)), DECIDED, "decision"),
        "the-definition-names-no-change": (edit("sindri/products.jsonl", lambda e: "changeId" in e["data"], lambda e: e["data"].pop("changeId")), DECIDED, "definition"),
        "the-orders-are-gone": (without("sindri/orders.jsonl", lambda e: True), DECIDED, "orders"),
        "the-permit-is-gone": (without("sindri/permits.jsonl", lambda e: True), DECIDED, "permits"),
        "the-co-signature-is-gone": (without("sindri/attestations.jsonl", lambda e: True), DECIDED, "co-signature"),
        "another-command-is-in-its-place": (another_command, DECIDED, "command"),
        "the-second-signature-is-the-first": (bad_signature, DECIDED, "command"),
        "the-result-of-the-command-is-gone": (without(ledger, lambda e: e["event"]["outcome"] == "applied"), DECIDED, "ledger"),
        "the-change-at-the-tool-is-gone": (without("history/history.jsonl", lambda e: e["type"].endswith(".change") and e["data"]["verdict"] == "explained"), DECIDED, "observation"),
        "the-noted-interval-is-another": (edit("sindri/changes.jsonl", changes("reported", FOUND), lambda e: [o.update(until="2026-01-01T00:00:00.000Z") for o in e["data"]["observed"]]), FOUND, "observation"),
        "the-commanded-change-is-noted-as-found": (edit("sindri/changes.jsonl", changes("reported", FOUND),
            lambda e: e["data"].update(observed=[{k: c[k] for k in change_trace.KEY} for c in explained])), FOUND, "observation"),
        "a-tightening-is-gone": (result_lost, DECIDED, "results"),
        "the-tightenings-are-another-tools": (results_of_another_tool, DECIDED, "results"),
        "a-tightening-ran-another-program": (program_swapped, DECIDED, "results"),
        "the-visit-is-another": (visit_moved, FOUND, "visit"),
        "the-link-to-the-incident-is-gone": (without("sindri/changes.jsonl", changes("incident-linked", FOUND)), FOUND, None),
        "the-last-verdicts-are-gone": (last_revision_lost, FOUND, None),
    }
    whole = {c: said(change_trace.trace(recording, c)) for c in (DECIDED, FOUND)}

    def run(name):
        damage, change, step = cases[name]
        copy = out / name
        shutil.copytree(recording, copy, ignore=shutil.ignore_patterns("ot.messages", "expected-samples", "registry", "history-torque", "lineage.jsonl"))
        damage(copy)
        t = change_trace.trace(copy, change)
        shutil.rmtree(copy)
        steps = {m["step"] for m in t["missing"]}
        return f"control-{name}", step in steps if step else not steps and said(t) != whole[change]

    shutil.rmtree(out, ignore_errors=True)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return dict(pool.map(run, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path)
    p.add_argument("--python")
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--recording", type=pathlib.Path)
    p.add_argument("--broker-port", type=int, default=1914)
    p.add_argument("--telemetry-port", type=int, default=1915)
    p.add_argument("--sim-port", type=int, default=48434)
    p.add_argument("--kafka-port", type=int, default=9115)
    a = p.parse_args()
    a.out, recording, jars = a.out.resolve(), a.recording, {}
    if not recording:
        a.src = a.src.resolve()
        stack = E37(a)
        try:
            stack.up()
            stack.story()
        finally:
            stack.down()
        recording, jars = stack.recording, {n: digest(j) for n, j in stack.jar.items()}
        files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
        write(recording / "recording.json", {"id": "E37", "files": files})
    a.out.mkdir(parents=True, exist_ok=True)
    traces, cases = check(recording)
    for t in traces.values():
        write(a.out / f"trace-{t['change']}.json", t)
    cases |= controls(recording, a.out / "controls")
    outcome = all(v is True for v in cases.values())
    report = {"id": "E37", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "missing": {k: v["missing"] for k, v in traces.items()}, "jarSha256": jars}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
