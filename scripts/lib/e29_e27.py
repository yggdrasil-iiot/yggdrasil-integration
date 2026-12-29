"""E27 in the cluster of E29."""

import json
import socket
import subprocess
import threading

import cluster
import e27


class E27(cluster.Services, e27.E27):
    """E27's line 1: Heimdall, and Hermod with its worker and its control plane, in the cluster, from the folder that
    scripts/site_deployment.py makes of deploy/line1/site.json. The relay that keeps an answer back is a tool of the gate and
    stays on this host."""

    manifests = {"heimdall": ("line1", "heimdall"), "api": ("line1", "hermod-api"), **{f"worker-{n}": ("line1", "hermod-worker") for n in (1, 2)}}
    settings = {"heimdall": cluster.Services.sealed, "api": {"SERVER_PORT": None}}
    secret = ("HERMOD_DB_USER", "HERMOD_DB_PASS")
    hermod_as = {}  # what the site file says of Hermod besides
    cases = {}

    def addresses(self, name):
        relay = f"tcp://{{}}:{self.a.relay_port}"
        return {"PLANT_URL": (self.opcua,) * 2, "DB_URL": (self.database()["HERMOD_DB_URL"], "jdbc:postgresql://postgres:5432/hermod"),
                "TEMPORAL": ("127.0.0.1:7233", "temporal:7233"),
                "MQTT_URL": (relay.format("localhost"), relay.format(self.plant_host)) if name.startswith("worker") else (self.mqtt, "tcp://broker:1883")}

    def places(self):
        return {self.registry: "/site/registry", self.work / "ledger": "/data/ledger", self.work / "plugins": "/plugins", self.key(e27.WRITER): "/secret/command.key",
                **{self.hermod / app / "build/install" / app / "lib": f"/hermod/{app}" for app in ("app", "authoring-api")}}

    def overlay(self, name, line):
        """The line, and once more with the relay as the broker: the worker comes from there, and has to reach the relay."""
        worker = name.startswith("worker")
        out = self.work / ("site-worker" if worker else "site-line")
        if not out.exists():
            given = json.loads((cluster.ROOT / "deploy" / line / "site.json").read_text(encoding="utf-8"))
            theirs = {k: v for k, (_, v) in self.addresses(name).items()}
            given.update(registry=str(self.registry), addresses={"plant": theirs["PLANT_URL"], "commands": theirs["MQTT_URL"], "database": theirs["DB_URL"], "temporal": theirs["TEMPORAL"]})
            given["hermod"].update(self.hermod_as)
            if worker:
                self.let_out("hermod-worker", self.a.relay_port)
            else:
                self.ledger_key(e27.GROUP, e27.EDGE)
                files = self.work / "secrets"
                files.mkdir()
                for k in self.secret:
                    (files / k).write_text(self.database()[k], encoding="utf-8")
                self.keep_secret("hermod-database", *(files / k for k in self.secret))
                self.keep_secret("hermod-command-key", f"command.key={self.key(e27.WRITER)}")
            self.make(out, given)
        return cluster.Made(out, without=("NetworkPolicy",) if worker else ())

    def let_out(self, name, port):
        """This service to this port of the host, where a tool of the gate listens."""
        cluster.kubectl("apply", "-f", "-", text=json.dumps({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": f"test-{name}"}, "spec": {
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": name}}, "policyTypes": ["Egress"],
            "egress": [{"to": [{"ipBlock": {"cidr": f"{self.plant_host}/32"}}], "ports": [{"port": port}]}]}}))

    def database(self):
        return {**super().database(), "HERMOD_TEMPORAL_ADDRESS": "127.0.0.1:7233"}  # where it is without a cluster, too

    def publish_plugin(self):
        """With Hermod's command line in a pod, into the volume that the worker and the control plane read."""
        folder = self.work / "plugin-files"
        folder.mkdir()
        cluster.Overlay(self.work / "site-plugins", "hermod/plugins", files={"greet-plugin": [self.plugin]}, generatorOptions={"disableNameSuffixHash": True}).create()
        cluster.once("publish-plugin", "yggdrasil/hermod:locked", ["-cp", "/hermod/app/*", "yggdrasil.hermod.app.CliKt", "publish", "/greet-plugin/greet-plugin.jar"],
                     {**self.database(), "HERMOD_DB_URL": self.addresses("api")["DB_URL"][1], "HERMOD_PLUGIN_DIR": "/plugins"}, {"yggdrasil/database": "yes"},
                     {"/plugins": {"persistentVolumeClaim": {"claimName": "hermod-plugins"}}, "/greet-plugin": {"configMap": {"name": "greet-plugin"}}})

    def start(self, name, ready, *argv, **env):
        super().start(name, ready, *argv, **env)
        if name == "relay":
            forward(self.plant_host, self.a.relay_port)
        if name == "api":
            log = open(self.work / "api-door.log", "w", encoding="utf-8")
            self.processes["api-door"] = subprocess.Popen(cluster.command("port-forward", "deployment/hermod-api", f"{self.a.api_port}:18090"),
                                                          stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)

    def stop(self, name):
        self.kill_service(name)

    def record(self):
        self.cases.update({
            **self.audited(),
            "cluster-every-service-was-one-pod-that-never-restarted": all(cluster.ran(pod) for _, _, pod in self.started.values()),
            "cluster-the-folder-of-the-line-has-these-services-and-no-other": sorted(w for _, w, _ in self.started.values())
                == sorted(o["metadata"]["name"] for o in cluster.Made(self.work / "site-line").objects if o["kind"] in ("Deployment", "StatefulSet")),
            "cluster-the-control-plane-is-reached-through-the-cluster-alone": not cluster.reaches(self.started["api"][2]["status"]["podIP"], 18090, "yggdrasil/hermod:locked",
                                                                                                    **{"yggdrasil/plant": "yes"})})
        super().record()


def forward(host, port):
    """Pods reach the relay, which listens on 127.0.0.1 alone, at the address where they reach the machines."""
    def pump(source, target):
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        for s in (source, target):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def serve(server):
        while True:
            client, _ = server.accept()
            relay = socket.create_connection(("127.0.0.1", port))
            for pair in ((client, relay), (relay, client)):
                threading.Thread(target=pump, args=pair, daemon=True).start()

    threading.Thread(target=serve, args=(socket.create_server((host, port)),), daemon=True).start()
