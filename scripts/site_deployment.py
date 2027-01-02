#!/usr/bin/env python3
"""The Kubernetes deployment of one line, made from its published release and one file about the site.

    python scripts/site_deployment.py <site.json> <out>          # exit 0 written, 1 refused, 2 usage

The release says which equipment there is, where it is read, which tools take commands and which certificate their server has.
The site file says what no release knows: the addresses, the images, and how each kind of equipment is read. Its paths start at
its own folder.

  registry, definitions   the folder that Bifrost published the release into, and the one with the definitions for Muninn
  addresses               plant, commands, telemetry, kafka, database (jdbc:postgresql://...), temporal. With telemetry and joiningProcess,
                          commands and telemetry are two brokers: each bridge writes down everything its broker has
  network                 plant, mqtt, kafka, database, temporal: the CIDRs (or NetworkPolicy peers) of an address that is a DNS
                          name with a dot
  images                  heimdall, muninn, bridge, confirm, hermod: the reference in the site's own registry
  commandGate             stream; certificates: the SHA-1 thumbprints a person compared with what the server shows on site.
                          Or, for commands that no mapping release describes: group, edge; anyServer: true, because then nothing
                          says which certificate the server has and Heimdall writes to whatever answers at the address.
                          With both: policy: a policy.json in place of the one in the registry; settings: further environment of
                          Heimdall; acceptLoss: why entries of the ledger are gone for good, for the next time it is sealed
  telemetry               stream, group, periodMs; definitions: "<semantic definition>@<version>" to "<definition>@<version>";
                          routing: the bridge's routing file; storeMaxBytes, storeMaxAge
  joiningProcess          definition, periodMs, name: one reader for each tool that takes a joining process.
                          "{equipment}" in the name stands for the tool; storeMaxBytes, storeMaxAge
  joiningResults          definition, equipment, mapping, name, periodMs, storeMaxBytes, storeMaxAge
  hermod                  recipe: "<recipe>@<version>" in the registry; principal: whose key it signs its commands with;
                          workers, controlPlanes: how many of each, 1 if it says nothing; events: true to publish the runs over
                          MQTT; settings: further environment of "worker" and "api"

Every Muninn keeps what it reads on its volume and sends it again until it is in Kafka. storeMaxAge (30m) and storeMaxBytes (8388608) say
how much it keeps: what is older or more is gone if it has not arrived by then. Each waits until its host is online, and a person says
so at the broker: hostsToAnnounce in the report has the names.

Everything that is wrong is reported at once, and then nothing is written. <out> is a folder of its own that a site can keep in
git: it has a copy of the manifests it builds on, and the same input gives the same bytes. An earlier <out> of this tool is
replaced, unless somebody has changed a file in it. Private keys are never read: the report names the Secrets to be made.
<out>/seal is not part of <out>: a person applies it to seal Heimdall's ledger, before Heimdall takes its first command.
Signatures are not checked here either; Heimdall and Muninn check them when they start.
"""

import gzip
import hashlib
import io
import ipaddress
import json
import os
import pathlib
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.parse

DEPLOY = pathlib.Path(__file__).resolve().parents[1] / "deploy"
MARK = "site-report.json"
JOINING_CALL = "opc-40450-1-select-joining-process"
LEDGER_KEY = "ledger-key.json", "ledger-key.pkcs8.b64"  # the files that EdgeLedger writes
ADDRESSES = {"plant": "PLANT_URL", "commands": "MQTT_URL", "telemetry": "TELEMETRY_URL", "kafka": "KAFKA", "database": "DB_URL", "temporal": "TEMPORAL"}
PART = int(os.environ.get("SITE_PART_BYTES", 700_000))  # of a ConfigMap. The API server takes 1 MiB, and counts base64. A gate makes it small
KEYS = {  # what a site file may say: True for what it has to
    "": {"registry": True, "definitions": False, "addresses": True, "network": False, "images": False, "commandGate": False, "telemetry": False,
         "joiningProcess": False, "joiningResults": False, "hermod": False},
    "addresses": dict.fromkeys(ADDRESSES, False),
    "network": {"plant": False, "mqtt": False, "kafka": False, "database": False, "temporal": False},
    "images": {"heimdall": False, "muninn": False, "bridge": False, "confirm": False, "hermod": False},
    "commandGate": {"stream": False, "certificates": False, "group": False, "edge": False, "anyServer": False, "policy": False, "settings": False, "acceptLoss": False},
    "telemetry": {"stream": True, "group": True, "periodMs": True, "definitions": True, "routing": False, "storeMaxBytes": False, "storeMaxAge": False},
    "joiningProcess": {"definition": True, "periodMs": True, "name": True, "storeMaxBytes": False, "storeMaxAge": False},
    "joiningResults": {"definition": True, "equipment": True, "mapping": True, "name": True, "periodMs": True, "storeMaxBytes": False, "storeMaxAge": False},
    "hermod": {"recipe": True, "principal": True, "workers": False, "controlPlanes": False, "events": False, "settings": False},
}
TEXTS = {"addresses": tuple(ADDRESSES), "images": tuple(KEYS["images"]), "commandGate": ("stream", "group", "edge", "policy", "acceptLoss"), "hermod": ("recipe", "principal")}

