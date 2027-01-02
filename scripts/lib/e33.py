"""E33: did each weld robot run the program its work permit names? Five visits of four bodies to the framing cell.

    python scripts/lib/e33.py --src work/src --python <interpreter with the oracle> --out work/e33
        [--telemetry-port 1897] [--sim-port 48416] [--kafka-port 9097]

Runs with an interpreter that has Sindri installed. Bifrost, Muninn and Forseti must be built under <src>. Live: Bifrost's
simulator with the weld cell, one Muninn for the cell and for each of its four robots, one more Muninn that takes the weld
results the simulator sends as events, a broker, Kafka, Forseti's bridge, Sindri, and Forseti's driver as the robots and the
bodies (scenarios/e33.json). The cell's own controller selects the programs. Heimdall is not here: E15 and E25 have shown that it
keeps out a command without a permit. This gate asks what is left to ask where the controller selects by itself.

Tyr's body bundle is the release. Its rule for the weld cell and its hierarchy are used, with this line's waiting times and
one more device, the one the weld results come from. Sindri and Forseti read the same release.

  V1  car 1, a sedan: robots 1 and 2 run what they are permitted.
  V2  car 2, an SUV: nobody has changed the program of robot 1.
  V3  car 3, a sedan: robot 1 welds before its permit is there. Robot 2 has a permit and does nothing.
  V4  car 2 again, with its program selected: every robot does what it is permitted.
  V5  car 4, a sedan: robot 1 starts with the SUV's program and changes after some spots. Robot 3 welds without a permit.

Then robot 1 is suspect from the third visit to the end of the fourth. Sindri says what was permitted, the controller's results
say what was done, and Forseti says to which visit a result belongs. Only the three together answer the question. The answers
are written by hand in scenarios/e33-answers.json, and each wrong way to work them out must give others.
"""

import argparse
import concurrent.futures
import json
import pathlib
import shutil
import sys
import time

import e25
from e15 import instant, now, read_lines
from e21 import digest
from e25 import ROOT, journal, load, tightenings, write

CELL = "synthetic-site:body-line:weld-cell"
ROBOTS = [f"{CELL}:weld-robot{n}" for n in (1, 2, 3, 4)]
PROGRAMS = {"sedan": {1: "BW-10", 2: "BW-11"}, "suv": {1: "BW-20", 3: "BW-21", 4: "BW-22"}}
CARS = {1: "sedan", 2: "suv", 3: "sedan", 4: "sedan"}
VISITS = {f"V{i}": car for i, car in enumerate((1, 2, 3, 2, 4), 1)}
MODEL, RESULTS = "station-model", "weld-result"  # the cell and its robots have the same four members
# Kafka places a record by its device. Forseti reads only the partitions that the cell and its robots fall on, and this name falls on one.
RESULT_DEVICE, RESULT_EDGE = f"{CELL}:weld-cell-results", "feed-weld-results"
WELD_MS = 2000  # how long one weld takes here
VALUES = ("WeldCurrent", "WeldTime", "ElectrodeForce")
RESULT_MEMBERS = {k: v for k, v in e25.RESULT_MEMBERS.items() if not k.startswith("Torque")} | {v + end: "Double" for v in VALUES for end in ("", "Low", "High")}
RELEASE, RULES = ("weld-rules", "1.0.0"), {"weld-attribution": "1.5.0", "weld-impact": "1.5.0"}
PLANT = "1.7.0"
ANSWERS = {k: v for k, v in load(ROOT / "scenarios/e33-answers.json").items() if k != "description"}
SEEN = "affected-candidate"


def unit(n):
    return f"UNIT{n:013d}"


