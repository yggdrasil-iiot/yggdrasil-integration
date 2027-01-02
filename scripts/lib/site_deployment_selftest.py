"""What scripts/site_deployment.py makes and what it refuses, on a release made here. No product and no cluster is needed.

    python scripts/lib/site_deployment_selftest.py        # with kubectl on the PATH, the folder is rendered as well
"""

import copy
import hashlib
import io
import itertools
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

SITE = pathlib.Path(__file__).parents[1] / "site_deployment.py"
SERVER = b"the certificate of the server"
SEEN = hashlib.sha1(SERVER).hexdigest()
CALL = "opc-40450-1-select-joining-process"


def sha(content):
    return hashlib.sha256(content).hexdigest()


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())


def release(registry, stream, tools, padding=0, move=None):
    """A line with one station for each two tools. The tools take commands; the stations have no signals."""
    folder = registry / "mappings/releases" / f"{stream}-first/1.0.0"
    files = []

    def add(kind, name, value, **more):
        path = f"{kind}/{name}.json"
        put(folder / "payload" / path, {"kind": kind, "id": name, "version": "1.0.0", **value})
        files.append({"kind": kind, "id": name, "version": "1.0.0", "path": path, "sha256": sha((folder / "payload" / path).read_bytes()), **more})

    nodes = [("site", None), (stream, "site"), ("results", stream)]
    for i in range(1, tools + 1):
        tool, station, node = f"n{i}", f"station{(i + 1) // 2}", f"Line/Nutrunner{i}"
        if i % 2:
            nodes.append((station, stream))
        nodes.append((tool, station))
        reads = {"torque": f"{node}.Torque", "running": f"{node}.Running", "selected": f"{node}/Joining.Selected"}
        if tool == move:
            reads["running"] = "Line/Elsewhere.Running"
        for name, identifier in reads.items():
            add("source-definition", f"{tool}-{name}", {"access": {"kind": "opcua-node", "namespaceUri": "urn:sim", "identifierType": "string", "identifier": identifier}})
        add("target-instance", tool, {"equipmentInstanceId": tool, "semanticDefinitionRef": {"id": "tool", "version": "1.0.0"}})
        add("mapping-set", f"{tool}-mapping", {"equipmentInstanceId": tool, "targetInstanceRef": {"id": tool, "version": "1.0.0"}, "mappings": [
            {"mappingId": f"{tool}-{n}", "valueRef": {"kind": "source", "sourceRef": {"id": f"{tool}-{n}", "version": "1.0.0"}}} for n in reads]})
        add("command-binding", f"{tool}-select", {
            "equipmentRef": {"id": "plant", "version": "1.0.0", "equipmentInstanceId": tool}, "command": {"group": "Plant:Line", "edge": "gate"},
            "method": {"objectNodeId": f"nsu=urn:sim;s={node}/Joining", "methodNodeId": f"nsu=urn:sim;s={node}/Joining.Select", "callForm": CALL},
            "endpointRef": {"applicationUri": "urn:server", "certificates": [{"thumbprintSha1": SEEN, "certificateRef": {"id": "server", "version": "1.0.0"}}]}})
    put(folder / "payload/data/server.der", SERVER)
    put(folder / "payload/data/manual.bin", os.urandom(padding))
    add("evidence-artifact", "server", {"file": {"path": "data/server.der", "sha256": sha(SERVER)}})
    add("equipment-hierarchy", "plant", {"nodes": [{"equipmentInstanceId": n, "parentEquipmentInstanceId": p} for n, p in nodes]})
    put(folder / "payload/proposal.json", {"kind": "mapping-proposal", "files": files})
    put(folder / "release.json", {"id": f"{stream}-first"})
    put(registry / f"mappings/heads/{stream}.json", {"id": f"{stream}-first", "version": "1.0.0", "sha256": sha((folder / "release.json").read_bytes())})


