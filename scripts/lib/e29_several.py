"""The part of E29 with more than one Hermod: two workers and two control planes on line 1, and pods that go away while they work.

The stack is that of E27, with the components deploy/hermod/worker/more, api/more and api/events.

  1. Both control planes are given the same request at the same time. There is one run.
  2. Heimdall applies the first write of that run, and the relay keeps the answer. The pod of the worker that waits for it is
     killed. The answer is let through. The other worker hears it, and the run goes on: the command is not sent again, and
     nobody has to say what happened. The run is not approved, and the setpoints are put back.
  3. A second run gets as far. This time the worker that waits is asked to stop. It hears the answer, finishes its step and
     ends by itself.
  4. The control plane that publishes the events is killed, and a third run is given to the other one, which takes over. Then
     that one is asked to stop, and a third takes over from it.

What each system wrote goes unchanged into <out>/recording. The checks read that folder alone, and each control is a copy with
one thing changed that a named check has to refuse.
"""

import argparse
import concurrent.futures
import json
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import cluster
import e27
import e29_e27
from e15 import now, read_lines
from e27 import RPM, edit, edit_lines, millis, write

RUNS = ("several-1", "several-2", "several-3")
EVENTS = "spBv1.0/Hermod/#"
HEARS, BOUND = "hears the answers of Heimdall", "bound workflow ot-recipe-stage-activate@1.0.0"
TABLES = (*e27.TABLES, "execution_instance", "governance_event", "control_lease")


