"""E15: a tool changes its joining process only on a work order, seen from the execution system to the machine.

    python scripts/lib/e15.py --src work/src --out work/e15 [--broker-port 1887] [--sim-port 48402]

Runs with an interpreter that has Sindri installed. Bifrost's jars must be built under <src>/bifrost. Live: the broker
image stack-lock.json names, Bifrost's simulator, a running Heimdall, Sindri, and Line2Plant.java as the tool's
controller. One car, UNIT0000000000001, an SUV, stands at nutrunner 1 with TP-10 selected, the sedans' program;
its order says TP-17.

  1. The line controller and a person both sign "select TP-17" without a work order. Heimdall refuses it.
  2. Sindri is asked to co-sign that same proposal and does not.
  3. Sindri issues the permit. The controller proposes the sedans' TP-10 with it. Sindri does not co-sign, the command
     goes out all the same, and Heimdall refuses it because the permit says TP-17.
  4. The controller proposes TP-17 with the permit, Sindri co-signs, Heimdall calls the Method.
  5. The controller asks for a second selection on the same permit. Sindri does not co-sign it.

What each system wrote goes unchanged into <out>/recording, with a SHA-256 of every file in recording.json. The checks
read that folder alone, and each check is shown to fail on a copy with one thing changed.
"""

import argparse
import base64
import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import load_der_public_key

UNIT, VISIT = "UNIT0000000000001", "visit-7"
STATION = "synthetic-site:line2:station1"
DEVICE, MEMBER = STATION + ":nutrunner1", "Line2/Station1/Nutrunner1"
SELECTED, COUNT = (f"{MEMBER}/JoiningProcessManagement.{n}" for n in ("SelectedJoiningProcessId", "SelectionCount"))
METHOD = f"nsu=urn:bifrost:opcua:sim;s={MEMBER}/JoiningProcessManagement.SelectJoiningProcess"
GROUP, EDGE = "Bifrost:Line2", "joining-edge-cmd"
BEFORE, ORDERED = "TP-10", "TP-17"
FILES = ("plant.jsonl", "commands.jsonl", "occupancy.jsonl", "permits.jsonl", "genealogy.jsonl", "blocked.json", "mismatched.json", "ordered.json", "trusted-keys.jsonl", "steps.json")


def now():
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def instant(text):
    whole, _, rest = text.rstrip("Z").partition(".")
    return datetime.datetime.fromisoformat(whole + "." + (rest + "000000")[:6] + "+00:00")


def read_lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


