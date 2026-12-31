"""E44: a machine is accepted twice, as a virtual one and as the one the supplier installed, with the same tests and against the same release.

    python scripts/lib/e44.py --src work/src --out work/e44 [--jobs 4] [--port 48440]

Runs with an interpreter that has Tyr's requirements, Sindri and asyncua. The jars of Bifrost and Mimir must be built under <src>.

  1. Before there is a plant, Sindri's planning record takes the questions the line has to answer, the options and the decisions. One decision
     is taken up again and decided anew. The end of the record is signed and given to the owner.
  2. Tyr makes the submission for two nutrunners from a register and one type definition, and Bifrost publishes it.
  3. scripts/acceptance.py runs the tests of scenarios/e44/plan.json on Bifrost's simulator. The integrator signs.
  4. It runs them again on supplier_tools.py, an OPC UA server of another make with the same addresses: once as agreed, once with each defect
     a delivery may have, and once as a first delivery with two defects that is then repaired. Integrator and owner sign.
  5. Refused are evidence that was altered, left unsigned, made with another plan, for another release or on another machine, a registry or a
     planning record that was put back to an earlier day, and a machine whose software changed.

What belongs to the owner alone lies in <out>/owner: the witness of the newest head of the registry and the signed head of the planning record.
"""

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLAN = ROOT / "scenarios/e44/plan.json"
STREAM, SITE, TOOLS = "line5", "new-site", ("l5-n1", "l5-n2")
OPC_STATES = {"0": "NotAvailable", "1": "OutOfService", "2": "NotExecuting", "3": "Executing"}
BOTH = TOOLS
# defect -> the tests that do not pass, all others do
DEFECTS = {
    "no-counter=2": {"signals-as-approved": ("l5-n2",), "runs-counted": ("l5-n2",)},
    "counts-good-only=1": {"runs-counted": ("l5-n1",)},
    "silent-program=1": {"program-change-counted": ("l5-n1",)},
    "odd-state=2": {"states-known": ("l5-n2",)},
    "idle-as-broken=1": {"states-known": ("l5-n1",)},
    "no-unit=1": {"car-at-the-tool": ("l5-n1",)},
    "crossed": {t: BOTH for t in ("car-at-the-tool", "program-change-counted", "runs-counted", "states-known")},
    "old-clock": {"time-as-approved": BOTH},
}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, indent=1) + "\n").encode())


def call(*argv, ok=(0,), cwd=None):
    done = subprocess.run([str(x) for x in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=600)
    if done.returncode not in ok:
        raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}\n{done.stdout[-3000:]}{done.stderr[-3000:]}")
    return done


class Server:
    """A machine that runs while the block lasts."""

    def __init__(self, log, ready, *argv, **env):
        self.log, self.ready = log, ready
        with open(log, "w", encoding="utf-8") as out:
            self.process = subprocess.Popen([str(x) for x in argv], stdout=out, stderr=subprocess.STDOUT, env={**os.environ, **env})

    def __enter__(self):
        end = time.monotonic() + 60
        while self.ready not in self.log.read_text(encoding="utf-8", errors="replace"):
            if self.process.poll() is not None or time.monotonic() > end:
                self.__exit__()
                raise RuntimeError(f"{self.log.name}: not ready\n{self.log.read_text(encoding='utf-8', errors='replace')[-2000:]}")
            time.sleep(0.1)
        return self

    def __exit__(self, *_):
        self.process.kill()
        self.process.wait()