# What Muninn keeps of its samples: if the site file does not say it, and at most, by the size of its volume. It writes before it deletes,
# and deletes an eighth at a time, so half of a volume is the most.
KEPT_AGE, KEPT_BYTES, KEPT_AT_LEAST = "30m", 8_388_608, 65_536
VOLUMES = {"64Mi": 33_554_432, "1Gi": 536_870_912}
UNITS = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}
LOOKBACK = 3_600_000  # a confirmer reads at least this much of Kafka again when it starts, and never less than a Muninn keeps


def sha(content, algorithm="sha256"):
    return hashlib.new(algorithm, content).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def yaml(value, depth=0):
    """Block style for what has a structure, JSON for the rest. JSON strings are YAML strings."""
    pad = "  " * depth
    if isinstance(value, dict) and value:
        return "".join(f"{pad}{k}:" + (f"\n{yaml(v, depth + 1)}" if nested(v) else f" {json.dumps(v)}\n") for k, v in value.items())
    return "".join(f"{pad}- {yaml(v, depth + 1).lstrip()}" if nested(v) else f"{pad}- {json.dumps(v)}\n" for v in value)


def nested(value):
    return isinstance(value, (dict, list)) and bool(value)


def archive(files):
    """A .tgz of {name: bytes} that has the same bytes whenever the content is the same."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as t:
        for name, content in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(content), 0o644
            t.addfile(entry, io.BytesIO(content))
    return gzip.compress(raw.getvalue(), mtime=0)


def environment(base):
    """The variables that a manifest or a component of it sets, and those with an address."""
    text = "".join(p.read_text(encoding="utf-8") for p in (DEPLOY / base).rglob("*.yaml"))
    return {*re.findall(r"\{name: ([A-Z][A-Z0-9_]*), value:", text), *ADDRESSES.values()}


def tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class Release:
    """The current release of a stream, and only what this tool needs of it."""

    def __init__(self, registry, stream):
        mappings = registry / "mappings"
        head = read(mappings / "heads" / f"{stream}.json")
        folder = mappings / "releases" / head["id"] / head["version"]
        if sha((folder / "release.json").read_bytes()) != head["sha256"]:
            raise ValueError("release.json is not the one that the head names")
        self.name, self.payload, self.files = f"{head['id']} {head['version']}", folder / "payload", {}
        for f in read(self.payload / "proposal.json")["files"]:
            content = (self.payload / f["path"]).read_bytes()
            if sha(content) != f["sha256"]:
                raise ValueError(f"{f['path']} is not the file that the proposal names")
            self.files.setdefault(f["kind"], []).append(json.loads(content))
        plants = self.files.get("equipment-hierarchy", [])
        if len(plants) != 1:
            raise ValueError(f"it has {len(plants)} equipment hierarchies, not one")
        self.parent = {n["equipmentInstanceId"]: n["parentEquipmentInstanceId"] for n in plants[0]["nodes"]}

    def of(self, kind, field="id"):
        return {d[field]: d for d in self.files.get(kind, [])}

    def path(self, equipment):
        """site:line:station:tool, which is what Muninn calls the device."""
        return (self.path(self.parent[equipment]) + ":" if self.parent[equipment] else "") + equipment

    def commands(self):
        """The bindings that select a joining process, by tool."""
        return {b["equipmentRef"]["equipmentInstanceId"]: b for b in self.files.get("command-binding", []) if b["method"]["callForm"] == JOINING_CALL}

    def readings(self):
        """For each equipment with mapped signals: (semantic definition, namespace, node)."""
        sources, targets, commands = self.of("source-definition"), self.of("target-instance"), self.commands()
        for mapped in self.files.get("mapping-set", []):
            equipment = mapped["equipmentInstanceId"]
            selects = commands[equipment]["method"]["objectNodeId"] if equipment in commands else None
            nodes = set()
            for m in mapped["mappings"]:
                if m["valueRef"]["kind"] != "source":
                    continue
                access = sources[m["valueRef"]["sourceRef"]["id"]]["access"]
                if access["kind"] != "opcua-node" or access["identifierType"] != "string" or "." not in access["identifier"]:
                    yield equipment, None, f"{m['mappingId']} is not read from an OPC UA node with a name"
                    break
                node = access["namespaceUri"], access["identifier"].rpartition(".")[0]
                if f"nsu={node[0]};s={node[1]}" != selects:  # that one has a reader of its own
                    nodes.add(node)
            else:
                ref = targets[mapped["targetInstanceRef"]["id"]]["semanticDefinitionRef"]
                if len(nodes) == 1:
                    yield equipment, f"{ref['id']}@{ref['version']}", nodes.pop()
                else:
                    yield equipment, None, f"its signals are at {len(nodes)} nodes, not one: {', '.join(sorted(n for _, n in nodes))}"


class Site:
    def __init__(self, path):
        self.home, self.problems, self.workloads, self.notes = path.resolve().parent, [], {}, {}
        self.given = read(path)
        self.release, self.definitions, self.streams, self.edge, self.certificates = {}, {}, {}, None, {}
        self.kept, self.hosts, self.keeping = {}, {}, {}  # by broker: how long its Muninns keep a sample, and whom they wait for; by part: what it says
        self.keys("", self.given)
        for part in KEYS:
            if part and part in self.given:
                self.keys(part, self.given[part])
        if self.problems:
            return
        self.registry = self.home / self.given["registry"]
        if not (self.registry / "identity/authorized-keys.jsonl").is_file():
            self.wrong(f"registry: {self.registry} has no identity/authorized-keys.jsonl")
            return
        self.addresses = self.given["addresses"]
        self.command_gate()
        self.telemetry()
        self.joining_process()
        self.joining_results()
        self.confirmers()
        self.hermod()
        self.network()
        self.pack()

    # -- what is wrong ---------------------------------------------------------------------------------

    def wrong(self, problem):
        self.problems.append(problem)

    def keys(self, part, given):
        if not isinstance(given, dict):
            self.wrong(f"{part or 'the site file'}: an object expected")
            return
        for k in given:
            if k not in KEYS[part]:
                self.wrong(f"{part + '.' if part else ''}{k}: not known here")
        for k in TEXTS.get(part, ()):
            if given.get(k) is not None and not isinstance(given[k], str):
                self.wrong(f"{part}.{k}: a text expected")
        for k, needed in KEYS[part].items():
            if needed and given.get(k) in (None, ""):
                self.wrong(f"{part + '.' if part else ''}{k}: missing")

    def address(self, name, variable):
        """The ConfigMap entry of an address, and its host and port for the network policy."""
        text = self.addresses.get(name)
        if not text:
            self.wrong(f"addresses.{name}: missing")
        return f"$({variable})"

    def broker(self, name):
        """The host and the port of an MQTT address, to see whether two are the same. Two names of one broker look different here."""
        text = str(self.addresses.get(name) or "")
        try:
            url = urllib.parse.urlsplit(text if "//" in text else f"//{text}")
            return url.hostname and (url.hostname.rstrip("."), url.port or (8883 if url.scheme in ("ssl", "tls", "mqtts") else 1883))
        except ValueError:
            return None

    def stream(self, part, name):
        if name not in self.streams:
            try:
                self.streams[name] = Release(self.registry, name)
            except (OSError, ValueError, KeyError) as bad:
                self.streams[name] = None
                self.wrong(f"{part}.stream: {name} cannot be read: {type(bad).__name__} {bad}")
        return self.streams[name]

    def definition(self, where, name):
        """Its arguments for Muninn, after a look at whether it was published and is still the same."""
        if name not in self.definitions:
            self.definitions[name] = None
            if "definitions" not in self.given:
                self.wrong("definitions: missing")
            else:
                self.definitions[name] = self.published(where, name, "definitions")
        ref, _, version = str(name).partition("@")
        return ref, version

    def published(self, where, name, place):
        """The hash of these setpoints, which have to be what their manifest says."""
        ref, _, version = str(name).partition("@")
        folder = self.home / self.given[place] / "recipe" / ref / version
        if not version or not (folder / "manifest.json").is_file():
            self.wrong(f"{where}: {name} is not published in {self.given[place]}")
            return None
        found = sha((folder / "recipe-setpoints.yaml").read_bytes())
        if read(folder / "manifest.json")["contentSha256"] != found:
            self.wrong(f"{where}: {name} is not what its manifest says")
        return found

    def registered(self, name, principal):
        """Whether the registry has a key for this principal in identity/<name>."""
        path = self.registry / "identity" / name
        return path.is_file() and any(json.loads(x)["principal"] == principal for x in path.read_text(encoding="utf-8").splitlines() if x.strip())

    def settings(self, where, given, base, fixed):
        """The environment of a service: what this tool knows, and what the site adds to it."""
        if not isinstance(given, dict):
            self.wrong(f"{where}: an object expected")
            given = {}
        for k in sorted(given.keys() & (environment(base) | fixed.keys())):
            self.wrong(f"{where}.{k}: this comes from the release or the manifest")
        return [{"name": k, "value": str(v)} for k, v in {**fixed, **given}.items()]

    def file(self, where, name):
        path = self.home / name
        if not path.is_file():
            self.wrong(f"{where}: {path} is not there")
            return b""
        return path.read_bytes()

    # -- the services ----------------------------------------------------------------------------------

    def command_gate(self):
        given = self.given.get("commandGate")
        if given is None:
            return
        named = [k for k in ("group", "edge") if given.get(k)]
        if bool(given.get("stream")) == bool(named):
            self.wrong("commandGate: either stream, or group and edge")
            return
        if named:
            for k in ("group", "edge"):
                if k not in named:
                    self.wrong(f"commandGate.{k}: missing")
            if given.get("anyServer") is not True or given.get("certificates"):
                self.wrong("commandGate.anyServer: true is needed without a stream, and no certificates: no release says which certificate the server has")
            self.edge = given.get("group"), given.get("edge")
        else:
            if "anyServer" in given:
                self.wrong("commandGate.anyServer: not with a stream, whose release names the certificate of the server")
            self.commanded(given)
        if not self.edge:
            return
        if "policy" not in given and not (self.registry / "policy.json").is_file():
            self.wrong("commandGate.policy: missing, and the registry has no policy.json")
        ledger = "ledger:{}/{}".format(*self.edge)
        if not self.registered("edge-keys.jsonl", ledger):
            self.wrong(f"commandGate: the registry has no key of {ledger} in identity/edge-keys.jsonl. EdgeLedger seal makes one and prints the line")
        if "acceptLoss" in given and not str(given["acceptLoss"] or "").strip():
            self.wrong("commandGate.acceptLoss: say why the entries are gone")
        self.address("plant", "PLANT_URL"), self.address("commands", "MQTT_URL")
        env = self.settings("commandGate.settings", given.get("settings", {}), "heimdall", {"SPB_GROUP": self.edge[0], "SPB_EDGE": self.edge[1]})
        self.add("heimdall", "heimdall", "StatefulSet", "heimdall", None, {"env": env}, components=() if self.certificates else ("heimdall/any-server",))
        self.notes.update(ledgerKey=ledger)

    def commanded(self, given):
        """The edge that the commands of the release go to, and the certificates of the servers they are for."""
        release = self.stream("commandGate", given["stream"])
        if not release:
            return
        edges = sorted({(b["command"]["group"], b["command"]["edge"]) for b in release.files.get("command-binding", [])})
        if len(edges) != 1:
            self.wrong(f"commandGate: {release.name} has commands for {len(edges)} edges, and this makes one Heimdall: {edges}")
            return
        artifacts, offered = release.of("evidence-artifact"), {}
        for b in release.files["command-binding"]:
            for c in b.get("endpointRef", {}).get("certificates", []):
                offered[c["thumbprintSha1"]] = (release.payload / artifacts[c["certificateRef"]["id"]]["file"]["path"]).read_bytes()
        seen = {str(t).lower().replace(":", "") for t in given.get("certificates") or ()}
        for t in sorted(offered.keys() - seen):
            self.wrong(f"commandGate.certificates: the release names a server certificate {t}. Compare it with the one the server shows on site, and write it here")
        for t in sorted(seen - offered.keys()):
            self.wrong(f"commandGate.certificates: {t} is not a certificate of the release")
        for t, der in offered.items():
            if sha(der, "sha1") != t:
                self.wrong(f"commandGate: the certificate in the release for {t} has another thumbprint")
        if not offered:
            self.wrong(f"commandGate: {release.name} names no certificate of a server")
        self.certificates, self.edge = {f"{t}.der": der for t, der in offered.items()}, edges[0]
        self.notes.update(commandedTools=len(release.commands()))

    def reader(self, name, definition, namespace, node, broker, group, edge, stream, equipment, period, *more, **container):
        ref, version = self.definition(name, definition)
        self.add(name, "muninn", "StatefulSet", "muninn", name, {"args": ["feed", "/site/definitions", ref, version, self.address("plant", "PLANT_URL"), namespace, node,
                 broker, group, edge, "--hierarchy", "/site/registry/mappings", stream, equipment, "--session", str(period), *more, "--hierarchy-floor", "/data/head-floor.json"]}, **container)

    def resends(self, part, broker, host, volume="64Mi"):
        """The arguments of a Muninn that keeps its samples until they are in Kafka. Muninn and the confirmer refuse what is refused here."""
        given = self.given[part]
        age, most = given.get("storeMaxAge", KEPT_AGE), given.get("storeMaxBytes", KEPT_BYTES)
        found = re.fullmatch(r"([1-9][0-9]{0,8})(ms|s|m|h|d)", age) if isinstance(age, str) else None
        ms = int(found[1]) * UNITS[found[2]] if found else 0
        if not found or ms >= 10**16:
            self.wrong(f"{part}.storeMaxAge: a duration such as 30m, 12h or 7d expected")
        if type(most) is not int or not KEPT_AT_LEAST <= most <= VOLUMES[volume]:
            self.wrong(f"{part}.storeMaxBytes: a number from {KEPT_AT_LEAST} to {VOLUMES[volume]} expected, half of the volume of {volume}")
        self.kept.setdefault(broker, []).append(ms)
        self.hosts.setdefault(broker, []).append(host)
        self.keeping[part] = {"storeMaxAge": age, "storeMaxBytes": most}
        return ["--reconnect", "--primary-host", host, "--store", "/data/store", "--store-max-bytes", str(most), "--store-max-age", str(age), "--confirm"]

    def confirmers(self):
        """What tells the Muninns of a broker which samples are in Kafka: one for each bridge, because it reads the topics of that bridge."""
        for broker, name, suffix, url, topics in (("telemetry", "confirm", None, "$(TELEMETRY_URL)", "ot"), ("commands", "confirm-joining", "joining", "$(MQTT_URL)", "joining")):
            if broker in self.kept:
                self.add(name, "confirm", "Deployment", "confirm", suffix, {"args": ["--kafka", "$(KAFKA)", "--mqtt", url, "--lookback-ms", str(max([LOOKBACK, *self.kept[broker]])),
                         "--messages-topic", f"{topics}.messages", "--dead-letter-topic", f"{topics}.dead-letter", "--client-id", f"muninn-{name}"]},
                         labels={"app.kubernetes.io/name": name} if suffix else None)  # confirm selects its pods by this name alone
        if self.kept:
            self.notes.update(resending=self.keeping, hostsToAnnounce={b: sorted(h) for b, h in self.hosts.items()})

    def bridge(self, name, suffix, arguments, **container):
        self.kept.setdefault("commands" if suffix == "joining" else "telemetry", [])  # a bridge without a reader has its confirmer too
        self.add(name, "bridge", "Deployment", "bridge", suffix, {"args": ["--mqtt", *arguments, "--reconnect", "true"], **container})

    def telemetry(self):
        given = self.given.get("telemetry")
        release = given and self.stream("telemetry", given["stream"])
        self.pins, self.routed = {}, None
        if not release:
            return
        read_as, unknown, before = given["definitions"], {}, len(self.problems)
        for equipment, semantic, node in release.readings():
            if semantic is None:
                self.wrong(f"telemetry: {equipment}: {node}")
                continue
            if semantic not in read_as:
                unknown.setdefault(semantic, []).append(equipment)
                continue
            device = release.path(equipment)
            edge = device.partition(":")[2].replace(":", "-")
            self.reader(edge, read_as[semantic], *node, self.address("telemetry", "TELEMETRY_URL"), given["group"], edge, given["stream"], equipment, given["periodMs"],
                        *self.resends("telemetry", "telemetry", f"host-{edge}"))
            self.pins[device] = self.definitions[read_as[semantic]]
        for semantic, equipment in unknown.items():
            self.wrong(f"telemetry.definitions: nothing for {semantic}, which {len(equipment)} equipment has, {equipment[0]} first")
        if "routing" in given:
            self.routed = self.file("telemetry.routing", given["routing"])
            routes = set(json.loads(self.routed)["devices"]) if len(self.problems) == before else set(self.pins)
            for d in sorted(routes ^ set(self.pins)):
                self.wrong(f"telemetry.routing: {d} is " + ("not in it" if d in self.pins else "in it and is not equipment that is read"))
        results = self.given.get("joiningResults")
        self.bridge("bridge-telemetry", "telemetry", [self.address("telemetry", "TELEMETRY_URL"), "--kafka", self.address("kafka", "KAFKA"), "--client-id", "forseti-bridge",
                    "--pins", "/release/pins.json", *(["--joining-devices", "/release/joining-devices.json"] if results else []),
                    *(["--routing", "/release/routing.json"] if self.routed else [])], volumeMounts=[{"name": "release", "mountPath": "/release", "readOnly": True}])
        self.notes.update(readEquipment=len(self.pins), equipmentWithoutSignals=sorted(release.parent.keys() - {d.rpartition(":")[2] for d in self.pins}))

    def joining_process(self):
        given = self.given.get("joiningProcess")
        if not given:
            return
        gate = self.given.get("commandGate", {})
        if not gate.get("stream"):
            self.wrong("joiningProcess: this needs commandGate with a stream, whose release names the tools")
            return
        release = self.stream("commandGate", gate["stream"])
        if not release:
            return
        if "telemetry" in self.given and self.broker("commands") == self.broker("telemetry") is not None:
            self.wrong("addresses: commands and telemetry are the same broker. Each bridge writes down everything its broker has, so the readings would also go to "
                       "joining.messages, and the joining processes to ot.messages. Give them two brokers")
        for equipment, binding in release.commands().items():
            name = given["name"].replace("{equipment}", equipment)
            namespace, _, node = binding["method"]["objectNodeId"].removeprefix("nsu=").partition(";s=")
            self.reader(name, given["definition"], namespace, node, self.address("commands", "MQTT_URL"), binding["command"]["group"], f"feed-{name}", gate["stream"], equipment,
                        given["periodMs"], *self.resends("joiningProcess", "commands", f"host-feed-{name}"))
        self.bridge("bridge-joining", "joining", [self.address("commands", "MQTT_URL"), "--kafka", self.address("kafka", "KAFKA"), "--client-id", "joining-bridge",
                    *(x for t in ("messages", "sessions", "dead-letter") for x in (f"--{t}-topic", f"joining.{t}"))])

    def joining_results(self):
        given = self.given.get("joiningResults")
        if not given:
            return
        stream = self.given.get("telemetry", {}).get("stream")
        release = stream and self.stream("telemetry", stream)
        if not release:
            if not stream:
                self.wrong("joiningResults: this needs telemetry, whose bridge takes the results")
            return
        if given["equipment"] not in release.parent:
            self.wrong(f"joiningResults.equipment: {given['equipment']} is not in the hierarchy of {release.name}")
            return
        self.intake, device, edge = self.file("joiningResults.mapping", given["mapping"]), release.path(given["equipment"]), f"feed-{given['name']}"
        if device in self.pins:
            self.wrong(f"joiningResults.equipment: {given['equipment']} is already read for its signals")
        self.reader(given["name"], given["definition"], "-", "-", self.address("telemetry", "TELEMETRY_URL"), self.given["telemetry"]["group"], edge, stream, given["equipment"],
                    given["periodMs"], *self.resends("joiningResults", "telemetry", f"host-{edge}", "1Gi"), "--joining-results", "/release/joining-intake.json",
                    spec={"volumeClaimTemplates": [{"metadata": {"name": "data"}, "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}}]})
        self.pins[device], self.result_device = self.definitions[given["definition"]], device

    def hermod(self):
        given = self.given.get("hermod")
        if not given:
            return
        if "commandGate" not in self.given:
            self.wrong("hermod: this needs commandGate, which says where its commands go")
        if not self.registered("authorized-keys.jsonl", given["principal"]):
            self.wrong(f"hermod.principal: the registry has no key of {given['principal']} in identity/authorized-keys.jsonl")
        self.published("hermod.recipe", given["recipe"], "registry")
        for name in ("plant", "commands", "database", "temporal"):
            self.address(name, ADDRESSES[name])
        if not str(self.addresses.get("database") or "jdbc:postgresql://").startswith("jdbc:postgresql://"):
            self.wrong("addresses.database: jdbc:postgresql://<host>:<port>/<database> expected")
        settings, (group, edge) = given.get("settings", {}), self.edge or ("", "")
        if not isinstance(settings, dict):
            self.wrong("hermod.settings: an object expected")
            settings = {}
        for k in sorted(settings.keys() - {"worker", "api"}):
            self.wrong(f"hermod.settings.{k}: not known here")
        recipe = {"HERMOD_RECIPE_SETPOINTS": f"/site/registry/recipe/{given['recipe'].replace('@', '/')}/recipe-setpoints.yaml"}
        worker = {**recipe, "HERMOD_SPB_GROUP": group, "HERMOD_SPB_EDGE": edge, "HERMOD_COMMAND_PRINCIPAL": given["principal"]}
        for name, count, fixed in (("worker", "workers", worker), ("api", "controlPlanes", recipe)):
            many, base = given.get(count, 1), f"hermod/{name}"
            if type(many) is not int or many < 1:
                self.wrong(f"hermod.{count}: a number of at least 1 expected")
                continue
            events = name == "api" and given.get("events") is True
            env = self.settings(f"hermod.settings.{name}", settings.get(name, {}), base, fixed)
            self.add(f"hermod-{name}", base, "Deployment", f"hermod-{name}", None, {"env": env}, {"replicas": many} if many > 2 else None,
                     [f"{base}/more"] * (many > 1) + [f"{base}/events"] * events)
        if not isinstance(given.get("events", False), bool):
            self.wrong("hermod.events: true or false expected")

    def add(self, name, base, kind, workload, suffix, container, spec=None, components=(), labels=None):
        """A folder with one service. `suffix` tells several of the same base apart, and so do `labels` instead of the usual one."""
        full = f"{workload}-{suffix}" if suffix else workload
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", full) or len(full) > 52:  # a StatefulSet puts 11 characters into a label of 63
            self.wrong(f"{name}: {full} cannot be the name of a workload: small letters, digits and hyphens, 52 at most")
        if name in self.workloads:
            self.wrong(f"{name}: two services would have this name" + ("; put {equipment} into joiningProcess.name" if "{" not in self.given.get("joiningProcess", {}).get("name", "{") else ""))
        content = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "namespace": "yggdrasil", "resources": [f"../../base/{base}"]}
        if components:
            content.update(components=[f"../../base/{c}" for c in components])
        if suffix:
            content.update(nameSuffix=f"-{suffix}", labels=[{"pairs": labels or {"app.kubernetes.io/instance": suffix}, "includeSelectors": True}])
        self.workloads[name] = {"base": base, "name": full, "kustomization": content, "patch": {
            "apiVersion": "apps/v1", "kind": kind, "metadata": {"name": workload},
            "spec": {"template": {"spec": {"containers": [{"name": workload, **container}] if container else []}}, **(spec or {})}}}

    # -- the network -----------------------------------------------------------------------------------

    def network(self):
        """Who may be reached: what the addresses say, and for a name with a dot what the site file says, because a policy knows no names."""
        self.policies = {}
        inside = {"mqtt": 1883, "kafka": 9092, "database": 5432, "temporal": 7233}
        for policy, names, default in (("plant", ("plant",), 4840), ("mqtt", ("commands", "telemetry"), 1883), *((k, (k,), inside[k]) for k in ("kafka", "database", "temporal"))):
            rules = []
            for name in names:
                for one in filter(None, str(self.addresses.get(name) or "").removeprefix("jdbc:").split(",")):
                    try:
                        url = urllib.parse.urlsplit(one if "://" in one else f"//{one}")
                        host, port = url.hostname, url.port or default
                    except ValueError:
                        host = None
                    if not host:
                        self.wrong(f"addresses.{name}: {one} is not an address")
                        continue
                    peers = self.given.get("network", {}).get(policy)
                    if peers:
                        peers = [p if isinstance(p, dict) else {"ipBlock": {"cidr": p}} for p in peers]
                    elif policy in inside and "." not in host and ":" not in host:  # a Service of this namespace
                        peers, port = [{"podSelector": {"matchLabels": {"yggdrasil/serves": policy}}}], inside[policy]
                    else:
                        try:
                            ip = ipaddress.ip_address(host)
                            peers = [{"ipBlock": {"cidr": f"{ip}/{ip.max_prefixlen}"}}]
                        except ValueError:
                            self.wrong(f"network.{policy}: missing. {host} is a name, and a network policy needs addresses")
                            continue
                    rule = {"to": peers, "ports": [{"port": port}]}
                    if rule not in rules:
                        rules.append(rule)
            for block in (p["ipBlock"]["cidr"] for r in rules for p in r["to"] if "ipBlock" in p):
                try:
                    ipaddress.ip_network(block)
                except ValueError as bad:
                    self.wrong(f"network.{policy}: {bad}")
            if rules:
                self.policies[policy] = rules

    # -- the files of the release ----------------------------------------------------------------------

    def pack(self):
        files, policy = tree(self.registry), self.given.get("commandGate", {}).get("policy")
        for name in sorted(n for n in files if n.endswith(".key") or "pkcs8" in n):  # everything here goes into a ConfigMap
            self.wrong(f"registry: {name} looks like a private key. Keep it somewhere else")
        if policy:
            files["policy.json"] = self.file("commandGate.policy", policy)
        content = {"registry.tgz": archive(files)}
        if self.definitions:
            content["definitions.tgz"] = archive(tree(self.home / self.given.get("definitions", "")))
        if self.pins or "bridge-telemetry" in self.workloads:  # which reads the file also when it has no pin
            content["pins.json"] = (json.dumps(self.pins, indent=2) + "\n").encode()
        if self.routed:
            content["routing.json"] = self.routed
        if hasattr(self, "result_device"):
            content.update({"joining-devices.json": (json.dumps([self.result_device]) + "\n").encode(), "joining-intake.json": self.intake})
        self.parts = [{}]
        for name, whole in content.items():  # an archive that is too large is cut, and the pod puts it together
            pieces = [whole] if len(whole) <= PART else [whole[i:i + PART] for i in range(0, len(whole), PART)]
            for n, piece in enumerate(pieces):
                if len(pieces) > 1 and not name.endswith(".tgz"):
                    self.wrong(f"{name}: {len(whole)} bytes do not fit into a ConfigMap")
                if sum(map(len, self.parts[-1].values())) + len(piece) > PART:
                    self.parts.append({})
                self.parts[-1][name if len(pieces) == 1 else f"{name}.{n:02}"] = piece
        self.notes.update(releaseBytes=sum(map(len, content.values())))

    # -- the folder ------------------------------------------------------------------------------------

    def write(self, out):
        def put(name, content):
            path = out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())

        shared = ["common", *(["hermod/plugins"] if "hermod-worker" in self.workloads else [])]
        for base in sorted({*shared, *(w["base"] for w in self.workloads.values())}):
            for name, content in tree(DEPLOY / base).items():
                put(f"base/{base}/{name}", content.replace(b"\r\n", b"\n"))
        maps = [f"release{f'-{n}' if n else ''}" for n in range(len(self.parts))]
        for name, w in self.workloads.items():
            pod = w["patch"]["spec"]["template"]["spec"]
            takes_release = w["base"] in ("heimdall", "muninn", "hermod/worker", "hermod/api") or any(m["name"] == "release" for c in pod["containers"] for m in c.get("volumeMounts", []))
            if takes_release and (w["base"] == "bridge" or len(maps) > 1):
                pod["volumes"] = [{"name": "release", "configMap": {"name": "release"}} if len(maps) == 1 else
                                  {"name": "release", "configMap": None, "projected": {"sources": [{"configMap": {"name": m}} for m in maps]}}]
            if pod["containers"] or pod.get("volumes"):
                w["kustomization"]["patches"] = [{"path": "patch.yaml"}]
                put(f"services/{name}/patch.yaml", yaml(w["patch"]))
            put(f"services/{name}/kustomization.yaml", yaml(w["kustomization"]))
        generators = [{"name": "site", "literals": [f"{k}={self.addresses[n]}" for n, k in ADDRESSES.items() if self.addresses.get(n)]}]
        for name, part in zip(maps, self.parts):
            for f, content in part.items():
                put(f"{name}/{f}", content)
            generators.append({"name": name, "files": [f"{name}/{f}" for f in part]})
        if self.certificates:
            for f, content in self.certificates.items():
                put(f"plant-certificates/{f}", content)
            generators.append({"name": "plant-certificates", "files": [f"plant-certificates/{f}" for f in self.certificates]})
        images = []
        for name, reference in self.given.get("images", {}).items():
            where, _, digest = reference.partition("@")
            repository, _, tag = where.rpartition(":") if ":" in where.rpartition("/")[2] else (where, "", "")
            images.append({"name": f"yggdrasil/{name}", "newName": repository, **({"digest": digest} if digest else {"newTag": tag or "latest"})})
        secrets = {}
        if "heimdall" in self.workloads:
            secrets["heimdall-ledger-key"] = list(LEDGER_KEY)
            if self.certificates:
                secrets["heimdall-identity"] = ["edge-cert.der", "edge-key.pkcs8"]
            loss = self.given["commandGate"].get("acceptLoss")
            put("seal/patch.yaml", yaml({"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "heimdall-seal"}, "spec": {"template": {"spec": {"containers": [
                {"name": "seal", "args": ["seal", "/ledger-key", "/data/ledger", *self.edge, *(["--accept-loss", str(loss)] if loss else [])]}]}}}}))
            put("seal/kustomization.yaml", yaml({"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "namespace": "yggdrasil",
                "resources": ["../base/heimdall/seal"], "patches": [{"path": "patch.yaml"}], **({"images": images} if images else {})}))
        if "hermod-worker" in self.workloads:
            secrets.update({"hermod-database": ["HERMOD_DB_USER", "HERMOD_DB_PASS"], "hermod-command-key": ["command.key"]})
        put("kustomization.yaml", yaml({
            "apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "namespace": "yggdrasil",
            "resources": [*(f"base/{b}" for b in shared), *(f"services/{n}" for n in self.workloads)], "configMapGenerator": generators, **({"images": images} if images else {}),
            "patches": [{"target": {"kind": "NetworkPolicy", "name": p}, "patch": json.dumps([{"op": "replace", "path": "/spec/egress", "value": rules}])} for p, rules in self.policies.items()]}))
        report = {"kind": "site-deployment", "releases": {s: r.name for s, r in sorted(self.streams.items())}, "services": sorted(w["name"] for w in self.workloads.values()), **self.notes,
                  "secretsToMake": secrets, "imagesNotGiven": sorted({w["base"].partition("/")[0] for w in self.workloads.values()} - set(self.given.get("images", {})))}
        put(MARK, json.dumps({**report, "files": {n: sha(c) for n, c in sorted(tree(out).items())}}, indent=2) + "\n")
        return report


def ours(out):
    """Whether everything in the folder is as this tool wrote it."""
    if not (out / MARK).is_file():
        return [f"{out} is there and was not made by this tool"]
    wrote, there = read(out / MARK)["files"], {n: sha(c) for n, c in tree(out).items() if n != MARK}
    return [f"{out / n} was changed after this tool wrote it" for n in sorted(wrote.keys() | there.keys()) if wrote.get(n) != there.get(n)]


def main(argv):
    if len(argv) != 2:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    path, out = pathlib.Path(argv[0]), pathlib.Path(argv[1]).resolve()
    try:
        site = Site(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as bad:  # a value or a file of another shape than expected
        print(json.dumps({"kind": "site-deployment", "problems": [f"{path}: {type(bad).__name__} {bad}"]}, indent=2))
        return 1
    problems = site.problems + (ours(out) if out.exists() else [])
    if not problems and not site.workloads:
        problems = ["the site file asks for no service"]
    if problems:
        print(json.dumps({"kind": "site-deployment", "problems": list(dict.fromkeys(problems))}, indent=2))
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = pathlib.Path(tempfile.mkdtemp(prefix=".site-", dir=out.parent))
    try:
        report = site.write(staging)
        if out.exists():
            shutil.rmtree(out)
        staging.chmod(0o755)
        staging.replace(out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