class E33(e25.E25):
    results, station, machines = ((RESULT_EDGE, RESULT_DEVICE),), CELL, ROBOTS
    group, stream, streams, rule, result_model = "body", "line2", ("line2",), f"weld-attribution@{RULES['weld-attribution']}", RESULTS

    def __init__(self, a):
        a.broker_port = a.telemetry_port  # one broker is enough: no command goes over it
        super().__init__(a)
        self.sim_options = (f"-Dbifrost.sim.scanMs={self.scan}", f"-Dbifrost.sim.joiningResultMs={WELD_MS}", f"-Dbifrost.sim.weldRobots={len(ROBOTS)}")

    # -- the release -----------------------------------------------------------------------------------

    def publish_rules(self):
        """What Tyr's body bundle says of the weld cell, approved and published by two people."""
        bundle = self.work / "bundle-rules"
        shutil.copytree(self.a.src / "tyr/fixtures/scene-binding/body-bundle", bundle)
        proposal = load(bundle / "proposal.json")
        kept = []
        for f in proposal["files"]:
            other_line = f["id"].startswith(("line2-attribution", "line2-impact")) or f["kind"] in ("mapping-set", "target-instance", "source-definition") and not f["id"].startswith("weld-")
            if f["kind"] == "scene-binding" or other_line:
                (bundle / f["path"]).unlink()
            else:
                kept.append(f)
        proposal["files"] = kept
        self.add_device(bundle, proposal)
        for f in kept:
            if f["id"] in RULES:
                rule = load(bundle / f["path"])
                rule["version"] = f["version"] = RULES[f["id"]]
                if f["kind"] == "attribution-rule":
                    rule["temporal"].update(e25.WAIT)
                    rule["equipmentRef"]["version"] = PLANT
                else:
                    rule["attributionRuleRef"]["version"] = RULES["weld-attribution"]
                write(bundle / f["path"], rule)
                f["sha256"] = digest(bundle / f["path"])
        write(bundle / "proposal.json", proposal)
        submission = load(bundle / "submission.json")
        submission["context"]["equipment"].append({"id": RESULT_DEVICE.rpartition(":")[2], "label": "Joining results of the weld cell"})
        submission.update(streamId=self.stream, version=RELEASE[1], proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
        write(bundle / "submission.json", submission)
        self.gates("mapping", "approve", self.registry, bundle, "approval-e33", *self.signers())
        self.gates("mapping", "publish", self.registry, bundle, *RELEASE, "--approval", "approval-e33", *self.signers())
        shutil.copyfile(self.registry / "identity/authorized-keys.jsonl", self.recording / "trusted-keys.jsonl")

    def add_device(self, bundle, proposal):
        """The device the weld results come from, in the hierarchy and in the register that is the evidence for it."""
        entry = {f["kind"]: f for f in proposal["files"] if f["id"] in ("line2-plant", "hierarchy-plant-register")}
        plant, register = (load(bundle / entry[k]["path"]) for k in ("equipment-hierarchy", "evidence-artifact"))
        device, table = RESULT_DEVICE.rpartition(":")[2], bundle / register["file"]["path"]
        text = table.read_text(encoding="utf-8") + f"{device},Joining results of the weld cell,WORKUNIT_11,weld-cell\n"
        table.write_text(text, encoding="utf-8", newline="\n")
        register["file"]["sha256"] = digest(table)
        register["scope"].append(device)
        plant["nodes"].append({"equipmentInstanceId": device, "label": "Joining results of the weld cell", "equipmentLevel": "WORKUNIT_11", "parentEquipmentInstanceId": "weld-cell",
                               "evidenceRefs": [{"artifactId": register["id"], "locator": {"kind": "text-line", "line": len(text.splitlines())}}]})
        for f, value in ((entry["equipment-hierarchy"], plant), (entry["evidence-artifact"], register)):
            value["version"] = f["version"] = PLANT
            write(bundle / f["path"], value)
            f["sha256"] = digest(bundle / f["path"])

    def members(self, ref):
        if ref == RESULTS:
            return json.dumps({"templateRef": ref, "version": "1.0.0", "members": [{"name": n, "type": t, "semanticId": f"urn:bifrost:sem:JoiningResult/{n}", "range": None}
                                                                                    for n, t in RESULT_MEMBERS.items()], "params": [], "conformsTo": None})
        return super().members(ref)

    # -- the stack -------------------------------------------------------------------------------------

    def up(self):
        self.kafka_up(KAFKA_NUM_PARTITIONS=6)
        self.telemetry_broker = self.container_up("telemetry", "hivemq-ce", (self.a.telemetry_port, 1883), HIVEMQ_ALLOW_ALL_CLIENTS="true")
        self.identities()
        self.start("sim", "OPC-UA sim listening", "java", *self.sim_options, "-jar", self.jar["sim"], SIM_BIND_HOST=self.plant_host, SIM_BIND_PORT=str(self.a.sim_port),
                   SIM_REQUIRE_IDENTITY="on", SIM_GOVERNED_THUMBPRINT=self.governed("").strip(","))
        self.publish_rules()
        self.publish_definitions([MODEL, RESULTS])
        write(self.recording / "deployment.json", {d: {"templateRef": MODEL, "version": "1.0.0"} for d in (self.station, *self.machines)})
        shutil.copyfile(self.scenario, self.recording / "scenario.json")
        shutil.copyfile(ROOT / "scenarios/e33-joining-intake.json", self.intake)
        self.run("java", "-cp", self.jar["loop"], pathlib.Path(__file__).with_name("Routing.java"), self.registry, self.stream, self.routing)
        self.where = ("--registry", self.registry, "--definitions", self.definitions, "--deployment", self.recording / "deployment.json",
                      "--stream", self.stream, "--routing", self.routing)
        told = [x.split("\t") for x in self.java("loop", "deployment", *self.where, "--pins-out", self.work / "pins.json").splitlines()]
        self.tail, edges = next(int(x[1]) for x in told if x[0] == "tail-ms"), [x[1:] for x in told if x[0] == "edge"]
        self.result_definition = self.definitions / f"recipe/{RESULTS}/1.0.0/recipe-setpoints.yaml"
        write(self.work / "pins-bridge.json", {**load(self.work / "pins.json"), self.results[0][1]: digest(self.result_definition)})
        write(self.work / "joining-devices.json", [self.results[0][1]])
        self.kafka_ready()
        self.wait(lambda: "Started HiveMQ in" in self.container_log(self.telemetry_broker), "the broker is not ready", 90)
        self.java("loop", "topics", "--kafka", self.servers, name="topics")
        self.start("bridge", "[BRIDGE] subscribed", "java", "-jar", self.jar["bridge"], "--mqtt", self.telemetry, "--kafka", self.servers, "--client-id", "forseti-bridge",
                   "--pins", self.work / "pins-bridge.json", "--joining-devices", self.work / "joining-devices.json", "--routing", self.routing,
                   "--stop-file", self.work / "bridge.stop", "--run-record", self.work / "bridge-run.json")
        for edge in edges:
            self.feed(*edge)
        self.results_up()
        devices = [*((e, d) for e, d, *_ in edges), *self.results]
        for edge, _ in devices:
            self.online(self.telemetry, edge)
        self.wait(lambda: all(f"[BRIDGE] session session-up {e} {d}" in (self.work / "bridge.log").read_text(encoding="utf-8") for e, d in devices),
                  "the feeds are not up", 60)

    def identities(self):
        """The two people who approve and publish the release."""
        (self.registry / "identity").mkdir(parents=True)
        lines = [self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", self.work / "keys").stdout.splitlines()[0]
                 for who in ("proposer", "approver")]
        (self.registry / "identity/authorized-keys.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        write(self.registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": who, "principal": who, "action": action, "target": "mapping-publication", "kind": "mapping-release", "ref": self.stream}
            for who, action in (("proposer", "publish"), ("approver", "approve"))]})

    # -- Sindri ----------------------------------------------------------------------------------------

    def sindri(self, *verb, ok=(0,)):
        return self.run(sys.executable, "-m", "sindri", "--data", self.work / "sindri", "--release", self.registry / "mappings/releases" / "/".join(RELEASE), "--approval",
                        self.registry / "mappings/attestations/approval-e33.dsse.json", "--trusted-keys", self.registry / "identity/authorized-keys.jsonl", *verb, ok=ok)

    def orders(self):
        """The two models, and a body with a released order for every car."""
        def work(model):
            return [{"equipment": ROBOTS[n - 1], "joiningProcessId": p} for n, p in PROGRAMS[model].items()]

        for model in PROGRAMS:
            self.tell("define-product", f"-{model}", model=model, operations=work(model))
        self.tell("receive-coils", happenedAt=now(), epcList=["urn:sindri:coil:C1"])
        for n, model in CARS.items():
            began = now()
            time.sleep(0.01)
            self.tell("transform", f"-{n}", startedAt=began, happenedAt=now(), station="synthetic-site:body-line:underbody-cell", inputEPCList=["urn:sindri:coil:C1"],
                      inputQuantityList=[], outputEPCList=["urn:sindri:unit:" + unit(n)], outputQuantityList=[], model=model)
            self.tell("create-order", f"-{n}", orderId=f"WO-{n:03d}", unitId=unit(n), model=model, operations=work(model))
            self.tell("release-order", f"-{n}", orderId=f"WO-{n:03d}")

    def permits(self, visit, *robots):
        for n in robots or PROGRAMS[CARS[VISITS[visit]]]:
            self.tell("issue-permit", f"-{visit}-{n}", unitId=unit(VISITS[visit]), equipment=ROBOTS[n - 1])

    # -- the run ---------------------------------------------------------------------------------------

    def select(self, robot, program):
        """The cell's controller selects a program at a robot by itself."""
        done = self.run("java", "-cp", self.jar["heimdall"], pathlib.Path(__file__).with_name("Line2Panel.java"), self.opcua, self.work / "panel-pki", e25.e21.PANEL_URI,
                        program, f"Body/WeldCell/Robot{robot}")
        self.steps["selected"].append({"robot": ROBOTS[robot - 1], **json.loads(done.stdout.splitlines()[-1])})

    def line(self, drive):
        for visit in VISITS:
            self.follow(f"{visit}-arrive", drive)
            arrived = time.monotonic()
            self.permits(visit, *((2,) if visit == "V3" else ()))
            if visit == "V3":
                time.sleep(max(0, arrived + 16 - time.monotonic()))
                self.permits(visit, 1)
            if visit == "V5":
                time.sleep(max(0, arrived + 18 - time.monotonic()))
                self.select(1, "BW-10")
            self.follow(f"{visit}-depart", drive)
            if visit == "V3":
                self.select(1, "BW-20")

    def story(self):
        steps = self.steps = {"begun": now(), "selected": []}
        log, capture = self.recording / "drive.jsonl", self.recording / "capture"
        self.orders()
        self.drive(log)
        time.sleep(self.tail / 1000 + 5)  # the rule keeps waiting for late data after the last event
        self.stop_bridge("bridge")
        self.sindri("export", "--out", self.work / "records")
        for name in ("occupancy", "permits", "genealogy"):
            shutil.copyfile(self.work / f"records/{name}.jsonl", self.recording / f"sindri/{name}.jsonl")
        self.judge(log, capture)
        steps["ended"] = now()
        write(self.recording / "steps.json", steps)


