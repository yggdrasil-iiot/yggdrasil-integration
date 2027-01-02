"""E25 in the cluster of E29."""

import hashlib

import cluster
import e15
import e25


class E25(cluster.Services, e25.E25):
    """E25's line 2: Heimdall, the bridges, the Muninns and the confirmer in the cluster, from the folder that scripts/site_deployment.py makes of deploy/line2/site.json."""

    manifests = {"heimdall": ("line2", "heimdall"), "bridge": ("line2", "bridge-telemetry"), "bridge-joining": ("line2", "bridge-joining"),
                 "confirm": ("line2", "confirm"), "confirm-joining": ("line2", "confirm-joining"), **{f"muninn-{n}": ("line2", f"muninn-{n}") for n in (
                     "line2-station1", "line2-station1-nutrunner1", "line2-station1-nutrunner2", "line2-station2", "line2-station3", "joining-management", "results")}}
    # A bridge stops on SIGTERM here, and one that lives for months has to find its broker again.
    dropped = {n: ("--stop-file", "--run-record") for n in ("bridge", "bridge-joining")}
    added = {**{n: ["--reconnect", "true"] for n in ("bridge", "bridge-joining")},
             **{n: ["--hierarchy-floor", "/data/head-floor.json"] for n in manifests if n.startswith("muninn-")}}  # a pod forgets, its volume does not
    settings = {"heimdall": cluster.Services.sealed, **{n: {"JAVA_TOOL_OPTIONS": "-Duser.home=/data"} for n in manifests if n.startswith("muninn-")}}
    part = "20000"  # small enough to cut the release, which a pod has to put together again
    cases = {}

    def addresses(self, name):
        return {"PLANT_URL": (self.opcua,) * 2, "MQTT_URL": (self.mqtt, "tcp://broker:1883"), "TELEMETRY_URL": (self.telemetry, "tcp://telemetry:1883"),
                "KAFKA": (self.servers, "kafka:9092")}

    def places(self):
        return {self.registry: "/site/registry", self.definitions: "/site/definitions", self.work / "ledger": "/data/ledger", self.work / "edge-pki": "/site/identity",
                self.work / "trust": "/site/trust", self.work / "pins-bridge.json": "/release/pins.json",
                self.work / "joining-devices.json": "/release/joining-devices.json", self.routing: "/release/routing.json", self.intake: "/release/joining-intake.json",
                **{self.work / f"store-{n}": "/data/store" for n in (*(f"feed-{x}" for x in ("joining-management", "results")), *(
                    k.removeprefix("muninn-") for k in self.manifests if k.startswith("muninn-line2-")))}}

    def overlay(self, name, line):
        """Heimdall starts before the rules of the line are published, and everything else after: two runs of the tool, as at a site with a new release."""
        out = self.work / ("site-heimdall" if name == "heimdall" else "site-line")
        if out.exists():
            return cluster.Made(out)
        given = e25.load(cluster.ROOT / "deploy" / line / "site.json")
        theirs = {k: v for k, (_, v) in self.addresses(name).items()}
        given.update(registry=str(self.registry), definitions=str(self.definitions), addresses={
            "plant": theirs["PLANT_URL"], "commands": theirs["MQTT_URL"], "telemetry": theirs["TELEMETRY_URL"], "kafka": theirs["KAFKA"]})
        given["commandGate"]["certificates"] = [hashlib.sha1(p.read_bytes()).hexdigest() for p in (self.work / "trust/trusted/certs").iterdir()]
        given["telemetry"]["routing"], given["joiningResults"]["mapping"] = str(self.routing), str(self.intake)
        if name == "heimdall":
            given = {k: v for k, v in given.items() if k in ("registry", "addresses", "commandGate")}
            self.keep_secret("heimdall-identity", *sorted((self.work / "edge-pki").iterdir()))
            self.ledger_key(e15.GROUP, e15.EDGE)
        self.make(out, given, self.part)
        return cluster.Made(out)

    def stop_bridge(self, name):
        if name == "bridge":  # nothing has been stopped yet
            line = cluster.Made(self.work / "site-line")
            pins, = line.folder.glob("release*/pins.json")
            self.cases.update({
                "cluster-every-service-was-one-pod-that-never-restarted": all(cluster.ran(pod) for _, _, pod in self.started.values()),
                "cluster-the-folder-of-the-line-has-these-services-and-no-other": sorted(w for _, w, _ in self.started.values())
                    == sorted(o["metadata"]["name"] for o in line.objects if o["kind"] in ("Deployment", "StatefulSet")),
                "cluster-the-tool-found-the-pins-that-forseti-found": e25.load(pins) == e25.load(self.work / "pins-bridge.json"),
                "cluster-the-release-came-in-parts": len(list(line.folder.glob("release*/registry.tgz.*"))) > 1})
        code = self.stop_service(name)
        if code != 143:  # the JVM's exit code after a SIGTERM; the bridge ends with 1 when it could not write everything
            raise RuntimeError(f"{name} ended with {code}")
        self.cases[f"cluster-{name}-wrote-what-it-had-and-stopped"] = True

    def keep_line(self):
        self.cases.update(self.audited())
        super().keep_line()
