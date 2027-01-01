"""The part of E29 that no other gate has: a pod is killed, and what it had to remember is on its volume.

Line 2 stands as in E25, with one car at the tool and only the Muninn that takes the tightening results.

  1. Heimdall carries out a command with a work order. Its pod is killed. The same signed command is sent once more, while it
     is still valid. The new Heimdall refuses it, because the ledger says that it was carried out.
  2. The pod is killed again and again, and each time the same command is sent: after the entries of the day are gone from the
     volume; after a person has accepted that loss; with a new volume, as after the loss of a disk; and after a person has sealed that one. Heimdall has no memory of
     the command any more, and refuses it all the same: the head of the ledger counts entries that are not there, there is no
     head, or the command is older than the seal.
  3. The broker of the devices goes away. The tool goes on, and Muninn keeps its results on the volume. The tool stops, and the
     pod is killed. The broker comes back. Every result arrives in Kafka.
  4. The volume of Muninn says which head it trusted. It is made to say a newer one, which is how things stand when a site has gone
     back to an older copy of its registry. Muninn refuses to start. With its own record back, it starts.

The controls take away what this rests on. A Heimdall with a new volume that asks for no head carries the command out a second
time. A Muninn with a new volume loses results.
"""

import argparse
import json
import pathlib
import re
import shutil
import time

import cluster
import e15
import e29_e25
from e15 import read_lines
from e21 import digest
from e25 import RESULT_EDGE, UNITS, load, write

COUNT = "Line2/Station1/Nutrunner1/JoiningProcessManagement.SelectionCount"

LOSS = "the entries of the day were deleted"


