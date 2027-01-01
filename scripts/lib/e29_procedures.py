"""The part of E29 that does what docs/OPERATIONS.md tells a person to do, with the commands it has there.

Line 2 stands as in E25, without station 3, from a folder that the tool of an earlier commit made. Nobody builds a car and nothing is judged.

  replaced   The folder is made again by the tool of today. Its Muninns have a volume, which Kubernetes does not add to a StatefulSet
             that is there. Those without one are deleted, and the folder is applied.
  late       The bridge of the joining process starts after its Muninn. What the Muninn sends has no birth for it until somebody asks
             for a Rebirth.
  released   Two people publish the next release. The folder is made from the same site file and applied, and every edge is asked for a Rebirth.
  added      The release after that has station 3. Its routing is added, the folder is made and applied, and its host is said to be online.
"""

import argparse
import hashlib
import io
import json
import pathlib
import re
import shutil
import subprocess
import tarfile
import time

import cluster
import e15
import e25
import e29_e25
from e21 import digest
from e25 import JOINING, RESULT_DEVICE, RESULT_EDGE, STREAM, load, write

OLDER = "e8898f0c275c5663aeb88eb47501f0f02091103b"  # the last commit whose folders have Muninns without a volume
NEW = "station3"
NEW_DEVICE = f"synthetic-site:line2:{NEW}"
NEW_EDGE = f"line2-{NEW}"
e25.MODELS.pop(NEW_DEVICE)  # the line begins without it


def without(value, word):
    """The value, less every entry of a list that says this word."""
    if isinstance(value, dict):
        return {k: without(v, word) for k, v in value.items()}
    if isinstance(value, list):
        return [x for x in (without(v, word) for v in value) if word not in json.dumps(x)]
    return value