class E27(e29_e27.E27):  # the name leads to the scenario of E27
    cases = {}

    def __init__(self, a):
        super().__init__(a)
        self.logs, self.doors, self.free = {}, {}, a.api_port + 1
        self.steps = {"prepared": [], "at": {}}

    # -- the stack -----------------------------------------------------------------------------------

    def addresses(self, name):
        found = super().addresses(name)
        if name == "api":  # it publishes to the broker itself; the relay is for the commands
            found["MQTT_URL"] = self.mqtt, "tcp://broker:1883"
        return found

    def material(self, name, folder):
        parts = {"api": ("api/more", "api/events")}.get(name, ("worker/more",) if name.startswith("worker") else ())
        return {**super().material(name, folder), "components": [cluster.relative(f"hermod/{p}", self.work / f"site-{name}") for p in parts]}

    def start(self, name, ready, *argv, **env):
        if name == "api":
            # Before the first control plane: it has to hear the first birth.
            super().start("events", "[WATCH] subscribed", "java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.TopicWatcher", "--sparkplug", EVENTS, "1500", MQTT_URL=self.mqtt)
            env.update(HERMOD_EMIT_MODE="sparkplug", HERMOD_EMIT_MQTT_URL=self.mqtt)
        super().start(name, ready, *argv, **env)

    def up(self):
        super().up()
        for name in ("worker-1", "api", "api-door"):  # what follows one pod ends with it, and here pods are to end
            self.logs[name] = self.processes.pop(name)

    def down(self):
        super().down()
        for p in (*self.logs.values(), *self.doors.values()):
            p.kill()

    def crew(self, name, *says):
        """The two pods of a service, once both are ready and have said this."""
        overlay, workload, _ = self.started[name]

        def ready():
            pods = overlay.pods(workload)
            return len(pods) == 2 and all(p["status"].get("containerStatuses", [{}])[0].get("ready") for p in pods) and pods
        self.wait(ready, f"there are not two pods of {name}", 120)
        names = [p["metadata"]["name"] for p in ready() or self.crew(name, *says)]
        for pod in (n for n in names if n not in self.logs):
            self.logs[pod] = subprocess.Popen(cluster.command("logs", "-f", pod, "-c", workload), stdin=subprocess.DEVNULL, stdout=open(self.work / f"{pod}.log", "w", encoding="utf-8"),
                                              stderr=subprocess.STDOUT)
        self.wait(lambda: all(x in self.said(n) for n in names for x in says), f"a pod of {name} does not say {says}", 90)
        return names

    def said(self, pod):
        return (self.work / f"{pod}.log").read_text(encoding="utf-8", errors="replace")

    def door(self, pod):
        """Requests go to this control plane from here on; returns its address on this host."""
        if pod not in self.doors:
            self.free += 1
            log = open(self.work / f"{pod}-door-{self.free}.log", "w", encoding="utf-8")
            self.doors[pod] = subprocess.Popen(cluster.command("port-forward", f"pod/{pod}", f"{self.free}:18090"), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            self.doors[pod].address = f"http://localhost:{self.free}/api"
        self.api = self.doors[pod].address
        self.wait(self.up_api, f"{pod} does not answer", 60)
        return self.api

    # -- a run ----------------------------------------------------------------------------------------

    def order(self, address, run):
        """Asks one control plane to bring the mixer to the recipe; returns what it said."""
        body = {"reconciliationId": run, "nodes": ["recipe.rpmSetpoint", "recipe.tempSetpoint"], "source": "e29", "proposalRef": "e29"}
        request = urllib.request.Request(address + "/reconciliations", method="POST", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "Idempotency-Key": "request-" + run})
        try:
            with urllib.request.urlopen(request, timeout=90) as r:
                return {"status": r.status, "answer": json.loads(r.read())}
        except urllib.error.HTTPError as e:
            return {"status": e.code, "answer": json.loads(e.read())}

    def state(self, run, step):
        return (self.ask("GET", f"/runs/{run}/nodes") or {}).get(step)

    def temporal(self, *argv):
        """What Temporal answers its own command line."""
        return json.loads(self.inside("temporal", "sh", "-c", f"temporal {' '.join(argv)} --address $(hostname -i):7233 -o json").stdout)

    def waiting(self, run):
        """The command whose answer the relay keeps, and the pod of the worker that waits for it."""
        last = self.relay / "held-last"
        self.wait(lambda: last.exists() and (self.relay / "held" / f"{last.read_text(encoding='utf-8').strip()}.bin").exists(), "Heimdall did not answer the write", 60)
        pending, = self.temporal("workflow", "describe", "-w", run)["pendingActivities"]
        held = last.read_text(encoding="utf-8").strip()
        last.unlink()
        return held, pending["lastWorkerIdentity"].partition("@")[2]  # its process and the name of its host, which is that of the pod

    def let_through(self, held):
        (self.relay / "released" / held).touch()
        self.run(sys.executable, self.hermod / "scripts/lib/e05.py", "publish", "--broker", f"localhost:{self.a.broker_port}",
                 "--topic", (self.relay / "held" / f"{held}.topic").read_text(encoding="utf-8"), "--file", self.relay / "held" / f"{held}.bin")

    def finish(self, run):
        """Not approved: Hermod puts both setpoints back."""
        self.wait(lambda: self.state(run, "activateRecipe") == "AWAITING_APPROVAL", f"{run} did not go on", 90)
        self.wait(lambda: self.published(run), f"{run}: its beginning was not published", 60)  # nobody publishes it after the end
        self.ask("POST", f"/runs/{run}/reject", {"reason": "not approved"})
        self.wait(lambda: self.state(run, "stageRecipe") == "COMPENSATED", f"{run}: the setpoints were not put back", 60)
        self.steps[run]["result"] = self.ask("GET", f"/runs/{run}?wait=true")

    def published(self, run, count=1):
        """Whether so many events of this run have gone out: its beginning, and its end."""
        return sum(e["run_id"] == run and e["published_at"] is not None for e in self.table("governance_event")) == count

    def leader(self):
        lease, = self.table("control_lease")
        return lease["term"], lease["holder"]

    def story(self):
        self.prepare()
        workers, planes = self.crew("worker-1", HEARS, BOUND), self.crew("api", "Started AuthoringApplication")
        self.steps["crew"] = {"workers": workers, "planes": planes}
        addresses = [self.door(p) for p in planes]

        first, second, third = RUNS
        (self.relay / "arm").touch()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda x: self.order(x, first), addresses))
        held, pod = self.waiting(first)
        self.at("workerKilled")
        cluster.kubectl("delete", "pod", pod, "--grace-period=0", "--force")
        self.logs[pod].wait(timeout=60)
        self.steps[first] = {"answers": answers, "held": held, "worker": pod}
        self.at("answerLetThrough")
        self.let_through(held)
        self.finish(first)
        # The same request, once more to each: it is the run that there is.
        self.steps[first]["again"] = [self.order(x, first) for x in addresses]

        self.crew("worker-1", HEARS, BOUND)
        (self.relay / "arm").touch()
        self.steps[second] = {"answers": [self.order(self.api, second)]}
        held, pod = self.waiting(second)
        self.at("workerAskedToStop")
        cluster.kubectl("delete", "pod", pod, "--wait=false")
        self.wait(lambda: "stopping; finishing the steps it has" in self.said(pod), f"{pod} was not asked to stop", 10)
        self.let_through(held)
        self.logs[pod].wait(timeout=90)
        self.at("workerStopped")
        self.steps[second].update(held=held, worker=pod, stopped=any(x.endswith("] stopped") for x in self.said(pod).splitlines()))
        self.finish(second)

        self.wait(lambda: all(self.published(r, 2) for r in (first, second)), "the events of the first two runs were not published", 60)
        leaders = [self.leader()]
        pod, = (p for p in planes if leaders[0][1].startswith(p))
        survivor, = (p for p in planes if p != pod)
        self.door(survivor)
        self.at("leaderKilled")
        cluster.kubectl("delete", "pod", pod, "--grace-period=0", "--force")
        self.steps[third] = {"answers": [self.order(self.api, third)]}
        self.wait(lambda: self.state(third, "activateRecipe") == "AWAITING_APPROVAL", f"{third} did not go on", 90)
        self.wait(lambda: self.leader()[0] > leaders[0][0] and self.published(third), "nobody took over the events", 60)
        leaders.append(self.leader())
        self.finish(third)
        self.wait(lambda: self.published(third, 2), "the end of the third run was not published", 60)

        # The one that took over may be the survivor or the pod that came for the killed one.
        pod, = (p for p in self.crew("api", "Started AuthoringApplication") if leaders[1][1].startswith(p))
        self.at("leaderAskedToStop")
        cluster.kubectl("delete", "pod", pod, "--wait=false")
        self.wait(lambda: self.leader()[0] > leaders[1][0], "nobody took over from the one that stopped", 60)
        self.at("leaderFollowed")
        leaders.append(self.leader())
        self.crew("api", "Started AuthoringApplication")
        self.wait(lambda: self.said_births() >= 3, "the last leader did not say that it is there", 30)
        self.steps["leaders"] = leaders
        time.sleep(3)
        self.at("end")

    def said_births(self):
        return (self.work / "events.log").read_text(encoding="utf-8", errors="replace").count("/NBIRTH/")

    def record(self):
        write(self.recording / "steps.json", self.steps)
        write(self.recording / "hermod.json", {t: self.table(t) for t in TABLES})
        for run in RUNS:
            write(self.recording / f"history-{run}.json", self.temporal("workflow", "show", "-w", run))
        shutil.copy(self.relay / "events.log", self.recording / "relay.log")
        shutil.copy(self.work / "events.log", self.recording / "events.log")
        self.copy_ledger()
        shutil.copytree(self.work / "ledger", self.recording / "ledger")


