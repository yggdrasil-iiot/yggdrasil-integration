"""E25: three cars at one tool, a failed tool check, and which of the cars it concerns, from the machine to the verdict.

    python scripts/lib/e25.py --src work/src --python <interpreter with the oracle> --out work/e25
        [--broker-port 1894] [--sim-port 48414] [--kafka-port 9095]

Runs with an interpreter that has cryptography installed. Bifrost, Muninn and Forseti must be built under <src>. Live: the
broker and Kafka images stack-lock.json names, Bifrost's simulator, one Muninn per device of line 2, Forseti's bridge, and
Forseti's driver as the machines and the cars (scenarios/e25.json).

  1. UNIT0000000000001 stands at station 1 while nutrunner 1 runs.
  2. UNIT0000000000002 stands there and the tool does not run.
  3. UNIT0000000000003 stands there while the tool runs again.
  4. The tool fails its check. It is suspect from the arrival of the first car.
  5. The interval is narrowed: it is suspect from the arrival of the third car only.

Forseti judges the captured topics with the rule published for this run, and writes the lineage of that run. Forseti's
independent oracle judges the same capture. The checks read the recording alone, follow every verdict back to the definition
files, the signed rule release and the captured bytes, and are shown to fail on a copy with one thing changed.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import e15
from e15 import now, read_lines

ROOT = pathlib.Path(__file__).parents[2]
STREAM, TOOL = "line2", "synthetic-site:line2:station1:nutrunner1"
UNITS = [f"UNIT000000000000{n}" for n in (1, 2, 3)]
PUBLISHER = "definition-publisher"
MODELS = {"synthetic-site:line2:station1": "station-model", "synthetic-site:line2:station2": "station-model", "synthetic-site:line2:station3": "station-model",
          TOOL: "tool-model", "synthetic-site:line2:station1:nutrunner2": "tool-model"}
# The rule Forseti ships waits twelve minutes for late data. This line's messages arrive within a second, so its rule waits 40 s.
WAIT = {"outOfOrdernessMs": 5000, "allowedLatenessMs": 40000, "enterToleranceMs": 2000, "leaveToleranceMs": 2000}
RULES = {"line2-attribution": "1.1.0", "line2-impact": "1.1.0"}
RELEASE = ("line2-rules", "1.1.0")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


class E25(e15.Stack):
    def __init__(self, a):
        super().__init__(a)
        self.forseti = a.src / "forseti"
        del self.jar["heimdall"]  # no command is sent here
        self.jar.update(muninn=a.src / "muninn/target/muninn.jar", bridge=self.forseti / "bridge/target/forseti-bridge.jar",
                        loop=self.forseti / "loop/target/forseti-loop.jar", forseti=self.forseti / "cli/target/forseti.jar")
        self.kafka, self.containers = f"localhost:{a.kafka_port}", []
        self.registry, self.definitions = self.recording / "registry", self.recording / "definitions"
        self.scenario, self.routing = ROOT / "scenarios/e25.json", self.recording / "routing.json"

    def java(self, jar, *argv, name=None):
        done = self.run("java", "-Xmx2g", "-jar", self.jar[jar], *argv)
        if name:
            (self.work / f"{name}.log").write_text(done.stdout + done.stderr, encoding="utf-8")
        return done.stdout

    # -- what is published before anything runs --------------------------------------------------------

    def keygen(self, *who):
        return "".join(self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", w, "--out", self.work / "keys").stdout.splitlines()[0]
                       + "\n" for w in who)

    def publish_rules(self):
        """Forseti's rule set for line 2 with this line's waiting times, approved and published by two people."""
        bundle = self.work / "bundle"
        shutil.copytree(self.forseti / "fixtures/registry/mappings/releases/line2-rules/1.0.0/payload", bundle)
        proposal = load(bundle / "proposal.json")
        for f in proposal["files"]:
            if f["id"] not in RULES:
                continue
            rule = load(bundle / f["path"])
            rule["version"] = f["version"] = RULES[f["id"]]
            if f["kind"] == "attribution-rule":
                rule["temporal"].update(WAIT)
            else:
                rule["attributionRuleRef"]["version"] = RULES["line2-attribution"]
            write(bundle / f["path"], rule)
            f["sha256"] = digest(bundle / f["path"])
        write(bundle / "proposal.json", proposal)
        submission = load(bundle / "submission.json")
        submission.update(version=RELEASE[1], proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
        write(bundle / "submission.json", submission)

        (self.registry / "identity").mkdir(parents=True)
        keys = self.keygen("proposer", "approver")
        for path in (self.registry / "identity/authorized-keys.jsonl", self.recording / "trusted-keys.jsonl"):
            path.write_text(keys, encoding="utf-8", newline="\n")
        write(self.registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": f"{who}-{action}", "principal": who, "action": action, "target": "mapping-publication", "kind": "mapping-release", "ref": STREAM}
            for who, action in (("proposer", "publish"), ("approver", "approve"))]})
        signers = ("--by", "proposer", "--by-key", self.key("proposer"), "--approved-by", "approver", "--approved-by-key", self.key("approver"))
        self.gates("mapping", "approve", self.registry, bundle, "approval-e25", *signers)
        self.gates("mapping", "publish", self.registry, bundle, *RELEASE, "--approval", "approval-e25", *signers)

    def publish_definitions(self):
        """The two definitions the Muninns feed, signed by a publisher the definitions' own policy names."""
        source, refs = self.work / "definition-source", sorted(set(MODELS.values()))
        (self.definitions / "identity").mkdir(parents=True)
        source.mkdir()
        (self.definitions / "identity/authorized-keys.jsonl").write_text(self.keygen(PUBLISHER), encoding="utf-8", newline="\n")
        write(self.definitions / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": r, "principal": PUBLISHER, "action": "publish", "target": "recipe-publication", "kind": "recipe-setpoints", "ref": r} for r in refs]})
        for r in refs:
            shutil.copyfile(self.forseti / f"fixtures/live/definitions/recipe/{r}/1.0.0/recipe-setpoints.yaml", source / f"{r}.json")
        git = ("git", "-C", source, "-c", "core.autocrlf=false", "-c", "user.name=e25", "-c", "user.email=e25@yggdrasil.invalid", "-c", "commit.gpgsign=false")
        for step in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "definitions")):
            self.run(*git, *step)
        for r in refs:
            self.run("java", "-jar", self.jar["gates"], "provenance", "publish", self.definitions, source, f"{r}.json", r, "1.0.0", "--kind", "recipe-setpoints",
                     "--by", PUBLISHER, "--by-key", self.key(PUBLISHER))
        write(self.recording / "deployment.json", {d: {"templateRef": m, "version": "1.0.0"} for d, m in MODELS.items()})

    # -- the stack -------------------------------------------------------------------------------------

    def container(self, name, image, *argv):
        name = f"yggdrasil-e25-{name}-{os.getpid()}"
        self.run("docker", "run", "-d", "--rm", "--name", name, *argv, load(ROOT / "stack-lock.json")["images"][image])
        self.containers.append(name)
        return name

    def up(self):
        self.publish_rules()
        self.publish_definitions()
        shutil.copyfile(self.scenario, self.recording / "scenario.json")
        shutil.copyfile(self.forseti / "fixtures/recordings/smoke/routing.json", self.routing)  # the same five devices, over six partitions
        self.where = ("--registry", self.registry, "--definitions", self.definitions, "--deployment", self.recording / "deployment.json",
                      "--stream", STREAM, "--routing", self.routing)
        told = [x.split("\t") for x in self.java("loop", "deployment", *self.where, "--pins-out", self.work / "pins.json").splitlines()]
        self.tail, edges = next(int(x[1]) for x in told if x[0] == "tail-ms"), [x[1:] for x in told if x[0] == "edge"]
        s = load(self.scenario)
        self.scan, self.period = str(s["scanMs"]), str(s["muninnPeriodMs"])

        port = self.a.kafka_port
        broker = self.container("hivemq", "hivemq-ce", "-p", f"127.0.0.1:{self.a.broker_port}:1883", "-e", "HIVEMQ_ALLOW_ALL_CLIENTS=true")
        settings = {"KAFKA_NODE_ID": 1, "KAFKA_PROCESS_ROLES": "broker,controller", "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@localhost:19093",
                    "KAFKA_LISTENERS": f"PLAINTEXT://:{port},CONTROLLER://:19093", "KAFKA_ADVERTISED_LISTENERS": f"PLAINTEXT://localhost:{port}",
                    "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT", "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
                    "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false", "KAFKA_NUM_PARTITIONS": 6, "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": 1,
                    "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": 1, "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": 1}
        kafka = self.container("kafka", "kafka", "-p", f"127.0.0.1:{port}:{port}", *(x for k, v in settings.items() for x in ("-e", f"{k}={v}")))
        self.start("sim", "OPC-UA sim listening", "java", f"-Dbifrost.sim.scanMs={self.scan}", "-jar", self.jar["sim"], SIM_BIND_PORT=str(self.a.sim_port))
        self.wait(lambda: "Kafka Server started" in self.run("docker", "logs", kafka).stdout, "Kafka is not ready", 90)
        self.wait(lambda: "Started HiveMQ in" in self.run("docker", "logs", broker).stdout, "the broker is not ready", 90)
        self.java("loop", "topics", "--kafka", self.kafka, name="topics")
        self.start("bridge", "[BRIDGE] subscribed", "java", "-jar", self.jar["bridge"], "--mqtt", self.mqtt, "--kafka", self.kafka, "--client-id", "forseti-bridge",
                   "--pins", self.work / "pins.json", "--routing", self.routing, "--stop-file", self.work / "bridge.stop", "--run-record", self.work / "bridge-run.json")
        for edge, _, ref, version, ns, node, instance in edges:
            self.start(f"muninn-{edge}", f"waiting for host host-{edge}", "java", "-Xmx256m", "-jar", self.jar["muninn"], "feed", self.definitions, ref, version,
                       self.opcua, ns, node, self.mqtt, STREAM, edge, "--hierarchy", self.registry / "mappings", STREAM, instance, "--session", self.period,
                       "--primary-host", f"host-{edge}")
        for edge, *_ in edges:
            self.java("muninn", "host", self.mqtt, "state", f"host-{edge}", "true", str(int(time.time() * 1000)))
        self.wait(lambda: all(f"[BRIDGE] session session-up {e} {d}" in (self.work / "bridge.log").read_text(encoding="utf-8") for e, d, *_ in edges),
                  "the feeds are not up", 60)
        # Forseti's preflight knows its own two placements only; the recorder refuses a capture that does not fit the scenario.

    def down(self):
        for p in reversed(self.processes.values()):
            p.kill()
            p.wait()
        for name in self.containers:
            subprocess.run(["docker", "stop", "-t", "2", name], capture_output=True)
        shutil.rmtree(self.work / "keys", ignore_errors=True)  # private keys live for this run only

    # -- the run and its verdicts ----------------------------------------------------------------------

    def story(self):
        steps = {"begun": now()}
        drive, capture = self.recording / "drive.jsonl", self.recording / "capture"
        self.java("loop", "drive", "--kafka", self.kafka, *self.where, "--scenario", self.scenario, "--opcua", self.opcua, "--driver-client-id", "forseti-driver",
                  "--log", drive, name="drive")
        steps["driven"] = now()
        time.sleep(self.tail / 1000 + 5)  # the rule keeps waiting for late data after the last event
        (self.work / "bridge.stop").touch()
        if self.processes.pop("bridge").wait(timeout=60) != 0 or load(self.work / "bridge-run.json")["outcome"] != "stopped":
            raise RuntimeError("the bridge failed")
        steps["captured"] = now()
        self.java("loop", "record", "--kafka", self.kafka, *self.where, "--scenario", self.scenario, "--drive-log", drive, "--out", capture, "--name", "e25",
                  "--report", self.recording / "capture-report.json", "--dead-letter", self.recording / "dead-letter.jsonl", name="record")
        lock = self.recording / "capture-lock.json"
        for more in (("--write-lock",), ()):
            self.java("forseti", "recordings", "verify-capture", capture, "--lock", lock, "--registry", self.registry, *more, name="verify-capture")
        state, trusted = self.work / "state", ("--trusted-keys", self.recording / "trusted-keys.jsonl")
        made = json.loads(self.java("forseti", "generation", "new", "--state", state, "--mappings", self.registry / "mappings", *trusted, "--stream", STREAM,
                                    "--rule", f"line2-attribution@{RULES['line2-attribution']}", "--recording", capture))
        self.java("forseti", "run", "--engine", "core", "--recording", capture, "--registry", self.registry, "--state", state, "--generation", made["generation"],
                  "--out", self.recording / "judged", "--lineage", self.recording / "lineage.jsonl", "--lineage-kafka", f"kafka://{self.kafka}", name="judge")
        compared = json.loads(self.java("forseti", "recordings", "compare", capture, "--registry", self.registry, *trusted, "--python", self.a.python,
                                        "--out", self.work / "compare"))
        write(self.recording / "compare.json", compared)
        write(self.recording / "steps.json", steps)


