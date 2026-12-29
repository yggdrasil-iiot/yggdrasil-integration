"""E23 in the cluster of E29: the twin runs there, and the store that it reads on this host."""

import json

import cluster
import e23


class Pair(e23.Pair):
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