# -- the checks, over the recording alone -------------------------------------------------------------------


class Recording:
    def __init__(self, folder):
        self.steps, self.hermod = (json.loads((folder / f"{n}.json").read_text(encoding="utf-8")) for n in ("steps", "hermod"))
        self.at = {k: millis(v) for k, v in self.steps["at"].items()}
        self.runs = [self.steps[r] for r in RUNS]
        self.history = {r: json.loads((folder / f"history-{r}.json").read_text(encoding="utf-8"))["events"] for r in RUNS}
        self.ledger = [e["event"] for f in sorted((folder / "ledger").rglob("*.jsonl")) for e in read_lines(f)]
        lines = [x.split() for x in (folder / "relay.log").read_text(encoding="utf-8").splitlines()]
        self.sent = [x[2] for x in lines if len(x) > 2 and x[1] == "NCMD"]
        self.attempts = {x["cmd_id"]: x for x in self.hermod["command_attempt"]}
        self.said = [m.groups() for m in re.finditer(r"^\[WATCH\] spBv1\.0/Hermod/(\w+)/\S+ retained=\w+ seq=\S+ metrics=\[(.*)\]$", (folder / "events.log").read_text(encoding="utf-8"), re.M)]

    def metric(self, kind, name):
        return [m.group(1) for k, text in self.said if k == kind and (m := re.search(rf"{re.escape(name)}:\w+=([^,\]]*)", text))]

    def timed_out(self, run):
        return sum(e["eventType"].endswith("ACTIVITY_TASK_TIMED_OUT") for e in self.history[run])

    def outcomes(self, command):
        return [e["outcome"] for e in self.ledger if e["cmdId"] == command]