def routed(routing, device=None):
    """Forseti's routing file, without this device, and with the digest it has to have."""
    content = {k: v for k, v in routing.items() if k != "routingDigest"}
    content["devices"] = {k: v for k, v in content["devices"].items() if k != device}
    return {**content, "routingDigest": hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def prune(bundle, proposal):
    """Takes station 3 out of a bundle: what is about it alone, and its entry in everything else."""
    for f in [f for f in proposal["files"] if NEW in f["id"]]:
        content = load(bundle / f["path"])
        if f["kind"] == "evidence-artifact":
            (bundle / content["file"]["path"]).unlink()
        (bundle / f["path"]).unlink()
        proposal["files"].remove(f)
    for f in proposal["files"]:
        content = without(load(bundle / f["path"]), NEW)
        if f["id"] == "hierarchy-plant-register":
            table = bundle / content["file"]["path"]
            table.write_text("".join(x for x in table.read_text(encoding="utf-8").splitlines(keepends=True) if not x.startswith(NEW)), encoding="utf-8", newline="\n")
            content["file"]["sha256"] = digest(table)
        write(bundle / f["path"], content)
        f["sha256"] = digest(bundle / f["path"])
    write(bundle / "submission.json", without(load(bundle / "submission.json"), NEW))


def renew(bundle, before, version, base):
    """Makes this bundle the release after `before`: what is not as it was there gets this version, and so does what refers to it."""
    proposal, submission = load(bundle / "proposal.json"), load(bundle / "submission.json")
    content, old = {f["id"]: load(bundle / f["path"]) for f in proposal["files"]}, {f["id"]: load(before / f["path"]) for f in load(before / "proposal.json")["files"]}
    renewed = set()

    def refer(value):
        if isinstance(value, dict):
            return {k: version if k == "version" and value.get("id") in renewed else refer(v) for k, v in value.items()}
        return [refer(v) for v in value] if isinstance(value, list) else value

    while changed := {i for i, c in content.items() if i in old and c != old[i]} - renewed:
        renewed |= changed
        content = {i: refer(c) for i, c in content.items()}
    for f in proposal["files"]:
        write(bundle / f["path"], content[f["id"]])
        f.update(version=content[f["id"]]["version"], sha256=digest(bundle / f["path"]))
    proposal["baseRelease"] = submission["baseRelease"] = base
    write(bundle / "proposal.json", proposal)
    submission.update(version=version, proposalSha256=digest(bundle / "proposal.json"), workspaceSha256=digest(bundle / "proposal.json"))
    write(bundle / "submission.json", submission)


def earlier(folder):
    """The tool and the manifests as they were at OLDER."""
    def git(*argv, ok=True):
        return subprocess.run(["git", "-C", str(cluster.ROOT), *argv], capture_output=True, check=ok)
    if git("cat-file", "-e", f"{OLDER}^{{commit}}", ok=False).returncode != 0:
        git("fetch", "--depth", "1", "origin", OLDER)
    with tarfile.open(fileobj=io.BytesIO(git("archive", OLDER, "scripts/site_deployment.py", "deploy").stdout)) as t:
        t.extractall(folder, filter="data")
    return folder / "scripts/site_deployment.py"


class E25(e29_e25.E25):  # the name leads to the scenario of E25
    # A Muninn of the earlier folder has no volume.
    added = {k: v for k, v in e29_e25.E25.added.items() if not k.startswith("muninn-")}
    settings = {k: v for k, v in e29_e25.E25.settings.items() if not k.startswith("muninn-")}
    part, cases, again = None, {}, {}

    # -- what is published ------------------------------------------------------------------------------

    def add_device(self, bundle, proposal):
        whole = self.work / "bundle-whole"
        shutil.copytree(bundle, whole)
        everything = load(whole / "proposal.json")
        super().add_device(whole, everything)
        write(whole / "proposal.json", everything)
        prune(bundle, proposal)
        super().add_device(bundle, proposal)

    def next_release(self, version, before, change, whole=False):
        """Two people approve and publish it. Returns its bundle."""
        bundle = self.work / f"bundle-{version}"
        shutil.copytree(self.work / "bundle-whole" if whole else before, bundle)
        if whole:  # its rules and its words about itself are those of the release before, and station 3 comes back into them
            self.as_before(bundle, before)
        change(bundle)
        renew(bundle, before, version, load(self.registry / f"mappings/heads/{STREAM}.json"))
        self.gates("mapping", "approve", self.registry, bundle, f"approval-{version}", *self.signers())
        self.gates("mapping", "publish", self.registry, bundle, e25.RELEASE[0], version, "--approval", f"approval-{version}", *self.signers())
        self.run("java", "-jar", self.jar["gates"], "mapping", "verify-head", self.registry, STREAM)
        return bundle

    def as_before(self, bundle, before):
        """Gives what is not about station 3 the versions, times and words that the line has now."""
        proposal, now = load(bundle / "proposal.json"), {f["id"]: load(before / f["path"]) for f in load(before / "proposal.json")["files"]}
        versions = {i: c["version"] for i, c in now.items()}

        def refer(value):
            if isinstance(value, dict):
                return {k: versions[value["id"]] if k == "version" and value.get("id") in versions else refer(v) for k, v in value.items()}
            return [refer(v) for v in value] if isinstance(value, list) else value

        for f in proposal["files"]:
            content = refer(load(bundle / f["path"]))
            if f["kind"] == "attribution-rule":
                content["temporal"] = now[f["id"]]["temporal"]
            write(bundle / f["path"], content)
        write(bundle / "proposal.json", proposal)
        submission, station = load(before / "submission.json"), load(bundle / "submission.json")["context"]
        for kind in ("equipment", "connections"):
            submission["context"][kind] += [x for x in station[kind] if NEW in json.dumps(x)]
        write(bundle / "submission.json", submission)

    def java(self, jar, *argv, name=None, ok=(0,)):
        if argv[0] == "deployment":  # before anybody reads the routing
            write(self.routing, routed(load(self.routing), NEW_DEVICE))
        return super().java(jar, *argv, name=name, ok=ok)

    # -- what a person sees -----------------------------------------------------------------------------

    def site_line(self):
        return self.work / "site-line"

    def devices(self):
        """Edge and device of everything that the telemetry bridge takes."""
        pins, = self.site_line().glob("release*/pins.json")
        return [(RESULT_EDGE if d == RESULT_DEVICE else d.partition(":")[2].replace(":", "-"), d) for d in load(pins)]

    def log(self, workload):
        return cluster.kubectl("logs", workload, ok=False).stdout

    def sessions(self, bridge="bridge-telemetry"):
        """How often this bridge said that a device came up, and which pod said it."""
        pod, = (p["metadata"]["uid"] for p in self.pods(f"deployment/{bridge}"))
        said = re.findall(r"^\[BRIDGE\] session session-up (\S+) (\S+)$", self.log(f"deployment/{bridge}"), re.M)
        return pod, {x: said.count(x) for x in said}

    def pods(self, workload):
        kind, name = workload.split("/")
        suffix = r"-\d+" if kind == "statefulset" else r"-[a-z0-9]+-[a-z0-9]{5}"
        return [p for p in cluster.items(cluster.kubectl("get", "pods", "-o", "json").stdout)
                if re.fullmatch(name + suffix, p["metadata"]["name"]) and p["metadata"]["ownerReferences"][0]["kind"] in ("StatefulSet", "ReplicaSet")]

    def come_up(self, devices, before, bridge="bridge-telemetry"):
        """Waits until the bridge has said of each device that it came up, once more than before."""
        def up():
            pod, now = self.sessions(bridge)
            return all(now.get(d, 0) > (before[1].get(d, 0) if pod == before[0] else 0) for d in devices)
        self.wait(up, f"not every device came up: {devices}", 120)
        return True

    def workloads(self):
        return [f"{o['kind'].lower()}/{o['metadata']['name']}" for o in cluster.Made(self.site_line()).objects if o["kind"] in ("Deployment", "StatefulSet")]

    def apply_line(self):
        """`kubectl apply --server-side -k <folder>`, and then a person waits until everything runs and the pods of before are gone."""
        cluster.kubectl("apply", "--server-side", "-k", self.site_line())
        for w in self.workloads():
            cluster.kubectl("rollout", "status", w, "--timeout=240s")
        self.wait(lambda: not any("deletionTimestamp" in p["metadata"] for p in cluster.items(cluster.kubectl("get", "pods", "-o", "json").stdout)), "a pod of before is still there", 180)

    def rebirth(self, url, group, edge):
        self.java("muninn", "host", url, "rebirth", group, edge)

    def heads(self):
        """What the volume of each Muninn says of the head it trusted."""
        told = {}
        for w in (w for w in self.workloads() if w.startswith("statefulset/muninn-")):
            name = w.partition("/")[2]
            told[name] = {s: v["headSha256"] for s, v in json.loads(cluster.kubectl("exec", f"{name}-0", "--", "cat", "/data/head-floor.json").stdout).items()}
        return told

    def trusts_what_is_published(self):
        """Every Muninn trusts the head that the registry of the site has."""
        head = {s: digest(self.registry / f"mappings/heads/{s}.json") for s in ("line2", STREAM)}
        told = self.heads()
        return len(told) > 1 and all(h and h.items() <= head.items() for h in told.values())

    def rows(self, topic):
        """How many rows the topic has."""
        return sum(int(x.rpartition(":")[2]) for x in self.in_kafka("kafka-get-offsets", "--topic", topic).stdout.split() if x.startswith(f"{topic}:"))

    def make_line(self):
        """The same site file, and the folder is made in its place. Returns the releases and the services that the report names."""
        self.make(self.site_line(), load(self.work / "site-line.json"), self.part)
        report = load(self.site_line() / "site-report.json")
        return report["releases"], report["services"]

    def ended_and_started_again(self):
        """Keeps the last words of every container that Kubernetes started again. This is for whoever reads the report; each step
        has its own check that everything came up."""
        pods = cluster.items(cluster.kubectl("get", "pods", "-o", "json").stdout)
        for p in pods:
            for s in p["status"].get("containerStatuses", []):
                if s["restartCount"]:
                    name = p["metadata"]["name"]
                    words = cluster.kubectl("logs", name, "-c", s["name"], "--previous", ok=False).stdout
                    print(f"[E29] {name} was started again {s['restartCount']} time(s), its last words:\n{words[-1500:]}", flush=True)
                    self.again.setdefault(name, []).append(words)

    def every_word(self, out):
        """What each pod says and said before it was started again, into the report: a step that was not done needs its reason."""
        for name in cluster.kubectl("get", "pods", "-o", "name", ok=False).stdout.split():
            for which in ([], ["--previous"]):
                words = cluster.kubectl("logs", name, "--all-containers", *which, ok=False).stdout
                if words:
                    (out / f"{name.replace('/', '-')}{'-before' if which else ''}.log").write_text(words, encoding="utf-8")

    # -- the four procedures ----------------------------------------------------------------------------

    def replaced(self):
        """2.3: a Muninn of an earlier folder gets its volume."""
        before, results = self.sessions(), "data-muninn-results-0"
        volume = json.loads(cluster.kubectl("get", "pvc", results, "-o", "json").stdout)["metadata"]["uid"]
        there = {o["metadata"]["name"]: o for o in cluster.items(cluster.kubectl("get", "statefulsets", "-o", "json").stdout)}
        bare = {n for n, o in there.items() if n.startswith("muninn-") and not o["spec"].get("volumeClaimTemplates")}
        self.tool = cluster.Services.tool
        self.make_line()
        tried = cluster.kubectl("apply", "--server-side", "--dry-run=server", "-k", self.site_line(), ok=False)
        refused = set(re.findall(r'StatefulSet\.apps "([^"]+)" is invalid', tried.stderr))
        for name in sorted(bare):
            cluster.kubectl("delete", "statefulset", name)
        self.apply_line()
        self.cases.update({
            "replaced-control-without-the-deletion-kubernetes-refuses": tried.returncode != 0 and refused == bare and len(bare) > 1 or tried.stderr[-1500:],
            "replaced-every-device-comes-up-again": self.come_up(self.devices(), before),
            "replaced-every-muninn-remembers-its-head": self.trusts_what_is_published(),
            "replaced-the-results-keep-their-volume": json.loads(cluster.kubectl("get", "pvc", results, "-o", "json").stdout)["metadata"]["uid"] == volume,
        })

    def late(self):
        """1.5: the bridge of the joining process is later than its Muninn."""
        bridge, muninn = "deployment/bridge-joining", f"statefulset/muninn-{JOINING}"
        cluster.kubectl("scale", bridge, "--replicas=0")
        self.wait(lambda: not self.pods(bridge), "the bridge did not stop", 180)
        old, = (p["metadata"]["uid"] for p in self.pods(muninn))
        cluster.kubectl("delete", "pod", f"muninn-{JOINING}-0")
        self.wait(lambda: [p for p in self.pods(muninn) if p["metadata"]["uid"] != old] and "session up" in self.log(muninn), "there is no birth", 120)
        refused, taken = self.rows("joining.dead-letter"), self.rows("joining.messages")
        cluster.kubectl("scale", bridge, "--replicas=1")
        cluster.kubectl("rollout", "status", bridge, "--timeout=180s")
        self.wait(lambda: "[BRIDGE] subscribed" in self.log(bridge), "the bridge does not listen", 60)
        self.wait(lambda: self.rows("joining.dead-letter") > refused, "nothing went to the dead letters", 60)
        before = self.sessions("bridge-joining")
        alone = (before[1], self.rows("joining.messages") - taken)
        self.rebirth(self.mqtt, e15.GROUP, f"feed-{JOINING}")
        up = self.come_up([(f"feed-{JOINING}", e15.DEVICE)], before, "bridge-joining")
        self.wait(lambda: self.rows("joining.messages") > taken, "no message after the Rebirth", 60)
        self.cases.update({"late-control-without-a-birth-the-data-is-a-dead-letter": alone == ({}, 0) or str(alone), "late-after-the-rebirth-the-data-arrives": up})

    def take_over(self, name, devices):
        """2.2, steps 4 and 5: applies the folder, and asks each edge for a Rebirth once the bridges listen."""
        uids = {p["metadata"]["uid"] for w in self.workloads() for p in self.pods(w)}
        before = self.sessions()
        self.apply_line()
        kept = {w for w in self.workloads() for p in self.pods(w) if p["metadata"]["uid"] in uids}
        for bridge in ("bridge-telemetry", "bridge-joining"):
            self.wait(lambda: "[BRIDGE] subscribed" in self.log(f"deployment/{bridge}"), f"{bridge} does not listen", 60)
        for edge, _ in devices:
            self.rebirth(self.telemetry, self.group, edge)
        self.cases.update({f"{name}-every-pod-that-takes-the-release-is-new": kept == {"deployment/bridge-joining", "deployment/confirm"} or str(kept),
                           f"{name}-every-device-comes-up": self.come_up(devices, before)})

    def released(self, before):
        """2.2: a new release, from its approval to the devices."""
        def change(bundle):
            f, = [f for f in load(bundle / "proposal.json")["files"] if f["kind"] == "attribution-rule"]
            rule = load(bundle / f["path"])
            rule["temporal"]["allowedLatenessMs"] += 1000
            write(bundle / f["path"], rule)

        was = load(self.site_line() / "site-report.json")
        bundle = self.next_release("1.2.0", before, change)
        releases, services = self.make_line()
        self.take_over("released", self.devices())
        self.cases.update({"released-the-folder-names-the-new-release-and-the-same-services": (releases, services) == ({**was["releases"], STREAM: f"{e25.RELEASE[0]} 1.2.0"}, was["services"]),
                           "released-every-muninn-trusts-the-new-head": self.trusts_what_is_published()})
        return bundle

    def extended(self, before):
        """3.3: a machine more."""
        services = load(self.site_line() / "site-report.json")["services"]
        self.next_release("1.3.0", before, lambda bundle: None, whole=True)
        try:
            self.make_line()
            told = "the folder was made"
        except RuntimeError as refused:
            told = str(refused)
        write(self.routing, load(self.forseti / "fixtures/recordings/smoke/routing.json"))
        _, now = self.make_line()
        known = [d for d in self.devices() if d != (NEW_EDGE, NEW_DEVICE)]
        self.take_over("added", known)
        muninn = f"statefulset/muninn-{NEW_EDGE}"
        self.wait(lambda: f"waiting for host host-{NEW_EDGE}" in self.log(muninn), "the new Muninn does not wait", 60)
        before = self.sessions()
        self.java("muninn", "host", self.telemetry, "state", f"host-{NEW_EDGE}", "true", str(int(time.time() * 1000)))
        up = self.come_up([(NEW_EDGE, NEW_DEVICE)], before)
        time.sleep(3)
        cluster.kubectl("scale", "deployment/bridge-telemetry", "--replicas=0")  # what reads the topic ends when nothing arrives for a while
        self.wait(lambda: not self.pods("deployment/bridge-telemetry"), "the bridge did not stop", 180)
        seen = [m for m in map(json.loads, self.consumed("ot.messages").splitlines()) if m.get("device") == NEW_DEVICE]
        self.cases.update({
            "added-control-without-its-routing-the-tool-refuses": f"{NEW_DEVICE} is not in it" in told or told[-1500:],
            "added-the-folder-has-one-service-more": set(now) - set(services) == {f"muninn-{NEW_EDGE}"} and not set(services) - set(now),
            "added-control-it-waits-until-its-host-is-online": (NEW_EDGE, NEW_DEVICE) not in before[1],
            "added-it-comes-up-and-its-values-arrive": up and len(seen) > 0,
            "added-every-muninn-trusts-the-new-head": self.trusts_what_is_published(),
        })

    def up(self):
        self.tool = earlier(self.work / "earlier")
        super().up()

    def story(self):
        for name in self.started:  # the pods go, and what follows their logs ends with them
            self.processes.pop(name).kill()
        self.replaced()
        self.ended_and_started_again()
        self.late()
        bundle = self.released(self.work / "bundle-rules")
        self.ended_and_started_again()  # before the next folder takes these pods away
        self.extended(bundle)
        self.ended_and_started_again()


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
    except BaseException:
        stack.every_word(a.out)
        raise
    finally:
        print(json.dumps(stack.cases, indent=2), flush=True)  # also when a step could not be done
        stack.down()
    write(a.out / "report.json", {"id": "procedures", "cases": {}})
    return 0
