"""E24: a line of mixed equipment runs for hours, and what the products say of it afterwards still agrees.

    python scripts/lib/e24.py --src work/src --out work/e24 [--minutes 10] [--tools 40] [--period-ms 1000] [--faketime <libfaketime.so>]

Runs with an interpreter that has Tyr's requirements. The jars of Bifrost and Mimir must be built under <src>. The line comes
from one equipment register, as in E16: nutrunners, which take commands, and stations and a mixer, which do not. The weld
controller is in the register on hold: its signals are in kA, ms and kN, and the contracts have no code for them. LineLoad.java then sends one command per period, reads every signal once a second and now and then uses a
maintenance panel. While it runs

  - Heimdall is killed, not stopped, after 35 % of the time, and started again;
  - the UTC day changes at about half time, when --faketime names libfaketime (every program started here gets the same shift);
  - the broker is restarted after 65 % of the time.

Three records are held against each other: the simulator's own list of selections, Heimdall's ledger and the tag history.
Heimdall is measured ten times, the audit and the history queries once at the end, over a part of the samples and over all.
"""

import argparse
import collections
import datetime
import json
import os
import pathlib
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request

import e16
from e16 import EDGE, GROUP, ISSUER, STREAM

PANEL_URI = "urn:yggdrasil:maintenance-panel"
HEALTH = 48413
STATIONS = 3
DAY_MS = 86_400_000
NUTRUNNER = (".Torque", ".Running", ".UnitId", ".VisitId", ".VisitPresent", "/JoiningProcessManagement.SelectedJoiningProcessId",
             "/JoiningProcessManagement.SelectionCount")
# Type id: (what it is, members: (name, OPC UA type, unit, high end of the range, changes at every scan)). "?" is a unit the
# contracts have no code for.
TYPES = {
    "station": ("Assembly station", (("Running", "Boolean", None, None, True), ("UnitId", "String", None, None, True),
                                     ("VisitId", "String", None, None, True), ("VisitPresent", "Boolean", None, None, True))),
    "mixer": ("Sealant mixer", (("Rpm", "Double", "rpm", "3000", True), ("Temp", "Double", "Cel", "450", True), ("Running", "Boolean", None, None, True))),
    "weld-controller": ("Weld controller", (("WeldCurrent", "Double", "?", "12", False), ("WeldTime", "Double", "?", "500", False),
                                            ("ElectrodeForce", "Double", "?", "6", False))),
}
OTHERS = [("station", f"l3-s{i}", f"Line2/Station{i}") for i in range(1, STATIONS + 1)] + [
    ("mixer", "l3-m1", "Line1/Mixer1")]
HELD = ("weld-controller", "l3-w1", "BodyShop/Weld1", "no unit code for kA, ms and kN")


def equipment_type(name, policy):
    """The definition a site writes once for a type without a Method."""
    label, members = TYPES[name]
    unit = lambda code: {"status": "not-applicable"} if code is None else {"status": "unknown"} if code == "?" else {"status": "known", "code": code}
    return {
        "kind": "equipment-type", "schemaVersion": "1.0.0", "id": name, "version": "1.0.0", "evidence": f"Synthetic manual, {label.lower()} signals",
        "semanticDefinition": {"kind": "semantic-definition", "schemaVersion": "2.12.0", "id": f"{name}-model", "version": "1.0.0", "members": [
            {"memberId": m.lower(), "name": m, "semanticId": f"urn:bifrost:sem:{name}/{m}", "description": f"{label} {m}", "valueType": t, "unit": unit(code),
             "role": "measurement" if code else "status", "range": {"low": "0", "high": high} if high else None} for m, t, code, high, _ in members]},
        "temporalPolicy": policy,
        "signals": [{"id": m.lower(), "memberId": m.lower(), "nodeSuffix": "." + m, "valueType": "Float64" if t == "Double" else t,
                     "inputStage": "already-engineered", "unit": unit(code),
                     "transform": [{"op": "cast", "to": "Double", "rounding": "exact", "overflow": "error"}] if t == "Double" else [],
                     **({} if scanned else {"maxAgeMs": DAY_MS})} for m, t, code, _, scanned in members],
        "workOrderMethod": None}