class E25(e29_e25.E25):  # the name leads to the scenario of E25
    valid_for, part, cases = "900", None, {}

    def java(self, jar, *argv, name=None):
        told = super().java(jar, *argv, name=name)
        # The devices of the line are not needed: no reader for them.
        return "".join(x + "\n" for x in told.splitlines() if not x.startswith("edge\t")) if argv[0] == "deployment" else told

    def joining_bundle(self, certificate):
        """A command may be valid for as long as the pod needs to come back so often. Everything else is the release of E25."""
        super().joining_bundle(certificate)
        bundle = self.work / "bundle"
        proposal, submission = load(bundle / "proposal.json"), load(bundle / "submission.json")
        entry, = [f for f in proposal["files"] if f["kind"] == "command-binding"]
        link = load(bundle / entry["path"])
        link["maxValiditySeconds"] = int(self.valid_for)
        write(bundle / entry["path"], link)
        entry["sha256"] = digest(bundle / entry["path"])
        write(bundle / "proposal.json", proposal)
        submission.update(proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
        write(bundle / "submission.json", submission)

    # -- what happens -----------------------------------------------------------------------------------

    def selections(self):
        """How often a joining process was selected at the tool, as the tool says."""
        time.sleep(2.5)  # it is read once a second
        text = (self.recording / "plant.jsonl").read_text(encoding="utf-8")
        return int(json.loads(text[: text.rfind("\n")].splitlines()[-1])["values"][COUNT]["value"])

    def told(self, command):
        return [e["outcome"] + (":" + e["reason"].split(":")[0] if e.get("reason") else "") for e in self.events(command)]

    def again(self, command, meanwhile=None):
        """The pod of Heimdall is killed, and the command that it has carried out is sent once more. Returns why Heimdall
        refuses it, or that it was applied, and how often the tool was told."""
        self.restart_service("heimdall", meanwhile)
        log = self.follow_service("heimdall", "[BRIDGE] ready")
        if meanwhile:
            shutil.rmtree(self.work / "ledger", ignore_errors=True)  # the copy of a volume that has changed
        before, found = self.told(command) if not meanwhile else [], []

        def answered():
            found[:] = re.findall(rf"^\[BRIDGE\] DENY \S+ cmdId={command} reason=(.+?)(?: \(.*)?$", log.read_text(encoding="utf-8", errors="replace"), re.M) \
                or self.told(command)[len(before):][1:]  # after the reservation
            return found

        self.gates("command", "publish", self.work / "ordered.signed.json", "--broker", self.mqtt)
        self.wait(answered, "Heimdall did not answer the command that was sent again", 30)
        return [found[-1], self.selections()]

    def forget(self, volume):
        """The entries of the day are gone, and the head is still there."""
        cluster.once("forget", "yggdrasil/heimdall:locked", ["rm /data/ledger/commands/*/*/*.jsonl"], mounts={"/data": {"persistentVolumeClaim": {"claimName": volume}}},
                     command=["sh", "-ec"])

    def accept_loss(self, _):
        """The site file says why the entries are gone, and the folder made from it seals the ledger."""
        given = load(self.work / "site-heimdall.json")
        given["commandGate"]["acceptLoss"] = LOSS
        self.make(self.work / "site-loss", given)
        cluster.Made(self.work / "site-loss").seal()

    def seal(self, _):
        self.started["heimdall"][0].seal()

    def without_a_head(self, volume):
        cluster.lose(volume)
        cluster.kubectl("set", "env", "statefulset/heimdall", "REQUIRE_COMMAND_LEDGER_HEAD-")

    def arrived(self):
        """The results that Kafka has, each with its number at the tool."""
        rows = [json.loads(x) for x in self.consumed("ot.messages").splitlines()]
        return [{**m, "number": int(next(x["value"] for x in m["members"] if x["metric"] == "SequenceNumber"))} for m in rows
                if any(x["metric"] == "SequenceNumber" for x in m["members"])]

    def outage(self, meanwhile=None):
        """The broker goes, the tool goes on and stops, the pod is killed, the broker comes back, and the tool goes on."""
        self.plant(f"stand {UNITS[0]} {self.visit}")
        cluster.kubectl("scale", "deployment/telemetry", "--replicas=0")
        cluster.kubectl("wait", "--for=delete", "pod", "-l", "test=telemetry", "--timeout=60s")
        begun = int(time.time() * 1000)
        time.sleep(22)  # the tool makes a result every five seconds
        self.plant("leave")
        time.sleep(3)
        ended = int(time.time() * 1000)
        self.restart_service("muninn-results", meanwhile)
        cluster.kubectl("scale", "deployment/telemetry", "--replicas=1")
        cluster.kubectl("rollout", "status", "deployment/telemetry", "--timeout=60s")
        self.wait(lambda: "Started HiveMQ in" in self.container_log("telemetry"), "the broker did not come back", 60)
        self.java("muninn", "host", self.telemetry, "state", f"host-{RESULT_EDGE}", "true", str(int(time.time() * 1000)))
        self.follow_service("muninn-results", f"waiting for host host-{RESULT_EDGE}")
        self.plant(f"stand {UNITS[0]} {self.visit}")
        time.sleep(20)
        self.plant("leave")  # what reads the topic ends when nothing arrives for a while
        time.sleep(3)
        return begun, ended

    def older_registry(self):
        """Returns what the volume of Muninn remembers, what Muninn says when that is newer than its registry and how it ends, and what it says with its own record back."""
        overlay, workload, pod = self.started["muninn-results"]
        pod, floor = pod["metadata"]["name"], "/data/head-floor.json"

        def while_it_is_down(name, script):
            """Muninn is stopped as a person does it, and nobody else has the volume."""
            follower = self.processes.pop("muninn-results", None)
            cluster.kubectl("scale", f"statefulset/{workload}", "--replicas=0")
            self.wait(lambda: not cluster.items(cluster.kubectl("get", "pods", "-l", overlay.label(workload), "-o", "json").stdout), "Muninn did not stop", 120)
            if follower:
                follower.wait(timeout=60)
            told = cluster.once(name, "yggdrasil/muninn:locked", [script], mounts={"/data": {"persistentVolumeClaim": {"claimName": f"data-{pod}"}}}, command=["sh", "-ec"])
            cluster.kubectl("scale", f"statefulset/{workload}", "--replicas=1")
            return told

        def says(text):
            """What the pod said, or the container before this one: the cluster starts one that refuses again and again."""
            found = []

            def said():
                found[:] = [x for more in ((), ("--previous",)) for x in (cluster.kubectl("logs", pod, *more, ok=False).stdout,) if text in x]
                return found
            self.wait(said, f"Muninn did not say {text}", 120)
            return found[0]

        def ended():
            status = json.loads(cluster.kubectl("get", "pod", pod, "-o", "json").stdout)["status"]["containerStatuses"][0]
            return [s["terminated"]["exitCode"] for s in (status["state"], status["lastState"]) if "terminated" in s]

        remembered = json.loads(while_it_is_down("newer", f"cat {floor}; cp {floor} /data/kept.json; sed -i -E 's/(\"headVersion\" *: *[0-9]+)/\\19/' {floor}"))
        refused = says("[MUNINN] refuse")
        self.wait(ended, "Muninn refused and did not end", 60)
        code = ended()[0]
        while_it_is_down("kept", f"mv /data/kept.json {floor}")
        return remembered, refused, code, says(f"waiting for host host-{RESULT_EDGE}")

    def story(self):
        self.steps = {}
        self.orders(UNITS[0])
        self.tell("arrive", unitId=UNITS[0], station=e15.STATION, scannedAt=e15.now())
        e15.Stack.controller(self)
        self.plant(f"stand {UNITS[0]} {self.visit}")
        time.sleep(4)

        command = self.send("ordered", self.permit(UNITS[0]), "sindri")
        first, once = self.told(command), self.selections()
        shutil.copytree(self.work / "ledger", self.recording / "ledger-before")
        after = {"itsPodWasKilled": self.again(command)}
        self.cases.update(self.audited())
        shutil.copytree(self.work / "ledger", self.recording / "ledger-after")
        for name, meanwhile in (("entriesWereGone", self.forget), ("theLossWasAccepted", self.accept_loss)):
            after[name] = self.again(command, meanwhile)
        self.copy_ledger()
        accepted = [(e["phase"], e["value"], e["reason"]) for f in self.ledger() for e in (x["event"] for x in read_lines(f)) if "cmdId" not in e]
        for name, meanwhile in (("aNewVolume", cluster.lose), ("aPersonSealedIt", self.seal), ("control: a new volume and no head", self.without_a_head)):
            after[name] = self.again(command, meanwhile)

        kept = self.outage()
        with_volume = self.arrived()
        lost = self.outage(cluster.lose)
        everything = self.arrived()
        remembered, refused, code, again = self.older_registry()
        write(self.recording / "steps.json", {"command": command, "first": [first, once], "after": after, "kept": kept, "lost": lost, "remembered": remembered, "refused": [code, *refused.splitlines()], "results": everything})

        old, new = ([x for p in sorted((self.recording / f"ledger-{n}/commands").rglob("*.jsonl")) for x in read_lines(p)] for n in ("before", "after"))
        behind = [m for m in with_volume if kept[0] <= max(x["sourceTs"] for x in m["members"]) <= kept[1]]
        numbers = sorted({m["number"] for m in with_volume})
        missing = set(range(1, max(m["number"] for m in everything) + 1)) - {m["number"] for m in everything}
        self.cases.update({
            "the-command-was-carried-out-once": first == ["reserved", "applied"] and once == 1,
            "after-the-restart-the-same-command-is-refused": after["itsPodWasKilled"] == ["command.replay", once],
            "with-entries-gone-every-command-is-refused": after["entriesWereGone"] == ["command.ledger.untrusted: command.ledger.behind-head", once],
            "after-the-loss-was-accepted-the-command-is-refused": after["theLossWasAccepted"] == ["command.ledger.untrusted: command.ledger.before-seal", once],
            "the-ledger-says-what-was-lost-and-why": accepted == [("reseal", "3", LOSS)],
            "with-a-new-volume-every-command-is-refused": after["aNewVolume"] == ["command.ledger.untrusted: command.ledger.head-missing", once],
            "a-command-from-before-the-seal-is-refused": after["aPersonSealedIt"] == ["command.ledger.untrusted: command.ledger.before-seal", once],
            "the-ledger-goes-on-where-it-was": new[: len(old)] == old and len(new) > len(old) and all(b["prevHash"] == a["entryHash"] for a, b in zip(new, new[1:])),
            "control-without-the-head-heimdall-carries-it-out-again": after["control: a new volume and no head"] == ["applied", once + 1],
            "the-results-of-the-outage-came-later-and-say-so": len(behind) >= 3 and all(m.get("isHistorical") for m in behind),
            "no-result-is-missing-after-the-restart": numbers == list(range(1, len(numbers) + 1)),
            "control-without-its-volume-the-results-are-lost": len(missing) >= 3,
            "the-volume-says-which-head-muninn-trusted": {k: v["headSha256"] for k, v in remembered.items()} == {self.stream: digest(self.registry / f"mappings/heads/{self.stream}.json")},
            "with-an-older-registry-muninn-refuses-to-start": "head rollback" in refused and "waiting for host" not in refused and code == 1,
            "control-with-its-own-record-muninn-starts": "refuse" not in again,
        })


def main():
    p = argparse.ArgumentParser()
    for name in ("--src", "--out"):
        p.add_argument(name, type=pathlib.Path, required=True)
    p.add_argument("--python")
    for name in ("broker", "telemetry", "sim", "kafka"):
        p.add_argument(f"--{name}-port", type=int, required=True)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E25(a)
    try:
        stack.up()
        stack.story()
    finally:
        stack.down()
    write(a.out / "report.json", {"id": "restart", "cases": {}, **{k: v for k, v in load(stack.recording / "steps.json").items() if k != "results"}})
    return 0

