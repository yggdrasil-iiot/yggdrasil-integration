"""The services of a gate as pods. What the gate would start as a process on this host is applied from deploy/ instead.

A gate says how it starts each service. A manifest says it too, for a site that has no gate. `Cluster.start` compares the two
word by word before it applies anything, so that what a gate shows of a service is true of the manifest.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import threading
import time

ROOT = pathlib.Path(__file__).parents[2]
STATE = ROOT / "work/cluster"
NAMESPACE = "yggdrasil"


def plant():
    """The address of this host as a pod sees it. The machines listen there."""
    return (STATE / "plant").read_text(encoding="utf-8").strip()


def command(*argv):
    return ["kubectl", "--kubeconfig", str(STATE / "kubeconfig"), "-n", NAMESPACE, *map(str, argv)]


def kubectl(*argv, text=None, ok=True):
    done = subprocess.run(command(*argv), input=text, capture_output=True, text=True, encoding="utf-8")
    if ok and done.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(map(str, argv))}: {done.stderr[-2000:]}")
    return done


def relative(manifests, folder):
    """A folder of deploy/ as a kustomization in `folder` names it."""
    return os.path.relpath(ROOT / "deploy" / manifests, folder).replace(os.sep, "/")


def items(text):
    """The objects of `kubectl -o json`: a list, or one after the other, as `create` prints them."""
    objects, rest = [], text.strip()
    while rest:
        got, end = json.JSONDecoder().raw_decode(rest)
        objects += got["items"] if got["kind"] == "List" else [got]
        rest = rest[end:].lstrip()
    return objects


class Overlay:
    """What a site adds to the manifests: a folder with a kustomization of its own."""

    def __init__(self, folder, *resources, config=None, files=None, **more):
        """config: the addresses. files: the name of a ConfigMap, and the files that go into it."""
        folder.mkdir(parents=True)

        def generated(sets):
            for name, paths in (sets or {}).items():
                (folder / name).mkdir()
                for path in paths:
                    (folder / name / path.name).write_bytes(path.read_bytes())
            return [{"name": name, "files": [f"{name}/{p.name}" for p in paths]} for name, paths in (sets or {}).items()]

        self.folder = folder
        content = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "namespace": NAMESPACE,
                   "resources": [relative(r, folder) for r in resources],
                   "configMapGenerator": [{"name": "site", "literals": [f"{k}={v}" for k, v in (config or {}).items()]}, *generated(files)], **more}
        (folder / "kustomization.yaml").write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8", newline="\n")  # JSON is YAML
        self.objects = items(kubectl("apply", "-k", folder, "--dry-run=client", "-o", "json").stdout)

    def workload(self, name):
        found, = [o for o in self.objects if o["kind"] in ("Deployment", "StatefulSet") and o["metadata"]["name"] == name]
        return found

    def compare(self, name, args, env=None):
        """Refuses a manifest that starts the service in another way than the gate does."""
        container, = self.workload(name)["spec"]["template"]["spec"]["containers"]
        says = container.get("args", []), {e["name"]: e["value"] for e in container.get("env", [])}
        if says != (args, env or {}):
            raise RuntimeError(f"{name}: the gate starts it with\n  {args}\n  {env or {}}\nand the manifest with\n  {says[0]}\n  {says[1]}")

    def create(self):
        """What has nothing to wait for."""
        kubectl("apply", "-k", self.folder)

    def apply(self, name):
        """Starts this workload, and what else the overlay has of the same name, and waits until it is ready."""
        kubectl("apply", "-k", self.folder)
        kubectl("rollout", "status", f"{self.workload(name)['kind'].lower()}/{name}", "--timeout=180s")
        return self.pod(name)

    def label(self, name):
        return ",".join(f"{k}={v}" for k, v in self.workload(name)["spec"]["selector"]["matchLabels"].items())

    def pods(self, name):
        return [p for p in items(kubectl("get", "pods", "-l", self.label(name), "-o", "json").stdout) if "deletionTimestamp" not in p["metadata"]]

    def pod(self, name):
        """The pod of this workload; the first one of a workload that is to have several."""
        found = self.pods(name)
        if len(found) != self.workload(name)["spec"].get("replicas", 1):
            raise RuntimeError(f"{name}: {len(found)} pods")
        return found[0]

    def stop(self, name, pod):
        """Scales the workload to none, as somebody who takes it down does; returns the exit code of the service."""
        ended = '{.status.containerStatuses[0].state.terminated.exitCode}{"\\n"}'
        watch = subprocess.Popen(command("get", "pod", pod["metadata"]["name"], "-w", "-o", f"jsonpath={ended}"), stdout=subprocess.PIPE, text=True)
        limit = threading.Timer(180, watch.kill)
        limit.start()
        try:
            watch.stdout.readline()  # the pod as it is now: the watch is on
            kubectl("scale", f"{self.workload(name)['kind'].lower()}/{name}", "--replicas=0")
            return next((int(x) for x in watch.stdout if x.strip()), None)
        finally:
            limit.cancel()
            watch.kill()


class Made(Overlay):
    """The folder that scripts/site_deployment.py made for a whole line. A gate starts the services one after the other, so each is applied alone."""

    def __init__(self, folder, without=()):
        """without: the kinds of objects that are left out."""
        self.folder, self.without = folder, without
        self.objects = items(kubectl("create", "-k", folder, "--dry-run=client", "-o", "json").stdout)

    def put(self, name):
        started = self.workload(name)
        others = [o for o in self.objects if o["kind"] not in ("Deployment", "StatefulSet", *self.without)]
        # By the server: the note that a client leaves on what it applies has no room for a release.
        kubectl("apply", "--server-side", "--force-conflicts", "-f", "-", text=json.dumps({"apiVersion": "v1", "kind": "List", "items": [*others, started]}))

    def apply(self, name):
        self.put(name)
        kubectl("rollout", "status", f"{self.workload(name)['kind'].lower()}/{name}", "--timeout=180s")
        return self.pod(name)

    def seal(self):
        """What README.md tells a person to do about Heimdall's ledger while Heimdall is scaled to none."""
        kubectl("delete", "job", "heimdall-seal", "--ignore-not-found")
        kubectl("apply", "--server-side", "-k", self.folder / "seal")
        done = kubectl("wait", "--for=condition=complete", "job/heimdall-seal", "--timeout=150s", ok=False)
        told = kubectl("logs", "job/heimdall-seal", ok=False).stdout
        if done.returncode != 0:
            raise RuntimeError(f"the ledger was not sealed: {done.stderr}{told[-2000:]}")
        return told