# -- what each robot did, from the recording alone -------------------------------------------------------


WRONG = ("the-permit-is-the-work", "a-good-weld-is-the-right-weld", "all-visits-of-a-car-are-one", "the-first-weld-speaks", "the-last-weld-speaks",
         "the-time-of-the-permit-is-not-looked-at", "a-robot-without-a-permit-is-left-out", "a-robot-that-did-not-weld-is-left-out")


def arrivals(folder):
    """Sindri's number of each arrival in the cell, and the visit of the driver that it is: the same car and time."""
    sent = {(e["unitId"], e["readPoint"], e["eventTime"]): e["eventId"].partition("-")[0] for x in read_lines(folder / "drive.jsonl") for e in x["sent"]
            if e.get("bizStep", "").endswith(":arriving")}
    known = [x["data"] for x in read_lines(folder / "sindri/occupancy.jsonl")]
    return {e["eventId"]: sent[e["unitId"], e["readPoint"], e["eventTime"]] for e in known if e["bizStep"].endswith(":arriving") and e["readPoint"] == CELL}


def verdict(permit, welds, wrong=None):
    if permit is None:
        return "no-permit"
    if wrong == "the-permit-is-the-work":
        return "as-permitted"
    if not welds:
        return "not-done"
    welds = welds[:1] if wrong == "the-first-weld-speaks" else welds[-1:] if wrong == "the-last-weld-speaks" else welds
    right = [w["ResultEvaluation"] == "1" if wrong == "a-good-weld-is-the-right-weld" else w["ProgramId"] == permit["data"]["joiningProcessId"] for w in welds]
    if not all(right):
        return "partly-other-program" if any(right) else "other-program"
    if wrong != "the-time-of-the-permit-is-not-looked-at" and any(w["at"] < instant(permit["time"]) for w in welds):
        return "before-the-permit"
    return "as-permitted"


