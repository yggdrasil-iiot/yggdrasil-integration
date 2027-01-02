"""E25: three cars at one tool, from a refused command to the cars a failed tool check concerns, in one recording.

    python scripts/lib/e25.py --src work/src --python <interpreter with the oracle> --out work/e25
        [--broker-port 1894] [--telemetry-port 1895] [--sim-port 48414] [--kafka-port 9095]

Runs with an interpreter that has Sindri installed. Bifrost, Muninn and Forseti must be built under <src>. Live: the stack of
E21 (Sindri, Heimdall, the simulator, the Muninn that reads the tool's joining process, its bridge), one Muninn per device of
line 2 with Forseti's own bridge on a second MQTT broker, one more Muninn that takes the tool's tightening results, which the simulator
sends as events, and Forseti's driver as the machines and the cars (scenarios/e25.json).

  1. UNIT0000000000001, an SUV, stands at station 1 while nutrunner 1 runs with the sedans' TP-10 selected. The controller asks
     for TP-17 without a work order, and Heimdall refuses it. Sindri issues the permit. The controller asks for TP-10 with it;
     Sindri does not co-sign, and Heimdall refuses that too. For TP-17 Sindri co-signs, and Heimdall selects it.
  2. UNIT0000000000002 stands there and the tool does not run.
  3. Once it has left, somebody selects TP-10 at the maintenance panel. Heimdall is not asked.
  4. UNIT0000000000003 stands there while the tool runs again.
  5. The tool fails its check. It is suspect from the arrival of the first car.
  6. The interval is narrowed: it is suspect from the arrival of the third car only.

Forseti judges the captured topics with the rule published for this run, and writes the lineage of that run. Forseti's
independent oracle judges the same capture. `gates tag-history` says of each change at the tool which command explains it.
While it runs, live.py keeps a folder next to the recording that only grows, for a viewer that looks on.
The checks read the recording alone, follow every verdict back to the definition files, the signed rule release and the
captured bytes, and are shown to fail on a copy with one thing changed.
"""

import argparse
import concurrent.futures
import datetime
import json
import pathlib
import shutil
import subprocess
import sys
import time

import e15
import e21
import live
from e15 import instant, now, read_lines
from e21 import TARGETS, digest

ROOT = pathlib.Path(__file__).parents[2]
# Two releases of one registry: "line2" says which command reaches the tool, this one how the cars are judged.
STREAM, TOOL = "line2-quality", e15.DEVICE
UNITS = [f"UNIT000000000000{n}" for n in (1, 2, 3)]
MODELS = {"synthetic-site:line2:station1": "station-model", "synthetic-site:line2:station2": "station-model", "synthetic-site:line2:station3": "station-model",
          TOOL: "tool-model", "synthetic-site:line2:station1:nutrunner2": "tool-model"}
# The rule Forseti ships waits twelve minutes for late data. This line's messages arrive within a second, so its rule waits 40 s.
WAIT = {"outOfOrdernessMs": 5000, "allowedLatenessMs": 40000, "enterToleranceMs": 2000, "leaveToleranceMs": 2000}
RULES = {"line2-attribution": "1.1.0", "line2-impact": "1.1.0"}
RELEASE = ("line2-rules", "1.1.0")
PLANT = "1.1.0"
COMMANDS = ("refused", "mismatched", "ordered")
JOINING = "joining-management"
# Tightening results come as events, not as values of the tool, so they have a device, a definition and a Muninn of their own.
RESULTS, RESULT_DEVICE, RESULT_EDGE = "joining-result", "synthetic-site:line2:station1:nutrunner1-joining", "feed-results"
RESULT_MS = 5000  # how long one tightening takes
RESULT_MEMBERS = {"ResultId": "String", "SequenceNumber": "String", "IsPartial": "Boolean", "IsSimulated": "Boolean", "ResultEvaluation": "Int32", "VehicleId": "String",
                  "JointId": "String", "ProgramId": "String", "ToolId": "String", "Torque": "Double", "TorqueLow": "Double", "TorqueHigh": "Double"}
JOINING_TOPICS = {"messages": "joining.messages", "sessions": "joining.sessions", "dead-letter": "joining.dead-letter"}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


