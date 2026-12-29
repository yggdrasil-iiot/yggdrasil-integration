"""E29: another gate's story and checks, with its services in a cluster.

    python scripts/lib/e29.py e23|e25 <arguments of scripts/lib/e23.py or e25.py>

scripts/cluster.sh makes the cluster. The other gate runs as it is; only the class that starts its services is replaced.
Its report gets the checks of the cluster as well.
"""

import json
import pathlib
import shutil
import sys

import cluster
import e23
import e25


class Twin(e23.Pair):
    """E23's store on this host, and the twin that reads it in the cluster."""

    plant = cluster.plant()
    cases = {}

    def start(self, name, *argv):
        if name != "twin":
            return super().start(name, *argv)
        pair, address = self.work.name, f"opc.tcp://{self.plant}:{self.opcua}/pbs"
        self.name = f"twin-{pair}"
        same = {f"--server.port={self.http}": "--server.port=8080", f"--pbs.drift.opcua.endpoint={address}": "--pbs.drift.opcua.endpoint=$(PLANT_URL)"}
        # Two twins run at once here, each with its own store, and this host asks them. Neither is so at a site.
        self.overlay = cluster.Overlay(self.work / "site", "twin", config={"PLANT_URL": address}, nameSuffix=f"-{pair}",
                                       labels=[{"pairs": {"pair": pair}, "includeSelectors": True}],
                                       patches=[{"target": {"kind": "Service"}, "patch": json.dumps([{"op": "add", "path": "/spec/type", "value": "NodePort"},
                                                                                                    {"op": "add", "path": "/spec/ports/0/nodePort", "value": self.http - 18000}])}])
        self.overlay.compare(self.name, [same.get(str(x), str(x)) for x in argv[argv.index("-jar") + 2:]])
        self.pod = self.overlay.apply(self.name)
        self.processes[name] = cluster.follow(self.pod, open(self.work / "twin.log", "w", encoding="utf-8"))

    def stop(self, *names):
        if not names and "twin" in self.processes:
            pair, image = self.work.name, "yggdrasil/twin:locked"
            self.cases[f"cluster-the-{pair}-twin-was-one-pod-that-never-restarted"] = cluster.ran(self.pod)
            if "store" in self.processes:
                self.cases["cluster-a-pod-without-the-label-does-not-reach-the-plant"] = not cluster.reaches(self.plant, self.opcua, image)
                self.cases["control-a-pod-with-the-label-reaches-it"] = cluster.reaches(self.plant, self.opcua, image, **{"yggdrasil/plant": "yes"})
        super().stop(*names)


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

    def addresses(self):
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
        self.ledger()
        super().keep_line()


def main():
    item, sys.argv = sys.argv[1], sys.argv[1:]
    gate, name, services = {"e23": (e23, "Pair", Twin), "e25": (e25, "E25", E25)}[item]
    setattr(gate, name, services)
    code = gate.main()
    path = pathlib.Path(sys.argv[sys.argv.index("--out") + 1]) / "report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    report["cases"].update(services.cases)
    outcome = code == 0 and bool(services.cases) and all(v is True for v in services.cases.values())
    report.update(id=f"E29 {report['id']}", outcome="PASS" if outcome else "FAIL")
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"id": report["id"], "outcome": report["outcome"], "cluster": services.cases}, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