def worked_out(folder, wrong=None):
    visit_of, permits, welds = arrivals(folder), {}, {}
    for p in read_lines(folder / "sindri/permits.jsonl"):
        if not p["data"]["equipment"].startswith(CELL + ":"):
            continue  # a tool of another line
        permits[visit_of[p["data"]["arrivalEventId"]], p["data"]["equipment"].rpartition(":")[2]] = p
    for w in tightenings(folder):
        visit, robot = w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0], "weld-robot" + w["ToolId"].removeprefix("Robot")
        same = [v for v in VISITS if VISITS[v] == VISITS[visit]] if wrong == "all-visits-of-a-car-are-one" else [visit]
        for v in same:
            welds.setdefault((v, robot), []).append(w)
    found = {v: {} for v in VISITS}
    for key in sorted({*permits, *welds}):
        said = verdict(permits.get(key), welds.get(key, []), wrong)
        if not (said == "no-permit" and wrong in ("a-robot-without-a-permit-is-left-out", "the-permit-is-the-work")
                or said == "not-done" and wrong == "a-robot-that-did-not-weld-is-left-out"):
            found[key[0]][key[1]] = said
    return found


def check(a, folder):
    welds = tightenings(folder)
    coverage = [b for k, b in e25.joining_rows(folder).values() if k["kind"] == "coverage"]
    running = {(x["key"], m["sourceTs"]): m["value"] for p in sorted((folder / "capture/ot.messages").glob("*.jsonl")) for x in read_lines(p) if x["key"] in ROBOTS
               for m in x["value"]["members"] if m["metric"] == "Running"}
    seen = [running.get((f"{CELL}:weld-robot{w['ToolId'][-1]}", w["row"]["contents"][0]["eventTimes"][0])) for w in welds]
    others = {w: worked_out(folder, w) for w in WRONG}
    compared, captured = load(folder / "compare.json"), load(folder / "capture-report.json")
    last = {key["unitId"]: body["status"] for key, body in journal(folder, "forseti.affected")}
    lineage = e25.Lineage(a, folder, "--trace", unit(3))
    return {
        "each-robot-did-what-the-answers-say": worked_out(folder) == ANSWERS,
        "each-wrong-way-gives-other-answers": all(x != ANSWERS for x in others.values()) and len({json.dumps(x, sort_keys=True) for x in others.values()}) == len(WRONG),
        "every-weld-is-given-to-the-visit-of-its-body": len(welds) >= 40 and all(w["row"]["state"] == "attributed"
            and unit(VISITS[w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0]]) == w["VehicleId"] for w in welds),
        "no-weld-is-missing": [int(w["SequenceNumber"]) for w in welds] == list(range(1, len(welds) + 1)) and len(coverage) == 1 and coverage[0]["sequenceGaps"] == [],
        "a-robot-that-welds-is-running": all(x in (None, True) for x in seen) and sum(x is True for x in seen) * 2 > len(seen),
        "each-weld-has-its-three-values-within-the-limits": all((w["ResultEvaluation"] == "1") == all(w[v + "Low"] <= w[v] <= w[v + "High"] for v in VALUES) for w in welds),
        "the-incident-concerns-the-bodies-robot-1-welded-then": last == {unit(2): SEEN, unit(3): SEEN},
        "the-oracle-agrees": (compared["outcome"], compared["accepted"], compared["differences"], compared["oracleDigestMismatches"]) == ("equal", True, 0, 0)
            and compared["cuts"] == compared["cutsCompared"] > 0 and compared["groundTruth"]["ok"] is True
            and compared["keysAtLastCut"]["forseti.joining-results"] == len(e25.joining_rows(folder)),
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0 and captured["counts"]["ot.messages"] > 1000,
        "every-number-arrived-the-first-time": e25.only_again(e25.messages(folder)) == {},
        "no-message-was-lost-on-the-way": e25.gaps(e25.messages(folder, "ot.sessions")) == [],
        "the-lineage-holds": lineage.code == 0,
    }