def one_run_for_one_request(r):
    given, instances = r.runs[0], [i for i in r.hermod["execution_instance"] if i["run_id"] == RUNS[0]]
    started = [x for x in given["answers"] if x["status"] == 200]
    # The slower of the two either gets the same run or hears that the request is being carried out.
    return len(instances) == 1 and len(given["answers"]) == 2 and len(started) >= 1 and all(x["status"] in (200, 409) for x in given["answers"]) \
        and all(x["answer"]["runId"] == RUNS[0] for x in started) and [(x["status"], x["answer"]["runId"]) for x in given["again"]] == [(200, RUNS[0])] * 2


def the_other_worker_took_the_answer(r):
    a = r.attempts[r.runs[0]["held"]]
    return (a["target"], a["state"]) == (RPM, "APPLIED") and a["answered_at_ms"] > r.at["workerKilled"] and r.timed_out(RUNS[0]) == 1 \
        and r.runs[0]["worker"] in r.steps["crew"]["workers"]


def no_command_was_sent_twice(r):
    # Two setpoints written and put back, in each of three runs.
    return len(r.sent) == len(set(r.sent)) == 12 and all(r.outcomes(c) == ["pending", "applied"] for c in r.sent)


def nobody_had_to_say_what_happened(r):
    return not r.hermod["command_resolution"] and {a["state"] for a in r.attempts.values()} == {"APPLIED"} and len(r.attempts) == 6


def every_run_was_put_back_at_its_end(r):
    return all(x["result"]["completed"] is False for x in r.runs) and sum(x["outcome"] == "RESTORED" for x in r.hermod["command_audit"]) == 6


def the_worker_that_was_asked_to_stop_finished_its_step(r):
    x = r.runs[1]
    return r.attempts[x["held"]]["state"] == "APPLIED" and r.timed_out(RUNS[1]) == 0 and x["stopped"] \
        and r.at["workerStopped"] - r.at["workerAskedToStop"] < 45_000


def every_event_went_out_once(r):
    stored = r.hermod["governance_event"]
    return sorted(e["event_id"] for e in stored) == sorted(r.metric("NDATA", "Governance/EventId")) and all(e["published_at"] for e in stored) \
        and sorted((e["run_id"], e["event_type"]) for e in stored) == sorted((x, t) for x in RUNS for t in ("RECONCILING", "RECON_FAILED"))


def one_leader_after_the_other(r):
    terms, holders = zip(*r.steps["leaders"])
    births, deaths = ([int(x) for x in r.metric(k, "bdSeq")] for k in ("NBIRTH", "NDEATH"))
    # The first one was killed and the broker spoke for it; the second one said it itself.
    return len(set(holders)) == 3 and list(terms) == [terms[0], terms[0] + 1, terms[0] + 2] and births == [t % 256 for t in terms] and deaths == births[:2] \
        and [k for k, _ in r.said if k != "NDATA"] == ["NBIRTH", "NDEATH", "NBIRTH", "NDEATH", "NBIRTH"]


def the_one_that_stopped_gave_its_place_up(r):
    return r.at["leaderFollowed"] - r.at["leaderAskedToStop"] < 10_000  # it lasts 12 seconds when nobody gives it up


