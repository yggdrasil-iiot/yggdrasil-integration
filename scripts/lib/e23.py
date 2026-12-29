"""E23: a lane of the painted body store is blocked and the twin did not expect it.

    python scripts/lib/e23.py --src work/src --twin <control jar> --out work/e23 [--port 48406]

Bifrost's sim jar must be built under <src>, only for the Eclipse Milo server in it. Live: StoreServer.java, which stands
for the store's controller, and the twin (resequence-twin-lab), which reads it over OPC UA every half second and answers
GET /api/drift. The lanes are those of scenarios/e18/store.json, which says which approved equipment each of them is.

  1. The twin reads the store for the first time. What it reads then is what it expects from now on.
  2. After 8 seconds lane 3 is blocked. The twin has to report it.
  3. After 20 seconds the lane is free again. The report has to go away.

This is recorded. After it, on the same twin, the capacity of a lane changes, and then the controller goes away: the twin
has to say that it cannot see the store, which is something else than no difference. A second twin that starts while the
lane is blocked takes that as expected.
"""

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

STORE = json.loads((pathlib.Path(__file__).parents[2] / "scenarios/e18/store.json").read_text(encoding="utf-8"))
LANES = {x["id"]: x["capacity"] for x in STORE["lanes"]}
EQUIPMENT = {x["id"]: x["equipment"] for x in STORE["lanes"]}
BLOCKED, NARROWED = "L3", "L2"
BLOCK_AT, FREE_AT, END_AT = 8, 20, 28
KEPT = ("synthetic", "sourceAvailable", "baseline", "observed", "configFindings", "behavioralFindings", "reconciliationProposals")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now():
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def instant(text):
    whole, _, rest = text.rstrip("Z").partition(".")
    return datetime.datetime.fromisoformat(whole + "." + (rest + "000000")[:6] + "+00:00")