class Gate:
    def __init__(self, a):
        self.a, self.out, self.tyr = a, a.out, a.src / "tyr"
        self.jar = {n: a.src / "bifrost" / n / "target" / f"bifrost-{n}.jar" for n in ("gates", "sim", "heimdall")} | {"mimir": a.src / "mimir/target/mimir.jar"}
        self.registry, self.owner, self.inputs = (self.out / n for n in ("registry", "owner", "inputs"))
        for d in (self.registry / "identity", self.owner, self.inputs):
            d.mkdir(parents=True)
        self.witness, self.head = self.owner / "witness", self.owner / "planning-head.dsse.json"
        self.keys = Path(tempfile.mkdtemp(prefix="e44-keys-"))  # private keys live for this run only, and never beside its results
        self.cases, self.second = {}, 0

    def key(self, *names):
        return "".join(call("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", n, "--out", self.keys).stdout.splitlines()[0] + "\n" for n in names)

    # -- what was decided before there was a plant ------------------------------------------------------

    def planning(self, *verb, ok=(0,), data=None):
        return call(sys.executable, "-m", "sindri.planning", "--data", data or self.out / "planning", "--site", SITE, *verb, ok=ok)

    def record(self, op, data=None, **fields):
        self.second += 1
        command = {"commandId": f"plan-{self.second}", "receivedAt": f"2026-12-31T01:{self.second // 60:02d}:{self.second % 60:02d}.000Z", "op": op, **fields}
        path = self.inputs / "command.jsonl"
        path.write_text(json.dumps(command) + "\n", encoding="utf-8")
        self.planning("apply", path, data=data)

    def decide(self, change, equipment, question, options, adopted, why, check, data=None, **more):
        """options: name -> (summary, what it is expected to bring, up or down, why not or None)."""
        self.record("open-change", data, changeId=change, equipment=equipment, question=question, openedBy="quality", evidenceRef="urn:new-site:minutes:7", **more)
        for name, (summary, measure, direction, _) in options.items():
            self.record("propose-option", data, changeId=change, option=name, proposedBy="integrator", summary=summary, why=f"so that {measure} goes {direction}",
                        expected={"measure": measure, "direction": direction})
        self.record("decide-change", data, changeId=change, adopted=adopted, decidedBy="owner", why=why, notAdopted={n: o[3] for n, o in options.items() if n != adopted}, noOtherOption=None,
                    check={"compare": "the virtual and the installed machine", "records": ["the acceptance report of both"], "passes": check,
                           "refuseIf": ["the release differs", "the plan differs"]})

    def decisions(self):
        tool, station = f"{SITE}:{STREAM}:l5-station1:l5-n1", f"{SITE}:{STREAM}:l5-station1"
        self.decide("NB-1", tool, "Do the tools say themselves which car they work on and how often their program was selected?", {
            "tool-says-it": ("unit, visit and a selection count at the tool", "cars held without need after a wrong program", "down", None),
            "by-the-clock": ("join the tool to the car by time alone", "signals to deliver", "down", "two clocks that differ give the wrong car")},
            "tool-says-it", "a program changed back is seen by the count alone", "car-at-the-tool and program-change-counted")
        measure = "cars held without need after a tool fails its check"
        self.decide("NB-2", tool, "How do we know that a tool ran while its records were lost?", {
            "results-only": ("compare the results that arrived", "signals to deliver", "down", None), "count-runs": ("the tool counts its runs", measure, "down", "one more signal to pay for")},
            "results-only", "the results are there already", "results arrive")
        self.decide("NB-3", station, "How does the line say why it stands?", {
            "standard-states": ("the four states of OPC 40001-1", "stops nobody can explain", "down", None),
            "supplier-codes": ("the codes of each supplier as they are", "work for the supplier", "down", "every station would mean something else")},
            "standard-states", "one meaning for every station", "states-known")
        self.decide("NB-4", tool, "A lost result leaves no trace: do the tools count their runs after all?", {
            "count-runs": ("the tool counts its runs", measure, "down", None), "results-only": ("compare the results that arrived", "signals to deliver", "down", "a lost result is not seen")},
            "count-runs", "the count shows a run whose result was lost", "runs-counted", follows="NB-2")

    def sign_record(self, head):
        self.planning("sign-head", "--as", "keeper", "--key", self.keys / "keeper.key", "--out", head)

    # -- the release ---------------------------------------------------------------------------------------

    def describe(self):
        no_unit = {"status": "not-applicable"}
        t = load(self.tyr / "fixtures/line-onboarding/nutrunner.type.json")
        t |= {"id": "accepted-nutrunner", "evidence": "Acceptance plan nutrunner-acceptance 1.0.0", "workOrderMethod": None}
        model = t["semanticDefinition"]
        model |= {"id": "accepted-nutrunner-model", "schemaVersion": "2.34.0"}
        model["members"] += [
            {"memberId": "cycles", "name": "OperationCycleCounter", "semanticId": "urn:bifrost:sem:Tool/OperationCycleCounter", "description": "Times the tool began to run (OPC 40001-1)",
             "valueType": "Int32", "unit": no_unit, "role": "status", "range": None},
            {"memberId": "state", "name": "MachineryItemState", "semanticId": "urn:bifrost:sem:Tool/MachineryItemState", "description": "State of the tool (OPC 40001-1)", "valueType": "String",
             "unit": no_unit, "role": "status", "range": None,
             "states": {"standard": "OPC 40001-1 MachineryItemState", "entries": [{"value": s, "state": s} for s in OPC_STATES.values()]}}]
        t["signals"] += [
            {"id": "cycles", "memberId": "cycles", "nodeSuffix": "/OperationCounters.OperationCycleCounter", "valueType": "UInt32", "inputStage": "already-engineered", "unit": no_unit,
             "transform": [{"op": "cast", "to": "Int32", "rounding": "exact", "overflow": "error"}]},
            {"id": "state", "memberId": "state", "nodeSuffix": "/MachineryItemState.CurrentState.Number", "valueType": "UInt32", "inputStage": "already-engineered", "unit": no_unit,
             "transform": [{"op": "enum-map", "entries": [{"raw": c, "value": s} for c, s in OPC_STATES.items()], "onUnknown": "bad-quality"}]}]
        save(self.inputs / "nutrunner.type.json", t)
        save(self.inputs / "setup.json", {
            "kind": "line-setup", "schemaVersion": "1.0.0", "streamId": STREAM, "hierarchyId": "new-plant", "label": "New plant", "reviewer": "line-engineer", "origin": "synthetic",
            "register": {"path": "register.csv", "capturedAt": "2026-12-31T00:00:00Z"}, "types": ["nutrunner.type.json"],
            "servers": [{"id": "plc", "label": "Tool controller", "accessProfileRef": "s7-1500-opcua-v1", "namespaceUri": "urn:bifrost:opcua:sim", "certificate": None}], "command": None})
        rows = ["equipmentInstanceId,label,equipmentLevel,parent,type,server,nodePrefix,overrides,hold", f"{SITE},New site,SITE_1,,,,,,", f"{STREAM},Line 5,PRODUCTIONLINE_5,{SITE},,,,,",
                f"l5-station1,Station 1,WORKCELL_6,{STREAM},,,,,"]
        rows += [f"{t},Nutrunner {t[-1]},WORKUNIT_11,l5-station1,accepted-nutrunner@1.0.0,plc,Line2/Station1/Nutrunner{t[-1]},," for t in TOOLS]
        (self.inputs / "register.csv").write_bytes(("\n".join(rows) + "\n").encode())

    def submission(self, name, setup=None):
        tool, db, setup = self.tyr / "backend/line_onboarding.py", self.out / "line.sqlite3", setup or self.inputs / "setup.json"
        plan = json.loads(call(sys.executable, tool, "plan", "--db", db, "--setup", setup).stdout)
        call(sys.executable, tool, "apply", "--db", db, "--setup", setup, "--plan-sha256", plan["planSha256"])
        done = json.loads(call(sys.executable, tool, "submit", "--db", db, "--id", name, "--by", "proposer", "--bifrost-jar", self.jar["gates"], "--mapping-registry", self.registry).stdout)
        if done["preflightFindings"]:
            raise RuntimeError(f"Tyr finds {done['preflightFindings']}")
        return Path(done["path"])

    def publish(self, folder, version, registry=None, witness=None):
        signers = ("--by", "proposer", "--by-key", self.keys / "proposer.key", "--approved-by", "approver", "--approved-by-key", self.keys / "approver.key")
        call("java", "-jar", self.jar["gates"], "mapping", "approve", registry or self.registry, folder, f"approval-{version}", *signers)
        call("java", "-jar", self.jar["gates"], "mapping", "publish", registry or self.registry, folder, "line5-tools", version, "--approval", f"approval-{version}", *signers,
             "--anchor-dir", witness or self.witness)

    # -- the tests -----------------------------------------------------------------------------------------

    def acceptance(self, verb, *argv, ok=(0,), plan=PLAN, registry=None, witness=None, keys=None):
        common = () if verb == "sign" else ("--plan", plan, "--registry", registry or self.registry, "--anchor-dir", witness or self.witness, "--gates", self.jar["gates"],
                                            "--keys", keys or self.keys / "people.jsonl")
        return call(sys.executable, ROOT / "scripts/acceptance.py", verb, *common, *argv, ok=ok)

    def sign(self, folder, *who):
        for name in who:
            self.acceptance("sign", folder, "--as", name, "--key", self.keys / f"{name}.key")

    def virtual(self):
        port = self.a.port
        with Server(self.out / "sim.log", "OPC-UA sim listening", "java", "-Dbifrost.sim.scanMs=100", "-jar", self.jar["sim"], SIM_BIND_PORT=str(port)):
            endpoint = f"opc.tcp://localhost:{port}"
            operator = f'java -cp "{self.jar["heimdall"].as_posix()}" "{(HERE / "VirtualTools.java").as_posix()}" {endpoint}'
            self.acceptance("run", "--submission", self.folder, "--mimir", self.jar["mimir"], "--endpoint", endpoint, "--phase", "virtual", "--operator", operator, "--out", self.out / "virtual", ok=(0, 1))
        self.sign(self.out / "virtual", "integrator")

    def supplier(self, name, n, *defects, software="2.1.0", serial="0815"):
        port, control = self.a.port + n, self.a.port + 100 + n
        return Server(self.out / f"{name}.log", "listening", sys.executable, HERE / "supplier_tools.py", "serve", "--port", port, "--control", control, "--software", software, "--serial", serial,
                      *(x for d in defects for x in ("--defect", d))), f"opc.tcp://localhost:{port}", control

    def installed(self, name, n, *defects, **which):
        """One run on the supplier's machine, signed by both."""
        machine, endpoint, control = self.supplier(name, n, *defects, **which)
        folder = self.out / "installed" / name
        with machine:
            self.trial(folder, endpoint, control)
        self.sign(folder, "integrator", "owner")
        return folder

    def trial(self, folder, endpoint, control, ok=(0, 1), virtual=None, **more):
        operator = f'"{Path(sys.executable).as_posix()}" "{(HERE / "supplier_tools.py").as_posix()}" operate --control {control}'
        return self.acceptance("run", "--submission", self.folder, "--mimir", self.jar["mimir"], "--endpoint", endpoint, "--phase", "installed", "--operator", operator,
                               "--virtual", virtual or self.out / "virtual", "--out", folder, ok=ok, **more)

    def answer(self, *folders, ok=(0, 1), planning=None, head=None, virtual=None, endpoint=None, **more):
        """What the tool tells, or why it refuses if the exit code is 2."""
        done = self.acceptance("answer", "--planning", planning or self.out / "planning", "--planning-head", head or self.head, "--virtual", virtual or self.out / "virtual",
                               *(x for f in folders for x in ("--installed", f)), *(("--endpoint", endpoint) if endpoint else ()), ok=ok, **more)
        return json.loads(done.stdout) if done.returncode != 2 else done.stderr.strip()

    # -- the gate ------------------------------------------------------------------------------------------

    def run(self):
        plan = load(PLAN)
        (self.registry / "identity/authorized-keys.jsonl").write_bytes(self.key("proposer", "approver").encode())
        save(self.registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": a, "principal": w, "action": a, "target": "mapping-publication", "kind": "mapping-release", "ref": STREAM} for w, a in (("proposer", "publish"), ("approver", "approve"))]})
        (self.keys / "people.jsonl").write_bytes(self.key("integrator", "owner", "keeper").encode())
        self.key("stranger")
        self.decisions()
        self.sign_record(self.head)
        self.describe()
        self.folder = self.submission("line5-first")
        self.publish(self.folder, "1.0.0")
        self.virtual()
        passed_virtual = load(self.out / "virtual/report.json")["results"]
        everything = {f"{t}/{e}" for t in plan["tests"] for e in TOOLS}
        self.cases["the-virtual-machine-passes-every-test"] = {f"{r['test']}/{r['equipment']}" for r in passed_virtual if r["outcome"] == "passed"} == everything

        runs = [("as-agreed", ()), *((d.replace("=", "-"), (d,)) for d in DEFECTS), ("first-delivery", ("no-counter=2", "odd-state=1"))]
        with concurrent.futures.ThreadPoolExecutor(self.a.jobs) as pool:
            folders = dict(zip((n for n, _ in runs), pool.map(lambda x: self.installed(x[1][0], x[0], *x[1][1]), enumerate(runs, 1))))
            told = dict(zip(folders, pool.map(self.answer, folders.values())))
            second = pool.submit(self.second_delivery, folders)
            self.refusals(folders["as-agreed"], folders["odd-state-2"], pool)
            second.result()

        lost = {}
        for defect, wrong in DEFECTS.items():
            name = defect.replace("=", "-")
            expected = {f"{t}/{e}" for t, tools in wrong.items() for e in tools}
            questions = {q["id"] for q in plan["questions"] if set(q["tests"]) & set(wrong)}
            t = told[name]
            lost[defect] = {"tests": sorted(t["broken"] + t["notPossible"]), "questions": sorted(q["question"] for q in t["questions"] if not q["answerable"]),
                            "seenByReadingAlone": bool({"signals-as-approved", "time-as-approved"} & set(wrong))}
            self.cases[f"{name}: exactly-the-tests-it-breaks"] = set(lost[defect]["tests"]) == expected and not t["accepted"]
            self.cases[f"{name}: exactly-the-questions-it-costs"] = set(lost[defect]["questions"]) == questions
        good = told["as-agreed"]
        self.cases["the-machine-as-agreed-is-accepted"] = good["accepted"] and set(good["asOnTheVirtualMachine"]) == everything and good["server"]["manufacturer"] == "Example supplier"
        self.cases["the-states-no-test-brought-about-are-named"] = good["statesNotSeen"] == {t: ["NotAvailable", "OutOfService"] for t in TOOLS}
        self.cases["a-missing-signal-is-not-possible-and-named"] = told["no-counter-2"]["notPossible"] == ["runs-counted/l5-n2"] and any(
            "no signal cycles" in w for q in told["no-counter-2"]["questions"] for x in q["lost"] for w in x["why"])
        self.cases["every-question-leads-to-the-decision-that-asked-for-it"] = {q["question"]: q["decision"]["changeId"] for q in good["questions"]} == {q["id"]: q["decision"] for q in plan["questions"]}
        return lost, good, load(self.out / "repaired.json")

    def second_delivery(self, folders):
        n = len(folders) + 1
        folder = self.installed("second-delivery", n)
        told = self.answer(folders["first-delivery"], folder)
        save(self.out / "repaired.json", told)
        self.cases["what-was-repaired-between-two-runs-is-named"] = told["accepted"] and told["repaired"] == ["runs-counted/l5-n2", "signals-as-approved/l5-n2", "states-known/l5-n1"] \
            and len(told["asOnTheVirtualMachine"]) == 2 * len(load(PLAN)["tests"]) - 3 and not told["worse"]
        other = self.installed("another-machine", n + 3, serial="0816")
        self.cases["the-evidence-of-another-machine-repairs-nothing"] = "not of one installed machine" in self.answer(folders["first-delivery"], other, ok=(2,))
        self.cases["runs-out-of-order-are-refused"] = "not in their order" in self.answer(folder, folders["first-delivery"], ok=(2,))
        # The same machine after an update that nobody announced.
        machine, endpoint, _ = self.supplier("updated", n + 1, software="2.2.0")
        with machine:
            now = self.answer(folder, endpoint=endpoint)
        machine, endpoint, _ = self.supplier("unchanged", n + 2)
        with machine:
            same = self.answer(folder, endpoint=endpoint, ok=(0,))
        machine, endpoint, _ = self.supplier("exchanged", n + 4, serial="0816")
        with machine:
            exchanged = self.answer(folder, endpoint=endpoint)
        self.cases["a-machine-in-the-place-of-the-accepted-one-is-seen"] = not exchanged["accepted"] and list(exchanged["changedSince"]) == ["applicationUri"]
        self.cases["a-machine-with-other-software-is-no-longer-the-accepted-one"] = not now["accepted"] and now["changedSince"] == {"softwareVersion": ["2.1.0", "2.2.0"]} and same["changedSince"] == {}

    def craft(self, source, name, signers, change, virtual=None):
        """Evidence that somebody with the keys wrote by hand: change(report, statement) alters it, then it is hashed and signed as it should be."""
        folder = Path(shutil.copytree(source, self.out / "altered" / name))
        report, envelope = load(folder / "report.json"), load(folder / "evidence.dsse.json")
        statement = json.loads(base64.b64decode(envelope["payload"]))
        change(report, statement["predicate"])
        save(folder / "report.json", report)
        digests = {"report.json": folder / "report.json", **({"virtual": virtual / "evidence.dsse.json"} if virtual else {})}
        for c in statement["predicate"]["configuration"]:
            if c["name"] in digests:
                c["digest"]["sha256"] = hashlib.sha256(digests[c["name"]].read_bytes()).hexdigest()
        save(folder / "evidence.dsse.json", {**envelope, "payload": base64.b64encode(json.dumps(statement).encode()).decode(), "signatures": []})
        self.sign(folder, *signers)
        return folder

    def refusals(self, good, bad, pool):
        """Every case must be refused for its own reason: exit code 2 and the words that go with it."""
        altered = self.out / "altered"

        def copy(folder, name):
            return Path(shutil.copytree(folder, altered / name))

        def all_passed(report, predicate):
            for r in report["results"]:
                r.update(outcome="passed", why=[])
            predicate.update(result="PASSED", passedTests=predicate["passedTests"] + predicate["failedTests"], failedTests=[])

        def one_failed(report, predicate):
            report["results"][-1].update(outcome="failed", why=["it did not"])
            predicate.update(result="FAILED", failedTests=[predicate["passedTests"].pop()])

        def one_left_out(report, predicate):
            report["results"].pop()
            predicate["passedTests"].pop()

        both, wanted = ("integrator", "owner"), {}
        report_only = copy(bad, "report")
        report = load(report_only / "report.json")
        all_passed(report, {"passedTests": [], "failedTests": []})
        save(report_only / "report.json", report)
        wanted["a-report-written-anew-is-refused"] = "another report.json", lambda: self.answer(report_only, ok=(2,))
        statement = self.craft(bad, "statement", (), all_passed)
        save(statement / "evidence.dsse.json", {**load(statement / "evidence.dsse.json"), "signatures": load(bad / "evidence.dsse.json")["signatures"]})
        wanted["a-statement-written-anew-is-refused"] = "no signature of integrator, owner", lambda: self.answer(statement, ok=(2,))
        forged = self.craft(bad, "forged", (), all_passed)
        for name in both:
            self.acceptance("sign", forged, "--as", name, "--key", self.keys / "stranger.key")
        wanted["a-stranger-under-both-names-is-refused"] = "no signature of integrator, owner", lambda: self.answer(forged, ok=(2,))
        half = self.craft(good, "half", ("integrator",), lambda *_: None)
        wanted["the-integrator-alone-does-not-accept"] = "no signature of owner", lambda: self.answer(half, ok=(2,))
        # The owner's name registered with the integrator's key as well, written a little differently: one person could sign for two.
        people = [json.loads(line) for line in (self.keys / "people.jsonl").read_text(encoding="utf-8").splitlines()]
        shared = altered / "people.jsonl"
        shared.write_text("".join(json.dumps(p) + "\n" for p in (*people, {**people[0], "principal": "owner", "publicKey": people[0]["publicKey"] + "\n"})), encoding="utf-8")
        wanted["one-key-under-two-names-is-refused"] = "two names share one key", lambda: self.answer(good, ok=(2,), keys=shared)
        short = self.craft(good, "left-out", both, one_left_out)
        wanted["a-test-left-out-of-signed-evidence-is-missed"] = "not every test was made", lambda: self.answer(short, ok=(2,))
        failed = self.craft(self.out / "virtual", "virtual-failed", ("integrator",), one_failed)
        after_failed = self.craft(good, "after-failed", both, lambda *_: None, virtual=failed)
        wanted["an-installed-machine-is-not-accepted-if-the-virtual-one-failed"] = "did not pass on the virtual machine", lambda: self.answer(after_failed, ok=(2,), virtual=failed)
        itself = self.craft(good, "itself", both, lambda r, _: r["server"].update(load(self.out / "virtual/report.json")["server"]))
        wanted["the-virtual-machine-does-not-pass-for-the-installed-one"] = "not of one installed machine", lambda: self.answer(itself, ok=(2,))
        plan = load(PLAN)
        del plan["tests"]["states-known"]
        plan["questions"].pop()
        save(altered / "plan.json", plan)
        wanted["evidence-of-a-plan-with-fewer-tests-is-refused"] = "another plan.json", lambda: self.answer(good, ok=(2,), plan=altered / "plan.json")
        unsigned = copy(self.out / "virtual", "unsigned")
        save(unsigned / "evidence.dsse.json", {**load(unsigned / "evidence.dsse.json"), "signatures": []})
        never = altered / "never", "opc.tcp://localhost:1", 1
        wanted["the-installed-machine-is-not-tested-without-signed-virtual-evidence"] = "virtual: no signature of integrator", lambda: self.trial(*never, ok=(2,), virtual=unsigned).stderr

        # The release is revised after the acceptance, and the owner's witness moves on with it.
        later, witness = copy(self.registry, "registry"), copy(self.witness, "witness")
        t = load(self.inputs / "nutrunner.type.json")
        t["version"] = t["semanticDefinition"]["version"] = "1.1.0"
        t["semanticDefinition"]["members"][0]["range"]["high"] = "80"
        save(altered / "inputs/nutrunner.type.json", t)
        save(altered / "inputs/setup.json", load(self.inputs / "setup.json"))
        (altered / "inputs/register.csv").write_bytes((self.inputs / "register.csv").read_bytes().replace(b"@1.0.0", b"@1.1.0"))
        revised = self.submission("line5-second", altered / "inputs/setup.json")
        self.publish(revised, "1.1.0", later, witness)
        wanted["evidence-of-an-earlier-release-is-refused"] = "about release 1.0.0, installed is 1.1.0", lambda: self.answer(good, ok=(2,), registry=later, witness=witness)
        wanted["a-registry-put-back-to-an-earlier-day-is-refused"] = "mapping.head-rollback", lambda: self.answer(good, ok=(2,), witness=witness)

        # A decision is taken up again: its question has none any more. The record of the day before does not bring it back.
        before, taken_up = copy(self.out / "planning", "planning-before"), copy(self.out / "planning", "planning-now")
        self.decide("NB-5", f"{SITE}:{STREAM}:l5-station1", "The supplier offers its own codes for less: do we take them?", {
            "supplier-codes": ("the codes of each supplier as they are", "work for the supplier", "down", None), "standard-states": ("the four states of OPC 40001-1", "stops nobody can explain", "down", "costs more")},
            "supplier-codes", "for the first year", "nothing", follows="NB-3", data=taken_up)
        new = self.owner / "planning-head-later.dsse.json"
        self.planning("sign-head", "--as", "keeper", "--key", self.keys / "keeper.key", "--out", new, data=taken_up)
        wanted["a-planning-record-of-an-earlier-day-is-refused"] = "lost lines", lambda: self.answer(good, ok=(2,), planning=before, head=new)
        wanted["decisions-that-nobody-signed-are-refused"] = "added after its head was signed", lambda: self.answer(good, ok=(2,), planning=taken_up)
        told = pool.submit(self.answer, good, planning=taken_up, head=new)
        said = {case: (words, pool.submit(do)) for case, (words, do) in wanted.items()}
        self.cases |= {case: words in answer.result() for case, (words, answer) in said.items()}
        self.cases["the-refused-test-was-not-begun"] = not never[0].exists()
        told = told.result()
        self.cases["a-decision-taken-up-again-no-longer-carries-its-question"] = not told["accepted"] and [q["question"] for q in told["questions"] if not q["decision"]] == ["why-the-line-waited"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--port", type=int, default=48440)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    gate, begun = Gate(a), time.monotonic()
    try:
        lost, good, repaired = gate.run()
    finally:
        shutil.rmtree(gate.keys)
    report = {"id": "E44", "outcome": "PASS" if all(gate.cases.values()) else "FAIL", "cases": gate.cases, "defects": lost,
              "seenByReadingAlone": sorted(d for d, x in lost.items() if x["seenByReadingAlone"]), "acceptedServer": good["server"], "repaired": repaired["repaired"],
              "seconds": round(time.monotonic() - begun, 1)}
    save(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["outcome"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