def controls(a, recording, out):
    """A check has to fail on a copy with one thing changed."""
    def edit(path, change):
        def damage(folder):
            for file in folder.glob(path):
                file.write_text("".join(json.dumps(x) + "\n" for x in change(read_lines(file))), encoding="utf-8", newline="\n")
        return damage

    def of_number_two(x):
        return any({"name": "SequenceNumber", "type": "String", "value": "2"} in c["members"] for c in ((x["value"] or {}).get("body") or {}).get("contents", ())) if x["key"] else False

    def other_program(lines):
        for x in filter(of_number_two, lines):
            for c in x["value"]["body"]["contents"]:
                next(m for m in c["members"] if m["name"] == "ProgramId")["value"] = "BW-99"
        return lines

    def other_permit(lines):
        lines[0]["data"]["joiningProcessId"] = "BW-99"
        return lines

    judged = "judged/journals/forseti.joining-results/*.jsonl"
    cases = {"one-weld-had-another-program": (edit(judged, other_program), "each-robot-did-what-the-answers-say"),
             "one-permit-names-another-program": (edit("sindri/permits.jsonl", other_permit), "each-robot-did-what-the-answers-say"),
             "one-weld-is-gone": (edit(judged, lambda lines: [x for x in lines if not of_number_two(x)]), "no-weld-is-missing")}

    def run(name):
        damage, broken = cases[name]
        shutil.copytree(recording, out / name)
        damage(out / name)
        said = check(a, out / name)[broken]
        shutil.rmtree(out / name)
        return "control-" + name, said is False

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        return dict(pool.map(run, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--telemetry-port", type=int, default=1897)
    p.add_argument("--sim-port", type=int, default=48416)
    p.add_argument("--kafka-port", type=int, default=9097)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E33(a)
    try:
        stack.up()
        stack.story()
    finally:
        stack.down()
    recording = stack.recording
    files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
    write(recording / "recording.json", {"id": "E33", "files": files})
    cases = {**check(a, recording), **controls(a, recording, a.out / "controls")}
    outcome = all(v is True for v in cases.values())
    report = {"id": "E33", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "robots": worked_out(recording), "welds": len(tightenings(recording)),
              "messages": load(recording / "capture-report.json")["counts"]["ot.messages"], "jarSha256": {n: digest(j) for n, j in stack.jar.items() if j.exists()}}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