def follow(pod, log):
    """The pod's log as a file. This ends when the pod does, as the process would have."""
    return subprocess.Popen(command("logs", "-f", pod["metadata"]["name"], "-c", pod["spec"]["containers"][0]["name"]), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)


def once(name, image, args, env=None, labels=None, mounts=None, command=None):
    """Runs a pod to its end and returns what it said."""
    volumes = [(f"v{n}", path, volume) for n, (path, volume) in enumerate((mounts or {}).items())]
    container = {"name": "once", "image": image, "args": args, "env": [{"name": k, "value": v} for k, v in (env or {}).items()],
                 "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}, "volumeMounts": [{"name": n, "mountPath": path} for n, path, _ in volumes]}
    if command:
        container["command"] = command
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels or {}}, "spec": {
        "restartPolicy": "Never", "automountServiceAccountToken": False, "containers": [container], "volumes": [{"name": n, **volume} for n, _, volume in volumes],
        "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "fsGroup": 10001, "seccompProfile": {"type": "RuntimeDefault"}}}}
    kubectl("apply", "-f", "-", text=json.dumps(pod))
    done = kubectl("wait", "--for=jsonpath={.status.phase}=Succeeded", f"pod/{name}", "--timeout=90s", ok=False)
    told = kubectl("logs", name, ok=False).stdout.strip()
    if done.returncode != 0:
        raise RuntimeError(f"{name}: {done.stderr}{told[-2000:]}")
    kubectl("delete", "pod", name, "--wait=false")
    return told


def reaches(host, port, image, **labels):
    """Whether a pod with these labels, and nothing else that a policy asks for, opens a connection."""
    name = "probe-" + "-".join(labels.values() or ["none"])
    told = once(name, image, [f"sleep 2; timeout 5 bash -c '</dev/tcp/{host}/{port}' && echo reached || echo refused"], labels=labels, command=["bash", "-c"])
    if told not in ("reached", "refused"):
        raise RuntimeError(f"{name}: {told}")
    return told == "reached"


def ran(pod):
    """The pod as it is now: still the one that was started, never restarted, and the image that was built here."""
    now = json.loads(kubectl("get", "pod", pod["metadata"]["name"], "-o", "json").stdout)
    status, = now["status"]["containerStatuses"]
    return now["metadata"]["uid"] == pod["metadata"]["uid"] and status["restartCount"] == 0 and status["ready"] and status["image"].endswith(":locked")


def lose(volume):
    """A volume is gone. The next pod gets a new, empty one."""
    kubectl("delete", "job", "heimdall-seal", "--ignore-not-found")  # its pod had the volume
    kubectl("delete", "pvc", volume, "--timeout=60s")


class Services:
    """For a gate's stack: the services in `manifests` run in the cluster, the machines, the people and Sindri on this host.

    The brokers and Kafka run in the cluster too, from the images that stack-lock.json names. A site has its own.
    """

    plant_host = plant()
    tool = ROOT / "scripts/site_deployment.py"  # what makes the folder of a site
    manifests = {}  # what the gate calls a service: (its line in deploy/, the name of the workload)
    dropped = {}    # what the gate calls a service: the options, each with a value, that only a process on this host needs
    added = {}      # what the gate calls a service: the arguments a service in a cluster has besides
    settings = {}   # likewise, the environment that is different; None for a variable that is not set
    # The other gates run Heimdall without the head of its ledger. In a cluster the volume can be lost, and then it has to know.
    sealed = {"HEALTH_PORT": "8080", "REQUIRE_COMMAND_LEDGER_HEAD": "on", "HEIMDALL_LEDGER_KEY_DIR": "/ledger-key"}
    secret = ()     # the variables that come from a Secret. Their values are not compared: the Secret is made from them
    cases = {}

    def __init__(self, a):
        super().__init__(a)
        self.started, self.lock, self.copied = {}, threading.Lock(), float("-inf")

    # -- to be said by the gate: what is where ---------------------------------------------------------

    def addresses(self, name):
        """The names in ConfigMap "site" of a service: what this host calls the address, and what a pod calls it."""
        raise NotImplementedError

    def places(self):
        """A path of this host: the path in a pod."""
        raise NotImplementedError

    def overlay(self, name, line):
        """The folder with this service, made for this run from deploy/<line>/site.json."""
        raise NotImplementedError

    # -- the services ----------------------------------------------------------------------------------

    def placed(self, service, text):
        """An argument of the gate as a pod has to have it."""
        for name, (ours, _) in self.addresses(service).items():
            if text == ours:
                return f"$({name})"
        for ours, theirs in self.places().items():
            if text == str(ours) or text.startswith((str(ours) + os.sep, f"{ours}/")):
                return theirs + text[len(str(ours)):].replace(os.sep, "/")
        return text

    def start(self, name, ready, *argv, **env):
        if name not in self.manifests:
            return super().start(name, ready, *argv, **env)
        given, args = [str(x) for x in (argv[argv.index("-jar") + 2:] if "-jar" in argv else argv[1:])], []  # an image without a main class is told which
        while given:
            if given[0] in self.dropped.get(name, ()):
                del given[:2]
            else:
                args.append(self.placed(name, given.pop(0)))
        env = {k: v for k, v in {**{k: self.placed(name, v) for k, v in env.items()}, **self.settings.get(name, {})}.items()
               if v not in (None, f"$({k})") and k not in self.secret}
        line, workload = self.manifests[name]
        overlay = self.overlay(name, line)
        overlay.compare(workload, args + self.added.get(name, []), env)
        if name == "heimdall":  # as README.md has it: applied, scaled to none, sealed, and started
            overlay.put(workload)
            kubectl("wait", "--for=create", "pvc/data-heimdall-0", "--timeout=60s")
            kubectl("scale", "statefulset/heimdall", "--replicas=0")
            overlay.seal()
        pod = overlay.apply(workload)
        self.started[name] = overlay, workload, pod
        self.processes[name] = follow(pod, open(self.work / f"{name}.log", "w", encoding="utf-8"))
        self.wait(lambda: ready in (self.work / f"{name}.log").read_text(encoding="utf-8", errors="replace"), f"{name} is not ready", 90)

    def make(self, out, given, part=None):
        """Runs scripts/site_deployment.py. part: the size at which it cuts the release."""
        site = out.with_name(f"{out.name}.json")
        site.write_text(json.dumps(given, indent=2) + "\n", encoding="utf-8", newline="\n")
        done = subprocess.run([sys.executable, str(self.tool), str(site), str(out)], capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, **({"SITE_PART_BYTES": part} if part else {})})
        out.with_name(f"{out.name}.log").write_text(done.stdout + done.stderr, encoding="utf-8")
        if done.returncode != 0:
            raise RuntimeError(f"site_deployment.py: {done.stdout[-3000:]}{done.stderr[-2000:]}")

    def keep_secret(self, name, *files):
        """What the tool leaves to a person."""
        kubectl("create", "secret", "generic", name, *(f"--from-file={p}" for p in files))

    def ledger_key(self, group, edge):
        """The key that Heimdall signs the head of its ledger with: made outside the cluster, its public half goes into the registry."""
        key = self.work / "ledger-key"
        line = self.run("java", "-cp", self.jar["heimdall"], "yggdrasil.bifrost.heimdall.EdgeLedger", "seal", key, self.work / "ledger-of-nobody", group, edge).stdout
        (self.registry / "identity/edge-keys.jsonl").write_text(line, encoding="utf-8", newline="\n")
        self.keep_secret("heimdall-ledger-key", *sorted(key.iterdir()))

    def audited(self):
        """What `gates command-log audit` says of the ledger as it is now, and of a copy without its last entry."""
        self.copy_ledger()
        edge, = (p.parent for p in (self.work / "ledger").rglob("ledger.head"))
        cut = self.work / "ledger-cut"
        shutil.rmtree(cut, ignore_errors=True)
        shutil.copytree(edge, cut)
        last = max(cut.glob("*.jsonl"))
        last.write_bytes(b"".join(last.read_bytes().splitlines(keepends=True)[:-1]))
        whole, short = (self.run("java", "-jar", self.jar["gates"], "command-log", "audit", d, "--keys", self.registry, ok=(0, 1)) for d in (edge, cut))
        return {"cluster-the-ledger-is-whole-and-its-head-is-signed": whole.returncode == 0,
                "control-the-ledger-without-its-last-entry-is-not": short.returncode == 1 and "command.ledger.behind-head" in short.stdout}

    def kill_service(self, name):
        """The end of a process that gets no time to do anything."""
        overlay, workload, pod = self.started.pop(name)
        kubectl("scale", f"{overlay.workload(workload)['kind'].lower()}/{workload}", "--replicas=0")
        kubectl("delete", "pod", pod["metadata"]["name"], "--grace-period=0", "--force", "--ignore-not-found")
        self.processes.pop(name).wait(timeout=60)

    def restart_service(self, name, meanwhile=None):
        """Kills the pod and leaves it to the cluster to start another one. `meanwhile` is told the name of the volume, and there is no pod until it is done."""
        overlay, workload, pod = self.started[name]
        reader, target = self.processes.pop(name), f"{overlay.workload(workload)['kind'].lower()}/{workload}"
        if meanwhile:
            kubectl("scale", target, "--replicas=0")
        kubectl("delete", "pod", pod["metadata"]["name"], "--grace-period=0", "--force", "--ignore-not-found")
        reader.wait(timeout=60)
        if meanwhile:
            meanwhile(f"data-{pod['metadata']['name']}")
            kubectl("scale", target, "--replicas=1")

        def another():
            found = kubectl("get", "pods", "-l", overlay.label(workload), "-o", "json").stdout
            return next((p for p in items(found) if p["metadata"]["uid"] != pod["metadata"]["uid"] and p["status"].get("phase") == "Running"), None)
        self.wait(another, f"there is no other pod of {name}", 60)
        self.started[name] = overlay, workload, another()

    def follow_service(self, name, ready):
        """The log of the pod that is there now, once it says that it is ready. Returns the path of it."""
        overlay, workload, pod = self.started[name]
        self.wait(lambda: ready in kubectl("logs", pod["metadata"]["name"], "-c", pod["spec"]["containers"][0]["name"], ok=False).stdout, f"{name} is not ready again", 90)
        log = self.work / f"{name}-{pod['metadata']['uid'][:4]}.log"
        self.processes[name] = follow(pod, open(log, "w", encoding="utf-8"))
        return log

    def stop_service(self, name):
        """The exit code after SIGTERM."""
        overlay, workload, pod = self.started.pop(name)
        code = overlay.stop(workload, pod)
        self.processes.pop(name).wait(timeout=60)
        return code

    # -- the brokers and Kafka -------------------------------------------------------------------------

    def container_up(self, role, image, *ports, **settings):
        """The same container as a pod, at the same ports of this host: deploy/test/kind.yaml leads them to a port of the node."""
        reference = json.loads((ROOT / "stack-lock.json").read_text(encoding="utf-8"))["images"][image]
        serves, inside, user = {"hivemq-ce": ("mqtt", 1883, 10000), "kafka": ("kafka", 9092, 1000), "postgres": ("database", 5432, 999),
                                "temporal-auto-setup": ("temporal", 7233, 1000)}[image]
        if image == "kafka":  # one listener for the pods and one for this host, each with the name it is reached by
            settings["KAFKA_LISTENERS"] += f",INSIDE://:{inside}"
            settings["KAFKA_ADVERTISED_LISTENERS"] += f",INSIDE://{role}:{inside}"
            settings["KAFKA_LISTENER_SECURITY_PROTOCOL_MAP"] += ",INSIDE:PLAINTEXT"
        labels = {"yggdrasil/serves": serves, "test": role, **({"yggdrasil/database": "yes"} if serves == "temporal" else {})}
        container = {"name": role, "image": reference, "env": [{"name": k, "value": str(v)} for k, v in settings.items()],
                     "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}
        spec = {"automountServiceAccountToken": False, "enableServiceLinks": False, "containers": [container],
                "securityContext": {"runAsNonRoot": True, "runAsUser": user, "seccompProfile": {"type": "RuntimeDefault"}}}
        doors = [{"name": f"host-{ours}", "port": 30000 + ours % 1000, "targetPort": theirs, "nodePort": 30000 + ours % 1000} for ours, theirs in ports]
        objects = [
            {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": role}, "spec": {"selector": {"matchLabels": {"test": role}},
             "template": {"metadata": {"labels": labels}, "spec": spec}}},
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": role}, "spec": {"type": "NodePort", "selector": {"test": role},
             "ports": [{"name": "inside", "port": inside, "targetPort": inside}, *doors]}},
            {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": f"test-{role}"}, "spec": {"podSelector": {"matchLabels": {"test": role}},
             "policyTypes": ["Ingress"], "ingress": [{"ports": [{"port": p} for p in sorted({inside, *(theirs for _, theirs in ports)})]}]}}]
        kubectl("apply", "-f", "-", text=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects}))
        return role

    def container_log(self, name):
        return kubectl("logs", f"deployment/{name}", ok=False).stdout  # nothing until the image is there

    def container_exec(self, name, *argv, stdin=False):
        return command("exec", *(("-i",) if stdin else ()), f"deployment/{name}", "--", *argv)

    def container_address(self, name):
        return name

    def container_down(self, name):
        """The cluster goes as a whole."""

    # -- what the gate reads of a service --------------------------------------------------------------

    def events(self, command_id):
        self.copy_ledger(0.3)
        return super().events(command_id)

    def ledger(self):
        self.copy_ledger(2)  # the live folder asks five times a second, and every copy starts a process in the pod
        return super().ledger()

    def copy_ledger(self, age=0):
        """Heimdall's ledger is on its volume. This host gets a copy of it, whole lines only, unless its last one is younger than `age` seconds."""
        with self.lock:
            if "heimdall" in self.started and time.monotonic() - self.copied >= age:
                pod = self.started["heimdall"][2]["metadata"]["name"]
                told = subprocess.run(command("exec", pod, "-c", "heimdall", "--", "sh", "-c", "cd /data && if [ -d ledger ]; then tar -cf - ledger; fi"), capture_output=True)
                if told.stdout and told.returncode in (0, 1):  # 1: a file grew while it was read
                    self.unpack(told.stdout)
                self.copied = time.monotonic()

    def unpack(self, content):
        path = self.work / "ledger.tar"
        path.write_bytes(content)
        with tarfile.open(path) as t:
            for member in (m for m in t if m.isfile()):
                data, target = t.extractfile(member).read(), self.work / member.name
                if target.suffix == ".jsonl":
                    data = data[: data.rfind(b"\n") + 1]
                if not target.exists() or target.read_bytes() != data:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    new = target.with_name(target.name + ".new")
                    new.write_bytes(data)
                    new.replace(target)

    def down(self):
        told = [kubectl(*argv, ok=False).stdout for argv in (("get", "pods,pvc,svc", "-o", "wide"), ("get", "events", "--sort-by=.lastTimestamp"), ("describe", "pods"))]
        (self.work / "cluster.log").write_text("\n".join(told), encoding="utf-8")
        super().down()
