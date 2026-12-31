"""Acceptance of a new machine: the same tests on the virtual machine and on the installed one, tied to the approved release by signatures.

    python scripts/acceptance.py run    --plan plan.json --registry R --anchor-dir W --gates G --keys K --submission S --mimir M --endpoint URL
                                        --phase virtual|installed --operator "<command>" --out DIR [--virtual DIR]
    python scripts/acceptance.py sign   DIR --as NAME --key K
    python scripts/acceptance.py answer --plan plan.json --registry R --anchor-dir W --gates G --keys K --planning DIR --planning-head HEAD
                                        --virtual DIR --installed DIR [--installed DIR ...] [--endpoint URL]

The plan starts from questions somebody will ask once the line runs. Each question names the tests that show it can be answered, and the
recorded decision that asked for them. The addresses, the types and the meanings of state codes come from the release that Bifrost published
and from nowhere else, so a test that passes says something about that release on that machine.

``run`` operates the tools through somebody at the machine (--operator, one command a line) and reads them over OPC UA. A test whose signal is
not there is not failed but not possible, and the report says which signal is missing. On the installed machine it starts only with signed
evidence that the same release passed the same tests on the virtual one.

The evidence is an in-toto Statement with the predicate test-result v0.1 in a DSSE envelope: the subject is the release, the configuration is the
plan, the report and, for the installed machine, the evidence of the virtual one. ``answer`` reads all of it again and says which question can be
answered, what was repaired between two runs, and, given an endpoint, whether the machine still is the one that was accepted.

Two things the owner keeps apart from what is handed over: the witness of the newest head of the registry (--anchor-dir) and the newest signed
head of Sindri's planning record (--planning-head). Without them an older registry or an older record would pass for the present one.
A machine is known by its application URI, which OPC UA makes unique to an installed server.

Exit codes: 0 done and everything asked for holds, 1 it does not, 2 the evidence or the input cannot be used.
"""

import argparse
import base64
import datetime
import hashlib
import json
import pathlib
import shlex
import subprocess
import sys
import tempfile
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import load_der_private_key, load_der_public_key

STATEMENT, PREDICATE = "https://in-toto.io/Statement/v1", "https://in-toto.io/attestation/test-result/v0.1"
PAYLOAD_TYPE = "application/vnd.in-toto+json"
# The first entry of ServerArray and ServerStatus.BuildInfo: every OPC UA server has them, whoever made it.
BUILD = {"applicationUri": 2254, "productUri": 2262, "manufacturer": 2263, "product": 2261, "softwareVersion": 2264, "buildNumber": 2265}
MISSING = ("preflight.namespace", "preflight.node")
TIMELY = ("preflight.clock", "preflight.stale")
REASONABLE = 4.0  # seconds a value may take to show what was just done at the machine
FAILED_ALREADY = 1.0  # seconds it gets once the test has failed on that tool
SILENCE = 60.0  # seconds after which the other side of a conversation is taken to be gone


