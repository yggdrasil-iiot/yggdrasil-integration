"""E27: a command whose answer never came, held until a person says what happened, and values put back afterwards.

    python scripts/lib/e27.py --src work/src --out work/e27 [--broker-port 1897] [--relay-port 1898] [--sim-port 48416]
                              [--pg-port 15446] [--api-port 18196]

Bifrost's and Hermod's builds must exist under <src>. Live: the broker, Postgres and Temporal images stack-lock.json names
(Temporal on 7233, which Hermod's worker has no setting for), Bifrost's simulator as the mixer of line 1, Heimdall, Hermod's
worker and authoring API, and Hermod's own relay (scripts/lib/e05.py) between the worker and the broker. Everybody reads and
writes the one simulator.

  1. Two signed commands put the setpoints where they are to be before the run: Rpm 1400 and Temp 190.
  2. Hermod is asked to bring the mixer to the published recipe, Rpm 1500 and Temp 200. Heimdall applies the first write
     and answers; the relay keeps the answer. Hermod holds the step. It sends nothing again and puts nothing back.
  3. The worker is stopped and started. The step is still held.
  4. The answer is delivered late. A person reads the mixer, the command ledger and the late answer, and records that the
     command was applied. Only then does Hermod write Temp.
  5. The person does not approve the activation. Hermod puts both setpoints back to what it read before it wrote.

What each system wrote goes unchanged into <out>/recording. The checks read that folder alone, and each control is a copy
with one thing changed that a named check has to refuse.
"""

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

import e15
from e15 import instant, now, read_lines

GROUP, EDGE, WRITER, PUBLISHER, PERSON = "Bifrost:Line1", "recipe-edge-cmd", "recipe-writer", "recipe-publisher", "line1-operator"
RPM, TEMP, ACTIVATE = (f"ns=2;s=Recipe/{n}" for n in ("Rpm", "Temp", "ApplyRecipe"))
BEFORE, ORDERED = {RPM: 1400.0, TEMP: 190.0}, {RPM: 1500.0, TEMP: 200.0}
RUN, RECIPE, VERSION = "e27-recipe-1", "line1", "1.0.0"
TABLES = ("command_attempt", "command_resolution", "command_late_response", "command_audit", "reconciliation_provenance")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


def millis(text):
    return int(instant(text).timestamp() * 1000)


