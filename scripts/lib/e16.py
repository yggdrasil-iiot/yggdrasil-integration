"""E16: a line of tools is brought under governance from its equipment register, and the time and edits it takes.

    python scripts/lib/e16.py --src work/src --out work/e16 [--tools 100] [--wrong 5] [--broker-port 1888] [--sim-port 48403]

Runs with an interpreter that has Tyr's requirements. The jars of Bifrost and Mimir must be built under <src>. Live: the
broker image stack-lock.json names, Bifrost's simulator with as many nutrunners as the register, and a Heimdall started
from the kit. The register is wrong the way an old export is: --wrong tools carry an address the controller does not
have, and the certificate on file is not the one the server shows.

  1. Tyr builds the submission from the register, one type definition and one setup file.
  2. Mimir compares it with the running server and names what does not match.
  3. The wrong cells and the certificate are corrected, Tyr runs again, Mimir finds nothing.
  4. Bifrost approves and publishes the release and derives the edge's kit from it.
  5. One tool is granted. A command to it is applied, the same command to its neighbour is refused.
  6. The whole line is granted, and the last tool takes a command.
  7. The tag history of the line names the tags those commands changed and explains both changes; the edge's ledger,
     sealed when the kit was installed, is whole. Without its last entry the audit fails.
  8. From the release, the granted policy and one file about the site, scripts/site_deployment.py makes the Kubernetes deployment of
     the line, and kubectl renders it. Nothing is applied here; E29 does that with line 2.

Every number in the report is taken from the files the products wrote or from the clock.
"""

import argparse
import csv
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