class Unusable(Exception):
    """Evidence or input that says nothing."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unusable(f"cannot read {path}: {e}") from e


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, indent=2) + "\n").encode())


def execute(*argv):
    """A program that ends by itself."""
    try:
        return subprocess.run([str(x) for x in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired as e:
        raise Unusable(f"{argv[0]} did not end within {e.timeout:.0f} s") from e


def now():
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# -- the release ---------------------------------------------------------------------------------------


class Release:
    """The release at the head of the plan's stream, after Bifrost verified the head and the whole history."""

    def __init__(self, registry, stream, gates, witness):
        said = []
        for verb in (("catalog", registry), ("verify-head", registry, stream, "--anchor-dir", witness)):
            done = execute("java", "-jar", gates, "mapping", *verb)
            if done.returncode:
                raise Unusable(f"Bifrost refuses the registry: {(done.stdout + done.stderr).strip()[-400:]}")
            said.append(done.stdout)
        head = json.loads(said[-1])["head"]
        self.name = f"releases/{head['id']}/{head['version']}/release.json"
        raw = (registry / "mappings" / self.name).read_bytes()
        self.sha256, self.version = digest(raw), head["version"]
        if self.sha256 != head["sha256"]:
            raise Unusable("the head names another release")
        payload = (registry / "mappings" / self.name).parent / "payload"
        self.proposal_sha256 = digest((payload / "proposal.json").read_bytes())
        documents = [load(payload / f["path"]) for f in load(payload / "proposal.json")["files"]]
        named = {(d["kind"], d["id"], d["version"]): d for d in documents if "kind" in d}
        self.tools = {}  # equipment -> member -> {node, transform, states}
        for d in documents:
            if d.get("kind") != "mapping-set":
                continue
            target = named["target-instance", d["targetInstanceRef"]["id"], d["targetInstanceRef"]["version"]]
            model = named["semantic-definition", target["semanticDefinitionRef"]["id"], target["semanticDefinitionRef"]["version"]]
            members, tool = {m["memberId"]: m for m in model["members"]}, self.tools.setdefault(d["equipmentInstanceId"], {})
            for m in d["mappings"]:
                source = named["source-definition", m["valueRef"]["sourceRef"]["id"], m["valueRef"]["sourceRef"]["version"]]
                member = m["memberPath"][0]["memberId"]
                meaning = {e["value"]: e["state"] for e in (members[member].get("states") or {"entries": []})["entries"]}
                tool[member] = {"source": source["id"], "node": f"nsu={source['access']['namespaceUri']};s={source['access']['identifier']}",
                                "states": {e["raw"]: meaning.get(e["value"]) for t in m["transform"] if t["op"] == "enum-map" for e in t["entries"]}}


# -- the machine ---------------------------------------------------------------------------------------