class E27(e15.Stack):
    def __init__(self, a):
        super().__init__(a)
        self.hermod, self.images, self.containers = a.src / "hermod", json.loads((pathlib.Path(__file__).parents[2] / "stack-lock.json").read_text(encoding="utf-8"))["images"], {}
        self.relay, self.api = self.work / "relay", f"http://localhost:{a.api_port}/api"
        self.steps, self.nodes = {"runId": RUN, "prepared": [], "at": {}}, None

    # -- containers ----------------------------------------------------------------------------------

    def container(self, role, image, ports, **settings):
        name = f"yggdrasil-e27-{role}-{os.getpid()}"
        self.run("docker", "run", "-d", "--rm", "--name", name, *(x for ours, theirs in ports for x in ("-p", f"127.0.0.1:{ours}:{theirs}")),
                 *(x for k, v in settings.items() for x in ("-e", f"{k}={v}")), self.images[image])
        self.containers[role] = name

    def inside(self, role, *argv, ok=(0,), text=None):
        done = subprocess.run(["docker", "exec", *(("-i",) if text else ()), self.containers[role], *argv], input=text, capture_output=True, text=True, encoding="utf-8")
        if ok and done.returncode not in ok:
            raise RuntimeError(f"{role}: {' '.join(argv)}: {done.stderr[-2000:]}")
        return done

    def table(self, name):
        order = {"command_audit": "at_millis", "command_attempt": "created_at_ms"}.get(name, "1")
        return json.loads(self.inside("postgres", "psql", "-U", "hermod", "-d", "hermod", "-tAc", f"SELECT coalesce(json_agg(t), '[]') FROM (SELECT * FROM {name} ORDER BY {order}) t").stdout)

    # -- Hermod --------------------------------------------------------------------------------------

    def ask(self, method, path, body=None, record=False, **headers):
        """One request to Hermod's API. A person's requests are kept with the time they were made."""
        at = now()
        request = urllib.request.Request(self.api + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(request, timeout=90) as r:
                status, text = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode()
        answer = json.loads(text) if text.strip() else None
        if record:
            with open(self.recording / "requests.jsonl", "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"at": at, "method": method, "path": path, "body": body, "status": status, "answer": answer}) + "\n")
        if status != 200:
            raise RuntimeError(f"{method} {path}: {status} {text[:500]}")
        return answer

    def up_api(self):
        try:
            self.ask("GET", "/workflows")
            return True
        except (OSError, RuntimeError):
            return False

    def states(self):
        """The states of the run's steps as Hermod reports them; a change is written down with the time it was seen."""
        nodes = self.ask("GET", f"/runs/{RUN}/nodes")
        if nodes and nodes != self.nodes:
            self.nodes = nodes
            with open(self.recording / "nodes.jsonl", "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"at": now(), "nodes": nodes}) + "\n")
        return nodes

    def java(self, app, main):
        return "java", "-cp", str(self.hermod / app / "build/install" / app / "lib") + "/*", main

    def database(self):
        return {"HERMOD_DB_URL": f"jdbc:postgresql://localhost:{self.a.pg_port}/hermod", "HERMOD_DB_USER": "hermod", "HERMOD_DB_PASS": "hermod",
                "HERMOD_PLUGIN_DIR": str(self.work / "plugins"), "HERMOD_WF_POLL_MS": "1000", "HERMOD_OPCUA_URL": self.opcua, "HERMOD_REQUIRE_ATTESTATION": "1",
                "HERMOD_RECIPE_SETPOINTS": str(self.registry / "recipe" / RECIPE / VERSION / "recipe-setpoints.yaml")}

    def worker(self, name):
        self.start(name, "starting; polling", *self.java("app", "yggdrasil.hermod.app.WorkerKt"), **self.database(), HERMOD_APPLY_MODE="ncmd",
                   HERMOD_MQTT_URL=f"tcp://localhost:{self.a.relay_port}", HERMOD_SPB_GROUP=GROUP, HERMOD_SPB_EDGE=EDGE, HERMOD_REQUIRE_SIGNED_COMMANDS="true",
                   HERMOD_COMMAND_PRINCIPAL=WRITER, HERMOD_COMMAND_KEY_FILE=str(self.key(WRITER)), HERMOD_WORKER_NAME="e27-worker")

    def stop(self, name):
        p = self.processes.pop(name)
        p.kill()
        p.wait()

    # -- the stack -----------------------------------------------------------------------------------

    def publish(self):
        """The recipe Hermod may bring the mixer to: Hermod's own file, signed by a publisher the policy names."""
        source = self.work / "source"
        (self.registry / "identity").mkdir(parents=True)
        source.mkdir()
        keys = [self.run("java", "-cp", self.jar["gates"], "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", self.work / "keys").stdout.splitlines()[0] for who in (PUBLISHER, WRITER)]
        (self.registry / "identity/authorized-keys.jsonl").write_text("\n".join(keys) + "\n", encoding="utf-8", newline="\n")
        write(self.registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": "publish-recipe", "principal": PUBLISHER, "action": "publish", "target": "recipe-publication", "kind": "recipe-setpoints", "ref": RECIPE}]})
        shutil.copy(self.hermod / "model/recipe-setpoints.yaml", source)
        git = ("git", "-C", source, "-c", "core.autocrlf=false", "-c", "user.name=e27", "-c", "user.email=e27@yggdrasil.invalid", "-c", "commit.gpgsign=false")
        for step in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "recipe")):
            self.run(*git, *step)
        self.run("java", "-jar", self.jar["gates"], "provenance", "publish", self.registry, source, "recipe-setpoints.yaml", RECIPE, VERSION, "--by", PUBLISHER, "--by-key", self.key(PUBLISHER))
        shutil.copy(self.bifrost / "heimdall/registry/policy.command.json", self.registry / "policy.json")

    def up(self):
        self.container("broker", "hivemq-ce", [(self.a.broker_port, 1883)], HIVEMQ_ALLOW_ALL_CLIENTS="true")
        self.container("postgres", "postgres", [(self.a.pg_port, 5432)], POSTGRES_USER="hermod", POSTGRES_PASSWORD="hermod", POSTGRES_DB="hermod")
        self.start("sim", "OPC-UA sim listening", "java", "-jar", self.jar["sim"], SIM_BIND_PORT=str(self.a.sim_port))
        self.start("watch", "[WATCH] ready", "java", "-cp", self.jar["heimdall"], pathlib.Path(__file__).with_name("RecipeWatch.java"), self.opcua, self.recording / "device.jsonl")
        self.publish()
        # Over TCP: while the image sets the database up it listens on its socket alone.
        self.wait(lambda: self.inside("postgres", "pg_isready", "-h", "127.0.0.1", "-U", "hermod", ok=()).returncode == 0, "Postgres is not ready", 90)
        address = self.run("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self.containers["postgres"]).stdout.strip()
        self.container("temporal", "temporal-auto-setup", [(7233, 7233)], DB="postgres12", DB_PORT=5432, POSTGRES_USER="hermod", POSTGRES_PWD="hermod", POSTGRES_SEEDS=address)
        for schema in ("registry/src/main/resources/registry-schema.sql", "app/src/main/resources/schema.sql"):
            self.inside("postgres", "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", "hermod", "-d", "hermod", text=(self.hermod / schema).read_text(encoding="utf-8"))
        self.wait(lambda: "Started HiveMQ in" in self.run("docker", "logs", self.containers["broker"]).stdout, "the broker is not ready", 90)
        self.start("heimdall", "[BRIDGE] ready", "java", "-jar", self.jar["heimdall"], MQTT_URL=self.mqtt, OPCUA_URL=self.opcua, SPB_GROUP=GROUP, SPB_EDGE=EDGE, HEALTH_PORT="0",
                   REGISTRY_PATH=str(self.registry), POLICY_PATH=str(self.registry / "policy.json"), REQUIRE_MATCHING_RULE="on",
                   COMMAND_LEDGER_PATH=str(self.work / "ledger"), REQUIRE_COMMAND_LEDGER="on")
        self.relay.mkdir()
        self.start("relay", "", sys.executable, self.hermod / "scripts/lib/e05.py", "proxy", "--listen", self.a.relay_port, "--upstream", f"localhost:{self.a.broker_port}", "--dir", self.relay)
        self.wait(lambda: (self.relay / "ready").exists(), "the relay is not ready")
        self.wait(lambda: self.inside("temporal", "sh", "-c", "temporal operator namespace describe default --address $(hostname -i):7233", ok=()).returncode == 0, "Temporal is not ready", 180)
        # The worker binds every workflow Hermod ships, and one of them uses this plugin.
        self.run(*self.java("app", "yggdrasil.hermod.app.CliKt"), "publish", self.hermod / "examples/greet-plugin/build/libs/greet-plugin.jar", **self.database())
        self.worker("worker-1")
        self.start("api", "", *self.java("authoring-api", "yggdrasil.hermod.authoring.AuthoringApplicationKt"), **self.database(), HERMOD_SOAK_DISABLED="1", SERVER_PORT=str(self.a.api_port))
        self.wait(self.up_api, "Hermod's API does not answer", 120)
        self.ask("POST", "/workflows?version=1.0.0", json.loads((self.hermod / "scripts/fixtures/compose/ot-recipe-stage-activate.json").read_text(encoding="utf-8")))
        self.wait(lambda: "bound workflow ot-recipe-stage-activate@1.0.0" in (self.work / "worker-1.log").read_text(encoding="utf-8", errors="replace"), "the worker has not taken the workflow", 30)

    def down(self):
        super().down()
        for name in self.containers.values():
            subprocess.run(["docker", "stop", "-t", "2", name], capture_output=True)

    # -- the run -------------------------------------------------------------------------------------

    def at(self, step):
        self.steps["at"][step] = now()

    def device(self):
        return read_lines(self.recording / "device.jsonl")[-1]["values"] if (self.recording / "device.jsonl").read_text(encoding="utf-8").endswith("\n") else self.device()

    def story(self):
        for node, value in BEFORE.items():
            cmd = str(uuid.uuid4())
            self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.RogueNcmd", node, value, "Double", "--cmd-id", cmd, "--sign", WRITER, self.key(WRITER),
                     MQTT_URL=self.mqtt, SPB_GROUP=GROUP, SPB_EDGE=EDGE)
            self.steps["prepared"].append({"node": node, "value": value, "cmdId": cmd})
            self.wait(lambda: [e["outcome"] for e in self.events(cmd)] == ["pending", "applied"], f"{node} was not prepared")
        self.wait(lambda: (self.device()["Line1/Mixer1.Rpm"], self.device()["Line1/Mixer1.Temp"]) == (BEFORE[RPM], BEFORE[TEMP]), "the mixer does not show the values it was given")
        time.sleep(3)

        (self.relay / "arm").touch()
        self.at("asked")
        self.ask("POST", "/reconciliations", {"reconciliationId": RUN, "nodes": ["recipe.rpmSetpoint", "recipe.tempSetpoint"], "source": "e27", "proposalRef": "e27"}, record=True,
                 **{"Idempotency-Key": "request-" + RUN})
        self.wait(lambda: self.states().get("stageRecipe") == "HELD", "the step is not held", 60)
        self.at("held")
        held = self.steps["heldCmdId"] = (self.relay / "held-last").read_text(encoding="utf-8").strip()
        time.sleep(4)

        looked = lambda: sum(x["outcome"] == "UNCONFIRMED" for x in self.table("command_audit"))
        self.at("workerStopped")
        self.stop("worker-1")
        before = looked()
        time.sleep(3)
        self.worker("worker-2")
        self.at("workerStarted")
        self.wait(lambda: looked() > before, "the held step did not run again after the restart", 90)
        self.wait(lambda: self.states().get("stageRecipe") == "HELD", "the step is not held after the restart", 30)
        self.at("heldAfterRestart")
        time.sleep(3)

        (self.relay / "released" / held).touch()
        self.at("answerReleased")
        self.run(sys.executable, self.hermod / "scripts/lib/e05.py", "publish", "--broker", f"localhost:{self.a.broker_port}",
                 "--topic", (self.relay / "held" / f"{held}.topic").read_text(encoding="utf-8"), "--file", self.relay / "held" / f"{held}.bin")
        self.wait(lambda: self.ask("GET", f"/commands/{held}")["lateResponses"], "the late answer was not written down", 30)
        time.sleep(3)

        late = self.ask("GET", f"/commands/{held}", record=True)["lateResponses"][0]["ok"]
        evidence = f"mixer Recipe/Rpm reads {self.device()['Recipe/Rpm']}; command ledger: {self.events(held)[-1]['outcome']}; late answer ok: {str(late).lower()}"
        self.at("resolved")
        self.ask("POST", f"/commands/{held}/resolution", {"resolvedBy": PERSON, "outcome": "APPLIED", "evidence": evidence, "note": ""}, record=True)
        self.wait(lambda: self.states().get("activateRecipe") == "AWAITING_APPROVAL", "the run did not go on", 60)
        self.at("awaitingApproval")
        time.sleep(4)

        self.at("rejected")
        self.ask("POST", f"/runs/{RUN}/reject", {"reason": "not approved"}, record=True)
        self.wait(lambda: self.states().get("stageRecipe") == "COMPENSATED", "the setpoints were not put back", 60)
        result = self.ask("GET", f"/runs/{RUN}?wait=true")
        self.states()
        self.at("compensated")
        time.sleep(4)
        write(self.recording / "run.json", {"result": result, "status": self.ask("GET", f"/runs/{RUN}")["status"], "compensation": self.ask("GET", f"/runs/{RUN}/compensation")})
        self.at("end")

    def record(self):
        write(self.recording / "steps.json", self.steps)
        write(self.recording / "hermod.json", {t: self.table(t) for t in TABLES})
        shutil.copy(self.relay / "events.log", self.recording / "relay.log")
        shutil.copytree(self.work / "ledger", self.recording / "ledger")
        shutil.copytree(self.registry, self.recording / "registry")


# -- the checks, over the recording alone ------------------------------------------------------------------


class Recording:
    def __init__(self, folder):
        self.folder, self.steps, self.hermod, self.outcome = folder, *(json.loads((folder / f"{n}.json").read_text(encoding="utf-8")) for n in ("steps", "hermod", "run"))
        self.at = {k: millis(v) for k, v in self.steps["at"].items()}
        self.held = self.steps["heldCmdId"]
        self.device = [(millis(x["at"]), x["values"]) for x in read_lines(folder / "device.jsonl")]
        self.nodes = [(millis(x["at"]), x["nodes"]) for x in read_lines(folder / "nodes.jsonl")]
        self.segments = sorted((folder / "ledger").rglob("*.jsonl"))
        self.ledger = [{**e["event"], "ms": millis(e["event"]["at"])} for f in self.segments for e in read_lines(f)]
        lines = [x.split() for x in (folder / "relay.log").read_text(encoding="utf-8").splitlines()]
        self.relay = [(int(x[0]), x[1], x[2]) for x in lines if len(x) > 2]
        self.attempts = {x["cmd_id"]: x for x in self.hermod["command_attempt"]}
        self.resolution, = self.hermod["command_resolution"] or [None]
        prepared = {p["cmdId"] for p in self.steps["prepared"]}
        self.applied = [e for e in self.ledger if e["outcome"] == "applied" and e["cmdId"] not in prepared]

    def reads(self, start, end, node):
        """The values one node had between two times, a read on either side left out."""
        found = [v[node] for t, v in self.device if self.at[start] < t < self.at[end]]
        if not found:
            raise LookupError(f"nothing was read between {start} and {end}")
        return found

    def sent(self, start, end):
        return [c for t, kind, c in self.relay if kind == "NCMD" and start <= t <= end]

    def audited(self, outcome):
        return [x for x in self.hermod["command_audit"] if x["outcome"] == outcome]


def number(value):
    return float(value)


def set_before_the_run(r, gates):
    first = {n: v for t, v in r.device if t < r.at["asked"] for n, v in v.items()}
    done = [(e["command"], number(e["value"])) for e in r.ledger if e["outcome"] == "applied" and e["ms"] < r.at["asked"]]
    return done == list(BEFORE.items()) and (first["Line1/Mixer1.Rpm"], first["Line1/Mixer1.Temp"]) == tuple(BEFORE.values())


def applied_and_the_answer_kept(r, gates):
    kinds = [k for _, k, c in r.relay if c == r.held and k in ("ARMED", "HOLD", "NCMD")]
    a = r.attempts[r.held]
    return kinds[:2] == ["ARMED", "NCMD"] and "HOLD" in kinds and [e["outcome"] for e in r.ledger if e["cmdId"] == r.held] == ["pending", "applied"] \
        and (a["state"], a["target"], number(a["value"])) == ("UNCONFIRMED", RPM, ORDERED[RPM])


def mixer_already_runs_at_the_new_value(r, gates):
    return set(r.reads("held", "resolved", "Line1/Mixer1.Rpm")) == {ORDERED[RPM]} and set(r.reads("held", "resolved", "Line1/Mixer1.Temp")) == {BEFORE[TEMP]}


def nothing_sent_while_held(r, gates):
    end = r.resolution["resolved_at_ms"]
    start = next(t for t, k, c in r.relay if k == "NCMD" and c == r.held)
    return r.sent(start, end) == [r.held] and not [e for e in r.ledger if start < e["ms"] < end and e["cmdId"] != r.held]


def nothing_put_back_while_held(r, gates):
    return all(x["at_millis"] > r.at["rejected"] for x in r.audited("RESTORED")) and all(c["atMillis"] > r.at["rejected"] for c in r.outcome["compensation"])


def held_across_the_restart(r, gates):
    stopped, started = r.at["workerStopped"], r.at["workerStarted"]
    looked = [x["at_millis"] for x in r.audited("UNCONFIRMED") if x["cmd_id"] == r.held]
    states = [n["stageRecipe"] for t, n in r.nodes if r.at["held"] - 1000 < t < r.resolution["resolved_at_ms"]]
    return any(t < stopped for t in looked) and any(started < t < r.resolution["resolved_at_ms"] for t in looked) \
        and bool(states) and set(states) <= {"HELD", "RUNNING"} and states[-1] == "HELD"


def late_answer_did_not_end_the_hold(r, gates):
    late = [x for x in r.hermod["command_late_response"] if x["cmd_id"] == r.held]
    return bool(late) and all(x["ok"] and not x["after_resolution"] and r.at["answerReleased"] <= x["arrived_at_ms"] < r.resolution["resolved_at_ms"] for x in late) \
        and r.attempts[r.held]["state"] == "UNCONFIRMED"


def a_person_said_applied(r, gates):
    x = r.resolution
    request, = (q for q in read_lines(r.folder / "requests.jsonl") if q["path"].endswith("/resolution"))
    return (x["cmd_id"], x["resolved_by"], x["outcome"]) == (r.held, PERSON, "APPLIED") and x["evidence"] == request["body"]["evidence"] \
        and str(ORDERED[RPM]) in x["evidence"] and "applied" in x["evidence"]


def goes_on_only_after_the_resolution(r, gates):
    other, = (a for a in r.attempts.values() if a["cmd_id"] != r.held)
    return (other["target"], number(other["value"]), other["state"]) == (TEMP, ORDERED[TEMP], "APPLIED") and other["created_at_ms"] > r.resolution["resolved_at_ms"] \
        and all([c for _, k, c in r.relay if k == "NCMD"].count(x) == 1 for x in r.attempts) \
        and set(r.reads("awaitingApproval", "rejected", "Line1/Mixer1.Temp")) == {ORDERED[TEMP]}


def never_activated(r, gates):
    return not any(e["command"] == ACTIVATE for e in r.ledger) and not any(v["Recipe/ApplyRecipe"] or v["Recipe/ApplyDone"] for _, v in r.device) \
        and any(n.get("activateRecipe") == "AWAITING_APPROVAL" for _, n in r.nodes) and r.outcome["result"]["completed"] is False


def put_back_what_it_had_read(r, gates):
    prior = {a["target"]: number(a["prior"]) for a in r.attempts.values()}
    restored = {x["opcua_node"]: number(x["value"]) for x in r.audited("RESTORED")}
    writes = {e["command"]: number(e["value"]) for e in r.applied if e["ms"] > r.at["rejected"]}
    return prior == restored == writes == BEFORE and [c["outcome"] for c in r.outcome["compensation"] if c["nodeId"] == "stageRecipe"] == ["COMPENSATED"]


def undone_in_reverse(r, gates):
    order = [s["id"] for s in json.loads((r.folder / "workflow.json").read_text(encoding="utf-8"))["steps"]]
    done = [order.index(c["nodeId"]) for c in sorted(r.outcome["compensation"], key=lambda c: c["index"])]
    return len(done) > 1 and done == sorted(done, reverse=True)


def mixer_reads_the_old_values_again(r, gates):
    last = r.device[-1][1]
    return (last["Line1/Mixer1.Rpm"], last["Line1/Mixer1.Temp"], last["Recipe/Rpm"], last["Recipe/Temp"]) == (*BEFORE.values(), *BEFORE.values()) and r.device[-1][0] > r.at["compensated"]


def every_write_was_signed_and_is_in_the_ledger(r, gates):
    chain = [subprocess.run(["java", "-jar", str(gates), "command-log", "verify", str(f)], capture_output=True).returncode for f in r.segments]
    through = [c for _, k, c in r.relay if k == "NCMD"]
    return chain == [0] and {e["subject"] for e in r.ledger} == {WRITER} and sorted(through) == sorted(e["cmdId"] for e in r.applied) and len(through) == 4


def the_recipe_was_the_published_one(r, gates):
    done = subprocess.run(["java", "-jar", str(gates), "provenance", "verify-attestation", str(r.folder / "registry"), RECIPE, VERSION], capture_output=True, text=True, encoding="utf-8")
    stamp, = r.hermod["reconciliation_provenance"]
    return "=> OK" in done.stdout and stamp["run_id"] == RUN and stamp["content_sha256"] == digest(r.folder / "registry/recipe" / RECIPE / VERSION / "recipe-setpoints.yaml")


CHECKS = (set_before_the_run, applied_and_the_answer_kept, mixer_already_runs_at_the_new_value, nothing_sent_while_held, nothing_put_back_while_held, held_across_the_restart,
          late_answer_did_not_end_the_hold, a_person_said_applied, goes_on_only_after_the_resolution, never_activated, put_back_what_it_had_read, undone_in_reverse,
          mixer_reads_the_old_values_again, every_write_was_signed_and_is_in_the_ledger, the_recipe_was_the_published_one)


def check(gates, folder, only=None):
    r, found = Recording(folder), {}
    for c in CHECKS:
        if only is None or c.__name__ == only:
            try:
                found[c.__name__.replace("_", "-")] = bool(c(r, gates))
            except (LookupError, ValueError, TypeError, StopIteration) as e:
                found[c.__name__.replace("_", "-")] = f"{type(e).__name__}: {e}"
    return found


def edit(name, change):
    def damage(folder):
        path = folder / name
        value = json.loads(path.read_text(encoding="utf-8"))
        change(value)
        write(path, value)
    return damage


def edit_lines(name, change):
    def damage(folder):
        path = folder / name
        path.write_text("".join(x + "\n" for x in change(path.read_text(encoding="utf-8").splitlines())), encoding="utf-8", newline="\n")
    return damage


def controls(gates, recording, out):
    """What one check says of a copy with one thing changed: every one of these has to be refused."""
    steps = json.loads((recording / "steps.json").read_text(encoding="utf-8"))
    held, at = steps["heldCmdId"], {k: millis(v) for k, v in steps["at"].items()}
    segment = next((recording / "ledger").rglob("*.jsonl")).relative_to(recording)

    def of(table, outcome=None, **match):
        def rows(h):
            return [x for x in h[table] if (outcome is None or x["outcome"] == outcome) and all(x[k] == v for k, v in match.items())]
        return rows

    def put(rows, **values):
        return edit("hermod.json", lambda h: [x.update(values) for x in rows(h)][:0])

    def drop(table, rows):
        return edit("hermod.json", lambda h: h.update({table: [x for x in h[table] if x not in rows(h)]}))

    def reads(start, end, node, value):
        def change(lines):
            out = [json.loads(x) for x in lines]
            for x in out:
                if at[start] < millis(x["at"]) < at.get(end, float("inf")):
                    x["values"][node] = value
            return [json.dumps(x) for x in out]
        return edit_lines("device.jsonl", change)

    def unsigned(lines):
        x = json.loads(lines[-1])
        x["event"]["subject"] = "somebody"
        return lines[:-1] + [json.dumps(x)]

    cases = {
        "the-mixer-was-set-differently": (edit_lines("device.jsonl", lambda x: [json.dumps({**json.loads(y), "values": {**json.loads(y)["values"], "Line1/Mixer1.Rpm": 1450.0}}) for y in x]), set_before_the_run),
        "the-answer-was-not-kept": (edit_lines("relay.log", lambda x: [y for y in x if " HOLD " not in y]), applied_and_the_answer_kept),
        "the-mixer-did-not-change": (reads("held", "resolved", "Line1/Mixer1.Rpm", BEFORE[RPM]), mixer_already_runs_at_the_new_value),
        "the-command-was-sent-again": (edit_lines("relay.log", lambda x: x + [f"{at['heldAfterRestart']} NCMD {held} again"]), nothing_sent_while_held),
        "values-were-put-back-while-held": (put(of("command_audit", "RESTORED"), at_millis=at["heldAfterRestart"]), nothing_put_back_while_held),
        "nobody-looked-after-the-restart": (edit("hermod.json", lambda h: h.update(command_audit=[x for x in h["command_audit"] if x["outcome"] != "UNCONFIRMED" or x["at_millis"] < at["workerStarted"]])), held_across_the_restart),
        "the-late-answer-said-no": (put(of("command_late_response"), ok=False), late_answer_did_not_end_the_hold),
        "somebody-else-resolved-it": (put(of("command_resolution"), resolved_by="hermod"), a_person_said_applied),
        "the-second-write-came-first": (put(of("command_attempt", state="APPLIED"), created_at_ms=at["held"]), goes_on_only_after_the_resolution),
        "the-mixer-was-activated": (reads("awaitingApproval", "rejected", "Recipe/ApplyDone", True), never_activated),
        "another-value-was-put-back": (put(of("command_audit", "RESTORED", opcua_node=RPM), value="1500.0"), put_back_what_it_had_read),
        "a-restore-is-missing": (drop("command_audit", of("command_audit", "RESTORED", opcua_node=TEMP)), put_back_what_it_had_read),
        "undone-in-the-same-order": (edit("run.json", lambda r: [c.update(index=-c["index"]) for c in r["compensation"]]), undone_in_reverse),
        "the-mixer-kept-the-new-value": (reads("compensated", None, "Line1/Mixer1.Rpm", ORDERED[RPM]), mixer_reads_the_old_values_again),
        "a-ledger-entry-was-changed": (edit_lines(segment, unsigned), every_write_was_signed_and_is_in_the_ledger),
        "a-ledger-entry-was-removed": (edit_lines(segment, lambda x: x[:-1]), every_write_was_signed_and_is_in_the_ledger),
        "another-recipe-was-used": (put(of("reconciliation_provenance"), content_sha256="0" * 64), the_recipe_was_the_published_one),
    }

    def one(name):
        damage, against = cases[name]
        copy = out / name
        shutil.copytree(recording, copy)
        damage(copy)
        return "control-" + name, list(check(gates, copy, against.__name__).values()) != [True]

    return dict(map(one, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    for name, port in (("broker", 1897), ("relay", 1898), ("sim", 48416), ("pg", 15446), ("api", 18196)):
        p.add_argument(f"--{name}-port", type=int, default=port)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E27(a)
    try:
        stack.up()
        stack.story()
        stack.record()
    finally:
        stack.down()
    recording, gates = stack.recording, stack.jar["gates"]
    shutil.copy(stack.hermod / "scripts/fixtures/compose/ot-recipe-stage-activate.json", recording / "workflow.json")
    write(recording / "recording.json", {"id": "E27", "files": {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}})
    cases = {**check(gates, recording), **controls(gates, recording, a.out / "controls")}
    outcome = all(v is True for v in cases.values())
    jars = {**stack.jar, **{f"hermod-{n}": stack.hermod / n / f"build/install/{n}/lib/{n}.jar" for n in ("app", "authoring-api")}}
    report = {"id": "E27", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "jarSha256": {n: digest(j) for n, j in jars.items()}}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