class E25(e21.E21):
    visit, streams, units, commands = "V1", ("line2", STREAM), UNITS, COMMANDS
    results = ((RESULT_EDGE, RESULT_DEVICE),)
    group, stream, rule, result_model = "line2", STREAM, f"line2-attribution@{RULES['line2-attribution']}", RESULTS
    compared = (0,)  # exit codes of the comparison that are no error: 1 says that something differs

    def __init__(self, a):
        super().__init__(a)
        self.forseti = a.src / "forseti"
        self.jar.update(loop=self.forseti / "loop/target/forseti-loop.jar", forseti=self.forseti / "cli/target/forseti.jar",
                        confirm=a.src / "muninn/confirm/target/muninn-confirm.jar")
        self.servers, self.telemetry, self.telemetry_broker = f"localhost:{a.kafka_port}", f"tcp://localhost:{a.telemetry_port}", None
        self.sindri_keys = self.recording / "sindri/trusted-keys.jsonl"
        self.sindri_keys.parent.mkdir()
        self.registry, self.definitions = self.recording / "registry", self.recording / "definitions"
        self.scenario, self.routing = ROOT / f"scenarios/{type(self).__name__.lower()}.json", self.recording / "routing.json"
        self.scan, self.period = (str(load(self.scenario)[k]) for k in ("scanMs", "muninnPeriodMs"))
        self.sim_options = (f"-Dbifrost.sim.scanMs={self.scan}", f"-Dbifrost.sim.joiningResultMs={RESULT_MS}")
        self.intake = self.recording / "joining-intake.json"
        self.live = live.Live(self, ("mfg.occupancy", "quality.incidents"), JOINING_TOPICS["messages"], {TOOL: "samples-torque/tool.jsonl", RESULT_DEVICE: "joining/results.jsonl"})

    def java(self, jar, *argv, name=None, ok=(0,)):
        done = self.run("java", "-Xmx2g", "-jar", self.jar[jar], *argv, ok=ok)
        if name:
            (self.work / f"{name}.log").write_text(done.stdout + done.stderr, encoding="utf-8")
        return done.stdout

    # -- what is published before anything runs --------------------------------------------------------

    def joining_bundle(self, certificate):
        """The release of the commands, without its rule for incidents: one stream judges a tool, and here that is STREAM."""
        super().joining_bundle(certificate)
        bundle = self.work / "bundle"
        proposal = load(bundle / "proposal.json")
        for f in [f for f in proposal["files"] if f["kind"] == "impact-rule"]:
            (bundle / f["path"]).unlink()
            proposal["files"].remove(f)
        write(bundle / "proposal.json", proposal)
        submission = load(bundle / "submission.json")
        submission.update(proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
        write(bundle / "submission.json", submission)

    def publish_rules(self):
        """Forseti's rule set for line 2 with this line's waiting times, approved and published by two people."""
        bundle = self.work / "bundle-rules"
        shutil.copytree(self.forseti / "fixtures/registry/mappings/releases/line2-rules/1.0.0/payload", bundle)
        proposal = load(bundle / "proposal.json")
        self.add_device(bundle, proposal)
        for f in proposal["files"]:
            if f["id"] not in RULES:
                continue
            rule = load(bundle / f["path"])
            rule["version"] = f["version"] = RULES[f["id"]]
            if f["kind"] == "attribution-rule":
                rule["temporal"].update(WAIT)
                rule["equipmentRef"]["version"] = PLANT
            else:
                rule["attributionRuleRef"]["version"] = RULES["line2-attribution"]
            write(bundle / f["path"], rule)
            f["sha256"] = digest(bundle / f["path"])
        write(bundle / "proposal.json", proposal)
        submission = load(bundle / "submission.json")
        submission["context"]["equipment"].append({"id": RESULT_DEVICE.rpartition(":")[2], "label": "Joining results of nutrunner 1"})
        submission.update(streamId=STREAM, version=RELEASE[1], proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
        write(bundle / "submission.json", submission)

        self.gates("mapping", "approve", self.registry, bundle, "approval-e25", *self.signers())
        self.gates("mapping", "publish", self.registry, bundle, *RELEASE, "--approval", "approval-e25", *self.signers())
        # Whoever judges trusts the two people who signed, and nobody else.
        signed = (self.registry / "identity/authorized-keys.jsonl").read_text(encoding="utf-8").splitlines()[:2]
        (self.recording / "trusted-keys.jsonl").write_text("\n".join(signed) + "\n", encoding="utf-8", newline="\n")

    def add_device(self, bundle, proposal):
        """The device the tightening results come from, in the plant's hierarchy and in the register that is the evidence for it."""
        entry = {f["kind"]: f for f in proposal["files"] if f["id"] in ("line2-plant", "hierarchy-plant-register")}
        plant, register = (load(bundle / entry[k]["path"]) for k in ("equipment-hierarchy", "evidence-artifact"))
        device = RESULT_DEVICE.rpartition(":")[2]
        table = bundle / register["file"]["path"]
        text = table.read_text(encoding="utf-8") + f"{device},Joining results of nutrunner 1,WORKUNIT_11,station1\n"
        table.write_text(text, encoding="utf-8", newline="\n")
        register["file"]["sha256"] = digest(table)
        register["scope"].append(device)
        plant["nodes"].append({"equipmentInstanceId": device, "label": "Joining results of nutrunner 1", "equipmentLevel": "WORKUNIT_11", "parentEquipmentInstanceId": "station1",
                               "evidenceRefs": [{"artifactId": register["id"], "locator": {"kind": "text-line", "line": len(text.splitlines())}}]})
        for f, value in ((entry["equipment-hierarchy"], plant), (entry["evidence-artifact"], register)):
            value["version"] = f["version"] = PLANT
            write(bundle / f["path"], value)
            f["sha256"] = digest(bundle / f["path"])

    def members(self, ref):
        if ref == RESULTS:
            return json.dumps({"templateRef": ref, "version": "1.0.0", "members": [{"name": n, "type": t, "semanticId": f"urn:bifrost:sem:JoiningResult/{n}", "range": None}
                                                                                    for n, t in RESULT_MEMBERS.items()], "params": [], "conformsTo": None})
        if ref in e21.FEEDS and ref not in MODELS.values():
            return super().members(ref)
        return (self.forseti / f"fixtures/live/definitions/recipe/{ref}/1.0.0/recipe-setpoints.yaml").read_text(encoding="utf-8")

    # -- the stack -------------------------------------------------------------------------------------

    def controller(self):
        """Forseti's driver turns the tool on and says which car stands there."""

    def up(self):
        self.kafka_up(KAFKA_NUM_PARTITIONS=6)
        self.telemetry_broker = self.container_up("telemetry", "hivemq-ce", (self.a.telemetry_port, 1883), HIVEMQ_ALLOW_ALL_CLIENTS="true")
        e15.Stack.up(self)
        self.publish_rules()
        self.publish_definitions([*sorted(set(MODELS.values())), JOINING, RESULTS])
        write(self.recording / "deployment.json", {d: {"templateRef": m, "version": "1.0.0"} for d, m in MODELS.items()})
        shutil.copyfile(self.scenario, self.recording / "scenario.json")
        shutil.copyfile(ROOT / "scenarios/e25-joining-intake.json", self.intake)
        shutil.copyfile(self.forseti / "fixtures/recordings/smoke/routing.json", self.routing)  # the same five devices, over six partitions
        self.where = ("--registry", self.registry, "--definitions", self.definitions, "--deployment", self.recording / "deployment.json",
                      "--stream", STREAM, "--routing", self.routing)
        told = [x.split("\t") for x in self.java("loop", "deployment", *self.where, "--pins-out", self.work / "pins.json").splitlines()]
        self.tail, edges = next(int(x[1]) for x in told if x[0] == "tail-ms"), [x[1:] for x in told if x[0] == "edge"]
        self.result_definition = self.definitions / f"recipe/{RESULTS}/1.0.0/recipe-setpoints.yaml"
        write(self.work / "pins-bridge.json", {**load(self.work / "pins.json"), RESULT_DEVICE: digest(self.result_definition)})
        write(self.work / "joining-devices.json", [RESULT_DEVICE])
        self.kafka_ready()
        self.wait(lambda: "Started HiveMQ in" in self.container_log(self.telemetry_broker), "the second broker is not ready", 90)

        # The joining process of the tool. Forseti's bridge takes one definition per device, so this goes over the other broker.
        self.joining_up()
        self.java("loop", "topics", "--kafka", self.servers, name="topics")
        self.start("bridge", "[BRIDGE] subscribed", "java", "-jar", self.jar["bridge"], "--mqtt", self.telemetry, "--kafka", self.servers, "--client-id", "forseti-bridge",
                   "--pins", self.work / "pins-bridge.json", "--joining-devices", self.work / "joining-devices.json", "--routing", self.routing, "--stop-file", self.work / "bridge.stop", "--run-record", self.work / "bridge-run.json")
        for edge in edges:
            self.feed(*edge)
        self.results_up()
        devices = [*((e, d) for e, d, *_ in edges), *self.results]
        for edge, _ in devices:
            self.online(self.telemetry, edge)
        self.wait(lambda: all(f"[BRIDGE] session session-up {e} {d}" in (self.work / "bridge.log").read_text(encoding="utf-8") for e, d in devices),
                  "the feeds are not up", 60)
        # Forseti's preflight knows its own two placements only; the recorder refuses a capture that does not fit the scenario.

    def resends(self, edge, most="8388608", age="30m"):
        """The arguments of a Muninn that keeps what it reads until it is in Kafka."""
        return ("--reconnect", "--primary-host", f"host-{edge}", "--store", self.work / f"store-{edge}", "--store-max-bytes", most, "--store-max-age", age, "--confirm")

    def confirmer(self, name, broker, topics):
        """What tells the Muninns of a broker what the bridge beside it has written to Kafka."""
        self.start(name, "[CONFIRM]", "java", "-Xmx256m", "-jar", self.jar["confirm"], "--kafka", self.servers, "--mqtt", broker, "--lookback-ms", "3600000",
                   "--messages-topic", f"{topics}.messages", "--dead-letter-topic", f"{topics}.dead-letter", "--client-id", f"muninn-{name}")

    def online(self, broker, edge):
        """Says that the host is there, as a person does. Until then Muninn sends nothing."""
        self.java("muninn", "host", broker, "state", f"host-{edge}", "true", str(int(time.time() * 1000)))

    def feed(self, edge, device, ref, version, ns, node, instance, *more, broker=None, kept=()):
        self.start(f"muninn-{edge}", f"waiting for host host-{edge}", "java", "-Xmx256m", "-jar", self.jar["muninn"], "feed", self.definitions, ref, version,
                   self.opcua, ns, node, broker or self.telemetry, self.group, edge, "--hierarchy", self.registry / "mappings", self.stream, instance, "--session", self.period,
                   *self.resends(edge, *kept), *more)

    def results_up(self):
        """The Muninn that subscribes to the tool's results, and what tells every Muninn of this broker that a sample is in Kafka."""
        self.confirmer("confirm", self.telemetry, "ot")
        (edge, device), = self.results
        self.start("muninn-results", f"waiting for host host-{edge}", "java", "-Xmx256m", "-jar", self.jar["muninn"], "feed", self.definitions, self.result_model, "1.0.0",
                   self.opcua, "-", "-", self.telemetry, self.group, edge, "--hierarchy", self.registry / "mappings", self.stream, device.rpartition(":")[2],
                   "--session", self.period, *self.resends(edge, "50000000", "1h"), "--joining-results", self.intake)

    def joining_up(self):
        for topic in JOINING_TOPICS.values():
            self.in_kafka("kafka-topics", "--create", "--topic", topic, "--partitions", "1", "--replication-factor", "1")
        self.start("bridge-joining", "[BRIDGE] subscribed", "java", "-jar", self.jar["bridge"], "--mqtt", self.mqtt, "--kafka", self.servers, "--client-id", "joining-bridge",
                   *(x for name, topic in JOINING_TOPICS.items() for x in (f"--{name}-topic", topic)),
                   "--stop-file", self.work / "bridge-joining.stop", "--run-record", self.work / "bridge-joining-run.json")
        self.confirmer("confirm-joining", self.mqtt, "joining")
        edge = f"feed-{JOINING}"
        self.start(f"muninn-{JOINING}", f"waiting for host host-{edge}", "java", "-Xmx256m", "-jar", self.jar["muninn"], "feed", self.definitions, JOINING, "1.0.0", self.opcua, e21.NS,
                   e21.FEEDS[JOINING][0], self.mqtt, e15.GROUP, edge, "--hierarchy", self.registry / "mappings", "line2", "nutrunner1", "--session", "1000", *self.resends(edge))
        self.online(self.mqtt, edge)

    def down(self):
        super().down()
        self.container_down(self.telemetry_broker)

    # -- the run and its verdicts ----------------------------------------------------------------------

    def stop_bridge(self, name):
        (self.work / f"{name}.stop").touch()
        if self.processes.pop(name).wait(timeout=60) != 0 or load(self.work / f"{name}-run.json")["outcome"] != "stopped":
            raise RuntimeError(f"{name} failed")

    def sent(self, event, drive):
        """Waits until the driver has sent this arrival or departure, and returns it."""
        found = []

        def written():
            log = self.recording / "drive.jsonl"
            lines = log.read_text(encoding="utf-8").rpartition("\n")[0].splitlines() if log.exists() else []
            found[:] = [e for x in lines for e in json.loads(x)["sent"] if e.get("eventId") == event]
            return found or drive.done()

        self.wait(written, f"the driver did not send {event}", 120)
        if not found:
            drive.result()
            raise RuntimeError(f"the driver ended without {event}")
        return found[0]

    def follow(self, event, drive):
        """Tells Sindri of this arrival or departure once the driver has sent it."""
        e, op = self.sent(event, drive), event.partition("-")[2]
        at = datetime.datetime.fromtimestamp(e["eventTime"] / 1000, datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        self.tell(op, f"-{event}", unitId=e["unitId"], station=e["readPoint"], scannedAt=at)

    def line(self, drive):
        """What happens at the tool while the cars go through."""
        self.follow("V1-arrive", drive)
        time.sleep(2)
        self.steps["refusedCmdId"] = self.send("refused", "none", "operator")
        time.sleep(3)
        permit = self.permit(UNITS[0])
        proposal, command = self.propose("mismatched", permit, "sindri", e15.BEFORE)
        if self.attest(proposal, self.work / "unused.json").returncode == 0:
            raise RuntimeError("Sindri co-signed another program than the permit's")
        self.steps["mismatchedCmdId"] = self.publish("mismatched", command, shutil.copyfile(proposal, self.work / "mismatched.signed.json"))
        time.sleep(3)
        self.steps["orderedCmdId"] = self.send("ordered", permit, "sindri")
        self.follow("V1-depart", drive)
        self.steps["liveAtFirstDeparture"] = self.live.count()
        for event in ("V2-arrive", "V2-depart"):
            self.follow(event, drive)
        self.steps["panel"] = self.panel(e15.BEFORE)
        for event in ("V3-arrive", "V3-depart"):
            self.follow(event, drive)

    def story(self):
        steps = self.steps = {"begun": now()}
        log, capture = self.recording / "drive.jsonl", self.recording / "capture"
        self.live.start(ROOT / "stack-lock.json")
        self.orders(*self.units)
        self.sindri("export", "--out", self.work / "records")
        self.drive(log)
        steps["driven"] = now()
        time.sleep(self.tail / 1000 + 5)  # the rule keeps waiting for late data after the last event
        for bridge in ("bridge", "bridge-joining"):
            self.stop_bridge(bridge)
        self.live.finish()
        steps["captured"] = now()
        self.keep_line()
        self.judge(log, capture)
        histories(self.jar["gates"], self.recording, self.recording)
        steps["ended"] = now()
        write(self.recording / "steps.json", steps)

    def drive(self, log):
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            drive = pool.submit(self.java, "loop", "drive", "--kafka", self.servers, *self.where, "--scenario", self.scenario, "--opcua", self.opcua,
                                "--driver-client-id", "forseti-driver", "--log", log, name="drive")
            self.line(drive)
            drive.result()

    def keep_line(self):
        """What Sindri, Heimdall and the Muninn at the tool wrote, unchanged."""
        samples = self.recording / "samples"
        samples.mkdir()
        (samples / f"{JOINING_TOPICS['messages']}.jsonl").write_text(self.consumed(JOINING_TOPICS["messages"]), encoding="utf-8", newline="\n")
        for name in ("dead-letter", "sessions"):
            (self.recording / f"joining-{name}.jsonl").write_text(self.consumed(JOINING_TOPICS[name]), encoding="utf-8", newline="\n")
        shutil.copytree(self.work / "ledger", self.recording / "ledger")
        self.sindri("export", "--out", self.work / "records-all")
        for name in ("occupancy", "permits", "genealogy"):
            shutil.copyfile(self.work / f"records-all/{name}.jsonl", self.recording / f"sindri/{name}.jsonl")
        (self.recording / "commands").mkdir()
        for name in self.commands:
            shutil.copyfile(self.work / f"{name}.signed.json", self.recording / f"commands/{name}.json")

    def seal(self, log, capture, *injected):
        """Records the topics, and pins the release that is the head now. Returns the generation that will judge with it."""
        self.java("loop", "record", "--kafka", self.servers, *self.where, "--scenario", self.scenario, "--drive-log", log, "--out", capture,
                  "--name", type(self).__name__.lower(), "--report", self.recording / "capture-report.json", "--dead-letter", self.recording / "dead-letter.jsonl",
                  *(x for _, d in self.results for x in ("--joining-definition", f"{d}={self.result_definition}")), *injected, name="record")
        lock = self.recording / "capture-lock.json"
        for more in (("--write-lock",), ()):
            self.java("forseti", "recordings", "verify-capture", capture, "--lock", lock, "--registry", self.registry, *more, name="verify-capture")
        return json.loads(self.java("forseti", "generation", "new", "--state", self.work / "state", "--mappings", self.registry / "mappings", "--trusted-keys",
                                    self.recording / "trusted-keys.jsonl", "--stream", self.stream, "--rule", self.rule, "--recording", capture))["generation"]

    def judge(self, log, capture, *injected, generation=None):
        generation = generation or self.seal(log, capture, *injected)
        self.java("forseti", "run", "--engine", "core", "--recording", capture, "--registry", self.registry, "--state", self.work / "state", "--generation", generation,
                  "--out", self.recording / "judged", "--lineage", self.recording / "lineage.jsonl", "--lineage-kafka", f"kafka://{self.servers}", name="judge")
        compared = json.loads(self.java("forseti", "recordings", "compare", capture, "--registry", self.recording / "registry", "--trusted-keys",
                                        self.recording / "trusted-keys.jsonl", "--python", self.a.python,
                                        "--out", self.work / f"compare-{generation}", ok=self.compared))
        write(self.recording / "compare.json", compared)


# -- the checks, which read a recording and nothing that ran -------------------------------------------


class Lineage:
    """What Forseti's lineage checker says of a recording."""

    def __init__(self, a, folder, *more):
        done = subprocess.run([a.python, "-I", str(a.src / "forseti/scripts/check-lineage.py"), str(folder / "lineage.jsonl"), "--run", str(folder / "judged"),
                               "--recording", str(folder / "capture"), "--registry", str(folder / "registry"), "--definitions", str(folder / "definitions"), *more],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.code, self.said = done.returncode, done.stdout + done.stderr


def messages(folder, topic="ot.messages"):
    """What Forseti's capture has of this topic."""
    return [x["value"] for p in sorted((folder / "capture" / topic).glob("*.jsonl")) for x in read_lines(p)]


def gaps(sessions, but=()):
    """Where the bridge saw that a message of an edge did not reach it. This has the first ones after a birth too, which only_again cannot tell
    from what Muninn read before its host was there. Without one session-up there is nothing to go by."""
    if not any(e["kind"] == "session-up" for e in sessions):
        return ["no session-up"]
    return [e for e in sessions if e["kind"] == "seq-gap" and e["device"] not in but]


def only_again(rows, but=()):
    """The numbers of each stream that did not come at once: they came when they were sent again, or never. What Muninn read before its host was there does not count:
    it is older than the first number it sent at once. Sending again hides a loss on the way, and nobody cut anything here."""
    first, again = {}, {}
    for m in rows:
        if m.get("sampleSeq") is not None and m["device"] not in but:
            (again if m.get("isHistorical") else first).setdefault(m["sampleStream"], set()).add(m["sampleSeq"])
    late = {s: sorted(set(range(min(numbers), max(numbers | again.get(s, set())) + 1)) - numbers) for s, numbers in first.items()}
    return {s: numbers for s, numbers in {**{s: sorted(numbers) for s, numbers in again.items() if s not in first}, **late}.items() if numbers}


def journal(folder, name):
    """The rows of a journal in the order they were written. Rows without a key report progress."""
    lines = [x for p in sorted((folder / "judged/journals" / name).glob("*.jsonl")) for x in read_lines(p)]
    return [(x["key"], x["value"]["body"]) for x in lines if x["key"] is not None and "body" in x["value"]]


OUT, SEEN, HELD = "not-affected-within-scope", "affected-candidate", "insufficient-evidence"
# Per revision of the incident: what Forseti said of each car, each time it said something new.
STORY = [
    (1, [(SEEN, "equipment-activity"), (HELD, "basis-provisional"), (HELD, "basis-provisional")]),
    (1, [(SEEN, "equipment-activity"), (OUT, "no-equipment-activity"), (HELD, "basis-provisional")]),
    (2, [(OUT, "interval-narrowed"), (OUT, "interval-narrowed"), (HELD, "basis-provisional")]),
    (2, [(OUT, "interval-narrowed"), (OUT, "interval-narrowed"), (SEEN, "equipment-activity")]),
]


def check(a, folder):
    sets = [body for _, body in journal(folder, "forseti.affected-sets")]
    told = []
    for b in sets:
        row = (b["incident"]["revision"], [(u["status"], u["reason"]) for u in sorted(b["units"], key=lambda u: u["unitId"])])
        if not told or told[-1] != row:
            told.append(row)
    last = {key["unitId"]: body for key, body in journal(folder, "forseti.affected")}
    compared, captured = load(folder / "compare.json"), load(folder / "capture-report.json")
    lineage = Lineage(a, folder, "--trace", UNITS[2])
    return {
        "the-first-car-was-a-candidate-until-the-interval-was-narrowed": [cars[0] for _, cars in told] == [cars[0] for _, cars in STORY],
        "the-second-car-is-out-because-the-tool-did-not-run": (OUT, "no-equipment-activity") in [cars[1] for n, cars in told if n == 1],
        "only-the-third-car-is-left": {u: b["status"] for u, b in last.items()} == dict(zip(UNITS, (OUT, OUT, SEEN))),
        "every-step-of-the-verdicts": told == STORY and sets[-1]["coverage"]["settled"] is True,
        "the-verdict-names-the-visit": [b["visitRef"]["arrivalEventId"] for b in last[UNITS[2]]["basis"]] == ["V3-arrive"],
        "the-oracle-agrees": (compared["outcome"], compared["accepted"], compared["differences"], compared["oracleDigestMismatches"]) == ("equal", True, 0, 0)
            and compared["cuts"] == compared["cutsCompared"] > 0 and compared["groundTruth"]["ok"] is True and compared["keysAtLastCut"]["forseti.affected"] == 3
            and compared["keysAtLastCut"]["forseti.joining-results"] == len(joining_rows(folder)),
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0 and captured["counts"]["ot.messages"] > 1000,
        "no-joining-process-was-refused": read_lines(folder / "joining-dead-letter.jsonl") == [],
        "every-number-arrived-the-first-time": only_again([*messages(folder), *read_lines(folder / f"samples/{JOINING_TOPICS['messages']}.jsonl")]) == {},
        "no-message-was-lost-on-the-way": gaps(messages(folder, "ot.sessions")) + gaps(read_lines(folder / "joining-sessions.jsonl")) == [],
        "the-lineage-holds": lineage.code == 0,
        "the-lineage-leads-to-the-definition-and-the-rules": all(x in lineage.said for x in (f"{TOOL}: tool-model 1.0.0", f"{RELEASE[0]} {RELEASE[1]}", f"signed head {STREAM}")),
    }


def joining_rows(folder):
    """What Forseti wrote of the tightening results: the last row of every key."""
    return {json.dumps(key, sort_keys=True): (key, body) for key, body in journal(folder, "forseti.joining-results")}


def tightenings(folder):
    """Forseti's row and the members of every tightening result, in the order of their numbers."""
    found = []
    for key, body in joining_rows(folder).values():
        if key["kind"] == "result":
            used, = [c for c in body["contents"] if c["used"]]
            found.append({"row": body, "at": datetime.datetime.fromtimestamp(used["eventTimes"][0] / 1000, datetime.UTC), "resultId": key["resultId"],
                          **{m["name"]: m["value"] for m in used["members"]}})
    return sorted(found, key=lambda r: int(r["SequenceNumber"]))


def check_results(folder, history):
    """Each tightening result against the cars, the tag history and the tool's own values, which came another way."""
    results, others = tightenings(folder), [(k["kind"], b) for k, b in joining_rows(folder).values() if k["kind"] != "result"]
    of = {u: [r for r in results if r["VehicleId"] == u] for u in UNITS}
    changes = history.of("change", "process")

    def programs(at):
        """What the tag history allows as the program at that instant: one, or two between two readings."""
        value = changes[0]["from"] if changes else None
        for c in changes:
            if at >= instant(c["until"]):
                value = c["to"]
            elif at > instant(c["after"]):
                return {c["from"], c["to"]}
        return {value}

    torque = {m["sourceTs"]: m["value"] for p in sorted((folder / "capture/ot.messages").glob("*.jsonl")) for x in read_lines(p) if x["key"] == TOOL
              for m in x["value"]["members"] if m["metric"] == "Torque"}
    read = [(r, torque.get(r["row"]["contents"][0]["eventTimes"][0])) for r in results]
    coverage = [b for k, b in others if k == "coverage"]
    intake = [b for k, b in others if k == "intake"]
    return {
        "every-tightening-is-given-to-the-visit-of-its-car": len(of[UNITS[0]]) >= 5 and not of[UNITS[1]] and len(of[UNITS[2]]) >= 2 and len(results) == sum(map(len, of.values()))
            and all(r["row"]["state"] == "attributed" and r["row"]["attributedTo"]["arrivalEventId"] == f"V{UNITS.index(r['VehicleId']) + 1}-arrive" for r in results),
        "no-tightening-is-missing": [int(r["SequenceNumber"]) for r in results] == list(range(1, len(results) + 1)) and len(coverage) == 1 and coverage[0]["sequenceGaps"] == []
            and all(not s[k] for s in coverage[0]["streams"] for k in ("missing", "conflicts", "notUnderstood", "late"))
            and {b["entry"] for b in intake} == {"opened"} and {b["configSha256"] for b in intake} == {digest(folder / "joining-intake.json")},
        "each-tightening-used-the-program-the-history-has": all(r["ProgramId"] in programs(r["at"]) for r in results)
            and of[UNITS[0]][-1]["ProgramId"] == e15.ORDERED and {r["ProgramId"] for r in of[UNITS[2]]} == {e15.BEFORE},
        "each-tightening-has-the-torque-the-tool-showed": all(seen in (None, r["Torque"]) for r, seen in read) and sum(seen is not None for _, seen in read) * 2 > len(read)
            and all((r["ResultEvaluation"] == "1") == (r["TorqueLow"] <= r["Torque"] <= r["TorqueHigh"]) for r in results),
    }


def histories(gates, folder, out):
    """Bifrost's history of the tags the Method changes, and of the torque, which Forseti's capture has."""
    torque = out / "torque-samples.jsonl"
    rows = [x["value"] for p in sorted((folder / "capture/ot.messages").glob("*.jsonl")) for x in read_lines(p) if x["key"] == TOOL]
    out.mkdir(exist_ok=True)
    torque.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8", newline="\n")
    made = e21.History(gates, folder, out / "history"), e21.History(gates, folder, out / "history-torque", "torque", samples=torque)
    torque.unlink()
    return made


def check_line(gates, folder, out):
    """The commands, the tool and the cars: who changed the joining process, and which car stood there."""
    steps, (h, torque) = load(folder / "steps.json"), histories(gates, folder, out)
    ledger = [x["event"] for p in sorted((folder / "ledger").rglob("*.jsonl")) for x in read_lines(p)]
    said = {name: [(e["outcome"], (e.get("reason") or "").split(":")[0]) for e in ledger if e["cmdId"] == steps[f"{name}CmdId"]] for name in COMMANDS}
    sent = [e for x in read_lines(folder / "drive.jsonl") for e in x["sent"] if "bizStep" in e]
    at = {e["eventId"]: datetime.datetime.fromtimestamp(e["eventTime"] / 1000, datetime.UTC) for e in sent}
    applied = [instant(e["at"]) for e in ledger if e["cmdId"] == steps["orderedCmdId"] and e["outcome"] == "applied"]
    permits = read_lines(folder / "sindri/permits.jsonl")
    seen = lambda rows: sorted((e["bizStep"], e["readPoint"], e["unitId"], e["eventTime"]) for e in rows)
    changes = {t: h.of("change", t) for t in TARGETS}
    process = [(c["verdict"], c["from"], c["to"]) for c in changes["process"]]
    alone = [c for t in TARGETS for c in changes[t] if c["verdict"] == "not-in-ledger"]
    panel = [instant(steps["panel"][k]) for k in ("before", "after")]
    return {
        **check_results(folder, h),
        "the-command-without-an-order-was-refused": said["refused"] == [("denied", "command.workorder.required")],
        "the-command-for-another-program-was-refused": said["mismatched"] == [("denied", "command.workorder.mismatch")],
        "nothing-else-reached-heimdall": {e["cmdId"] for e in ledger} == {steps[f"{name}CmdId"] for name in COMMANDS},
        "the-order-was-applied-while-the-first-car-stood-there": [o for o, _ in said["ordered"]] == ["reserved", "applied"] and at["V1-arrive"] < applied[0] < at["V1-depart"]
            and len(permits) == 1,
        "each-change-at-the-tool-is-explained-or-named": process == [("explained", e15.BEFORE, e15.ORDERED), ("not-in-ledger", e15.ORDERED, e15.BEFORE)]
            and all(h.verdicts(t) == ["explained", "not-in-ledger"] for t in TARGETS),
        "the-panel-changed-it-between-the-second-car-and-the-third": len(alone) == 2 and at["V2-depart"] < panel[0] and panel[1] < at["V3-arrive"]
            and all(instant(c["after"]) <= panel[1] and panel[0] <= instant(c["until"]) for c in alone),
        "sindri-saw-the-same-visits": len(sent) == 6 and seen(sent) == seen(x["data"] for x in read_lines(folder / "sindri/occupancy.jsonl")),
        "the-readings-name-the-published-definition": {r.get("definitionSha256") for t in TARGETS for r in h.of("reading", t)}
            == {digest(folder / f"definitions/recipe/{JOINING}/1.0.0/recipe-setpoints.yaml")},
        "the-history-comes-out-the-same-again": h.code == 1 and all((folder / d / n).read_bytes() == (out / d / n).read_bytes()
            for d in ("history", "history-torque") for n in ("history.jsonl", "manifest.json")),
        "the-torque-is-read-and-not-judged": torque.code == 0 and len(torque.of("change", "torque")) > 20 and not any(torque.verdicts("torque")),
    }


def live_control(folder, recording, steps, out):
    """A live folder that has lost one line is not the recording any more."""
    copy = out / "control-the-live-folder-lost-a-line"
    shutil.copytree(folder, copy)
    path = copy / "history/history.jsonl"
    path.write_text("".join(path.read_text(encoding="utf-8").splitlines(keepends=True)[:-1]), encoding="utf-8", newline="\n")
    said = live.check(copy, recording, steps)["the-live-folder-says-what-the-recording-says"]
    shutil.rmtree(copy)
    return {copy.name: said == {"history": False}}


def line_controls(gates, recording, out):
    """A check of the line has to fail on a copy with one thing changed."""
    def edit(path, change):
        def damage(folder):
            file, = folder.glob(path)
            file.write_text("".join(json.dumps(x) + "\n" for x in change(read_lines(file))), encoding="utf-8", newline="\n")
        return damage

    def other_reason(lines):
        next(x for x in lines if x["event"]["outcome"] == "denied")["event"]["reason"] = "command.signature"
        return lines

    def other_car(lines):
        lines[0]["data"]["unitId"] = UNITS[1]
        return lines

    def other_program(lines):
        for x in lines:
            for c in (x["value"].get("body") or {}).get("contents", ()) if x["key"] else ():
                next(m for m in c["members"] if m["name"] == "ProgramId")["value"] = "TP-99"
        return lines

    def one_missing(lines):
        """Without the results of number 2."""
        two = lambda x: x["key"] and any({"name": "SequenceNumber", "type": "String", "value": "2"} in c["members"] for c in (x["value"].get("body") or {}).get("contents", ()))
        return [x for x in lines if not two(x)]

    panel = int(instant(load(recording / "steps.json")["panel"]["before"]).timestamp() * 1000)
    judged = "judged/journals/forseti.joining-results/0.jsonl"  # the partition of station 1; the others have no result
    cases = {
        "each-tightening-used-the-program-the-history-has": edit(judged, other_program),
        "no-tightening-is-missing": edit(judged, one_missing),
        "the-command-without-an-order-was-refused": edit("ledger/**/*.jsonl", other_reason),
        "sindri-saw-the-same-visits": edit("sindri/occupancy.jsonl", other_car),
        "each-change-at-the-tool-is-explained-or-named": edit("samples/*.jsonl", lambda lines: [m for m in lines if m["publishTs"] < panel]),
    }

    def run(name):
        copy = out / name
        shutil.copytree(recording, copy)
        cases[name](copy)
        return "control-" + name, check_line(gates, copy, out / f"{name}-history")[name] is False

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        return dict(pool.map(run, cases))


def controls(a, recording, out):
    """The lineage of a copy with one thing changed has to break, at the link that was changed."""
    def edit(name, old, new):
        def damage(folder):
            path = next(p for p in sorted(folder.glob(name)) if old in p.read_bytes())
            path.write_bytes(path.read_bytes().replace(old, new, 1))
        return damage

    cases = {
        "control-the-definition-was-changed": (edit("definitions/recipe/tool-model/1.0.0/recipe-setpoints.yaml", b"{", b"{ "), "the definition bytes are not"),
        "control-the-captured-visits-were-changed": (edit("capture/mfg.occupancy/*.jsonl", UNITS[2].encode(), UNITS[1].encode()), "the captured bytes are not those of the manifest"),
        "control-the-release-is-another-one": (edit("registry/mappings/heads/line2-quality.json", b"1.1.0", b"1.2.0"), "the head file is not the one named"),
        "control-the-signed-head-was-changed": (edit("registry/mappings/head-attestations/line2-quality.dsse.json", b"{", b"{ "), "the head attestation is not the one named"),
        "control-a-verdict-was-changed": (edit("judged/journals/forseti.affected/*.jsonl", SEEN.encode(), OUT.encode()), "the outputs are not the journals the run wrote"),
        "control-the-judgement-names-other-pins": (edit("judged/run.json", b'"tool-model"', b'"station-model"'), "the event's pins are not those of run.json"),
    }

    def run(name):
        damage, broken = cases[name]
        copy = out / name
        shutil.copytree(recording, copy)
        damage(copy)
        lineage = Lineage(a, copy)
        shutil.rmtree(copy)
        return name, lineage.code == 1 and broken in lineage.said

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        return dict(pool.map(run, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--broker-port", type=int, default=1894)
    p.add_argument("--telemetry-port", type=int, default=1895)
    p.add_argument("--sim-port", type=int, default=48414)
    p.add_argument("--kafka-port", type=int, default=9095)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E25(a)
    try:
        stack.up()
        stack.story()
    finally:
        stack.down()
    recording, gates = stack.recording, stack.jar["gates"]
    files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
    write(recording / "recording.json", {"id": "E25", "files": files})
    cases = {**check_line(gates, recording, a.out / "history-again"), **check(a, recording), **line_controls(gates, recording, a.out / "controls"),
             **controls(a, recording, a.out / "controls"), **live.check(stack.live.folder, recording, stack.steps),
             **live_control(stack.live.folder, recording, stack.steps, a.out / "controls")}
    if stack.live.errors:
        print("live:", *stack.live.errors, sep="\n  ", file=sys.stderr)
    outcome = all(v is True for v in cases.values())
    report = {"id": "E25", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "messages": load(recording / "capture-report.json")["counts"]["ot.messages"],
              "jarSha256": {n: digest(j) for n, j in stack.jar.items()}}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
