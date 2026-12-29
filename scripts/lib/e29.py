"""E29: another gate's story and checks, with its services in a cluster.

    python scripts/lib/e29.py e23 <arguments of scripts/lib/e23.py>

scripts/cluster.sh makes the cluster. The other gate runs as it is; only the class that starts its services is replaced.
Its report gets the checks of the cluster as well.
"""

import json
import pathlib
import sys

import cluster
import e23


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


def main():
    item, sys.argv = sys.argv[1], sys.argv[1:]
    gate, name, services = {"e23": (e23, "Pair", Twin)}[item]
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