class Talk:
    """A program that answers every line it is given with one line."""

    def __init__(self, argv, log):
        self.log = open(log, "w", encoding="utf-8")
        self.process = subprocess.Popen([str(x) for x in argv], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, text=True, encoding="utf-8", errors="replace")

    def answer(self):
        gone = threading.Timer(SILENCE, self.process.kill)  # a killed program ends the line we wait for
        gone.start()
        line = self.process.stdout.readline()
        gone.cancel()
        if not line:
            raise Unusable(f"{self.process.args[-2:]} ended, see {self.log.name}")
        return line.strip()

    def say(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return self.answer()

    def close(self):
        try:
            self.process.stdin.write("stop\n")
            self.process.stdin.close()
            self.process.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        self.log.close()


def server(probe):
    read = json.loads(probe.say("read\t" + "\t".join(f"nsu=http://opcfoundation.org/UA/;i={i}" for i in BUILD.values())))["values"]
    return {name: v["value"] if v["good"] else None for name, v in zip(BUILD, read)}


class Trial:
    """The tests on one machine. ``results`` has one row per test and tool: passed, failed or not-possible, and why."""

    def __init__(self, plan, release, preflight, probe, person):
        self.plan, self.release, self.preflight, self.probe, self.person, self.results, self.patience = plan, release, preflight, probe, person, [], REASONABLE
        self.seen = {}  # equipment -> the states it was seen in
        self.missing = {(f["equipmentInstanceId"], f["document"]): f["code"] for f in preflight["findings"] if f["code"] in MISSING}

    def row(self, test, tool, problems, possible=True):
        self.results.append({"test": test, "equipment": tool, "outcome": "not-possible" if not possible else "failed" if problems else "passed", "why": problems})

    def read(self):
        """{tool: {member: value}} of everything the release reads. A value that is not good is None."""
        where = [(t, m, s["node"]) for t, tool in self.release.tools.items() for m, s in tool.items() if (t, s["source"]) not in self.missing]
        values = json.loads(self.probe.say("read\t" + "\t".join(n for _, _, n in where)))["values"]
        got = {t: {} for t in self.release.tools}
        for (t, m, _), v in zip(where, values):
            got[t][m] = v["value"] if v["good"] else None
        return got

    def until(self, tool, wanted):
        """Reads until the tool shows ``wanted`` or it had time enough. Returns the last reading and what it does not show."""
        end = time.monotonic() + self.patience
        while True:
            got = self.read()
            wrong = [f"{m} is {got[tool].get(m)!r}, expected {v!r}" for m, v in wanted.items() if got[tool].get(m) != v]
            if not wrong:
                return got, wrong
            if time.monotonic() > end:
                self.patience = FAILED_ALREADY
                return got, wrong
            time.sleep(0.05)

    def do(self, verb, tool, *rest):
        if (said := self.person.say(" ".join((verb, tool, *rest)))) != "done":
            raise Unusable(f"nobody could {verb} {tool}: {said}")

    def unmoved(self, tool, before, after, *members):
        return [f"{m} of {o} moved as well" for o in before if o != tool for m in members if m in before[o] and before[o][m] != after[o].get(m)]

    def signals(self):
        findings = self.preflight["findings"]
        for tool, members in self.release.tools.items():
            mine = [f for f in findings if f["equipmentInstanceId"] == tool]
            self.row("signals-as-approved", tool, [f"{f['document']}: {f['code']}, expected {f['expected']}, found {f['actual']}" for f in mine if f["code"] not in TIMELY])
            self.row("time-as-approved", tool, [f"{f['document'] or 'server clock'}: {f['code']}, found {f['actual']}" for f in findings
                                                if f["code"] in TIMELY and f["equipmentInstanceId"] in (tool, None)])

    def car(self, tool):
        problems = []
        for n in (1, 2):  # two cars: one alone would not show that the second replaces the first
            before = self.read()
            unit, visit = f"UNIT-{tool}-{n}", f"visit-{tool}-{n}"
            self.do("stand", tool, unit, visit)
            after, wrong = self.until(tool, {"unit": unit, "visit": visit, "present": True})
            problems += wrong + self.unmoved(tool, before, after, "unit", "visit", "present")
            self.do("leave", tool)
            problems += self.until(tool, {"present": False})[1]
        return problems

    def program(self, tool):
        first = self.read()
        at = first[tool]
        other = next((p for pair in self.plan["programs"] if at["selected-process"] in pair for p in pair if p != at["selected-process"]), None)
        if not other:
            return [f"the plan knows no second program beside {at['selected-process']!r}"]
        problems = []
        # There, back again, and the same once more: a tool that shows only which program is selected cannot tell the last two from no change.
        for n, process in enumerate((other, at["selected-process"], at["selected-process"]), 1):
            self.do("select", tool, process)
            after, wrong = self.until(tool, {"selected-process": process, "selection-count": at["selection-count"] + n})
            problems += wrong + self.unmoved(tool, first, after, "selected-process", "selection-count")
        return problems

    def runs(self, tool):
        first, problems = self.read(), []
        count = first[tool]["cycles"]
        for n, result in enumerate(("ok", "nok", "ok"), 1):  # the count is of runs, not of good ones
            problems += self.once(tool, result, count + n)
        self.probe.say("disconnect")
        for result in ("ok", "ok"):
            for verb in (("start", tool, result), ("finish", tool)):
                self.do(*verb)
                time.sleep(self.plan.get("holdSeconds", 0.6))  # nobody reads, so the time has to do
        self.probe.say("connect")
        after, wrong = self.until(tool, {"running": False, "cycles": count + 5})
        return problems + [f"after two runs that nobody read: {w}" for w in wrong] + self.unmoved(tool, first, after, "cycles")

    def once(self, tool, result, count):
        self.do("start", tool, result)
        problems = self.until(tool, {"running": True, "cycles": count})[1]
        self.do("finish", tool)
        return problems + self.until(tool, {"running": False, "cycles": count})[1]

    def states(self, tool):
        meaning, problems = self.release.tools[tool]["state"]["states"], []
        if not meaning or None in meaning.values():
            return ["the release does not say what the codes mean"]
        for running, verb in ((False, None), (True, ("start", tool, "ok")), (False, ("finish", tool))):
            if verb:
                self.do(*verb)
            got, wrong = self.until(tool, {"running": running})
            end = time.monotonic() + self.patience
            while meaning.get(str(got[tool].get("state"))) != ("Executing" if running else "NotExecuting") and time.monotonic() < end:
                time.sleep(0.05)
                got = self.read()
            code, state = got[tool].get("state"), meaning.get(str(got[tool].get("state")))
            self.seen.setdefault(tool, set()).add(state)
            if state is None:
                wrong.append(f"code {code!r} has no approved meaning")
            elif state != ("Executing" if running else "NotExecuting"):
                wrong.append(f"code {code!r} means {state} while the tool {'runs' if running else 'stands ready'}")
            problems += wrong
        return problems

    def all(self):
        self.signals()
        how = {"car-at-the-tool": self.car, "program-change-counted": self.program, "runs-counted": self.runs, "states-known": self.states}
        for test, needs in self.plan["tests"].items():
            if test not in how:
                continue
            for tool, members in self.release.tools.items():
                gone = [f"no signal {m}" + ("" if m in members else " in the release") for m in needs["members"] if m not in members or (tool, members[m]["source"]) in self.missing]
                self.patience = REASONABLE
                self.row(test, tool, gone or how[test](tool), possible=not gone)
        return self.results


def run(a):
    plan = load(a.plan)
    release = Release(a.registry, plan["stream"], a.gates, a.anchor_dir)
    if release.proposal_sha256 != digest((a.submission / "proposal.json").read_bytes()):
        raise Unusable("the submission is not the one the release was made from")
    if (a.phase == "installed") != bool(a.virtual):
        raise Unusable("the installed machine needs --virtual with the evidence of the virtual one, and only that machine")
    before = evidence(a.virtual, "virtual", plan, digest(a.plan.read_bytes()), release, a.keys) if a.virtual else None
    if before and before["result"] != "PASSED":
        raise Unusable("the release did not pass on the virtual machine")
    a.out.mkdir(parents=True)
    begun, checked = now(), execute("java", "-jar", a.mimir, "preflight", a.submission, a.endpoint, a.out / "preflight.json")
    if checked.returncode not in (0, 1):
        raise Unusable(f"Mimir could not look at {a.endpoint}: {checked.stderr.strip()[-400:]}")
    preflight, lib = load(a.out / "preflight.json"), pathlib.Path(__file__).parent / "lib"
    probe = Talk(["java", "-cp", a.probe_jar or a.gates.parents[2] / "heimdall/target/bifrost-heimdall.jar", lib / "AcceptanceProbe.java", a.endpoint], a.out / "probe.log")
    person = Talk(shlex.split(a.operator), a.out / "operator.log")
    try:
        probe.say("connect")
        if person.answer() != "ready":
            raise Unusable("nobody is at the machine")
        observed = server(probe)
        trial = Trial(plan, release, preflight, probe, person)
        results = trial.all()
    finally:
        probe.close()
        person.close()
    report = {"phase": a.phase, "plan": {"id": plan["id"], "version": plan["version"], "sha256": digest(a.plan.read_bytes())},
              "release": {"name": release.name, "version": release.version, "sha256": release.sha256}, "endpoint": a.endpoint, "server": observed,
              "begunAt": begun, "endedAt": now(), "preflight": {"proposalSha256": preflight["submission"]["proposalSha256"], "findings": len(preflight["findings"])},
              "statesNotSeen": {t: sorted(set(m["state"]["states"].values()) - trial.seen.get(t, set())) for t, m in release.tools.items() if "state" in m}, "results": results}
    save(a.out / "report.json", report)
    shown = {o: [r for r in results if r["outcome"] == o] for o in ("passed", "failed", "not-possible")}
    statement = {"_type": STATEMENT, "subject": [{"name": release.name, "digest": {"sha256": release.sha256}}], "predicateType": PREDICATE, "predicate": {
        "result": "PASSED" if len(shown["passed"]) == len(results) else "FAILED",
        "configuration": [{"name": "plan.json", "digest": {"sha256": report["plan"]["sha256"]}}, {"name": "report.json", "digest": {"sha256": digest((a.out / "report.json").read_bytes())}},
                          *([{"name": "virtual", "digest": {"sha256": before["sha256"]}}] if before else [])],
        "passedTests": [name(r) for r in shown["passed"]], "failedTests": [name(r) for r in results if r["outcome"] != "passed"]}}
    save(a.out / "evidence.dsse.json", {"payloadType": PAYLOAD_TYPE, "payload": base64.b64encode(json.dumps(statement, separators=(",", ":")).encode()).decode(), "signatures": []})
    print(json.dumps({"result": statement["predicate"]["result"], **{o: len(r) for o, r in shown.items()}}))
    return 0 if statement["predicate"]["result"] == "PASSED" else 1


# -- the evidence --------------------------------------------------------------------------------------


def name(result):
    return f"{result['test']}/{result['equipment']}"


def message(body):
    return f"DSSEv1 {len(PAYLOAD_TYPE)} {PAYLOAD_TYPE} {len(body)} ".encode() + body


def sign(a):
    envelope = load(a.folder / "evidence.dsse.json")
    if any(s["keyid"] == a.principal for s in envelope["signatures"]):
        raise Unusable(f"{a.principal} signed already")
    body = base64.b64decode(envelope["payload"])
    said = {c["name"]: c["digest"]["sha256"] for c in json.loads(body)["predicate"]["configuration"]}
    if said["report.json"] != digest((a.folder / "report.json").read_bytes()):
        raise Unusable("the report is not the one the evidence was made for")
    key = load_der_private_key(base64.b64decode(a.key.read_text(encoding="ascii").strip()), None)
    envelope["signatures"].append({"keyid": a.principal, "sig": base64.b64encode(key.sign(message(body))).decode()})
    save(a.folder / "evidence.dsse.json", envelope)
    return 0


def trusted(path):
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entry = json.loads(line)
            key = load_der_public_key(base64.b64decode(entry["publicKey"]))
            if any(key == k for who, keys in found.items() if who != entry["principal"] for k in keys):
                raise Unusable(f"{path}: two names share one key")
            found.setdefault(entry["principal"], []).append(key)
    return found


def signed(envelope, body, principal, keys):
    for key in keys.get(principal, []):
        for s in envelope["signatures"]:
            try:
                key.verify(base64.b64decode(s["sig"]), message(body))
                return True
            except InvalidSignature:
                continue
    return False


def evidence(folder, phase, plan, plan_sha256, release, keys, virtual=None):
    """What one signed run says about this very release and plan. Raises if it says it about anything else, or if a signature is missing."""
    raw = (folder / "evidence.dsse.json").read_bytes()
    try:
        envelope = json.loads(raw)
        body = base64.b64decode(envelope["payload"], validate=True)
        known = trusted(keys)
        if absent := [who for who in plan["signers"][phase] if not signed(envelope, body, who, known)]:
            raise Unusable(f"{phase}: no signature of {', '.join(absent)}")
        statement = json.loads(body)
        predicate, subject = statement["predicate"], statement["subject"]
        if envelope["payloadType"] != PAYLOAD_TYPE or statement["_type"] != STATEMENT or statement["predicateType"] != PREDICATE:
            raise Unusable(f"{phase}: not a test result")
        said = {c["name"]: c["digest"]["sha256"] for c in predicate["configuration"]}
        report_raw = (folder / "report.json").read_bytes()
        report = json.loads(report_raw)
        expected = {"plan.json": plan_sha256, "report.json": digest(report_raw), **({"virtual": virtual} if virtual else {})}
        if [s["digest"]["sha256"] for s in subject] != [release.sha256]:
            raise Unusable(f"{phase}: the evidence is about release {report['release']['version']}, installed is {release.version}")
        for part, sha in expected.items():
            if said.get(part) != sha:
                raise Unusable(f"{phase}: the evidence was made with another {part}")
        rows = report["results"]
        everything = {f"{t}/{e}" for t in plan["tests"] for e in release.tools}
        if len(rows) != len(everything) or {name(r) for r in rows} != everything:
            raise Unusable(f"{phase}: not every test was made on every tool")
        passed = {name(r) for r in rows if r["outcome"] == "passed"}
        if report["phase"] != phase or set(predicate["passedTests"]) != passed or set(predicate["failedTests"]) != everything - passed \
                or predicate["result"] != ("PASSED" if passed == everything else "FAILED"):
            raise Unusable(f"{phase}: the evidence and the report differ")
    except (ValueError, KeyError, TypeError, OSError) as e:
        raise Unusable(f"{phase}: the evidence cannot be read: {e!r}") from e
    return {"result": predicate["result"], "sha256": digest(raw), "report": report, "rows": {name(r): r for r in rows}}


def decisions(planning, head, keys, plan):
    """changeId -> the decision that stands, from Sindri's planning record. A decision that was taken up again and decided anew does not.

    The record has to end where the newest head says: with fewer lines something was removed, and nobody signed any lines after it."""
    with tempfile.TemporaryDirectory() as folder:  # a copy, because whoever writes the record holds its lock
        work = pathlib.Path(folder)
        (work / "journal.jsonl").write_bytes((planning / "journal.jsonl").read_bytes())
        said = []
        for verb in (("check-head", head.resolve(), "--signed-by", plan["record"]["keeper"], "--head-keys", keys.resolve()), ("export", "--out", work)):
            done = execute(sys.executable, "-m", "sindri.planning", "--data", folder, "--site", plan["record"]["site"], *verb)
            if done.returncode:
                raise Unusable(f"the planning record: {done.stderr.strip()[-400:]}")
            said.append(json.loads(done.stdout))
        if said[0]["since"]:
            raise Unusable(f"the planning record: {said[0]['since']} lines were added after its head was signed")
        exported = (work / "changes.jsonl").read_text(encoding="utf-8")
    found, followed = {}, {}
    for line in exported.splitlines():
        d = json.loads(line)["data"]
        if d["event"] == "opened" and "follows" in d:
            followed[d["changeId"]] = d["follows"]
        elif d["event"] == "decided":
            found[d["changeId"]] = {"changeId": d["changeId"], "adopted": d["adopted"], "decidedBy": d["decidedBy"], "why": d["why"], "notAdopted": d["notAdopted"]}
            found.pop(followed.get(d["changeId"]), None)
    return found


def answer(a):
    plan, plan_sha256 = load(a.plan), digest(a.plan.read_bytes())
    release, decided = Release(a.registry, plan["stream"], a.gates, a.anchor_dir), decisions(a.planning, a.planning_head, a.keys, plan)
    virtual = evidence(a.virtual, "virtual", plan, plan_sha256, release, a.keys)
    if virtual["result"] != "PASSED":
        raise Unusable("the release did not pass on the virtual machine")
    runs = [evidence(f, "installed", plan, plan_sha256, release, a.keys, virtual["sha256"]) for f in a.installed]
    machines = {r["report"]["server"]["applicationUri"] for r in runs}
    if len(machines) != 1 or not machines - {None, virtual["report"]["server"]["applicationUri"]}:
        raise Unusable(f"the runs are not of one installed machine: {sorted(map(str, machines))}")
    if [r["report"]["begunAt"] for r in runs] != sorted(r["report"]["begunAt"] for r in runs):
        raise Unusable("the runs on the installed machine are not in their order")
    first, last = runs[0]["rows"], runs[-1]["rows"]
    questions = []
    for q in plan["questions"]:
        decision = decided.get(q["decision"])
        lost = [{"test": n, "why": last[n]["why"]} for t in q["tests"] for n in sorted(last) if n.startswith(t + "/") and last[n]["outcome"] != "passed"]
        questions.append({"question": q["id"], "text": q["text"], "decision": decision, "answerable": not lost, "lost": lost})
    told = {"release": {"version": release.version, "sha256": release.sha256}, "virtual": virtual["result"], "installed": runs[-1]["result"], "runs": len(runs),
            "asOnTheVirtualMachine": sorted(n for n, r in first.items() if r["outcome"] == "passed"),
            "repaired": sorted(n for n, r in last.items() if r["outcome"] == "passed" and first[n]["outcome"] != "passed"),
            "broken": sorted(n for n, r in last.items() if r["outcome"] == "failed"), "notPossible": sorted(n for n, r in last.items() if r["outcome"] == "not-possible"),
            "worse": sorted(n for n, r in last.items() if r["outcome"] != "passed" and first[n]["outcome"] == "passed"), "statesNotSeen": runs[-1]["report"]["statesNotSeen"],
            "questions": questions, "server": runs[-1]["report"]["server"]}
    if a.endpoint:
        probe = Talk(["java", "-cp", a.probe_jar or a.gates.parents[2] / "heimdall/target/bifrost-heimdall.jar", pathlib.Path(__file__).parent / "lib/AcceptanceProbe.java", a.endpoint],
                     a.installed[-1] / "probe-now.log")
        try:
            probe.say("connect")
            present = server(probe)
        finally:
            probe.close()
        told["changedSince"] = {k: [v, present[k]] for k, v in told["server"].items() if v != present[k]}
    told["accepted"] = runs[-1]["result"] == "PASSED" and not told.get("changedSince") and all(q["decision"] for q in questions)
    print(json.dumps(told, indent=2))
    return 0 if told["accepted"] else 1


def main():
    p = argparse.ArgumentParser()
    verbs = p.add_subparsers(dest="verb", required=True)
    path = pathlib.Path
    r, s, w = verbs.add_parser("run"), verbs.add_parser("sign"), verbs.add_parser("answer")
    for v in (r, w):
        for option in ("--plan", "--registry", "--gates", "--keys"):
            v.add_argument(option, type=path, required=True)
        v.add_argument("--anchor-dir", type=path, required=True, help="the owner's witness of the newest head, see Bifrost's mapping verify-head")
        v.add_argument("--probe-jar", type=path, help="a jar with the Eclipse Milo client; that of Heimdall beside --gates if left out")
    for option in ("--submission", "--mimir", "--out"):
        r.add_argument(option, type=path, required=True)
    r.add_argument("--endpoint", required=True)
    r.add_argument("--phase", choices=("virtual", "installed"), required=True)
    r.add_argument("--operator", required=True, help="the program that stands for the person at the machine")
    r.add_argument("--virtual", type=path, help="folder of the signed run on the virtual machine")
    s.add_argument("folder", type=path)
    s.add_argument("--as", dest="principal", required=True)
    s.add_argument("--key", type=path, required=True)
    w.add_argument("--planning", type=path, required=True, help="folder of Sindri's planning record")
    w.add_argument("--planning-head", type=path, required=True, help="the newest signed head of that record, as the owner keeps it")
    w.add_argument("--virtual", type=path, required=True)
    w.add_argument("--installed", type=path, action="append", required=True)
    w.add_argument("--endpoint", help="ask the machine whether it still is the one that was accepted")
    a = p.parse_args()
    try:
        return {"run": run, "sign": sign, "answer": answer}[a.verb](a)
    except Unusable as e:
        print(f"unusable: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