class SiteTest(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.out = self.home / "out"
        release(self.home / "registry", "line", 3)
        put(self.home / "registry/policy.json", {"rules": []})
        self.keys("Plant:Line/gate")
        for name in ("reading", "joining", "result"):
            content = json.dumps({"templateRef": name}).encode()
            put(self.home / f"definitions/recipe/{name}/1.0.0/recipe-setpoints.yaml", content)
            put(self.home / f"definitions/recipe/{name}/1.0.0/manifest.json", {"contentSha256": sha(content)})
        put(self.home / "intake.json", {"version": 1})
        put(self.home / "routing.json", {"devices": {f"site:line:station{(i + 1) // 2}:n{i}": {} for i in (1, 2, 3)}})
        self.site = {
            "registry": "registry", "definitions": "definitions",
            "addresses": {"plant": "opc.tcp://10.20.0.5:4841", "commands": "tcp://broker:1883", "telemetry": "tcp://10.20.0.9:1884", "kafka": "k1.plant.example:9092,k2.plant.example:9092"},
            "network": {"kafka": ["10.20.1.0/24"]}, "images": {"heimdall": "registry.plant.example:5000/ot/heimdall:7", "muninn": f"registry.plant.example/muninn@sha256:{'a' * 64}"},
            "commandGate": {"stream": "line", "certificates": [SEEN]},
            "telemetry": {"stream": "line", "group": "line", "periodMs": 250, "definitions": {"tool@1.0.0": "reading@1.0.0"}, "routing": "routing.json"},
            "joiningProcess": {"definition": "joining@1.0.0", "periodMs": 1000, "name": "joining-{equipment}"},
            "joiningResults": {"definition": "result@1.0.0", "equipment": "results", "mapping": "intake.json", "name": "results", "periodMs": 250, "storeMaxBytes": 1_000_000, "storeMaxAge": "1h"}}

    def keys(self, *ledgers):
        put(self.home / "registry/identity/authorized-keys.jsonl", json.dumps({"principal": "recipe-writer", "publicKey": "a"}).encode() + b"\n")
        put(self.home / "registry/identity/edge-keys.jsonl", b"".join(json.dumps({"principal": f"ledger:{x}", "publicKey": "b"}).encode() + b"\n" for x in ledgers))

    def line1(self, **hermod):
        """The site file of line 1, and a registry for it: a recipe and no mapping release."""
        shutil.rmtree(self.home / "registry/mappings")
        self.keys("Bifrost:Line1/recipe-edge-cmd")
        put(self.home / "registry/recipe/line1/1.0.0/recipe-setpoints.yaml", b"rpm: 1500")
        put(self.home / "registry/recipe/line1/1.0.0/manifest.json", {"contentSha256": sha(b"rpm: 1500")})
        site = json.loads((SITE.parents[1] / "deploy/line1/site.json").read_text(encoding="utf-8"))
        site["hermod"].update(hermod)
        return site

    def make(self, site=None, code=0):
        put(self.home / "site.json", site or self.site)
        done = subprocess.run([sys.executable, str(SITE), str(self.home / "site.json"), str(self.out)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(code, done.returncode, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def refused(self, *expected, site=None):
        """Exactly these problems, each named by a part of it, and no folder."""
        there = self.out.exists()
        problems = self.make(site, 1)["problems"]
        self.assertEqual(len(expected), len(problems), problems)
        for e in expected:
            self.assertTrue(any(e in p for p in problems), f"{e}\nnot in\n{problems}")
        self.assertEqual(there, self.out.exists())

    def changed(self, **parts):
        site = copy.deepcopy(self.site)
        for part, values in parts.items():
            for k, v in values.items():
                site[part].pop(k) if v is None else site[part].update({k: v})
        return site

    def text(self):
        return {p.relative_to(self.out).as_posix(): p.read_bytes() for p in self.out.rglob("*") if p.is_file()}

    def rendered(self, part="."):
        if not shutil.which("kubectl"):
            if os.environ.get("CI"):
                self.fail("kubectl is needed")
            self.skipTest("no kubectl")
        done = subprocess.run(["kubectl", "kustomize", str(self.out / part)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(0, done.returncode, done.stderr)
        return done.stdout.split("\n---\n")

    # -- what it makes ---------------------------------------------------------------------------------

    def test_the_whole_line(self):
        report = self.make()
        self.assertEqual(sorted(["heimdall", "bridge-telemetry", "bridge-joining", "confirm", "confirm-joining", "muninn-results", *(f"muninn-joining-n{i}" for i in (1, 2, 3)),
                                 "muninn-line-station1-n1", "muninn-line-station1-n2", "muninn-line-station2-n3"]), report["services"])
        self.assertEqual((3, 3), (report["readEquipment"], report["commandedTools"]))
        self.assertEqual(["line", "results", "site", "station1", "station2"], report["equipmentWithoutSignals"])
        self.assertEqual(["bridge", "confirm"], report["imagesNotGiven"])
        pins = json.loads((self.out / "release/pins.json").read_text(encoding="utf-8"))
        self.assertEqual({"site:line:station1:n1", "site:line:station1:n2", "site:line:station2:n3", "site:line:results"}, set(pins))
        reader = (self.out / "services/line-station2-n3/patch.yaml").read_text(encoding="utf-8")
        self.assertIn('- "urn:sim"\n            - "Line/Nutrunner3"\n', reader)  # the node of the signals, not the one that takes the commands
        joining = (self.out / "services/joining-n3/patch.yaml").read_text(encoding="utf-8")
        self.assertIn('- "Line/Nutrunner3/Joining"\n            - "$(MQTT_URL)"\n            - "Plant:Line"\n            - "feed-joining-n3"\n', joining)

    def test_the_folder_renders(self):
        self.make()
        objects = self.rendered()
        plant, mqtt, kafka = (next(o for o in objects if "kind: NetworkPolicy" in o and f"\n  name: {n}\n" in o) for n in ("plant", "mqtt", "kafka"))
        self.assertTrue("cidr: 10.20.0.5/32" in plant and "port: 4841" in plant and "192.0.2.1" not in plant, plant)
        self.assertTrue("yggdrasil/serves: mqtt" in mqtt and "cidr: 10.20.0.9/32" in mqtt and "port: 1884" in mqtt, mqtt)
        self.assertTrue("cidr: 10.20.1.0/24" in kafka and "serves" not in kafka, kafka)
        gate = next(o for o in objects if "kind: StatefulSet" in o and "\n  name: heimdall\n" in o)
        self.assertEqual(2, gate.count("image: registry.plant.example:5000/ot/heimdall:7\n"))
        self.assertIn("secretName: heimdall-identity\n", gate)
        self.assertEqual(7, sum(f"image: registry.plant.example/muninn@sha256:{'a' * 64}" in o for o in objects))

    def test_every_muninn_has_a_volume_for_what_a_new_pod_must_know(self):
        self.make()
        readers = [o for o in self.rendered() if "\nkind: StatefulSet" in o and "\n  name: muninn-" in o]
        self.assertEqual(7, len(readers))
        for o in readers:
            self.assertIn("        - --hierarchy-floor\n        - /data/head-floor.json\n", o)
            self.assertIn("        - name: JAVA_TOOL_OPTIONS\n          value: -Duser.home=/data\n", o)
            self.assertEqual((1, 1), (o.count("mountPath: /data\n"), o.partition("volumeClaimTemplates:")[2].count("name: data\n")), o)
        sizes = {next(x.split()[1] for x in o.splitlines() if x.startswith("  name: muninn-")): o.partition("storage: ")[2].split()[0] for o in readers}
        self.assertEqual("1Gi", sizes.pop("muninn-results"))  # the one that keeps results
        self.assertEqual({"64Mi"}, set(sizes.values()))

    def arguments(self, name):
        """What the container of a workload gets, in the folder as Kubernetes would take it."""
        found, = [o for o in self.rendered() if re.search(r"^kind: (Deployment|StatefulSet)$", o, re.M) and f"\n  name: {name}\n" in o]
        lines = found.partition("      containers:\n")[2].partition("args:\n")[2].splitlines()
        return [x.strip()[2:].strip("\"'") for x in itertools.takewhile(lambda x: x.startswith("        - "), lines)], found

    def test_every_muninn_sends_again_what_did_not_arrive(self):
        report = self.make(self.changed(telemetry={"storeMaxAge": "2h"}, joiningProcess={"storeMaxBytes": 65536}))
        kept = {"muninn-line-station1-n1": ("2h", 8388608, "host-line-station1-n1"), "muninn-joining-n2": ("30m", 65536, "host-feed-joining-n2"), "muninn-results": ("1h", 1_000_000, "host-feed-results")}
        for name, (age, most, host) in kept.items():
            told, _ = self.arguments(name)
            at = told.index("--reconnect")
            self.assertEqual(["--reconnect", "--primary-host", host, "--store", "/data/store", "--store-max-bytes", str(most), "--store-max-age", age, "--confirm"], told[at:at + 10])
        self.assertEqual({"telemetry": {"storeMaxAge": "2h", "storeMaxBytes": 8388608}, "joiningProcess": {"storeMaxAge": "30m", "storeMaxBytes": 65536},
                          "joiningResults": {"storeMaxAge": "1h", "storeMaxBytes": 1_000_000}}, report["resending"])
        self.assertEqual({"telemetry": ["host-feed-results", "host-line-station1-n1", "host-line-station1-n2", "host-line-station2-n3"],
                          "commands": [f"host-feed-joining-n{i}" for i in (1, 2, 3)]}, report["hostsToAnnounce"])

    def test_what_a_muninn_keeps_if_the_site_file_does_not_say(self):
        site = self.changed(joiningResults={"storeMaxBytes": None, "storeMaxAge": None})
        self.assertEqual({p: {"storeMaxAge": "30m", "storeMaxBytes": 8388608} for p in ("telemetry", "joiningProcess", "joiningResults")}, self.make(site)["resending"])
        self.assertEqual("10m", self.make(self.changed(joiningResults={"storeMaxBytes": None, "storeMaxAge": "10m"}))["resending"]["joiningResults"]["storeMaxAge"])

    def test_each_bridge_has_its_confirmer(self):
        self.make(self.changed(telemetry={"storeMaxAge": "2h"}))
        for name, url, topics, lookback in (("confirm", "$(TELEMETRY_URL)", "ot", 7_200_000), ("confirm-joining", "$(MQTT_URL)", "joining", 3_600_000)):
            told, found = self.arguments(name)
            self.assertEqual({"--kafka": "$(KAFKA)", "--mqtt": url, "--lookback-ms": str(lookback), "--messages-topic": f"{topics}.messages",
                              "--dead-letter-topic": f"{topics}.dead-letter", "--client-id": f"muninn-{name}"}, dict(zip(told[::2], told[1::2])))
            # Each selects its own pods only. The selector of a Deployment cannot be changed, and confirm had this one before.
            self.assertEqual(f"app.kubernetes.io/name: {name}", found.partition("matchLabels:\n")[2].partition("\n  strategy")[0].strip())
            self.assertEqual(3, found.count(f"app.kubernetes.io/name: {name}\n") + (name == "confirm"), found)
            self.assertTrue("yggdrasil/kafka: \"yes\"" in found and "yggdrasil/mqtt: \"yes\"" in found)

    def test_a_confirmer_without_the_other(self):
        site = self.changed()
        del site["joiningResults"], site["joiningProcess"]
        self.assertTrue({"confirm"} == {s for s in self.make(site)["services"] if s.startswith("confirm")})
        site = self.changed()
        del site["joiningResults"], site["telemetry"]
        report = self.make(site)
        self.assertEqual(({"confirm-joining"}, ["commands"]), ({s for s in report["services"] if s.startswith("confirm")}, list(report["hostsToAnnounce"])))

    def test_what_a_muninn_cannot_keep(self):
        for part, most in (("telemetry", 33_554_432), ("joiningProcess", 33_554_432), ("joiningResults", 536_870_912)):
            for wrong in (65_535, most + 1, "8388608", True, 1e6, None, 0):
                site = self.changed()
                site[part]["storeMaxBytes"] = wrong
                self.refused(f"{part}.storeMaxBytes: a number from 65536 to {most} expected", site=site)
            for wrong in ("", "30", "0m", "1.5h", "30 m", "1w", 30, None, "999999999d"):
                site = self.changed()
                site[part]["storeMaxAge"] = wrong
                self.refused(f"{part}.storeMaxAge: a duration", site=site)
            self.make(self.changed(**{part: {"storeMaxBytes": most, "storeMaxAge": "7d"}}))

    def test_the_ledger_is_sealed_by_a_person(self):
        report = self.make()
        self.assertEqual("ledger:Plant:Line/gate", report["ledgerKey"])
        self.assertEqual({"heimdall-ledger-key", "heimdall-identity"}, set(report["secretsToMake"]))
        whole = self.rendered()
        self.assertFalse([o for o in whole if "kind: Job\n" in o])
        gate = next(o for o in whole if "kind: StatefulSet" in o and "\n  name: heimdall\n" in o)
        self.assertIn("name: REQUIRE_COMMAND_LEDGER_HEAD\n          value: \"on\"\n", gate)
        self.assertIn("secretName: heimdall-ledger-key\n", gate)
        job, = self.rendered("seal")
        self.assertIn("args:\n        - seal\n        - /ledger-key\n        - /data/ledger\n        - Plant:Line\n        - gate\n        command:\n", job)
        self.assertIn("image: registry.plant.example:5000/ot/heimdall:7\n", job)
        self.assertIn("claimName: data-heimdall-0\n", job)
        self.make(self.changed(commandGate={"acceptLoss": "the disk of node 3"}))
        self.assertIn("        - gate\n        - --accept-loss\n        - the disk of node 3\n", self.rendered("seal")[0])

    def test_line_1(self):
        report = self.make(self.line1())
        self.assertEqual(["heimdall", "hermod-api", "hermod-worker"], report["services"])
        self.assertEqual({"heimdall-ledger-key", "hermod-database", "hermod-command-key"}, set(report["secretsToMake"]))
        objects = self.rendered()
        gate, worker, api = (next(o for o in objects if "\nkind: " + kind in o and f"\n  name: {n}\n" in o)
                             for kind, n in (("StatefulSet", "heimdall"), ("Deployment", "hermod-worker"), ("Deployment", "hermod-api")))
        for gone in ("HEIMDALL_IDENTITY_DIR", "HEIMDALL_SERVER_TRUST_DIR", "mountPath: /certificates", "mountPath: /identity", "heimdall-identity", "plant-certificates"):
            self.assertNotIn(gone, gate)
        for o in (worker, api):
            self.assertIn("value: /site/registry/recipe/line1/1.0.0/recipe-setpoints.yaml\n", o)
            self.assertIn("replicas: 1\n", o)
        self.assertIn("name: HERMOD_SPB_GROUP\n          value: Bifrost:Line1\n", worker)
        self.assertNotIn("HERMOD_EMIT_MODE", api)
        policies = {n: next(o for o in objects if "kind: NetworkPolicy" in o and f"\n  name: {n}\n" in o) for n in ("plant", "database", "temporal")}
        self.assertTrue("cidr: 192.0.2.1/32" in policies["plant"] and "port: 5432" in policies["database"] and "port: 7233" in policies["temporal"], policies)
        self.assertEqual(1, sum("kind: PersistentVolumeClaim" in o and "name: hermod-plugins\n" in o for o in objects))

    def test_more_than_one_hermod(self):
        put(self.home / "registry/manual.bin", os.urandom(1_600_000))
        self.make(self.line1(workers=3, controlPlanes=2, events=True))
        objects = self.rendered()
        worker, api = (next(o for o in objects if "\nkind: Deployment" in o and f"\n  name: {n}\n" in o) for n in ("hermod-worker", "hermod-api"))
        self.assertTrue("replicas: 3\n" in worker and "topologySpreadConstraints" in worker and "replicas: 2\n" in api, worker + api)
        self.assertTrue("name: HERMOD_EMIT_MODE\n          value: sparkplug\n" in api and 'yggdrasil/mqtt: "yes"' in api, api)
        self.assertEqual(2, sum("kind: PodDisruptionBudget" in o for o in objects))
        for o in (worker, api):
            self.assertTrue(o.count("name: release-") >= 2 and "registry.tgz* | tar" in o, o)

    def test_the_same_input_gives_the_same_bytes(self):
        self.make()
        before = self.text()
        for p in (self.home / "registry").rglob("*"):
            os.utime(p, (1, 1))
        self.make()
        self.assertEqual(before, self.text())

    def test_a_large_release_is_cut_and_comes_together_again(self):
        release(self.home / "registry", "line", 3, padding=1_600_000)
        self.make()
        parts = sorted(self.out.glob("release*/registry.tgz.*"), key=lambda p: p.name)
        self.assertEqual(3, len(parts))
        with tarfile.open(fileobj=io.BytesIO(b"".join(p.read_bytes() for p in parts))) as t:
            whole = {m.name: t.extractfile(m).read() for m in t}
        self.assertEqual({p.relative_to(self.home / "registry").as_posix(): p.read_bytes() for p in (self.home / "registry").rglob("*") if p.is_file()}, whole)
        objects = self.rendered()
        self.assertLess(max(len(o) for o in objects), 1_048_576)
        names = [next(x.split()[1] for x in o.splitlines() if x.startswith("  name: release")) for o in objects if "kind: ConfigMap" in o and "\n  name: release" in o]
        for user in (o for o in objects if "kind: StatefulSet" in o or "\n  name: bridge-telemetry\n" in o):
            volume = user.partition("- name: release\n        projected:\n")[2].partition("defaultMode")[0]
            self.assertTrue(all(f"name: {n}\n" in volume + "\n" for n in names), user)

    def test_only_a_command_gate(self):
        self.make({k: self.site[k] for k in ("registry", "addresses", "commandGate", "network")})
        self.assertFalse((self.out / "release/definitions.tgz").exists())

    def test_a_policy_of_the_site_goes_in_place_of_the_other(self):
        put(self.home / "kit/policy.json", {"rules": ["one tool"]})
        self.make(self.changed(commandGate={"policy": "kit/policy.json"}))
        with tarfile.open(self.out / "release/registry.tgz") as t:
            self.assertEqual({"rules": ["one tool"]}, json.load(t.extractfile("policy.json")))

    # -- what it refuses -------------------------------------------------------------------------------

    def test_a_certificate_that_nobody_compared(self):
        self.refused(f"names a server certificate {SEEN}", site=self.changed(commandGate={"certificates": []}))
        self.refused(f"names a server certificate {SEEN}", "is not a certificate of the release", site=self.changed(commandGate={"certificates": ["00"]}))

    def test_a_ledger_that_nobody_can_check(self):
        self.keys("Plant:Line/another")
        self.refused("no key of ledger:Plant:Line/gate")
        self.keys("Plant:Line/gate")
        self.refused("commandGate.acceptLoss", site=self.changed(commandGate={"acceptLoss": " "}))

    def test_a_gate_is_of_a_release_or_named(self):
        self.refused("either stream, or group and edge", "with a stream", site=self.changed(commandGate={"stream": None}))
        self.refused("either stream, or group and edge", site=self.changed(commandGate={"group": "Plant:Line"}))
        site = copy.deepcopy(self.site)
        site["commandGate"] = {}
        self.refused("either stream, or group and edge", "with a stream", site=site)
        self.refused("anyServer: not with a stream", site=self.changed(commandGate={"anyServer": True}))
        site = self.line1()
        del site["commandGate"]["anyServer"], site["commandGate"]["edge"]
        self.refused("commandGate.edge: missing", "anyServer: true is needed", "no key of", site=site)

    def test_a_private_key_in_the_registry(self):
        put(self.home / "registry/ledger-key/ledger-key.pkcs8.b64", b"secret")
        self.refused("ledger-key.pkcs8.b64 looks like a private key")

    def test_a_value_of_another_type(self):
        self.refused("commandGate.acceptLoss: a text", site=self.changed(commandGate={"acceptLoss": 5}))
        self.refused("hermod.recipe: a text", site=self.line1(recipe=5))

    def test_a_hermod_that_could_not_work(self):
        site = self.line1(recipe="line1@2.0.0", principal="nobody", workers=0, events="yes", settings={"api": {"HERMOD_DB_URL": "x"}, "other": {}})
        site["addresses"].update(database="postgresql://postgres/hermod", temporal=None)
        self.refused("line1@2.0.0 is not published", "no key of nobody", "hermod.workers", "hermod.events", "hermod.settings.api.HERMOD_DB_URL", "hermod.settings.other",
                     "addresses.database", "addresses.temporal: missing", site=site)
        site = self.line1() if (self.home / "registry/mappings").exists() else json.loads((SITE.parents[1] / "deploy/line1/site.json").read_text(encoding="utf-8"))
        del site["commandGate"]
        self.refused("hermod: this needs commandGate", site=site)

    def test_everything_wrong_at_once(self):
        site = self.changed(telemetry={"definitions": {}, "periodMs": None}, joiningResults={"mapping": None})
        self.refused("telemetry.periodMs: missing", "joiningResults.mapping: missing", site=site)
        site = self.changed(addresses={"plant": "opc.tcp://plc.plant.example:4840", "commands": None}, telemetry={"definitions": {"tool@1.0.0": "reading@2.0.0"}},
                            joiningResults={"mapping": "nowhere.json", "equipment": "n1"}, joiningProcess={"name": "joining"})
        self.refused("network.plant: missing", "addresses.commands: missing", "reading@2.0.0 is not published", "nowhere.json is not there", "n1 is already read",
                     "two services would have this name", site=site)

    def test_one_broker_for_both_bridges(self):
        for commands, telemetry in (("tcp://broker:1883", "tcp://broker:1883"), ("tcp://Broker", "tcp://broker:1883"), ("ssl://10.20.0.9:1884", "tcp://10.20.0.9:1884"), ("broker:1883", "tcp://broker")):
            self.refused("commands and telemetry are the same broker", site=self.changed(addresses={"commands": commands, "telemetry": telemetry}))
        self.make(self.changed(addresses={"commands": "tcp://broker:1883", "telemetry": "tcp://broker:1884"}))
        alone = self.changed(addresses={"telemetry": "tcp://broker:1883"})  # with one bridge there is nothing to keep apart
        del alone["joiningProcess"]
        self.make(alone)

    def test_what_the_site_file_may_not_say(self):
        self.refused("commandGate.settings.POLICY_PATH", site=self.changed(commandGate={"settings": {"POLICY_PATH": "/tmp/policy.json"}}))
        self.refused("identityKey: not known here", site=self.changed(commandGate={"identityKey": "key"}))

    def test_a_release_that_was_changed(self):
        source = self.home / "registry/mappings/releases/line-first/1.0.0/payload/source-definition/n1-torque.json"
        source.write_bytes(source.read_bytes().replace(b"Nutrunner1", b"Nutrunner2"))
        self.refused("n1-torque.json is not the file that the proposal names")

    def test_a_definition_that_was_changed(self):
        put(self.home / "definitions/recipe/reading/1.0.0/recipe-setpoints.yaml", {"templateRef": "other"})
        self.refused("reading@1.0.0 is not what its manifest says")

    def test_equipment_that_the_tool_cannot_place(self):
        release(self.home / "registry", "line", 3, move="n2")
        self.refused("n2: its signals are at 2 nodes")

    def test_a_kind_of_equipment_without_a_definition(self):
        self.refused("nothing for tool@1.0.0, which 3 equipment has", site=self.changed(telemetry={"definitions": {}}))

    def test_a_routing_file_of_another_line(self):
        put(self.home / "routing.json", {"devices": {"site:line:station1:n1": {}, "site:line:station1:n2": {}, "site:line:station9:n9": {}}})
        self.refused("n3 is not in it", "n9 is in it and is not equipment that is read")

    def test_a_folder_that_is_not_its_own(self):
        put(self.out / "notes.txt", b"mine")
        self.refused("was not made by this tool")
        self.assertEqual(b"mine", (self.out / "notes.txt").read_bytes())

    def test_a_folder_that_somebody_changed(self):
        self.make()
        put(self.out / "services/heimdall/patch.yaml", b"mine")
        put(self.out / "notes.txt", b"mine")
        self.refused("patch.yaml was changed", "notes.txt was changed")
        self.assertEqual(b"mine", (self.out / "services/heimdall/patch.yaml").read_bytes())


if __name__ == "__main__":
    unittest.main()