class Stack:
    """Everything that runs, and nothing else: what is started here is stopped here."""

    visit, streams, sim_options = VISIT, ("line2",), ()  # the visit the tool names, the streams two people publish, and options of the simulator
    plant_host = "localhost"  # where the simulator listens
    valid_for = "30"  # seconds that a proposed command is good for

    def __init__(self, a):
        self.a, self.processes, self.broker = a, {}, None
        self.work, self.recording = a.out / "run", a.out / "recording"
        self.registry, self.sindri_keys = self.work / "registry", self.recording / "trusted-keys.jsonl"
        for d in (self.work / "keys", self.work / "trust/trusted/certs", self.recording):
            d.mkdir(parents=True)
        self.bifrost, self.sindri_src = a.src / "bifrost", a.src / "sindri"
        self.jar = {n: self.bifrost / n / "target" / f"bifrost-{n}.jar" for n in ("gates", "heimdall", "sim")}
        self.opcua = f"opc.tcp://{self.plant_host}:{a.sim_port}"
        self.mqtt = f"tcp://localhost:{a.broker_port}"

    def run(self, *argv, ok=(0,), **env):
        done = subprocess.run([str(x) for x in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, **env})
        if done.returncode not in ok:
            raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}\n{done.stdout[-2000:]}{done.stderr[-2000:]}")
        return done

    def gates(self, *argv):
        return json.loads(self.run("java", "-jar", self.jar["gates"], *argv).stdout.splitlines()[-1])

    def start(self, name, ready, *argv, **env):
        log = open(self.work / f"{name}.log", "w", encoding="utf-8")
        self.processes[name] = subprocess.Popen([str(x) for x in argv], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, text=True,
                                                env={**os.environ, **env})
        self.wait(lambda: ready in (self.work / f"{name}.log").read_text(encoding="utf-8", errors="replace"), f"{name} is not ready", 90)

    def wait(self, condition, why, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            dead = [n for n, p in self.processes.items() if p.poll() is not None]
            if dead:
                raise RuntimeError(f"{why}: {dead} ended")
            time.sleep(0.2)
        raise RuntimeError(why)

    def plant(self, command):
        self.processes["plant"].stdin.write(command + "\n")
        self.processes["plant"].stdin.flush()

    # -- containers: what a site has already ----------------------------------------------------------

    def container_up(self, role, image, *ports, **settings):
        """Runs an image that stack-lock.json names, with (port of this host, port of the container). Returns the container's name."""
        reference = json.loads((pathlib.Path(__file__).parents[2] / "stack-lock.json").read_text(encoding="utf-8"))["images"][image]
        name = f"yggdrasil-{type(self).__name__.lower()}-{role}-{os.getpid()}"
        self.run("docker", "run", "-d", "--rm", "--name", name, *(x for ours, theirs in ports for x in ("-p", f"127.0.0.1:{ours}:{theirs}")),
                 *(x for k, v in settings.items() for x in ("-e", f"{k}={v}")), reference)
        return name

    def container_log(self, name):
        return self.run("docker", "logs", name).stdout

    def container_exec(self, name, *argv, stdin=False):
        """The command that runs this in the container."""
        return ["docker", "exec", *(("-i",) if stdin else ()), name, *argv]

    def container_address(self, name):
        """Where another container reaches this one."""
        return self.run("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name).stdout.strip()

    def container_down(self, name):
        if name:
            subprocess.run(["docker", "stop", "-t", "2", name], capture_output=True)

    def ledger(self):
        return sorted((self.work / "ledger/commands").rglob("*.jsonl"))

    def events(self, command_id):
        return [e["event"] for f in self.ledger() for e in read_lines(f) if e["event"].get("cmdId") == command_id]

    def key(self, who):
        return self.work / "keys" / f"{who}.key"

    # -- Sindri --------------------------------------------------------------------------------------

    def sindri(self, *verb, ok=(0,)):
        release = self.sindri_src / "fixtures/line2"
        return self.run(sys.executable, "-m", "sindri", "--data", self.work / "sindri", "--release", release, "--approval", release / "approval.dsse.json",
                        "--trusted-keys", self.sindri_keys, *verb, ok=ok)

    def tell(self, op, name="", **fields):
        path = self.work / "command.jsonl"
        path.write_text(json.dumps({"commandId": f"e15-{op}{name}", "receivedAt": now(), "op": op, **fields}) + "\n", encoding="utf-8", newline="\n")
        self.sindri("apply", path)

    def attest(self, proposal, out):
        return self.sindri("attest", proposal, "--as", "sindri", "--key", self.key("sindri"), "--out", out, ok=(0, 1))

    # -- the stack -----------------------------------------------------------------------------------

    def governed(self, edge):
        """The certificates the simulator lets call a Method: the edge's, and nobody else's."""
        return edge

    def signers(self):
        return "--by", "proposer", "--by-key", self.key("proposer"), "--approved-by", "approver", "--approved-by-key", self.key("approver")

    def controller(self):
        """The tool's own controller."""
        self.start("plant", "[PLANT] ready", "java", "-cp", self.jar["heimdall"], pathlib.Path(__file__).with_name("Line2Plant.java"), self.opcua,
                   self.recording / "plant.jsonl")

    def joining_bundle(self, certificate):
        """The release that the two people approve: the tool, its Method, and the server that this certificate is of."""
        self.run(sys.executable, self.bifrost / "scripts/line2-joining-bundle.py", self.work / "bundle", certificate)

    def up(self):
        registry, gates = self.registry, self.jar["gates"]
        (registry / "identity").mkdir(parents=True)
        lines = [self.run("java", "-cp", gates, "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", self.work / "keys").stdout.splitlines()[0]
                 for who in ("proposer", "approver", "line-controller", "operator", "sindri")]
        (registry / "identity/authorized-keys.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        # Sindri trusts the two who approved the release it reads, and the controller whose proposals it co-signs.
        fixture = (self.sindri_src / "fixtures/line2/trusted-keys.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.sindri_keys.write_text("\n".join(fixture + lines[2:]) + "\n", encoding="utf-8", newline="\n")

        def grant(who, action, target, kind, ref="line2"):
            return {"id": f"{who}-{action}-{ref}", "principal": who, "action": action, "target": target, "kind": kind, "ref": ref}

        (registry / "identity/activation-policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": [
            *(grant(who, action, "mapping-publication", "mapping-release", s) for s in self.streams for who, action in (("proposer", "publish"), ("approver", "approve"))),
            grant("line-controller", "propose_command", "command", "method"), grant("operator", "approve_command", "command", "method"),
            grant("sindri", "attest_work_order", "work-order", "urn:sindri:line2")]}), encoding="utf-8")
        (registry / "policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": [
            {"id": "select-joining-process", "principal": "line-controller", "target": {"group": GROUP, "edge": EDGE, "device": DEVICE},
             "command": METHOD, "constraint": {"type": "String", "allowed": [BEFORE, ORDERED]}}]}), encoding="utf-8")

        thumbprint = self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.EdgeIdentity", "--print-thumbprint", self.work / "edge-pki",
                              f"urn:bifrost:heimdall:{GROUP.replace(':', '-')}:{EDGE}").stdout.strip()
        self.broker = self.container_up("broker", "hivemq-ce", (self.a.broker_port, 1883), HIVEMQ_ALLOW_ALL_CLIENTS="true")
        certificate = self.work / "sim-server.der"
        self.start("sim", "OPC-UA sim listening", "java", *self.sim_options, "-jar", self.jar["sim"], SIM_BIND_HOST=self.plant_host, SIM_BIND_PORT=str(self.a.sim_port), SIM_REQUIRE_IDENTITY="on",
                   SIM_GOVERNED_THUMBPRINT=self.governed(thumbprint), SIM_SERVER_CERT_OUT=str(certificate))
        shutil.copy(certificate, self.work / "trust/trusted/certs")
        self.controller()
        self.joining_bundle(certificate)
        self.gates("mapping", "approve", registry, self.work / "bundle", "approval-e15", *self.signers())
        self.gates("mapping", "publish", registry, self.work / "bundle", "line2-joining", "1.0.0", "--approval", "approval-e15", *self.signers())
        self.wait(lambda: "Started HiveMQ in" in self.container_log(self.broker), "the broker is not ready", 90)
        self.start("heimdall", "[BRIDGE] ready", "java", "-jar", self.jar["heimdall"], MQTT_URL=self.mqtt, OPCUA_URL=self.opcua, SPB_GROUP=GROUP, SPB_EDGE=EDGE,
                   HEALTH_PORT="0", REGISTRY_PATH=str(registry), POLICY_PATH=str(registry / "policy.json"), COMMAND_LEDGER_PATH=str(self.work / "ledger"),
                   HEIMDALL_IDENTITY_DIR=str(self.work / "edge-pki"), HEIMDALL_SERVER_TRUST_DIR=str(self.work / "trust"),
                   REQUIRE_SIGNED_ACTIVATION="off", REQUIRE_SIGNED_COMMAND="off")

    def down(self):
        for p in reversed(self.processes.values()):
            p.kill()
            p.wait()
        self.container_down(self.broker)
        shutil.rmtree(self.work / "keys", ignore_errors=True)  # private keys live for this run only

    # -- the five steps ------------------------------------------------------------------------------

    def propose(self, name, permit, co_signer, process=ORDERED):
        out = self.work / f"{name}.json"
        made = self.gates("command", "propose-work-order", self.registry, "--stream", "line2", "--method", METHOD, "--process", process, "--visit", self.visit,
                          "--permit", permit, "--by", "line-controller", "--by-key", self.key("line-controller"), "--approved-by", co_signer,
                          "--valid-for", self.valid_for, "--out", out)
        return out, made["cmdId"]

    def models(self):
        for model, process in (("sedan", BEFORE), ("suv", ORDERED)):
            self.tell("define-product", f"-{model}", model=model, operations=[{"equipment": DEVICE, "joiningProcessId": process}])

    def orders(self, *units):
        """Two models with a joining process each, and a released order for every unit, all of them SUVs."""
        self.models()
        panels = [f"urn:sindri:panel:A{n}" for n in range(1, len(units) + 1)]
        self.tell("receive-coils", happenedAt=now(), epcList=["urn:sindri:coil:C1"])
        self.tell("transform", "-press", happenedAt=now(), inputEPCList=["urn:sindri:coil:C1"], inputQuantityList=[], outputEPCList=panels, outputQuantityList=[])
        for n, (unit, panel) in enumerate(zip(units, panels), 1):
            order = f"WO-{n:03d}"
            self.tell("transform", f"-weld-{unit}", happenedAt=now(), inputEPCList=[panel], inputQuantityList=[], outputEPCList=["urn:sindri:unit:" + unit],
                      outputQuantityList=[], model="suv")
            self.tell("create-order", f"-{unit}", orderId=order, unitId=unit, model="suv", operations=[{"equipment": DEVICE, "joiningProcessId": ORDERED}])
            self.tell("release-order", f"-{unit}", orderId=order)

    def permit(self, unit, name=""):
        """Sindri's work permit for this unit at the tool."""
        self.tell("issue-permit", name, unitId=unit, equipment=DEVICE)
        self.sindri("export", "--out", self.work / "records")
        permit = self.work / "permit.json"
        permit.write_bytes((self.work / "records/permits.jsonl").read_bytes().splitlines()[-1])
        return permit

    def story(self):
        steps = {"begun": now()}
        self.orders(UNIT)
        self.tell("arrive", unitId=UNIT, station=STATION, scannedAt=now())
        self.plant(f"stand {UNIT} {VISIT}")
        time.sleep(5)

        proposal, blocked = self.propose("blocked", "none", "operator")
        signed = self.recording / "blocked.json"
        self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.ProposalFixture", "cosign", proposal, signed, "--by", "operator",
                 "--by-key", self.key("operator"))
        steps["blockedSent"] = now()
        self.gates("command", "publish", signed, "--broker", self.mqtt)
        self.wait(lambda: self.events(blocked), "Heimdall did not answer the first command")
        unordered, _ = self.propose("unordered", "none", "sindri")
        steps["sindriOnNoPermit"] = self.attest(unordered, self.work / "unordered.signed.json").stderr.strip()
        time.sleep(5)

        permit = self.permit(UNIT)
        proposal, mismatched = self.propose("mismatched", permit, "sindri", BEFORE)
        steps["sindriOnOtherProgram"] = self.attest(proposal, self.work / "mismatched.signed.json").stderr.strip()
        shutil.copy(proposal, self.recording / "mismatched.json")
        steps["mismatchedSent"] = now()
        self.gates("command", "publish", proposal, "--broker", self.mqtt)
        self.wait(lambda: self.events(mismatched), "Heimdall did not answer the command for another program")
        time.sleep(5)

        begun = time.monotonic()
        proposal, ordered = self.propose("ordered", permit, "sindri")
        signed = self.recording / "ordered.json"
        if self.attest(proposal, signed).returncode != 0:
            raise RuntimeError("Sindri did not co-sign its own permit")
        steps["orderedSent"] = now()
        self.gates("command", "publish", signed, "--broker", self.mqtt)
        self.wait(lambda: any(e["phase"] == "outcome" for e in self.events(ordered)) or any(e["outcome"] == "denied" for e in self.events(ordered)),
                  "Heimdall did not answer the ordered command")
        steps["proposeToAppliedSeconds"] = round(time.monotonic() - begun, 1)
        again, _ = self.propose("again", permit, "sindri")
        steps["sindriOnUsedPermit"] = self.attest(again, self.work / "again.signed.json").stderr.strip()
        time.sleep(5)
        self.plant("leave")
        self.tell("depart", unitId=UNIT, station=STATION, scannedAt=now())
        time.sleep(2)
        self.sindri("export", "--out", self.work / "records")
        self.plant("stop")
        self.processes.pop("plant").wait(timeout=20)
        steps.update(ended=now(), blockedCmdId=blocked, mismatchedCmdId=mismatched, orderedCmdId=ordered)
        segment, = self.ledger()
        self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.CommandLogGate", "verify", segment)
        shutil.copy(segment, self.recording / "commands.jsonl")
        for name in ("occupancy.jsonl", "permits.jsonl", "genealogy.jsonl"):
            shutil.copy(self.work / "records" / name, self.recording)
        (self.recording / "steps.json").write_text(json.dumps(steps, indent=2) + "\n", encoding="utf-8", newline="\n")


