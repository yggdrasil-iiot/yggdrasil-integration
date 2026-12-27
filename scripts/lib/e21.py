"""E21: every value read from a tag, every command to it and every change nobody commanded, on one time axis.

    python scripts/lib/e21.py --src work/src --out work/e21 [--broker-port 1889] [--sim-port 48404] [--kafka-port 9094]

Runs with an interpreter that has Sindri installed. Bifrost, Muninn and Forseti's bridge must be built under <src>. Live:
the stack of E15 (broker, simulator, Heimdall, Sindri, the tool's controller), and two Muninns that read nutrunner 1 and
publish it, Kafka and Forseti's bridge that records it. The car UNIT0000000000001, an SUV, stands at the tool with TP-10 selected.

  1. The controller asks for TP-17 without a work order. Heimdall refuses it.
  2. Sindri issues the permit and co-signs; Heimdall selects TP-17.
  3. Somebody at a maintenance panel, a second OPC UA client the server trusts, selects TP-10. Heimdall is not asked.

`gates tag-history` then reads the release, Heimdall's ledger and the recorded messages. Step 2 has to come out as explained
by its command, step 3 as not in the ledger, step 1 on the axis without a change. The tool's controller writes its own
record of the same tags once a second; the history has to agree with it. Every control changes one thing in a copy.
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
from e15 import COUNT, DEVICE, MEMBER, SELECTED, instant, now, read_lines

NS = "urn:bifrost:opcua:sim"
TAGS = {name: f"nsu={NS};s={node}" for name, node in (("process", SELECTED), ("count", COUNT), ("torque", MEMBER + ".Torque"))}
TARGETS = ("count", "process")
PANEL_URI = "urn:yggdrasil:maintenance-panel"
PUBLISHER = "definition-publisher"
# What each Muninn reads: the definition, the node whose components it is, the members.
FEEDS = {
    "tool-model": (MEMBER, {"Torque": "Double", "Running": "Boolean", "UnitId": "String", "VisitId": "String", "VisitPresent": "Boolean"}),
    "joining-management": (MEMBER + "/JoiningProcessManagement", {"SelectedJoiningProcessId": "String", "SelectionCount": "UInt32"}),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class E21(e15.Stack):
    def __init__(self, a):
        super().__init__(a)
        self.jar.update(muninn=a.src / "muninn/target/muninn.jar", bridge=a.src / "forseti/bridge/target/forseti-bridge.jar")
        self.kafka, self.definitions = None, self.work / "definitions"

    def governed(self, edge):
        panel = self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.EdgeIdentity", "--print-thumbprint", self.work / "panel-pki", PANEL_URI)
        return f"{edge},{panel.stdout.strip()}"

    def in_kafka(self, script, *argv):
        return self.run("docker", "exec", self.kafka, f"/opt/kafka/bin/{script}.sh", "--bootstrap-server", f"localhost:{self.a.kafka_port}", *argv)

    def up(self):
        image = json.loads((pathlib.Path(__file__).parents[2] / "stack-lock.json").read_text(encoding="utf-8"))["images"]["kafka"]
        name, port = f"yggdrasil-e21-kafka-{os.getpid()}", self.a.kafka_port
        settings = {"KAFKA_NODE_ID": 1, "KAFKA_PROCESS_ROLES": "broker,controller", "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@localhost:19093",
                    "KAFKA_LISTENERS": f"PLAINTEXT://:{port},CONTROLLER://:19093", "KAFKA_ADVERTISED_LISTENERS": f"PLAINTEXT://localhost:{port}",
                    "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT", "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
                    "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false", "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": 1,
                    "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": 1, "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": 1}
        self.run("docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:{port}", *(x for k, v in settings.items() for x in ("-e", f"{k}={v}")), image)
        self.kafka = name
        super().up()
        self.wait(lambda: "Kafka Server started" in self.run("docker", "logs", name).stdout, "Kafka is not ready", 90)
        for topic in ("ot.messages", "ot.sessions", "ot.dead-letter"):
            self.in_kafka("kafka-topics", "--create", "--topic", topic, "--partitions", "1", "--replication-factor", "1")
        self.start("bridge", "[BRIDGE] subscribed", "java", "-jar", self.jar["bridge"], "--mqtt", self.mqtt, "--kafka", f"localhost:{port}",
                   "--stop-file", self.work / "bridge.stop", "--run-record", self.work / "bridge-run.json")
        self.publish_definitions()
        for ref, (node, _) in FEEDS.items():
            self.start(f"muninn-{ref}", "session up", "java", "-jar", self.jar["muninn"], "feed", self.definitions, ref, "1.0.0", self.opcua, NS, node, self.mqtt,
                       e15.GROUP, f"feed-{ref}", "--hierarchy", self.work / "registry/mappings", "line2", "nutrunner1", "--session", "1000")
        self.wait(lambda: (self.work / "bridge.log").read_text(encoding="utf-8").count("[BRIDGE] session session-up") >= len(FEEDS), "the feeds are not up", 30)

    def publish_definitions(self):
        """The two definitions Muninn feeds, each signed by a publisher the definitions' own policy names."""
        source = self.work / "definition-source"
        (self.definitions / "identity").mkdir(parents=True)
        source.mkdir()
        key = self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", PUBLISHER, "--out", self.work / "keys").stdout.splitlines()[0]
        (self.definitions / "identity/authorized-keys.jsonl").write_text(key + "\n", encoding="utf-8", newline="\n")
        (self.definitions / "identity/activation-policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": [
            {"id": ref, "principal": PUBLISHER, "action": "publish", "target": "recipe-publication", "kind": "recipe-setpoints", "ref": ref} for ref in FEEDS]}), encoding="utf-8")
        for ref, (_, members) in FEEDS.items():
            (source / f"{ref}.json").write_text(json.dumps({"templateRef": ref, "version": "1.0.0", "members": [
                {"name": n, "type": t, "semanticId": f"urn:bifrost:sem:Tool/{n}", "range": None} for n, t in members.items()], "params": [], "conformsTo": None}),
                encoding="utf-8", newline="\n")
        git = ("git", "-C", source, "-c", "core.autocrlf=false", "-c", "user.name=e21", "-c", "user.email=e21@yggdrasil.invalid", "-c", "commit.gpgsign=false")
        for step in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "definitions")):
            self.run(*git, *step)
        for ref in FEEDS:
            self.run("java", "-jar", self.jar["gates"], "provenance", "publish", self.definitions, source, f"{ref}.json", ref, "1.0.0", "--kind", "recipe-setpoints",
                     "--by", PUBLISHER, "--by-key", self.key(PUBLISHER))

    def down(self):
        super().down()
        if self.kafka:
            subprocess.run(["docker", "stop", "-t", "2", self.kafka], capture_output=True)

    # -- the three steps -----------------------------------------------------------------------------

    def send(self, name, permit, co_signer):
        """Proposes TP-17, has it co-signed and publishes it; returns once Heimdall has answered."""
        proposal, command = self.propose(name, permit, co_signer)
        signed = self.work / f"{name}.signed.json"
        if co_signer == "sindri":
            if self.attest(proposal, signed).returncode != 0:
                raise RuntimeError("Sindri did not co-sign its own permit")
        else:
            self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.ProposalFixture", "cosign", proposal, signed, "--by", co_signer,
                     "--by-key", self.key(co_signer))
        self.steps[f"{name}Sent"] = now()
        self.gates("command", "publish", signed, "--broker", self.mqtt)
        self.wait(lambda: any(e["phase"] == "outcome" or e["outcome"] == "denied" for e in self.events(command)), f"Heimdall did not answer the {name} command")
        return command

    def story(self):
        steps = self.steps = {"begun": now()}
        for model, process in (("sedan", e15.BEFORE), ("suv", e15.ORDERED)):
            self.tell("define-product", f"-{model}", model=model, operations=[{"equipment": DEVICE, "joiningProcessId": process}])
        self.tell("receive-coils", happenedAt=now(), epcList=["urn:sindri:coil:C1"])
        self.tell("transform", "-press", happenedAt=now(), inputEPCList=["urn:sindri:coil:C1"], inputQuantityList=[], outputEPCList=["urn:sindri:panel:A1"], outputQuantityList=[])
        self.tell("transform", "-weld", happenedAt=now(), inputEPCList=["urn:sindri:panel:A1"], inputQuantityList=[], outputEPCList=["urn:sindri:unit:" + e15.UNIT],
                  outputQuantityList=[], model="suv")
        self.tell("create-order", orderId=e15.ORDER, unitId=e15.UNIT, model="suv", operations=[{"equipment": DEVICE, "joiningProcessId": e15.ORDERED}])
        self.tell("release-order", orderId=e15.ORDER)
        self.tell("arrive", unitId=e15.UNIT, station=e15.STATION, scannedAt=now())
        self.plant(f"stand {e15.UNIT} {e15.VISIT}")
        time.sleep(4)
        steps["refusedCmdId"] = self.send("refused", "none", "operator")
        time.sleep(3)
        self.tell("issue-permit", unitId=e15.UNIT, equipment=DEVICE)
        self.sindri("export", "--out", self.work / "records")
        permit = self.work / "permit.json"
        permit.write_bytes((self.work / "records/permits.jsonl").read_bytes().splitlines()[-1])
        steps["orderedCmdId"] = self.send("ordered", permit, "sindri")
        time.sleep(5)
        steps["panel"] = json.loads(self.run("java", "-cp", self.jar["heimdall"], pathlib.Path(__file__).with_name("Line2Panel.java"), self.opcua, self.work / "panel-pki",
                                             PANEL_URI, e15.BEFORE).stdout.splitlines()[-1])
        time.sleep(5)
        self.plant("leave")
        time.sleep(2)
        self.plant("stop")
        self.processes.pop("plant").wait(timeout=20)
        (self.work / "bridge.stop").touch()
        if self.processes.pop("bridge").wait(timeout=60) != 0:
            raise RuntimeError("the bridge failed")
        steps["ended"] = now()
        told = self.in_kafka("kafka-console-consumer", "--topic", "ot.messages", "--from-beginning", "--timeout-ms", "8000").stdout
        (self.recording / "samples").mkdir()
        (self.recording / "samples/ot.messages.jsonl").write_text("".join(x + "\n" for x in told.splitlines() if x), encoding="utf-8", newline="\n")
        shutil.copytree(self.work / "ledger", self.recording / "ledger")
        shutil.copytree(self.work / "registry", self.recording / "registry")
        self.sindri("export", "--out", self.work / "records-all")
        for name in ("occupancy", "permits", "genealogy"):
            shutil.copyfile(self.work / f"records-all/{name}.jsonl", self.recording / f"{name}.jsonl")
        for name in ("refused", "ordered"):
            shutil.copyfile(self.work / f"{name}.signed.json", self.recording / f"{name}.json")
        steps["definitions"] = {ref: digest(self.definitions / f"recipe/{ref}/1.0.0/recipe-setpoints.yaml") for ref in FEEDS}
        (self.recording / "steps.json").write_text(json.dumps(steps, indent=2) + "\n", encoding="utf-8", newline="\n")

    def without_effects(self):
        """The same release as E15 had it before 2.32.0: its link does not say what the Method changes."""
        bundle, registry = self.work / "bundle-silent", self.a.out / "registry-silent"
        shutil.copytree(self.work / "bundle", bundle)
        shutil.copytree(self.work / "registry/identity", registry / "identity")
        proposal = json.loads((bundle / "proposal.json").read_text(encoding="utf-8"))
        for f in proposal["files"]:
            if f["kind"] == "command-binding":
                path = bundle / f["path"]
                link = json.loads(path.read_text(encoding="utf-8"))
                del link["effects"]
                link["schemaVersion"] = "2.31.0"  # the version whose links do not have to say
                path.write_text(json.dumps(link), encoding="utf-8", newline="\n")
                f["sha256"] = digest(path)
        (bundle / "proposal.json").write_text(json.dumps(proposal), encoding="utf-8", newline="\n")
        submission = json.loads((bundle / "submission.json").read_text(encoding="utf-8"))
        submission.update(proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
        (bundle / "submission.json").write_text(json.dumps(submission), encoding="utf-8", newline="\n")
        signers = ("--by", "proposer", "--by-key", self.key("proposer"), "--approved-by", "approver", "--approved-by-key", self.key("approver"))
        self.gates("mapping", "approve", registry, bundle, "approval-silent", *signers)
        self.gates("mapping", "publish", registry, bundle, "line2-joining", "1.0.0", "--approval", "approval-silent", *signers)


# -- the history and its checks, over the recording alone ---------------------------------------------------


class History:
    def __init__(self, gates, folder, out, *tags):
        self.done = subprocess.run([str(x) for x in ("java", "-jar", gates, "tag-history", folder / "registry", "--stream", "line2", "--ledger", folder / "ledger",
                                                     "--samples", folder / "samples", *(y for t in tags for y in ("--tag", TAGS[t])), "--out", out)],
                                   capture_output=True, text=True, encoding="utf-8")
        self.code, self.refusal = self.done.returncode, self.done.stderr.strip()
        self.events = read_lines(out / "history.jsonl") if self.code < 2 else []
        self.manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8")) if self.code < 2 else {}

    def of(self, kind, tag):
        return [e["data"] for e in self.events if e["type"] == f"bifrost.tag-history.{kind}" and e["subject"] == TAGS[tag]]

    def verdicts(self, tag):
        return [c.get("verdict") for c in self.of("change", tag)]


def plain(value):
    return str(value).lower() if isinstance(value, bool) else str(value)


def read_by_the_controller(plant, node):
    """The values of a tag in the order the tool's own controller read them, repeats left out."""
    values = [plain(s["values"][node]["value"]) for s in plant]
    return [v for i, v in enumerate(values) if i == 0 or v != values[i - 1]]


def check(gates, folder, out):
    steps, plant = json.loads((folder / "steps.json").read_text(encoding="utf-8")), read_lines(folder / "plant.jsonl")
    h = History(gates, folder, out / "history")
    again, torque = History(gates, folder, out / "again"), History(gates, folder, out / "torque", "torque")
    if h.code == 2:
        return {"history-was-made": False, "refusal": h.refusal}
    panel = [instant(steps["panel"][k]) for k in ("before", "after")]
    changes = {t: h.of("change", t) for t in TARGETS}
    ordered = {t: [c for c in changes[t] if c.get("cmdId") == steps["orderedCmdId"]] for t in TARGETS}
    alone = {t: [c for c in changes[t] if c.get("verdict") == "not-in-ledger"] for t in TARGETS}
    commands = {t: {c["cmdId"]: c for c in h.of("command", t)} for t in TARGETS}
    applied = {t: commands[t].get(steps["orderedCmdId"], {}) for t in TARGETS}
    chain = {t: [c["from"] for c in changes[t][:1]] + [c["to"] for c in changes[t]] for t in TARGETS}
    return {
        "history-was-made": True,
        "judges-the-two-tags-the-method-changes": sorted(t["tag"] for t in h.manifest["tags"]) == sorted(TAGS[t] for t in TARGETS) and all("changes" in t for t in h.manifest["tags"]),
        "the-order-explains-its-change": all(len(x) == 1 and x[0]["verdict"] == "explained" for x in ordered.values())
            and (ordered["process"][0]["from"], ordered["process"][0]["to"]) == (e15.BEFORE, e15.ORDERED),
        "values-before-and-after-the-order": [(applied[t].get("before", {}).get("value"), applied[t].get("after", {}).get("value")) for t in TARGETS]
            == [("0", "1"), (e15.BEFORE, e15.ORDERED)],
        "the-panel-is-not-in-the-ledger": all(len(x) == 1 for x in alone.values()) and (alone["process"][0]["from"], alone["process"][0]["to"]) == (e15.ORDERED, e15.BEFORE)
            and all(instant(x[0]["after"]) <= panel[1] and panel[0] <= instant(x[0]["until"]) for x in alone.values()),
        "nothing-undecided": all(h.verdicts(t) == ["explained", "not-in-ledger"] for t in TARGETS) and h.code == 1,
        "the-refused-command-is-on-the-axis": all(commands[t].get(steps["refusedCmdId"], {}).get("outcome") == "denied" for t in TARGETS)
            and not any(c.get("cmdId") == steps["refusedCmdId"] for t in TARGETS for c in changes[t]),
        "agrees-with-the-controllers-own-record": all(chain[t] == read_by_the_controller(plant, node) for t, node in (("process", SELECTED), ("count", COUNT))),
        "changes-are-placed-within-two-seconds": all(c["resolutionMs"] <= 2000 for t in TARGETS for c in changes[t]),
        "readings-name-the-published-definition": {r.get("definitionSha256") for t in TARGETS for r in h.of("reading", t)} == {steps["definitions"]["joining-management"]},
        "torque-changes-and-is-not-judged": torque.code == 0 and torque.manifest["tags"][0].get("notJudged") == "not-a-target" and len(torque.of("change", "torque")) > 5
            and not any(torque.verdicts("torque")),
        "same-inputs-same-bytes": (out / "history/history.jsonl").read_bytes() == (out / "again/history.jsonl").read_bytes()
            and (out / "history/manifest.json").read_bytes() == (out / "again/manifest.json").read_bytes(),
    }


def edit_samples(change):
    def damage(folder):
        path = folder / "samples/ot.messages.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in change(read_lines(path))), encoding="utf-8", newline="\n")
    return damage


def edit_ledger(change):
    def damage(folder):
        path, = (folder / "ledger").rglob("*.jsonl")
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("".join(x + "\n" for x in change(lines)), encoding="utf-8", newline="\n")
    return damage


def reading(message, metric):
    return next((m for m in message["members"] if m["metric"] == metric), None)


def entry(lines, outcome):
    """The one line of the ledger with this outcome."""
    i, = [i for i, x in enumerate(lines) if json.loads(x)["event"]["outcome"] == outcome]
    return i


def before(cut):
    return lambda lines: [m for m in lines if m["publishTs"] < cut]


def controls(gates, recording, silent, out):
    """What the history says of a copy with one thing changed: name, the change, what has to come of it."""
    steps = json.loads((recording / "steps.json").read_text(encoding="utf-8"))
    panel = int(instant(steps["panel"]["before"]).timestamp() * 1000)

    def one_wrong_value(lines):
        m = [m for m in lines if (r := reading(m, "SelectedJoiningProcessId")) and r["value"] == e15.ORDERED][1]
        reading(m, "SelectedJoiningProcessId")["value"] = "TP-99"
        return lines

    def renumbered(lines):
        m = [m for m in lines if reading(m, "SelectedJoiningProcessId")][3]
        other = json.loads(json.dumps(m))
        reading(other, "SelectedJoiningProcessId")["value"] = "TP-99"
        return lines + [other]

    def without(outcome):
        return edit_ledger(lambda lines: lines[:entry(lines, outcome)] + lines[entry(lines, outcome) + 1:])

    def other_value(lines):
        i = entry(lines, "applied")
        x = json.loads(lines[i])
        x["event"]["observed"][0]["value"] = "TP-99"
        return lines[:i] + [json.dumps(x)] + lines[i + 1:]

    def no_observed(lines):
        i = entry(lines, "applied")
        x = json.loads(lines[i])
        del x["event"]["observed"]
        return lines[:i] + [json.dumps(x)] + lines[i + 1:]

    def older_release(folder):
        shutil.rmtree(folder / "registry")
        shutil.copytree(silent, folder / "registry")
        # The release has to have been in effect when the samples were read, so they are read an hour later.
        def later(lines):
            for m in lines:
                for r in m["members"]:
                    r.update(sourceTs=r["sourceTs"] + 3_600_000, serverTs=r["serverTs"] + 3_600_000)
            return lines
        edit_samples(later)(folder)

    refused = lambda h: h.code == 2 and "ledger-broken" in h.refusal
    truth = {t: ["explained", "not-in-ledger"] for t in TARGETS}
    found = lambda h: {t: h.verdicts(t) for t in TARGETS}
    original = History(gates, recording, out / "original")
    cases = {
        "until-the-panel-every-change-is-explained": (edit_samples(before(panel)), lambda h: h.code == 0 and found(h) == {t: ["explained"] for t in TARGETS}),
        "a-message-sent-twice-is-one-reading": (edit_samples(lambda lines: lines + lines), lambda h: h.events == original.events and h.manifest["repeatedMessages"] > 5),
        "control-one-number-two-values": (edit_samples(renumbered), lambda h: h.code == 2 and "repeats a sample number" in h.refusal),
        "control-a-reading-was-changed": (edit_samples(one_wrong_value), lambda h: found(h) != truth and h.verdicts("process").count("not-in-ledger") > 1),
        "control-the-value-after-was-changed": (edit_ledger(other_value), refused),
        "control-the-value-after-was-removed": (edit_ledger(no_observed), refused),
        "control-the-refusal-was-removed": (without("denied"), lambda h: found(h) == truth and not any(c["cmdId"] == steps["refusedCmdId"] for c in h.of("command", "process"))),
        "control-the-intent-was-removed": (without("reserved"), refused),
        "control-the-outcome-was-cut-off": (edit_ledger(lambda lines: lines[:entry(lines, "applied")]), lambda h: h.code == 1 and h.verdicts("process")[0] == "undecided"
                                            and h.of("change", "process")[0]["reason"] == "command-unconfirmed"),
        "control-the-ledger-is-missing": (lambda folder: [p.unlink() for p in (folder / "ledger").rglob("*.jsonl")],
                                          lambda h: h.code == 1 and all(c["reason"] == "ledger-incomplete" for t in TARGETS for c in h.of("change", t))),
        "control-the-release-does-not-say-what-the-method-changes": (older_release, lambda h: h.code == 1 and all(t["notJudged"] == "effects-undeclared" for t in h.manifest["tags"])),
    }

    def run(name):
        damage, holds = cases[name]
        copy = out / name / "recording"
        shutil.copytree(recording, copy)
        damage(copy)
        return name, bool(holds(History(gates, copy, out / name / "history", *(TARGETS if "release" in name else ()))))

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return dict(pool.map(run, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--broker-port", type=int, default=1889)
    p.add_argument("--sim-port", type=int, default=48404)
    p.add_argument("--kafka-port", type=int, default=9094)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E21(a)
    try:
        stack.up()
        stack.story()
        stack.without_effects()
    finally:
        stack.down()
    recording, gates = stack.recording, stack.jar["gates"]
    files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
    (recording / "recording.json").write_text(json.dumps({"id": "E21", "files": files}, indent=2) + "\n", encoding="utf-8", newline="\n")
    cases = check(gates, recording, a.out / "check")
    if cases.get("history-was-made"):
        cases.update(controls(gates, recording, a.out / "registry-silent", a.out / "controls"))
        shutil.copytree(a.out / "check/history", a.out / "history")
        shutil.copytree(a.out / "check/torque", a.out / "history-torque")
    messages = read_lines(recording / "samples/ot.messages.jsonl")
    judged = sum("verdict" in e["data"] for e in read_lines(a.out / "history/history.jsonl")) if (a.out / "history").exists() else 0
    outcome = judged > 0 and all(v is True for v in cases.values())
    report = {"id": "E21", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "messages": len(messages),
              "changesJudged": judged,
              "jarSha256": {n: digest(j) for n, j in stack.jar.items()}}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