class Pair:
    """One store and one twin that reads it."""

    plant = "localhost"  # where the store listens

    def __init__(self, a, name, offset, before=()):
        self.work, self.opcua, self.http, self.processes, self.checks = a.out / "run" / name, a.port + offset, a.port + offset + 1, {}, []
        self.work.mkdir(parents=True)
        try:
            self.start("store", "java", f"-Dstore.host={self.plant}", "-cp", a.src / "bifrost/sim/target/bifrost-sim.jar", pathlib.Path(__file__).with_name("StoreServer.java"), self.opcua,
                       *(f"{lane}={n}" for lane, n in LANES.items()))
            self.wait(lambda: "[STORE] ready" in self.log("store"), "the store is not ready")
            for line in before:
                self.tell(line)
            # The twin has no Kafka and no Ditto here: only its check of the store runs.
            self.start("twin", "java", "-jar", a.twin, f"--server.port={self.http}", "--pbs.lanes=" + ",".join(f"{lane}:{n}" for lane, n in LANES.items()),
                       "--pbs.drift.source=opcua", f"--pbs.drift.opcua.endpoint=opc.tcp://{self.plant}:{self.opcua}/pbs", "--pbs.drift.interval-ms=500",
                       "--pbs.twin.enabled=false", "--spring.kafka.listener.auto-startup=false", "--logging.level.root=INFO")
            self.wait(lambda: (self.ask() or {}).get("sourceAvailable"), "the twin does not see the store")
        except BaseException:
            self.stop()
            raise

    def start(self, name, *argv):
        with open(self.work / f"{name}.log", "w", encoding="utf-8") as log:
            self.processes[name] = subprocess.Popen([str(x) for x in argv], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, text=True, cwd=self.work)

    def log(self, name):
        return (self.work / f"{name}.log").read_text(encoding="utf-8", errors="replace")

    def wait(self, condition, why, seconds=90):
        end = time.monotonic() + seconds
        while not condition():
            dead = [n for n, p in self.processes.items() if p.poll() is not None]
            if dead or time.monotonic() > end:
                raise RuntimeError(f"{why}; ended: {dead}")
            time.sleep(0.2)

    def tell(self, line):
        """Changes the store and returns once the server has written down when."""
        n = len(self.changes())
        self.processes["store"].stdin.write(line + "\n")
        self.processes["store"].stdin.flush()
        self.wait(lambda: len(self.changes()) > n, f"the store did not take {line}")

    def changes(self):
        return [json.loads(x) for x in self.log("store").splitlines() if x.startswith("{") and x.endswith("}")]

    def ask(self):
        try:
            with urllib.request.urlopen(f"http://localhost:{self.http}/api/drift", timeout=5) as answer:
                got = json.load(answer)
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            return None
        return {"at": now(), **{k: got[k] for k in KEPT}}

    def watch(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if got := self.ask():
                self.checks.append(got)
            time.sleep(max(0, min(0.5, end - time.monotonic())))

    def until(self, condition, why):
        """The first answer that fits, or an error."""
        found = []
        self.wait(lambda: (got := self.ask()) and condition(got) and not found.append(got), why, 20)
        return found[0]

    def stop(self, *names):
        for n in names or list(self.processes)[::-1]:
            p = self.processes.pop(n)
            p.kill()
            p.wait()


def differences(check):
    return [(f["laneId"], f["kind"], f["expected"], f["observed"]) for f in check["configFindings"]]


BLOCK = [(BLOCKED, "UNEXPECTED_BLOCK", "unblocked", "blocked")]


def story(a):
    pair = Pair(a, "story", 0)
    try:
        for seconds, line in ((BLOCK_AT, f"{BLOCKED} blocked true"), (FREE_AT - BLOCK_AT, f"{BLOCKED} blocked false"), (END_AT - FREE_AT, None)):
            pair.watch(seconds)
            if line:
                pair.tell(line)
        checks, changes = pair.checks, pair.changes()
        pair.tell(f"{NARROWED} capacity 3")
        narrowed = pair.until(differences, "the twin did not see the capacity change")
        pair.tell(f"{NARROWED} capacity {LANES[NARROWED]}")
        pair.until(lambda c: not differences(c), "the capacity did not come back")
        pair.stop("store")
        gone = pair.until(lambda c: not c["sourceAvailable"], "the twin did not notice that the store is gone")
        return checks, changes, narrowed, gone
    finally:
        pair.stop()


def late(a):
    pair = Pair(a, "late", 10, [f"{BLOCKED} blocked true"])
    try:
        pair.watch(2)
        blocked = pair.checks[-1]
        pair.tell(f"{BLOCKED} blocked false")
        pair.tell("L1 blocked true")
        return blocked, pair.until(differences, "the second twin saw nothing")
    finally:
        pair.stop()


def faults(checks, changes):
    """What is wrong with a recording: the twin's answers against the changes the store itself wrote down."""
    if [(c["lane"], c["name"], c["value"]) for c in changes] != [(BLOCKED, "blocked", True), (BLOCKED, "blocked", False)]:
        return ["the store tells another story"]
    begun, ended = (instant(c["at"]) for c in changes)
    slack = datetime.timedelta(seconds=2)
    found = []
    for c in checks:
        at, told = instant(c["at"]), differences(c)
        inside = begun <= at < ended
        settled = not (begun <= at < begun + slack or ended <= at < ended + slack)
        if not c["sourceAvailable"]:
            found.append(f"{c['at']}: the store was not seen")
        elif settled and told != (BLOCK if inside else []):
            found.append(f"{c['at']}: {told}")
        elif not settled and told not in ([], BLOCK):
            found.append(f"{c['at']}: {told}")
        if c["baseline"] != {"lanes": LANES, "expectedBlocked": []}:
            found.append(f"{c['at']}: the twin expects something else")
        if bool(told) != (c["observed"]["blocked"] == [BLOCKED]) or c["observed"]["lanes"] != LANES:
            found.append(f"{c['at']}: what it saw does not fit what it reports")
        if any(b["breached"] for b in c["behavioralFindings"]):
            found.append(f"{c['at']}: a counter drifted")
    if not any(differences(c) for c in checks) or len(checks) < 40:
        found.append("too little was recorded")
    return found


def scene(checks, changes):
    """The recording for the 3D scene: one entry whenever the answer changed, and the approved equipment of every lane."""
    entries, last = [], None
    for c in checks:
        told = {"sourceAvailable": c["sourceAvailable"], "blocked": c["observed"]["blocked"], "findings": [
            {"equipment": EQUIPMENT[f["laneId"]], **f} for f in c["configFindings"]]}
        if told != last:
            entries.append({"at": c["at"], **told})
            last = told
    return {"id": "E23", "synthetic": "The store's controller is a stand-in that this gate runs. The twin and its answers are real.",
            "from": checks[0]["at"], "to": checks[-1]["at"], "equipment": EQUIPMENT, "expected": checks[0]["baseline"], "changes": changes, "answers": entries, "asked": len(checks)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--twin", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--port", type=int, default=48406)
    a = p.parse_args()
    a.src, a.twin, a.out = a.src.resolve(), a.twin.resolve(), a.out.resolve()
    recording = a.out / "recording"
    recording.mkdir(parents=True)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        first, second = pool.submit(story, a), pool.submit(late, a)
        (checks, changes, narrowed, gone), (expected_block, other) = first.result(), second.result()

    seen = scene(checks, changes)
    copy = lambda change: (lambda c: (change(c), c)[1])(json.loads(json.dumps(checks)))
    middle = next(i for i, c in enumerate(checks) if differences(c)) + 6
    cases = {
        "the-twin-reports-the-block-and-nothing-else": faults(checks, changes) == [],
        "one-difference-from-block-to-release": [[f["equipment"] for f in e["findings"]] for e in seen["answers"]] == [[], [EQUIPMENT[BLOCKED]], []],
        "it-was-seen-within-two-seconds": all(0 <= (instant(e["at"]) - instant(c["at"])).total_seconds() <= 2 for e, c in zip(seen["answers"][1:], changes, strict=True)),
        "it-proposes-a-review": [f["proposal"]["action"] for f in seen["answers"][1]["findings"]] == ["REVIEW_BLOCK"]
            and checks[-1]["reconciliationProposals"] == [],
        "a-capacity-change-is-another-difference": differences(narrowed) == [(NARROWED, "CAPACITY_CHANGED", str(LANES[NARROWED]), "3")],
        "a-store-that-is-gone-is-not-no-difference": gone["sourceAvailable"] is False and gone["baseline"] == checks[0]["baseline"],
        "a-block-from-the-start-is-expected": expected_block["sourceAvailable"] and differences(expected_block) == [] and expected_block["observed"]["blocked"] == [BLOCKED]
            and expected_block["baseline"]["expectedBlocked"] == [BLOCKED] and differences(other) == [("L1", "UNEXPECTED_BLOCK", "unblocked", "blocked")],
        "every-lane-is-approved-equipment-of-e18": sorted(seen["equipment"]) == sorted(checks[0]["observed"]["lanes"]),
        "control-one-answer-left-the-block-out": bool(faults(copy(lambda c: c[middle].update(configFindings=[])), changes)),
        "control-one-answer-names-another-lane": bool(faults(copy(lambda c: c[middle]["configFindings"][0].update(laneId="L1")), changes)),
        "control-one-answer-could-not-see-the-store": bool(faults(copy(lambda c: c[2].update(sourceAvailable=False)), changes)),
        "control-the-block-was-never-reported": bool(faults(copy(lambda c: [x.update(configFindings=[]) for x in c]), changes)),
        "control-the-store-was-never-freed": bool(faults(checks, changes[:1])),
    }
    (recording / "answers.jsonl").write_text("".join(json.dumps(c) + "\n" for c in checks), encoding="utf-8", newline="\n")
    (recording / "store.jsonl").write_text("".join(json.dumps(c) + "\n" for c in changes), encoding="utf-8", newline="\n")
    (recording / "difference.json").write_text(json.dumps(seen, indent=2) + "\n", encoding="utf-8", newline="\n")
    files = {f.name: digest(f) for f in sorted(recording.iterdir())}
    (recording / "recording.json").write_text(json.dumps({"id": "E23", "files": files}, indent=2) + "\n", encoding="utf-8", newline="\n")
    outcome = all(v is True for v in cases.values())
    text = json.dumps({"id": "E23", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "faults": faults(checks, changes)[:5], "asked": len(checks),
                       "twinSha256": digest(a.twin)}, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
