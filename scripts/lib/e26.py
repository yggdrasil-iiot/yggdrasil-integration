"""E26: the same tool, with its Muninn first cut off from the broker and later stopped. What a cut withholds comes back; what
nobody read does not.

    python scripts/lib/e26.py --src work/src --python <interpreter with the oracle> --out work/e26
        [--broker-port 1894] [--telemetry-port 1895] [--sim-port 48414] [--kafka-port 9095]

Runs like E25, whose stack it uses without commands and without tightening results. The Muninn at nutrunner 1 reaches its broker
through a relay in this process and keeps what it reads on disk (scenarios/e26.json).

  1. UNIT0000000000001 stands at station 1. The relay cuts the connection. The tool runs, and stops again, behind the cut.
  2. The tool fails a check while the connection is still cut. Forseti cannot say whether the car is concerned.
  3. The connection returns. Muninn sends what it kept, marked as history, and the car becomes a candidate.
  4. UNIT0000000000002 stands there with everything in order, and the tool does not run.
  5. UNIT0000000000003 stands there, and the Muninn at the tool is killed and started again later. The tool did not run, but
     nobody read it, and no later message changes that.
  6. The tool fails another check, and the three cars are in question: one is a candidate, one is out, one stays unknown.

The checks read the recording alone, and are shown to fail on a copy with one thing changed.
"""

import argparse
import concurrent.futures
import json
import pathlib
import shutil
import socket
import sys
import threading
import time

import e25
from e15 import read_lines
from e21 import digest
from e25 import HELD, OUT, SEEN, TOOL, UNITS, Lineage, journal, load, write

CUT, STOPPED = (13000, 50000), (105000, 120000)  # on the scenario's clock: the connection is gone, the process is gone
DURING, AFTER = "inc-during", "inc-after"