STREAM, GROUP, EDGE, ISSUER = "line3", "Bifrost:Line3", "joining-edge-cmd", "urn:sindri:line3"
COLUMNS = ["equipmentInstanceId", "label", "equipmentLevel", "parent", "type", "server", "nodePrefix", "overrides", "hold"]
# Odd and even tools of the simulator hold different joining processes; the second of each pair is the one ordered.
HOLDS = (("TP-20", "TP-27"), ("TP-10", "TP-17"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def write_rows(path, table):
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(table)


class Line:
    def __init__(self, a):
        self.a, self.processes, self.broker, self.seconds = a, {}, None, {}
        self.work = a.out / "run"
        self.inputs, self.registry, self.kit, self.keys = (self.work / n for n in ("inputs", "registry", "kit", "keys"))
        for d in (self.inputs, self.registry / "identity", self.keys):
            d.mkdir(parents=True)
        self.tyr = a.src / "tyr"
        self.jar = {n: a.src / "bifrost" / n / "target" / f"bifrost-{n}.jar" for n in ("gates", "heimdall", "sim")}
        self.jar["mimir"] = a.src / "mimir/target/mimir.jar"
        self.opcua, self.mqtt = f"opc.tcp://localhost:{a.sim_port}", f"tcp://localhost:{a.broker_port}"
        self.wrong = [f"l3-n{i}" for i in range(3, a.tools + 1, max(1, a.tools // max(1, a.wrong)))][:a.wrong]

    # -- processes -----------------------------------------------------------------------------------

    def run(self, *argv, ok=(0,), step=None, **env):
        begun = time.monotonic()
        done = subprocess.run([str(x) for x in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, **env})
        if step:
            self.seconds[step] = round(self.seconds.get(step, 0) + time.monotonic() - begun, 1)
        if done.returncode not in ok:
            raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}\n{done.stdout[-3000:]}{done.stderr[-2000:]}")
        return done

    def gates(self, *argv, step=None, ok=(0,)):
        return json.loads(self.run("java", "-jar", self.jar["gates"], *argv, step=step, ok=ok).stdout.splitlines()[-1])

    def start(self, name, ready, *argv, cwd=None, **env):
        path = self.work / f"{name}.log"
        with open(path, "w", encoding="utf-8") as log:
            self.processes[name] = subprocess.Popen([str(x) for x in argv], stdout=log, stderr=subprocess.STDOUT, cwd=cwd, env={**os.environ, **env})
        self.wait(lambda: ready in path.read_text(encoding="utf-8", errors="replace"), f"{name} is not ready", 90)

    def stop(self, name):
        p = self.processes.pop(name)
        p.kill()
        p.wait()

    def wait(self, condition, why, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            dead = [n for n, p in self.processes.items() if p.poll() is not None]
            if dead:
                raise RuntimeError(f"{why}: {dead} ended")
            time.sleep(0.2)
        raise RuntimeError(why)

    def down(self):
        for name in list(self.processes):
            self.stop(name)
        if self.broker:
            subprocess.run(["docker", "stop", "-t", "2", self.broker], capture_output=True)
        shutil.rmtree(self.keys, ignore_errors=True)  # private keys live for this run only
        shutil.rmtree(self.kit / "identity", ignore_errors=True)

    # -- the plant, and what the site has on file about it -------------------------------------------

    def plant(self):
        principals = ("proposer", "approver", "line-controller", "sindri")
        keys = [self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", self.keys).stdout.splitlines()[0]
                for who in principals]
        (self.registry / "identity/authorized-keys.jsonl").write_text("\n".join(keys) + "\n", encoding="utf-8", newline="\n")
        grants = (("proposer", "publish", "mapping-publication", "mapping-release"), ("approver", "approve", "mapping-publication", "mapping-release"),
                  ("line-controller", "propose_command", "command", "method"), ("sindri", "attest_work_order", "work-order", ISSUER))
        (self.registry / "identity/activation-policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": [
            {"id": f"{w}-{a}", "principal": w, "action": a, "target": t, "kind": k, "ref": STREAM} for w, a, t, k in grants]}), encoding="utf-8")
        self.identity = self.work / "identity"
        thumbprint = self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.EdgeIdentity", "--print-thumbprint", self.identity,
                              f"urn:bifrost:heimdall:{GROUP.replace(':', '-')}:{EDGE}").stdout.strip()
        image = json.loads((pathlib.Path(__file__).parents[2] / "stack-lock.json").read_text(encoding="utf-8"))["images"]["hivemq-ce"]
        name = f"yggdrasil-e16-{os.getpid()}"
        self.run("docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{self.a.broker_port}:1883", "-e", "HIVEMQ_ALLOW_ALL_CLIENTS=true", image)
        self.broker = name
        self.shown = self.work / "server-shown.der"
        self.start("sim", "OPC-UA sim listening", "java", f"-Dbifrost.sim.line2Tools={self.a.tools}", "-jar", self.jar["sim"], SIM_BIND_PORT=str(self.a.sim_port),
                   SIM_REQUIRE_IDENTITY="on", SIM_GOVERNED_THUMBPRINT=self.governed(thumbprint), SIM_SERVER_CERT_OUT=str(self.shown))

    def governed(self, edge):
        """The certificates the server lets command the tools: here the edge's alone."""
        return edge

    def register(self):
        fixture = self.tyr / "fixtures/line-onboarding"
        shutil.copy(fixture / "nutrunner.type.json", self.inputs)
        shutil.copy(self.tyr / "fixtures/command-binding/bundle/data/server-certificate-0.der", self.inputs / "server.der")
        setup = json.loads((fixture / "setup.json").read_text(encoding="utf-8"))
        setup["servers"][0]["certificate"]["path"] = "server.der"
        (self.inputs / "setup.json").write_text(json.dumps(setup, indent=1), encoding="utf-8", newline="\n")
        table = [COLUMNS, ["synthetic-site", "Synthetic site", "SITE_1"] + [""] * 6, [STREAM, "Line 3", "PRODUCTIONLINE_5", "synthetic-site"] + [""] * 5]
        for i in range(1, self.a.tools + 1):
            station = f"l3-station{(i + 1) // 2}"
            if i % 2:
                table.append([station, f"Station {(i + 1) // 2}", "WORKCELL_6", STREAM] + [""] * 5)
            tool = f"l3-n{i}"
            prefix = f"Line2/Station1/{'Legacy' if tool in self.wrong else ''}Nutrunner{i}"
            table.append([tool, f"Nutrunner {i}", "WORKUNIT_11", station, "nutrunner@1.0.0", "sim", prefix, "", ""])
        write_rows(self.inputs / "register.csv", table)
        self.first = table

    # -- the products --------------------------------------------------------------------------------

    def submission(self, name):
        tool, db, setup = self.tyr / "backend/line_onboarding.py", self.work / "line.sqlite3", self.inputs / "setup.json"
        plan = json.loads(self.run(sys.executable, tool, "plan", "--db", db, "--setup", setup, step=f"{name}: tyr plan").stdout)
        self.run(sys.executable, tool, "apply", "--db", db, "--setup", setup, "--plan-sha256", plan["planSha256"], step=f"{name}: tyr apply")
        done = json.loads(self.run(sys.executable, tool, "submit", "--db", db, "--id", f"{STREAM}-{name}", "--by", "proposer", step=f"{name}: tyr submit").stdout)
        return plan, pathlib.Path(done["path"])

    def preflight(self, name, folder):
        report = self.a.out / f"preflight-{name}.json"
        self.run("java", "-jar", self.jar["mimir"], "preflight", folder, self.opcua, report, ok=(0, 1), step=f"{name}: mimir preflight")
        return json.loads(report.read_text(encoding="utf-8"))

    def correct(self):
        """What a person does with the first report: fix the named rows, replace the certificate."""
        table = rows(self.inputs / "register.csv")
        for r in table:
            if r[0] in self.wrong:
                r[6] = r[6].replace("Legacy", "")
        write_rows(self.inputs / "register.csv", table)
        shutil.copy(self.shown, self.inputs / "server.der")
        return sum(x != y for a, b in zip(self.first, table) for x, y in zip(a, b))

    def publish(self, folder):
        signers = ("--by", "proposer", "--by-key", self.keys / "proposer.key", "--approved-by", "approver", "--approved-by-key", self.keys / "approver.key")
        if not self.gates("mapping", "validate", folder, step="bifrost validate")["accepted"]:
            raise RuntimeError("the submission is not valid")
        self.gates("mapping", "approve", self.registry, folder, "approval-1", *signers, step="bifrost approve")
        self.gates("mapping", "publish", self.registry, folder, "line3-first", "1.0.0", "--approval", "approval-1", *signers, step="bifrost publish")

    def install(self):
        built = self.gates("edge-kit", "build", self.registry, "--stream", STREAM, "--group", GROUP, "--edge", EDGE, "--out", self.kit, "--broker", self.mqtt,
                           "--server", self.opcua, step="edge-kit build")
        untouched = self.gates("edge-kit", "check", self.kit, ok=(1,), step="edge-kit check")
        shutil.move(self.identity, self.kit / "identity")
        candidate, = (self.kit / "trust/candidates").iterdir()
        if candidate.read_bytes() != self.shown.read_bytes():
            raise RuntimeError("the candidate certificate is not the one the server shows")
        shutil.move(candidate, self.kit / "trust/trusted/certs")
        sealed = self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.EdgeLedger", "seal", self.kit / "identity", self.kit / "ledger", GROUP, EDGE)
        (self.registry / "identity/edge-keys.jsonl").write_text(sealed.stdout, encoding="utf-8", newline="\n")
        return built, untouched

    def grant(self, tools):
        """Fill the two columns for these tools, write the policy, check, and start Heimdall from the kit."""
        path = self.kit / "policy/grants.csv"
        table, cells = rows(path), 0
        for r in table[1:]:
            if r[0].split(":")[-1] in tools and not r[2]:
                r[2], r[3], cells = "line-controller", ";".join(HOLDS[int(r[0].rsplit("-n", 1)[1]) % 2]), cells + 2
        write_rows(path, table)
        self.gates("edge-kit", "policy", self.kit, "--replace", step="edge-kit policy")
        checked = self.gates("edge-kit", "check", self.kit, step="edge-kit check")
        if "heimdall" in self.processes:
            self.stop("heimdall")
        env = dict(line.split("=", 1) for line in (self.kit / "edge.env").read_text(encoding="utf-8").splitlines() if not line.startswith("#"))
        self.start("heimdall", "[BRIDGE] ready", "java", "-jar", self.jar["heimdall"], cwd=self.kit, HEALTH_PORT="0", **env)
        return checked, cells

    def command(self, i):
        """One ordered selection for tool i; returns the ledger's outcomes and reasons for it."""
        tool, member, unit, visit = f"l3-n{i}", f"Line2/Station1/Nutrunner{i}", f"UNIT{i:013d}", f"visit-{i}"
        device, process = f"synthetic-site:{STREAM}:l3-station{(i + 1) // 2}:{tool}", HOLDS[i % 2][1]
        self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.SimVisitWriter", member, unit, visit, "true", OPCUA_URL=self.opcua)
        time.sleep(2)
        permit, proposal, signed = (self.work / f"{tool}.{n}.json" for n in ("permit", "proposal", "signed"))
        permit.write_text(json.dumps({
            "specversion": "1.0", "id": f"{i:08d}-1", "source": ISSUER, "type": "sindri.work-permit.recorded", "time": "2026-12-27T00:00:00.000Z",
            "dataschema": "urn:bifrost:schema:work-permit:1.0.0", "datacontenttype": "application/json",
            "data": {"orderId": f"WO-{i}", "unitId": unit, "equipment": device, "joiningProcessId": process, "arrivalEventId": f"arrival-{i}"}}), encoding="utf-8")
        made = self.gates("command", "propose-work-order", self.registry, "--stream", STREAM, "--method",
                          f"nsu=urn:bifrost:opcua:sim;s={member}/JoiningProcessManagement.SelectJoiningProcess", "--process", process, "--visit", visit, "--permit", permit,
                          "--by", "line-controller", "--by-key", self.keys / "line-controller.key", "--approved-by", "sindri", "--valid-for", "30", "--out", proposal)
        self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.ProposalFixture", "cosign", proposal, signed, "--by", "sindri", "--by-key", self.keys / "sindri.key")
        self.gates("command", "publish", signed, "--broker", self.mqtt)

        def events():
            found = [json.loads(x)["event"] for f in sorted((self.kit / "ledger/commands").rglob("*.jsonl")) for x in f.read_text(encoding="utf-8").splitlines()]
            return [(e["outcome"], (e.get("reason") or "").split(":")[0]) for e in found if e["cmdId"] == made["cmdId"]]
        self.wait(lambda: any(o != "reserved" for o, _ in events()), f"Heimdall did not answer the command for {tool}")
        return events()

    def history(self):
        """What the release and the ledger say of every tag a command may change. Nothing recorded the tags here, so the
        edge's own readings before and after its commands are the only ones."""
        none, out = self.work / "no-samples.jsonl", self.a.out / "tag-history"
        none.write_text("", encoding="utf-8")
        code = self.run("java", "-jar", self.jar["gates"], "tag-history", self.registry, "--stream", STREAM, "--ledger", self.kit / "ledger", "--samples", none,
                        "--out", out, ok=(0, 1), step="tag history").returncode
        events = [json.loads(x) for x in (out / "history.jsonl").read_text(encoding="utf-8").splitlines()]
        return code, json.loads((out / "manifest.json").read_text(encoding="utf-8")), [e for e in events if e["type"] == "bifrost.tag-history.change"]

    def deployment(self):
        """The folder that a cluster would be given for this line, and what kubectl makes of it."""
        source, definitions = self.work / "definition-source", self.work / "definitions"
        refs = {"nutrunner-reading": ("Torque", "Running", "UnitId", "VisitId", "VisitPresent"), "nutrunner-joining": ("SelectedJoiningProcessId", "SelectionCount")}
        types = {"Torque": "Double", "Running": "Boolean", "VisitPresent": "Boolean", "SelectionCount": "UInt32"}
        source.mkdir()
        (definitions / "identity").mkdir(parents=True)
        key = self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", "definitions", "--out", self.keys).stdout.splitlines()[0]
        (definitions / "identity/authorized-keys.jsonl").write_text(key + "\n", encoding="utf-8", newline="\n")
        (definitions / "identity/activation-policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": [
            {"id": r, "principal": "definitions", "action": "publish", "target": "recipe-publication", "kind": "recipe-setpoints", "ref": r} for r in refs]}), encoding="utf-8")
        for r, members in refs.items():
            (source / f"{r}.json").write_text(json.dumps({"templateRef": r, "version": "1.0.0", "members": [
                {"name": m, "type": types.get(m, "String"), "semanticId": f"urn:bifrost:sem:Tool/{m}", "range": None} for m in members], "params": [], "conformsTo": None}), encoding="utf-8", newline="\n")
        git = ("git", "-C", source, "-c", "core.autocrlf=false", "-c", "user.name=e16", "-c", "user.email=e16@yggdrasil.invalid", "-c", "commit.gpgsign=false")
        for step in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "definitions")):
            self.run(*git, *step)
        for r in refs:
            self.run("java", "-jar", self.jar["gates"], "provenance", "publish", definitions, source, f"{r}.json", r, "1.0.0", "--kind", "recipe-setpoints", "--by", "definitions",
                     "--by-key", self.keys / "definitions.key")
        head = json.loads((self.registry / f"mappings/heads/{STREAM}.json").read_text(encoding="utf-8"))
        payload = self.registry / "mappings/releases" / head["id"] / head["version"] / "payload"
        kinds = {f"{d['id']}@{d['version']}" for d in (json.loads(p.read_text(encoding="utf-8")) for p in (payload / "targets").glob("*.json")) for d in (d["semanticDefinitionRef"],)}
        site, out = self.work / "site.json", self.a.out / "deployment"
        site.write_text(json.dumps({
            "registry": "registry", "definitions": "definitions",
            "addresses": {"plant": "opc.tcp://192.0.2.1:4840", "commands": "tcp://broker:1883", "telemetry": "tcp://telemetry:1883", "kafka": "kafka:9092"},
            "commandGate": {"stream": STREAM, "certificates": [hashlib.sha1(self.shown.read_bytes()).hexdigest()], "policy": "kit/policy/policy.json"},
            "telemetry": {"stream": STREAM, "group": STREAM, "periodMs": 250, "definitions": {k: "nutrunner-reading@1.0.0" for k in sorted(kinds)}},
            "joiningProcess": {"definition": "nutrunner-joining@1.0.0", "periodMs": 1000, "name": "joining-{equipment}"}}, indent=2) + "\n", encoding="utf-8", newline="\n")
        made = json.loads(self.run(sys.executable, pathlib.Path(__file__).parents[1] / "site_deployment.py", site, out, step="site deployment").stdout)
        rendered = self.run("kubectl", "kustomize", out, step="kubectl kustomize").stdout.split("\n---\n")
        return made, [next(x[6:] for x in o.splitlines() if x.startswith("kind: ")) for o in rendered], max(len(o.encode()) for o in rendered)

    def audits(self):
        """The ledger as the edge left it, and a copy of it without its last entry."""
        edge, cut = self.edge(), self.work / "cut"
        shutil.copytree(edge, cut)
        last = max(cut.glob("*.jsonl"))
        last.write_bytes(b"".join(last.read_bytes().splitlines(keepends=True)[:-1]))
        return [self.audit(d) for d in (edge, cut)]

    def edge(self):
        return next(p.parent for p in (self.kit / "ledger").rglob("ledger.head"))

    def audit(self, folder):
        return self.run("java", "-jar", self.jar["gates"], "command-log", "audit", folder, "--keys", self.registry, ok=(0, 1)).stdout.strip()

    def sealed(self):
        """Whether the edge's head counts its last entry. Heimdall writes the entry first: killed between the two, it leaves an entry that the
        head does not know, and nobody can miss that one."""
        return "later than the head" not in self.audit(self.edge())

    def selections(self):
        return [x.split("[SIM] select ")[1].strip() for x in (self.work / "sim.log").read_text(encoding="utf-8", errors="replace").splitlines() if "[SIM] select " in x]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--tools", type=int, default=100)
    p.add_argument("--wrong", type=int, default=5)
    p.add_argument("--broker-port", type=int, default=1888)
    p.add_argument("--sim-port", type=int, default=48403)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    if not 1 <= a.wrong < a.tools // 4 + 1 or a.tools < 8:
        p.error("--tools at least 8, --wrong 1 to a quarter of them")
    line, n = Line(a), a.tools
    try:
        line.plant()
        line.register()
        line.wait(lambda: "Started HiveMQ in" in line.run("docker", "logs", line.broker).stdout, "the broker is not ready", 90)
        begun = time.monotonic()
        plan, folder = line.submission("first")
        before = line.preflight("first", folder)
        cells = line.correct()
        again, folder = line.submission("second")
        after = line.preflight("second", folder)
        line.publish(folder)
        built, untouched = line.install()
        one, one_cells = line.grant({"l3-n1"})
        total = time.monotonic() - begun
        applied, refused = line.command(1), line.command(2)
        begun = time.monotonic()
        whole, all_cells = line.grant({f"l3-n{i}" for i in range(1, n + 1)})
        total += time.monotonic() - begun
        last = line.command(n)
        selected = line.selections()
        line.wait(line.sealed, "Heimdall did not sign its last entry")
        line.stop("heimdall")
        code, manifest, changes = line.history()
        whole_ledger, cut_ledger = line.audits()
        made, kinds, largest = line.deployment()
    finally:
        line.down()

    by_code = {}
    for f in before["findings"]:
        by_code.setdefault(f["code"].split(".", 1)[1], set()).add(f["equipmentInstanceId"])
    everyone = {f"l3-n{i}" for i in range(1, n + 1)}
    member = "Line2/Station1/Nutrunner{}/JoiningProcessManagement = {}"
    cases = {
        "every-tool-came-from-the-register": plan["machines"] == n and len(plan["new"]) == n,
        "preflight-names-exactly-the-wrong-addresses": by_code.get("node") == set(line.wrong),
        "preflight-names-the-old-certificate-on-every-tool": by_code.get("certificate") == everyone,
        "preflight-has-nothing-else-to-say": set(by_code) <= {"node", "certificate", "method"} and by_code.get("method", set()) <= set(line.wrong),
        "corrected-submission-matches-the-server": after["findings"] == [] and after["checked"] == {"signals": 7 * n, "methods": n, "signalsOfOtherAccessKinds": 0},
        "a-person-changed-one-cell-per-wrong-tool": cells == a.wrong,
        "the-kit-names-every-tool-and-permits-none": built["equipment"] == n and untouched["granted"] == 0 and "policy.missing" in untouched["findings"],
        "one-tool-granted-first": one["ready"] and one["granted"] == 1,
        "the-granted-tool-is-commanded": [o for o, _ in applied] == ["reserved", "applied"],
        "its-neighbour-is-refused": refused == [("denied", "command.policy.denied")],
        "the-whole-line-granted": whole["ready"] and whole["granted"] == n,
        "the-last-tool-is-commanded": [o for o, _ in last] == ["reserved", "applied"],
        "the-machines-saw-those-two-only": selected == [member.format(i, HOLDS[i % 2][1]) for i in (1, n)],
        "no-method-leaves-its-changes-undeclared": plan["changesUndeclared"] == [],
        "the-history-covers-two-tags-of-every-tool": len(manifest["tags"]) == 2 * n and not any("notJudged" in t for t in manifest["tags"]),
        "the-commands-explain-what-they-changed": code == 0 and sorted((c["subject"].rsplit("Nutrunner", 1)[1], c["data"]["verdict"]) for c in changes) == sorted(
            (f"{i}/JoiningProcessManagement.{tag}", "explained") for i in (1, n) for tag in ("SelectedJoiningProcessId", "SelectionCount")),
        "the-edge-ledger-is-whole": "COMPLETE" in whole_ledger and "NOT" not in whole_ledger and manifest["ledgerEnds"] == [{"group": GROUP, "edge": EDGE, "end": "sealed"}],
        "the-release-becomes-a-deployment-of-the-whole-line": made["services"] == sorted([
            "heimdall", "bridge-telemetry", "bridge-joining", *(f"muninn-joining-l3-n{i}" for i in range(1, n + 1)),
            *(f"muninn-{STREAM}-l3-station{(i + 1) // 2}-l3-n{i}" for i in range(1, n + 1))]) and kinds.count("StatefulSet") == 2 * n + 1 and kinds.count("Deployment") == 2,
        "the-api-server-has-room-for-every-object": largest < 1 << 20,
        "a-lost-entry-is-named": "command.ledger.behind-head" in cut_ledger,
    }
    report = {
        "id": "E16", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "tools": n, "wrongInRegister": a.wrong,
        "byHand": {"typeDefinitions": 1, "setupFiles": 1, "registerRows": len(line.first) - 1, "registerCellsCorrected": cells, "certificatesReplaced": 1,
                   "grantCells": one_cells + all_cells, "addressesGiven": 2},
        "generated": {"submissionFiles": sum(1 for f in folder.rglob("*") if f.is_file()), "commandRules": whole["granted"], "toolsChangedInSecondRun": len(again["changed"]),
                      "services": len(made["services"]), "releaseBytes": made["releaseBytes"], "configMaps": kinds.count("ConfigMap")},
        "machineSeconds": {**line.seconds, "total": round(total, 1)},
        "preflightRequests": after["requests"], "refusal": refused, "ledger": {"whole": whole_ledger, "cut": cut_ledger}, "jarSha256": {k: digest(j) for k, j in line.jar.items()}}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