class LongRun(e16.Line):
    def __init__(self, a):
        super().__init__(a)
        self.points, self.disturbed = [], {}

    def start(self, name, ready, *argv, **options):
        if name == "heimdall":
            options["HEALTH_PORT"] = str(HEALTH)
        super().start(name, ready, *argv, **options)

    def governed(self, edge):
        panel = self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.EdgeIdentity", "--print-thumbprint", self.keys / "panel-pki", PANEL_URI)
        return f"{edge},{panel.stdout.strip()}"

    def register(self):
        """E16's register without its mistakes, four machines of two more types, and a weld controller on hold."""
        super().register()
        table = e16.rows(self.inputs / "register.csv")
        for kind, equipment, prefix in OTHERS:
            table.append([equipment, equipment, "WORKUNIT_11", STREAM, f"{kind}@1.0.0", "sim", prefix, "", ""])
        kind, equipment, prefix, why = HELD
        table.append([equipment, equipment, "WORKUNIT_11", STREAM, f"{kind}@1.0.0", "sim", prefix, "", why])
        e16.write_rows(self.inputs / "register.csv", table)
        self.inputs.joinpath("server.der").write_bytes(self.shown.read_bytes())
        policy = json.loads((self.inputs / "nutrunner.type.json").read_text(encoding="utf-8"))["temporalPolicy"]
        setup = json.loads((self.inputs / "setup.json").read_text(encoding="utf-8"))
        for kind in TYPES:
            (self.inputs / f"{kind}.type.json").write_text(json.dumps(equipment_type(kind, policy), indent=1), encoding="utf-8", newline="\n")
            setup["types"].append(f"{kind}.type.json")
        (self.inputs / "setup.json").write_text(json.dumps(setup, indent=1), encoding="utf-8", newline="\n")

    # -- the run -------------------------------------------------------------------------------------

    def load(self):
        a, site = self.a, f"synthetic-site:{STREAM}"
        devices = [f"{site}:l3-station{(i + 1) // 2}:l3-n{i}" for i in range(1, a.tools + 1)]
        machines = [{"device": d, "nodes": [f"Line2/Station1/Nutrunner{i}{s}" for s in NUTRUNNER]} for i, d in enumerate(devices, 1)]
        machines += [{"device": f"{site}:{equipment}", "nodes": [f"{prefix}.{m[0]}" for m in TYPES[kind][1]]} for kind, equipment, prefix in OTHERS]
        self.recorded, own = self.work / "load", self.work / "controller-registry"
        shutil.copytree(self.registry, own)  # the line's controller has its own copy, so it does not wait for Heimdall's lock
        config = {"opcua": self.opcua, "broker": self.mqtt, "group": GROUP, "edge": EDGE, "stream": STREAM, "issuer": ISSUER, "registry": str(own),
                  "keys": str(self.keys), "panelPki": str(self.keys / "panel-pki"), "panelUri": PANEL_URI, "out": str(self.recorded), "tools": a.tools,
                  "devices": devices, "machines": machines, "seconds": a.minutes * 60, "periodMs": a.period_ms, "sampleMs": a.sample_ms}
        path = self.work / "load.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        with open(self.work / "load.log", "w", encoding="utf-8") as log:
            self.processes["load"] = subprocess.Popen(
                ["java", "-Xmx1g", "-cp", os.pathsep.join(str(self.jar[j]) for j in ("heimdall", "gates")), str(pathlib.Path(__file__).with_name("LineLoad.java")), str(path)],
                stdout=log, stderr=subprocess.STDOUT)

    def through(self):
        """Ten measurements of Heimdall, one kill and one broker restart, then the end of the load."""
        begun, seconds, load = time.monotonic(), self.a.minutes * 60, self.processes["load"]
        plan = [(0.05 + 0.1 * i, self.measure) for i in range(10)] + [(0.35 + 0.02, self.kill), (0.65 + 0.02, self.broker_restart)]
        for share, action in sorted(plan, key=lambda x: x[0]):
            while time.monotonic() < begun + share * seconds:
                if load.poll() is not None or self.processes["heimdall"].poll() is not None:
                    raise RuntimeError("the load or Heimdall ended early")
                time.sleep(0.5)
            action(round(share, 2))
        if load.wait(timeout=seconds * 0.1 + 240) != 0:
            raise RuntimeError("the load failed, see load.log")
        self.processes.pop("load")

    def health(self):
        try:
            with urllib.request.urlopen(f"http://localhost:{HEALTH}/healthz", timeout=5) as r:
                return dict(x.split(" ") for x in r.read().decode().splitlines())
        except OSError:
            return {}

    def measure(self, share):
        pid = str(self.processes["heimdall"].pid)
        jcmd = lambda *argv: self.run("jcmd", pid, *argv).stdout
        jcmd("GC.run")
        heap = sum(int(k) for line in jcmd("GC.heap_info").splitlines() if "Metaspace" not in line and "class space" not in line for k in re.findall(r"\bused (\d+)K", line))
        threads = int(re.search(r"^java\.threads\.live=(\d+)", jcmd("PerfCounter.print"), re.M).group(1))
        size = sum(f.stat().st_size for f in (self.kit / "ledger").rglob("*.jsonl"))
        self.points.append({"share": share, "pid": pid, "heapAfterGcMb": round(heap / 1024, 1), "threads": threads, "ledgerMb": round(size / 2**20, 2),
                            "healthy": self.health().get("healthy")})
        print(json.dumps(self.points[-1]), flush=True)

    def recovers(self, name, begun):
        self.wait(lambda: self.health().get("healthy") == "1", f"Heimdall is not healthy after: {name}", 120)
        self.disturbed[name] = {"from": begun, "seconds": round(time.monotonic() - begun, 1)}

    def kill(self, _):
        begun = time.monotonic()
        self.stop("heimdall")  # Popen.kill: nothing is flushed or answered
        env = dict(x.split("=", 1) for x in (self.kit / "edge.env").read_text(encoding="utf-8").splitlines() if not x.startswith("#"))
        self.start("heimdall", "[BRIDGE] ready", "java", "-jar", self.jar["heimdall"], cwd=self.kit, **env)
        self.recovers("heimdall-killed", begun)

    def broker_restart(self, _):
        begun = time.monotonic()
        self.run("docker", "restart", "-t", "2", self.broker)
        self.recovers("broker-restarted", begun)

    # -- afterwards ----------------------------------------------------------------------------------

    def queries(self):
        """The audit of the ledger, and the history of one tag and of the whole line."""
        samples, ledger = sorted((self.recorded / "samples").glob("*.jsonl")), self.kit / "ledger"
        edge, = (p.parent for p in ledger.rglob("ledger.head"))
        audit = self.run("java", "-jar", self.jar["gates"], "command-log", "audit", edge, "--keys", self.registry, ok=(0, 1), step="audit").stdout.strip()
        tag = "nsu=urn:bifrost:opcua:sim;s=Line2/Station1/Nutrunner1/JoiningProcessManagement.SelectionCount"
        measured = "nsu=urn:bifrost:opcua:sim;s=Line1/Mixer1.Temp"
        # A quarter of the recording, by file; a short recording is one file and is asked whole.
        part = samples[:max(1, len(samples) // 4)]
        self.answers = {}
        for name, files, only in (("one tag, a quarter", part, [tag]), ("one tag", samples, [tag]), ("a tag no command changes", samples, [measured]),
                                  ("every commanded tag, a quarter", part, []), ("every commanded tag", samples, [])):
            out = self.a.out / ("history-" + re.sub(r"\W+", "-", name))
            argv = [x for f in files for x in ("--samples", f)] + [x for t in only for x in ("--tag", t)]
            code = self.run("java", "-jar", self.jar["gates"], "tag-history", self.registry, "--stream", STREAM, "--ledger", ledger, *argv, "--out", out,
                            ok=(0, 1), step=f"history: {name}").returncode
            self.answers[name] = {"exit": code, "manifest": json.loads((out / "manifest.json").read_text(encoding="utf-8")), "out": out}
        return audit


def lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def percentile(values, q):
    return round(sorted(values)[min(len(values) - 1, int(q * len(values)))], 1) if values else None


def judge(run, a, audit, plan, preflight):
    """What the three records say, held against each other."""
    told = lines(run.recorded / "commands.jsonl")
    ledger = [e["event"] for f in sorted((run.kit / "ledger").rglob("*.jsonl")) for e in lines(f)]
    segments = sorted(f.stem for f in (run.kit / "ledger").rglob("*.jsonl"))
    reserved = {e["cmdId"] for e in ledger if e["phase"] == "intent" and e["outcome"] == "reserved"}
    ended = collections.Counter((e["cmdId"], e["outcome"]) for e in ledger if e["phase"] == "outcome")
    applied = {c for (c, o) in ended if o == "applied"}
    open_ = reserved - {c for c, _ in ended}
    kinds = collections.defaultdict(list)
    for t in told:
        kinds[t["kind"]].append(t)
    panel = [t for t in kinds["panel"] if t["ok"]]
    selected = run.selections()
    whole = run.answers["every commanded tag"]
    changes = [e["data"] for e in lines(whole["out"] / "history.jsonl") if e["type"] == "bifrost.tag-history.change"]
    verdicts = collections.Counter(c["verdict"] for c in changes)
    undecided = [c for c in changes if c["verdict"] == "undecided"]
    unexplained = collections.Counter(c["tag"].rsplit("Nutrunner", 1)[1].split("/")[0] for c in changes if c["verdict"] == "not-in-ledger")
    refused = [t for k in ("without-permit", "sent-again") for t in kinds[k] if t["ms"] is not None]
    lost = [t for t in told if t["kind"] != "panel" and t["ms"] is None]
    orders = [t for t in kinds["ordered"] if t["ms"] is not None]
    tenth = max(20, len(orders) // 10)
    first, last = ([t["ms"] for t in part] for part in (orders[:tenth], orders[-tenth:]))
    same = [p for p in run.points if p["pid"] == run.points[-1]["pid"]]
    # A command is lost to a disturbance when it was under way, or due, while Heimdall or the broker was away.
    away = sum(d["seconds"] for d in run.disturbed.values()) + 2 * 5
    cases = {
        "mixed-line-from-one-register": plan["machines"] == a.tools + len(OTHERS) and plan["held"] == {HELD[1]: HELD[3]} and preflight["findings"] == [],
        "every-ordered-command-was-applied": bool(orders) and all(t["ok"] for t in orders),
        "nothing-else-was-applied": len(refused) > 0 and not any(t["ok"] for t in refused) and not {t["cmdId"] for t in kinds["without-permit"]} & (reserved | applied),
        "each-command-ran-once": len(applied) == sum(1 for (_, o) in ended if o == "applied") == sum(n for (_, o), n in ended.items() if o == "applied"),
        "only-the-disturbances-cost-commands": len(lost) <= away * 1000 / a.period_ms + 8,
        "the-machines-agree-with-the-ledger": len(applied) + len(panel) <= len(selected) <= len(applied) + len(panel) + len(open_),
        "the-ledger-is-whole": "COMPLETE" in audit and "NOT" not in audit,
        "the-ledger-crossed-midnight": len(segments) == 2 if a.faketime else True,
        "only-the-kill-left-commands-open": len(open_) <= 8,
        "the-history-explains-every-command": verdicts["explained"] == 2 * len(applied),
        "the-history-names-every-panel-change": unexplained == collections.Counter({str(t): 2 * n for t, n in collections.Counter(p["tool"] for p in panel).items()}),
        "the-history-leaves-only-open-commands-undecided": len(undecided) <= 2 * len(open_) and {c.get("cmdId") for c in undecided} <= open_,
        "no-verdict-on-a-tag-no-command-changes": [t.get("notJudged") for t in run.answers["a tag no command changes"]["manifest"]["tags"]] == ["not-a-target"],
        "answers-do-not-slow-down": statistics.median(last) <= 1.5 * statistics.median(first) + 50,
        "heap-does-not-grow": same[-1]["heapAfterGcMb"] <= 1.25 * same[1]["heapAfterGcMb"] + 16,
        "threads-do-not-grow": same[-1]["threads"] <= same[1]["threads"] + 8,
        "healthy-at-every-measurement": all(p["healthy"] == "1" for p in run.points),
    }
    return cases, {
        "commands": {k: dict(collections.Counter("applied" if t["ok"] else "refused" if t["ms"] is not None else t["detail"][:60] for t in v)) for k, v in kinds.items()},
        "refusals": dict(collections.Counter(re.sub(r"[0-9a-f-]{36}", "<id>", t["detail"])[:90] for t in refused)),
        "ledger": {"entries": len(ledger), "segments": segments, "applied": len(applied), "open": len(open_), "audit": audit.splitlines()[-1] if audit else ""},
        "selections": len(selected), "panel": len(panel), "verdicts": dict(verdicts), "undecided": dict(collections.Counter(c["reason"] for c in undecided)),
        "sampleMessages": whole["manifest"]["messages"], "sampleMb": round(sum(f.stat().st_size for f in (run.recorded / "samples").iterdir()) / 2**20, 1),
        "answerMs": {name: {"median": percentile(v, 0.5), "p99": percentile(v, 0.99)} for name, v in (("firstTenth", first), ("lastTenth", last), ("all", [t["ms"] for t in orders]))},
        "heimdall": run.points, "disturbances": {k: v["seconds"] for k, v in run.disturbed.items()}}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--minutes", type=float, default=10)
    p.add_argument("--tools", type=int, default=40)
    p.add_argument("--period-ms", type=int, default=1000)
    p.add_argument("--sample-ms", type=int, default=1000)
    p.add_argument("--broker-port", type=int, default=1893)
    p.add_argument("--sim-port", type=int, default=48412)
    p.add_argument("--faketime", type=pathlib.Path)
    a = p.parse_args()
    a.src, a.out, a.wrong = a.src.resolve(), a.out.resolve(), 0
    if a.tools < 8 or a.tools * a.period_ms < 40_000 // 2 or a.minutes < 3:
        p.error("--tools at least 8, a round of all tools at least 20 seconds, --minutes at least 3")
    if a.faketime:
        # Midnight at half time; two minutes go by before the load starts. Python itself was started without the shift.
        now = datetime.datetime.now(datetime.timezone.utc)
        midnight = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        shift = int((midnight - now).total_seconds() - 120 - a.minutes * 30)
        os.environ.update(LD_PRELOAD=str(a.faketime), FAKETIME=f"{shift:+d}s", FAKETIME_DONT_FAKE_MONOTONIC="1", DONT_FAKE_MONOTONIC="1")
    run = LongRun(a)
    try:
        run.plant()
        run.register()
        run.wait(lambda: "Started HiveMQ in" in run.run("docker", "logs", run.broker).stdout, "the broker is not ready", 90)
        plan, folder = run.submission("first")
        preflight = run.preflight("first", folder)
        run.publish(folder)
        run.install()
        run.grant({f"l3-n{i}" for i in range(1, a.tools + 1)})
        run.load()
        run.through()
        run.stop("heimdall")
        audit = run.queries()
    finally:
        run.down()
    cases, found = judge(run, a, audit, plan, preflight)
    report = {"id": "E24", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "minutes": a.minutes, "tools": a.tools, "machines": plan["machines"],
              "periodMs": a.period_ms, "sampleMs": a.sample_ms, **found, "seconds": run.seconds, "jarSha256": {k: e16.digest(j) for k, j in run.jar.items()}}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