class Relay:
    """The one way from the Muninn at the tool to its broker."""

    def __init__(self, broker):
        self.broker, self.open, self.sockets = broker, True, []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"tcp://localhost:{self.server.getsockname()[1]}"
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            try:
                if not self.open:
                    raise ConnectionRefusedError
                broker = socket.create_connection(("127.0.0.1", self.broker), 3)
            except OSError:
                client.close()
                continue
            broker.settimeout(None)
            self.sockets += client, broker
            for pair in ((client, broker), (broker, client)):
                threading.Thread(target=self.carry, args=pair, daemon=True).start()

    @staticmethod
    def carry(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            s.close()

    def cut(self):
        self.open = False
        for s in self.sockets:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # it had ended
        self.sockets.clear()

    def restore(self):
        self.open = True


class E26(e25.E25):
    results = ()

    def __init__(self, a):
        super().__init__(a)
        self.relay = Relay(a.telemetry_port)

    def joining_up(self):
        """Nobody selects a program in this run."""

    def results_up(self):
        """What tells each Muninn that a sample is in Kafka. It keeps a sample until then, and longer."""
        self.confirmer("confirm", self.telemetry, "ot")

    def feed(self, edge, device, *more):
        if device == TOOL:
            self.tool = edge, device, *more
            super().feed(*self.tool, broker=self.relay.url, kept=("50000000", "1h"))
        else:
            super().feed(edge, device, *more)

    def line(self, drive):
        began = self.sent("V1-arrive", drive)["eventTime"] - 10000  # its place in the scenario
        did = self.steps["did"] = {}

        def at(ms, name, act):
            time.sleep(max(0.0, (began + ms) / 1000 - time.time()))
            act()
            did[name] = int(time.time() * 1000)

        edge = f"muninn-{self.tool[0]}"

        def kill():
            process = self.processes.pop(edge)
            process.kill()
            process.wait()
            (self.work / f"{edge}.log").replace(self.work / f"{edge}-first.log")

        at(CUT[0], "cut", self.relay.cut)
        at(CUT[1], "restored", self.relay.restore)
        at(STOPPED[0], "killed", kill)
        at(STOPPED[1], "startedAgain", lambda: super(E26, self).feed(*self.tool, broker=self.relay.url, kept=("50000000", "1h")))

    def story(self):
        steps = self.steps = {}
        log, capture = self.recording / "drive.jsonl", self.recording / "capture"
        self.drive(log)
        time.sleep(self.tail / 1000 + 5)  # the rule keeps waiting for late data after the last event
        self.stop_bridge("bridge")
        # Forseti is told of the kill, and judges by it whether its verdicts are right. It is not told of the cut, after which nothing may be missing.
        self.judge(log, capture, "--injection", f"kill-muninn={TOOL.partition(':')[2]}@{STOPPED[0]}+{STOPPED[1] - STOPPED[0]}")
        write(self.recording / "steps.json", steps)


# -- the checks, which read a recording and nothing that ran -------------------------------------------


def samples(folder):
    """What Kafka has of the tool, in the order it arrived, each with the time the tool's values are from."""
    rows = [x["value"] for p in sorted((folder / "capture/ot.messages").glob("*.jsonl")) for x in read_lines(p) if x["key"] == TOOL]
    return [{**m, "at": max(x["sourceTs"] for x in m["members"]), "running": next(x["value"] for x in m["members"] if x["metric"] == "Running")} for m in rows]


def verdicts(folder, incident):
    """What Forseti said of each car for this incident, each time it said something new."""
    told = []
    for _, b in journal(folder, "forseti.affected-sets"):
        if b["incident"]["incidentId"] == incident:
            row = [(u["status"], u["reason"]) for u in sorted(b["units"], key=lambda u: u["unitId"])]
            if not told or told[-1] != row:
                told.append(row)
    return told


def visit(folder, unit):
    """What Forseti said of the record of this car's visit: its status, and what it lacks."""
    told = []
    for _, b in journal(folder, "forseti.work-records"):
        if b["unitId"] == unit:
            row = (b["status"], tuple(b["insufficiencyReasons"]))
            if not told or told[-1] != row:
                told.append(row)
    return told


def check(a, folder):
    did, rows = load(folder / "steps.json")["did"], samples(folder)
    streams = list(dict.fromkeys(m["sampleStream"] for m in rows))
    of = {s: [m for m in rows if m["sampleStream"] == s] for s in streams}
    late = [m for m in rows if m.get("isHistorical")]
    behind = [m for m in rows if did["cut"] + 1000 <= m["at"] <= did["restored"]]
    compared, captured, lineage = load(folder / "compare.json"), load(folder / "capture-report.json"), Lineage(a, folder)
    last = {u: visit(folder, u)[-1] for u in UNITS}
    return {
        "nothing-of-the-tool-arrived-while-it-was-cut-off": not [m for m in rows if did["cut"] + 500 <= m["bridgeReceivedAt"] <= did["restored"]],
        "what-it-read-meanwhile-came-later-and-says-so": len(behind) > (did["restored"] - did["cut"]) / 1000 and all(m in late and m["bridgeReceivedAt"] > did["restored"] for m in behind),
        "the-tool-ran-behind-the-cut-only": {m["at"] in {b["at"] for b in behind} for m in rows if m["running"]} == {True},
        "no-number-of-the-first-process-is-missing": len(streams) == 2 and sorted({m["sampleSeq"] for m in of[streams[0]]}) == list(range(max(m["sampleSeq"] for m in of[streams[0]]) + 1)),
        "nobody-read-the-tool-while-its-reader-was-stopped": not [m for m in rows if did["killed"] <= m["at"] + 500 and m["at"] <= did["startedAgain"] - 5000 and m["sampleStream"] == streams[1]]
            and min(m["publishTs"] for m in of[streams[1]]) - max(m["at"] for m in of[streams[0]]) > 10000,
        "the-first-car-was-unknown-until-the-samples-came": verdicts(folder, DURING)[0][0][0] == HELD and verdicts(folder, DURING)[-1][0] == (SEEN, "equipment-activity"),
        "the-visit-of-the-first-car-lacked-the-session-and-became-complete": any(s == "insufficient" and "session-gap" in why for s, why in visit(folder, UNITS[0])) and last[UNITS[0]] == ("complete", ()),
        "the-visit-of-the-third-car-stays-insufficient": last[UNITS[1]] == ("complete", ()) and last[UNITS[2]][0] == "insufficient" and "session-gap" in last[UNITS[2]][1],
        "one-candidate-one-out-one-unknown": [s for s, _ in verdicts(folder, AFTER)[-1]] == [SEEN, OUT, HELD],
        "the-oracle-agrees": (compared["outcome"], compared["accepted"], compared["differences"], compared["oracleDigestMismatches"]) == ("equal", True, 0, 0)
            and compared["cuts"] == compared["cutsCompared"] > 0 and compared["groundTruth"]["ok"] is True,
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0,
        "every-number-of-the-others-arrived-the-first-time": e25.only_again(e25.messages(folder), but=(TOOL,)) == {},
        "no-message-of-the-others-was-lost-on-the-way": e25.gaps(e25.messages(folder, "ot.sessions"), but=(TOOL,)) == [],
        "the-lineage-holds": lineage.code == 0,
    }


def controls(a, recording, out):
    """A check has to fail on a copy with one thing changed."""
    def of_tool(change):
        def damage(folder):
            for p in (folder / "capture/ot.messages").glob("*.jsonl"):
                p.write_text("".join(json.dumps(x) + "\n" for x in read_lines(p) if x["key"] != TOOL or change(x["value"])), encoding="utf-8", newline="\n")
        return damage

    def live(m):
        m.pop("isHistorical", None)
        return True

    held = []

    def one_lost(m):
        if m.get("isHistorical") and not held:
            held.append(m["sampleSeq"])
        return m["sampleSeq"] not in held or not m.get("isHistorical")

    def as_known(folder):
        for p in (folder / "judged/journals/forseti.affected-sets").glob("*.jsonl"):
            p.write_text(p.read_text(encoding="utf-8").replace(HELD, OUT), encoding="utf-8", newline="\n")

    cases = {"what-it-read-meanwhile-came-later-and-says-so": of_tool(live), "no-number-of-the-first-process-is-missing": of_tool(one_lost),
             "the-first-car-was-unknown-until-the-samples-came": as_known, "one-candidate-one-out-one-unknown": as_known}

    def run(name):
        copy = out / name
        shutil.copytree(recording, copy)
        cases[name](copy)
        said = check(a, copy)[name]
        shutil.rmtree(copy)
        return "control-" + name, said is False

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
    stack = E26(a)
    try:
        stack.up()
        stack.story()
    finally:
        stack.down()
    recording = stack.recording
    files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
    write(recording / "recording.json", {"id": "E26", "files": files})
    cases = {**check(a, recording), **controls(a, recording, a.out / "controls")}
    outcome = all(v is True for v in cases.values())
    report = {"id": "E26", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "messages": load(recording / "capture-report.json")["counts"]["ot.messages"],
              "jarSha256": {n: digest(j) for n, j in stack.jar.items()}}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