# -- the checks, which read a recording and nothing that ran -------------------------------------------


class Lineage:
    """What Forseti's lineage checker says of a recording."""

    def __init__(self, a, folder, *more):
        done = subprocess.run([a.python, "-I", str(a.src / "forseti/scripts/check-lineage.py"), str(folder / "lineage.jsonl"), "--run", str(folder / "judged"),
                               "--recording", str(folder / "capture"), "--registry", str(folder / "registry"), "--definitions", str(folder / "definitions"), *more],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.code, self.said = done.returncode, done.stdout + done.stderr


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
            and compared["cuts"] == compared["cutsCompared"] > 0 and compared["groundTruth"]["ok"] is True and compared["keysAtLastCut"]["forseti.affected"] == 3,
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0 and captured["counts"]["ot.messages"] > 1000,
        "the-lineage-holds": lineage.code == 0,
        "the-lineage-leads-to-the-definition-and-the-rules": all(x in lineage.said for x in (f"{TOOL}: tool-model 1.0.0", f"{RELEASE[0]} {RELEASE[1]}", "signed head line2")),
    }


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
        "control-the-release-is-another-one": (edit("registry/mappings/heads/line2.json", b"1.1.0", b"1.2.0"), "the head file is not the one named"),
        "control-the-signed-head-was-changed": (edit("registry/mappings/head-attestations/line2.dsse.json", b"{", b"{ "), "the head attestation is not the one named"),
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
    recording = stack.recording
    files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
    write(recording / "recording.json", {"id": "E25", "files": files})
    cases = {**check(a, recording), **controls(a, recording, a.out / "controls")}
    outcome = all(v is True for v in cases.values())
    report = {"id": "E25", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "messages": load(recording / "capture-report.json")["counts"]["ot.messages"],
              "jarSha256": {n: digest(j) for n, j in stack.jar.items()}}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