# -- the checks, over the recording alone ----------------------------------------------------------------


def statement(envelope):
    return json.loads(base64.b64decode(envelope["payload"]))


def signers(envelope, keys):
    body, kind, valid = base64.b64decode(envelope["payload"]), envelope["payloadType"], []
    message = f"DSSEv1 {len(kind)} {kind} {len(body)} ".encode() + body
    for signature in envelope["signatures"]:
        for key in keys.get(signature["keyid"], []):
            try:
                key.verify(base64.b64decode(signature["sig"]), message)
                valid.append(signature["keyid"])
            except InvalidSignature:
                pass
    return valid


def check(folder):
    plant, steps = read_lines(folder / "plant.jsonl"), json.loads((folder / "steps.json").read_text(encoding="utf-8"))
    ledger = [e["event"] for e in read_lines(folder / "commands.jsonl")]
    blocked, mismatched, ordered = (json.loads((folder / f"{n}.json").read_text(encoding="utf-8")) for n in ("blocked", "mismatched", "ordered"))
    keys = {}
    for k in read_lines(folder / "trusted-keys.jsonl"):
        keys.setdefault(k["principal"], []).append(load_der_public_key(base64.b64decode(k["publicKey"])))
    of = {name: [e for e in ledger if e["cmdId"] == steps[name + "CmdId"]] for name in ("blocked", "mismatched", "ordered")}
    ask = {name: statement(e)["predicate"] for name, e in (("blocked", blocked), ("mismatched", mismatched), ("ordered", ordered))}
    applied = next((instant(e["at"]) for e in of["ordered"] if e["outcome"] == "applied"), None)
    refused = instant(of["blocked"][0]["at"])
    value = lambda s, node: s["values"][node]["value"]
    early = [s for s in plant if applied is None or instant(s["at"]) < instant(of["ordered"][0]["at"])]
    late = [s for s in plant if applied and instant(s["at"]) > applied]
    standing = [s for s in plant if value(s, MEMBER + ".VisitPresent")]
    changed = {k for k in ask["ordered"] if ask["mismatched"][k] != ask["ordered"][k]}
    after = [s for s in standing if instant(s["at"]) > refused]
    sources = [instant(s["values"][MEMBER + ".Torque"]["sourceTime"]) for s in plant]
    permits = (folder / "permits.jsonl").read_bytes().splitlines()
    models = [(e["data"]["outputEPCList"], e["data"]["ilmd"]["sindri:model"]) for e in read_lines(folder / "genealogy.jsonl") if "ilmd" in e["data"]]
    unanswered = {k: v for k, v in ask["blocked"].items() if k not in ("cmdId", "validity", "approvedBy", "evidence")}
    return {
        "blocked-had-two-valid-signatures": signers(blocked, keys) == ["line-controller", "operator"],
        "blocked-for-the-missing-work-order": [(e["outcome"], e["reason"].split(":")[0]) for e in of["blocked"]] == [("denied", "command.workorder.required")],
        "same-command-but-for-the-order": unanswered == {k: v for k, v in ask["ordered"].items() if k in unanswered} and ask["blocked"]["evidence"] is None,
        "mismatched-for-the-program-of-the-order": [(e["outcome"], e["reason"].split(":")[0]) for e in of["mismatched"]] == [("denied", "command.workorder.mismatch")],
        "mismatched-differs-only-in-the-program": changed == {"cmdId", "validity", "method"} and ask["mismatched"]["method"] == {**ask["ordered"]["method"], "joiningProcessId": BEFORE},
        "sindri-signs-no-other-program": signers(mismatched, keys) == ["line-controller"] and f"the permit is for {ORDERED}" in steps["sindriOnOtherProgram"],
        "the-car-is-an-suv": models == [(["urn:sindri:unit:" + UNIT], "suv")],
        "ordered-was-applied": [e["outcome"] for e in of["ordered"]] == ["reserved", "applied"],
        "ordered-carries-sindris-permit": ask["ordered"]["evidence"] is not None and len(permits) == 1
            and base64.b64decode(ask["ordered"]["evidence"]["base64"]) == permits[0] and signers(ordered, keys) == ["line-controller", "sindri"],
        "nothing-else-reached-heimdall": {e["cmdId"] for e in ledger} == {steps[f"{n}CmdId"] for n in of},
        "tool-unchanged-until-the-order": any(instant(s["at"]) > refused for s in early) and all((value(s, SELECTED), value(s, COUNT)) == (BEFORE, 0) for s in early),
        "tool-changed-once": bool(late) and all((value(s, SELECTED), value(s, COUNT)) == (ORDERED, 1) for s in late[1:]) and len(late) > 3,
        "tool-kept-running": len(after) > 5 and all(value(s, MEMBER + ".Running") for s in standing) and len({value(s, MEMBER + ".Torque") for s in after}) > 3,
        "no-gap-in-the-samples": all(0 <= (b - a).total_seconds() <= 3 for a, b in zip(sources, sources[1:]))
            and all(v["good"] for s in plant for v in s["values"].values()),
        "sindri-signs-no-command-without-a-permit": "carries no work permit" in steps["sindriOnNoPermit"],
        "sindri-signs-one-command-per-permit": "another command was co-signed" in steps["sindriOnUsedPermit"],
    }