CHECKS = (one_run_for_one_request, the_other_worker_took_the_answer, no_command_was_sent_twice, nobody_had_to_say_what_happened, every_run_was_put_back_at_its_end,
          the_worker_that_was_asked_to_stop_finished_its_step, every_event_went_out_once, one_leader_after_the_other, the_one_that_stopped_gave_its_place_up)


def check(folder, only=None):
    r, found = Recording(folder), {}
    for c in (c for c in CHECKS if only in (None, c)):
        try:
            found[c.__name__.replace("_", "-")] = bool(c(r))
        except (LookupError, ValueError, TypeError) as e:
            found[c.__name__.replace("_", "-")] = f"{type(e).__name__}: {e}"
    return found


def controls(recording, out):
    """What one check says of a copy with one thing changed: every one of these has to be refused."""
    steps = json.loads((recording / "steps.json").read_text(encoding="utf-8"))
    held, stopped = steps[RUNS[0]]["held"], steps[RUNS[1]]["held"]

    def put(table, match, **values):
        return edit("hermod.json", lambda h: [x.update(values) for x in h[table] if match(x)])

    def last(lines, kind):
        return next(n for n in reversed(range(len(lines))) if f"/{kind}/" in lines[n])

    def without(kind):
        return lambda lines: [x for n, x in enumerate(lines) if n != last(lines, kind)]

    cases = {
        "the-request-made-two-runs": (edit("hermod.json", lambda h: h["execution_instance"].append(next(i for i in h["execution_instance"] if i["run_id"] == RUNS[0]))), one_run_for_one_request),
        "the-answer-was-settled-before-the-worker-ended": (put("command_attempt", lambda x: x["cmd_id"] == held, answered_at_ms=0), the_other_worker_took_the_answer),
        "the-command-was-sent-again": (edit_lines("relay.log", lambda x: x + [f"0 NCMD {held} again"]), no_command_was_sent_twice),
        "a-person-resolved-it": (edit("hermod.json", lambda h: h["command_resolution"].append({"cmd_id": held})), nobody_had_to_say_what_happened),
        "a-setpoint-was-not-put-back": (edit("hermod.json", lambda h: h["command_audit"].remove(next(x for x in h["command_audit"] if x["outcome"] == "RESTORED"))), every_run_was_put_back_at_its_end),
        "the-stopping-worker-left-its-command": (put("command_attempt", lambda x: x["cmd_id"] == stopped, state="UNCONFIRMED"), the_worker_that_was_asked_to_stop_finished_its_step),
        "its-step-ran-out-of-time": (edit(f"history-{RUNS[1]}.json", lambda h: h["events"].append({"eventType": "EVENT_TYPE_ACTIVITY_TASK_TIMED_OUT"})), the_worker_that_was_asked_to_stop_finished_its_step),
        "an-event-went-out-twice": (edit_lines("events.log", lambda x: x + [x[last(x, "NDATA")]]), every_event_went_out_once),
        "an-event-was-lost": (edit_lines("events.log", without("NDATA")), every_event_went_out_once),
        "a-leader-was-born-twice": (edit_lines("events.log", lambda x: x + [x[last(x, "NBIRTH")]]), one_leader_after_the_other),
        "the-one-that-stopped-said-nothing": (edit_lines("events.log", without("NDEATH")), one_leader_after_the_other),
        "the-place-was-not-given-up": (edit("steps.json", lambda s: s["at"].update(leaderFollowed=now())), the_one_that_stopped_gave_its_place_up),
    }
    found = {}
    for name, (damage, against) in cases.items():
        copy = out / name
        shutil.copytree(recording, copy)
        damage(copy)
        found["control-" + name] = list(check(copy, against).values()) != [True]
    return found


def main():
    p = argparse.ArgumentParser()
    for name in ("--src", "--out"):
        p.add_argument(name, type=pathlib.Path, required=True)
    for name in ("broker", "relay", "sim", "pg", "api"):
        p.add_argument(f"--{name}-port", type=int, required=True)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E27(a)
    try:
        stack.up()
        stack.story()
        stack.record()
    finally:
        stack.down()
    E27.cases.update({**check(stack.recording), **controls(stack.recording, a.out / "controls")})
    write(a.out / "report.json", {"id": "several", "cases": {}})
    return 0
