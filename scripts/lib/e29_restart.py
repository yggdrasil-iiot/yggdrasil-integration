"""The part of E29 that no other gate has: a pod is killed, and what it had to remember is on its volume.

Line 2 stands as in E25, with one car at the tool and only the Muninn that takes the tightening results.

  1. Heimdall carries out a command with a work order. Its pod is killed. The same signed command is sent once more, while it
     is still valid. The new Heimdall refuses it, because the ledger says that it was carried out.
  2. The broker of the devices goes away. The tool goes on, and Muninn keeps its results on the volume. The tool stops, and the
     pod is killed. The broker comes back. Every result arrives in Kafka.

Both are done again with a new, empty volume: then the command is carried out a second time, and results are missing.
"""

import argparse
import json
import pathlib
import shutil
import time

import cluster
import e15
import e29_e25
from e15 import read_lines
from e21 import digest
from e25 import RESULT_EDGE, UNITS, load, write

COUNT = "Line2/Station1/Nutrunner1/JoiningProcessManagement.SelectionCount"


class E25(e29_e25.E25):  # the name leads to the scenario of E25
    valid_for, part, cases = "240", None, {}

    def java(self, jar, *argv, name=None):
        told = super().java(jar, *argv, name=name)
        # The devices of the line are not needed: no reader for them.
        return "".join(x + "\n" for x in told.splitlines() if not x.startswith("edge\t")) if argv[0] == "deployment" else told

    def joining_bundle(self, certificate):
        """A command may be valid for as long as the pod needs to come back twice. Everything else is the release of E25."""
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

    def again(self, command, empty):
        """The pod of Heimdall is killed, and the command that it has carried out is sent once more."""
        self.restart_service("heimdall", empty)
        self.follow_service("heimdall", "[BRIDGE] ready")
        before = [] if empty else self.told(command)
        self.gates("command", "publish", self.work / "ordered.signed.json", "--broker", self.mqtt)
        self.wait(lambda: len(self.told(command)) > len(before) and self.told(command)[-1] != "reserved", "Heimdall did not answer the command that was sent again", 30)
        return self.told(command)[len(before):], self.selections()

    def arrived(self):
        """The results that Kafka has, each with its number at the tool."""
        rows = [json.loads(x) for x in self.consumed("ot.messages").splitlines()]
        return [{**m, "number": int(next(x["value"] for x in m["members"] if x["metric"] == "SequenceNumber"))} for m in rows
                if any(x["metric"] == "SequenceNumber" for x in m["members"])]

    def outage(self, empty):
        """The broker goes, the tool goes on and stops, the pod is killed, the broker comes back, and the tool goes on."""
        self.plant(f"stand {UNITS[0]} {self.visit}")
        cluster.kubectl("scale", "deployment/telemetry", "--replicas=0")
        cluster.kubectl("wait", "--for=delete", "pod", "-l", "test=telemetry", "--timeout=60s")
        begun = int(time.time() * 1000)
        time.sleep(22)  # the tool makes a result every five seconds
        self.plant("leave")
        time.sleep(3)
        ended = int(time.time() * 1000)
        self.restart_service("muninn-results", empty)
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
        refused, still = self.again(command, False)
        shutil.copytree(self.work / "ledger", self.recording / "ledger-after")
        shutil.rmtree(self.work / "ledger")
        repeated, twice = self.again(command, True)

        kept = self.outage(False)
        with_volume = self.arrived()
        lost = self.outage(True)
        everything = self.arrived()
        write(self.recording / "steps.json", {"command": command, "first": first, "again": refused, "againWithoutTheLedger": repeated, "selections": [once, still, twice],
                                              "kept": kept, "lost": lost, "results": everything})

        old, new = ([x for p in sorted((self.recording / f"ledger-{n}/commands").rglob("*.jsonl")) for x in read_lines(p)] for n in ("before", "after"))
        behind = [m for m in with_volume if kept[0] <= max(x["sourceTs"] for x in m["members"]) <= kept[1]]
        numbers = sorted({m["number"] for m in with_volume})
        missing = set(range(1, max(m["number"] for m in everything) + 1)) - {m["number"] for m in everything}
        self.cases.update({
            "the-command-was-carried-out-once": first == ["reserved", "applied"] and once == 1,
            "after-the-restart-the-same-command-is-refused": refused == ["denied:command.replay"] and still == once,
            "the-ledger-goes-on-where-it-was": new[: len(old)] == old and len(new) > len(old) and all(b["prevHash"] == a["entryHash"] for a, b in zip(new, new[1:])),
            "control-without-its-volume-heimdall-carries-it-out-again": repeated == ["reserved", "applied"] and twice == once + 1,
            "the-results-of-the-outage-came-later-and-say-so": len(behind) >= 3 and all(m.get("isHistorical") for m in behind),
            "no-result-is-missing-after-the-restart": numbers == list(range(1, len(numbers) + 1)),
            "control-without-its-volume-the-results-are-lost": len(missing) >= 3,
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

