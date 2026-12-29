"""E25 in the cluster of E29."""

import shutil

import cluster
import e25


class E25(cluster.Services, e25.E25):
    """E25's line 2: Heimdall, the bridges, the Muninns and the confirmer in the cluster."""

    manifests = {"heimdall": ("line2/heimdall", "heimdall"), "bridge": ("line2/bridge", "bridge-telemetry"), "bridge-joining": ("line2/bridge-joining", "bridge-joining"),
                 "confirm": ("confirm", "confirm"), **{f"muninn-{n}": (f"line2/{n}", f"muninn-{n}") for n in (
                     "line2-station1", "line2-station1-nutrunner1", "line2-station1-nutrunner2", "line2-station2", "line2-station3", "joining-management", "results")}}
    # A bridge stops on SIGTERM here, and one that lives for months has to find its broker again.
    dropped = {n: ("--stop-file", "--run-record") for n in ("bridge", "bridge-joining")}
    added = {n: ["--reconnect", "true"] for n in ("bridge", "bridge-joining")}
    settings = {"heimdall": {"HEALTH_PORT": "8080"}}
    cases = {}

    def addresses(self, name):
        return {"PLANT_URL": (self.opcua,) * 2, "MQTT_URL": (self.mqtt, "tcp://broker:1883"), "TELEMETRY_URL": (self.telemetry, "tcp://telemetry:1883"),
                "KAFKA": (self.servers, "kafka:9092")}

    def places(self):
        return {self.registry: "/site/registry", self.definitions: "/site/definitions", self.work / "ledger": "/data/ledger", self.work / "edge-pki": "/site/identity",
                self.work / "trust": "/site/trust", self.work / "results-store": "/data/store", self.work / "pins-bridge.json": "/release/pins.json",
                self.work / "joining-devices.json": "/release/joining-devices.json", self.routing: "/release/routing.json", self.intake: "/release/joining-intake.json"}

    def material(self, name, folder):
        release = [cluster.archive(d, folder / f"{n}.tgz") for n, d in (("registry", self.registry), ("definitions", self.definitions)) if d.exists()]
        for ours, theirs in self.places().items():
            if theirs.startswith("/release/") and ours.exists():
                release.append(shutil.copyfile(ours, folder / theirs.rpartition("/")[2]))
        if name != "heimdall":
            return {"files": {"release": release}}
        return {"files": {"release": release, "plant-certificates": sorted((self.work / "trust/trusted/certs").iterdir())},
                "secrets": {"heimdall-identity": sorted((self.work / "edge-pki").iterdir())}}

    def stop_bridge(self, name):
        if name == "bridge":  # nothing has been stopped yet
            whole = cluster.items(cluster.kubectl("create", "--dry-run=client", "-o", "json", "-k", cluster.ROOT / "deploy/line2").stdout)
            self.cases.update({
                "cluster-every-service-was-one-pod-that-never-restarted": all(cluster.ran(pod) for _, _, pod in self.started.values()),
                "cluster-the-manifest-of-the-line-has-these-services-and-no-other": sorted(w for _, w, _ in self.started.values())
                    == sorted(o["metadata"]["name"] for o in whole if o["kind"] in ("Deployment", "StatefulSet"))})
        code = self.stop_service(name)
        if code != 143:  # the JVM's exit code after a SIGTERM; the bridge ends with 1 when it could not write everything
            raise RuntimeError(f"{name} ended with {code}")
        self.cases[f"cluster-{name}-wrote-what-it-had-and-stopped"] = True

    def keep_line(self):
        self.copy_ledger()
        super().keep_line()