def rewrite(name, change):
    def damage(folder):
        path = folder / name
        lines = read_lines(path)
        path.write_text("".join(json.dumps(x) + "\n" for x in change(lines)), encoding="utf-8", newline="\n")
    return damage


def let_through(lines):
    for x in lines:
        if x["event"]["outcome"] == "denied":
            x["event"].update(outcome="applied")
    return lines


def other_reason(lines):
    for x in lines:
        if x["event"].get("reason", "").startswith("command.workorder.mismatch"):
            x["event"].update(reason="command.signature")
    return lines


def touched(lines):
    lines[len(lines) // 3]["values"][COUNT]["value"] = 1
    return lines


def stopped(lines):
    for s in lines:
        s["values"][MEMBER + ".Running"]["value"] = False
    return lines


def other_signature(folder):
    envelope = json.loads((folder / "blocked.json").read_text(encoding="utf-8"))
    envelope["signatures"][1]["sig"] = envelope["signatures"][0]["sig"]
    (folder / "blocked.json").write_text(json.dumps(envelope), encoding="utf-8")


def other_permit(folder):
    path = folder / "permits.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"TP-17"', b'"TP-10"'))


CONTROLS = {
    "blocked-for-the-missing-work-order": rewrite("commands.jsonl", let_through),
    "mismatched-for-the-program-of-the-order": rewrite("commands.jsonl", other_reason),
    "tool-unchanged-until-the-order": rewrite("plant.jsonl", touched),
    "tool-kept-running": rewrite("plant.jsonl", stopped),
    "no-gap-in-the-samples": rewrite("plant.jsonl", lambda lines: lines[:6] + lines[11:]),
    "blocked-had-two-valid-signatures": other_signature,
    "ordered-carries-sindris-permit": other_permit,
}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--broker-port", type=int, default=1887)
    p.add_argument("--sim-port", type=int, default=48402)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = Stack(a)
    try:
        stack.up()
        stack.story()
    finally:
        stack.down()
    recording = stack.recording
    (recording / "recording.json").write_text(json.dumps(
        {"id": "E15", "files": {n: hashlib.sha256((recording / n).read_bytes()).hexdigest() for n in FILES}}, indent=2) + "\n", encoding="utf-8", newline="\n")
    cases = check(recording)
    for name, damage in CONTROLS.items():
        copy = a.out / "controls" / name
        shutil.copytree(recording, copy)
        damage(copy)
        cases["control-" + name] = not check(copy)[name]
    report = {"id": "E15", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases,
              "proposeToAppliedSeconds": json.loads((recording / "steps.json").read_text(encoding="utf-8"))["proposeToAppliedSeconds"],
              "samples": len(read_lines(recording / "plant.jsonl")),
              "jarSha256": {n: hashlib.sha256(j.read_bytes()).hexdigest() for n, j in stack.jar.items()}}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
