"""The services of a gate as pods. What the gate would start as a process on this host is applied from deploy/ instead.

A gate says how it starts each service. A manifest says it too, for a site that has no gate. `Cluster.start` compares the two
word by word before it applies anything, so that what a gate shows of a service is true of the manifest.
"""

import json
import os
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).parents[2]
STATE = ROOT / "work/cluster"
NAMESPACE = "yggdrasil"


def plant():
    """The address of this host as a pod sees it. The machines listen there."""
    return (STATE / "plant").read_text(encoding="utf-8").strip()


def kubectl(*argv, text=None, ok=True):
    done = subprocess.run(["kubectl", "-n", NAMESPACE, *map(str, argv)], input=text, capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "KUBECONFIG": str(STATE / "kubeconfig")})
    if ok and done.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(map(str, argv))}: {done.stderr[-2000:]}")
    return done


def items(text):
    """The objects of `kubectl -o json`, one or a list of them."""
    got = json.loads(text)
    return got["items"] if got["kind"] == "List" else [got]


class Overlay:
    """What a site adds to the manifests: a folder with a kustomization of its own."""

    def __init__(self, folder, *resources, config=None, **more):
        folder.mkdir(parents=True)
        self.folder = folder
        content = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "namespace": NAMESPACE,
                   "resources": [os.path.relpath(ROOT / "deploy" / r, folder).replace(os.sep, "/") for r in resources],
                   "configMapGenerator": [{"name": "site", "literals": [f"{k}={v}" for k, v in (config or {}).items()]}], **more}
        (folder / "kustomization.yaml").write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8", newline="\n")  # JSON is YAML
        self.objects = items(kubectl("apply", "-k", folder, "--dry-run=client", "-o", "json").stdout)

    def workload(self, name):
        found, = [o for o in self.objects if o["kind"] in ("Deployment", "StatefulSet") and o["metadata"]["name"] == name]
        return found

    def compare(self, name, args):
        """Refuses a manifest that starts the service in another way than the gate does."""
        container, = self.workload(name)["spec"]["template"]["spec"]["containers"]
        if container["args"] != args:
            raise RuntimeError(f"{name}: the gate starts it with\n  {args}\nand the manifest with\n  {container['args']}")

    def apply(self, name):
        """Starts this workload, and what else the overlay has of the same name, and waits until it is ready."""
        kubectl("apply", "-k", self.folder)
        kubectl("rollout", "status", f"{self.workload(name)['kind'].lower()}/{name}", "--timeout=180s")
        return self.pod(name)

    def label(self, name):
        return ",".join(f"{k}={v}" for k, v in self.workload(name)["spec"]["selector"]["matchLabels"].items())

    def pod(self, name):
        found = [p for p in items(kubectl("get", "pods", "-l", self.label(name), "-o", "json").stdout) if "deletionTimestamp" not in p["metadata"]]
        if len(found) != 1:
            raise RuntimeError(f"{name}: {len(found)} pods")
        return found[0]


def follow(pod, log):
    """The pod's log as a file. This ends when the pod does, as the process would have."""
    return subprocess.Popen(["kubectl", "-n", NAMESPACE, "logs", "-f", pod["metadata"]["name"]], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            env={**os.environ, "KUBECONFIG": str(STATE / "kubeconfig")})


def reaches(host, port, image, **labels):
    """Whether a pod with these labels, and nothing else that a policy asks for, opens a connection."""
    name = "probe-" + "-".join(labels.values() or ["none"])
    secure = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels}, "spec": {
        "restartPolicy": "Never", "automountServiceAccountToken": False, "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [{"name": "probe", "image": image, "securityContext": secure,
                        "command": ["bash", "-c", f"sleep 2; timeout 5 bash -c '</dev/tcp/{host}/{port}' && echo reached || echo refused"]}]}}
    kubectl("apply", "-f", "-", text=json.dumps(pod))
    kubectl("wait", "--for=jsonpath={.status.phase}=Succeeded", f"pod/{name}", "--timeout=60s")
    told = kubectl("logs", name).stdout.strip()
    kubectl("delete", "pod", name, "--wait=false")
    if told not in ("reached", "refused"):
        raise RuntimeError(f"{name}: {told}")
    return told == "reached"


def ran(pod):
    """The pod as it is now: still the one that was started, never restarted, and the image that was built here."""
    now = json.loads(kubectl("get", "pod", pod["metadata"]["name"], "-o", "json").stdout)
    status, = now["status"]["containerStatuses"]
    return now["metadata"]["uid"] == pod["metadata"]["uid"] and status["restartCount"] == 0 and status["ready"] and status["image"].endswith(":locked")
