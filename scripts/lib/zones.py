"""Splits the approval of a body shop into zones, and asks of what was published who judges which robot.

Tyr's body bundle holds one weld cell with four robots. bundle() writes the submission of a zone with other cells and robots: every
document of a new device is the document of a device of the weld cell under another name. Every zone carries the hierarchy of the
whole plant, because Bifrost and Forseti look up a rule's equipment in the release of the rule. A release of its own is for Sindri,
which knows the plant and not the zones.

claims() reads published releases only. A robot is claimed by a stream if the stream's current attribution rule names it, and
judged by it if the impact rule takes incidents of it too. Bifrost refuses a second judge. It does not ask for a robot that nobody judges,
for one that two streams attribute, or for zones that speak of different versions of the plant.
"""

import json

from e21 import digest

SITE, LINE = "synthetic-site", "body-line"
HIERARCHY, REGISTER, USE = "line2-plant", "hierarchy-plant-register", "station-use-line2"
SHARED = {HIERARCHY, REGISTER, "occupancy-binding-line2", "incident-binding-line2", "robot-model", "station-model"}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def path_of(cell, device=None):
    return ":".join(filter(None, (SITE, LINE, cell, device)))


class Shop:
    """The cells that are new or fuller than in Tyr's bundle. cells: {cell: ([robots], [other devices])}. version: of the plant's hierarchy.
    without: devices of Tyr's plant that this one does not have."""

    def __init__(self, source, cells, version, without=()):
        self.source, self.cells, self.version, self.without = source, cells, version, without
        self.proposal, self.submission = load(source / "proposal.json"), load(source / "submission.json")
        self.entries = {f["id"]: f for f in self.proposal["files"]}
        known = {n["equipmentInstanceId"] for n in load(source / self.entries[HIERARCHY]["path"])["nodes"]}
        self.added = [x for cell, (robots, others) in cells.items() for x in
                      ([] if cell in known else [(cell, "Weld cell " + cell, "WORKCELL_6", LINE)])
                      + [(d, f"{what} {d}", "WORKUNIT_11", cell) for ds, what in ((robots, "Weld robot"), (others, "Joining results")) for d in ds if d not in known]]

    def bundle(self, out, stream, version, cells=(), only=None, judged=None, base=None, plant=False):
        """Writes a submission. cells: those of the zone. only: its robots, or None for all of its cells. judged: those of
        them whose incidents the zone judges, or None for all; with an empty one the zone has no rule for incidents. plant: the release of the whole plant instead, without the rule for the weld cell."""
        out.mkdir(parents=True)
        files, robots = [], [(cell, r) for cell in cells for r in self.cells[cell][0] if only is None or r in only]

        def put(kind, id_, version_, path, text):
            (out / path).parent.mkdir(exist_ok=True)
            (out / path).write_text(text, encoding="utf-8", newline="\n")
            files.append({"path": path, "kind": kind, "id": id_, "version": version_, "sha256": digest(out / path)})

        def data(path, text):
            (out / path).parent.mkdir(exist_ok=True)
            (out / path).write_text(text, encoding="utf-8", newline="\n")
            return {"path": path, "sha256": digest(out / path)}

        # What every release has, and for the plant all that is not of the weld cell.
        for f in self.proposal["files"]:
            if f["id"] in (HIERARCHY, REGISTER, USE) or f["kind"] == "scene-binding" or not (f["id"] in SHARED or plant and "weld-" not in f["id"]):
                continue
            doc = load(self.source / f["path"])
            if "file" in doc:
                (out / doc["file"]["path"]).parent.mkdir(exist_ok=True)
                (out / doc["file"]["path"]).write_bytes((self.source / doc["file"]["path"]).read_bytes())
            if f["kind"] == "attribution-rule":
                doc["equipmentRef"]["version"] = self.version
            put(f["kind"], f["id"], f["version"], f["path"], json.dumps(doc, indent=1) + "\n")

        register, tree = (load(self.source / self.entries[k]["path"]) for k in (REGISTER, HIERARCHY))
        rows = (self.source / register["file"]["path"]).read_text(encoding="utf-8").splitlines()
        for id_, label, level, parent in self.added:
            rows.append(f"{id_},{label},{level},{parent}")
            register["scope"].append(id_)
            tree["nodes"].append({"equipmentInstanceId": id_, "label": label, "equipmentLevel": level, "parentEquipmentInstanceId": parent,
                                  "evidenceRefs": [{"artifactId": REGISTER, "locator": {"kind": "text-line", "line": len(rows)}}]})
        tree["nodes"] = [n for n in tree["nodes"] if n["equipmentInstanceId"] not in self.without]
        register["version"] = tree["version"] = self.version
        register["file"].update(data(register["file"]["path"], "\n".join(rows) + "\n"))
        put("evidence-artifact", REGISTER, self.version, "evidence/hierarchy-0.json", json.dumps(register, indent=1) + "\n")
        put("equipment-hierarchy", HIERARCHY, self.version, "hierarchy/0.json", json.dumps(tree, indent=1) + "\n")
        if plant:
            self.station_use(data, put)

        # The documents of the cells and robots of the zone.
        def named(text, device, cell, like):
            return text.replace(like, device) if device == cell else text.replace(like, device).replace("weld-cell", cell)

        devices = [(cell, cell, "weld-cell") for cell in cells] + [(r, cell, f"weld-robot{i % 4 + 1}") for cell in cells for i, r in enumerate(self.cells[cell][0]) if (cell, r) in robots]
        for device, cell, like in devices:
            manual = load(self.source / self.entries[f"manual-{like}-running"]["path"])
            manual.update(id=f"manual-{device}-running", scope=[device])
            manual["file"].update(data(f"data/manual-{device}.txt", named((self.source / manual["file"]["path"]).read_text(encoding="utf-8"), device, cell, like)))
            put("evidence-artifact", manual["id"], "1.0.0", f"evidence/{device}.json", json.dumps(manual, indent=1) + "\n")
            for kind, folder, id_ in (("source-definition", "sources", "{}-running"), ("target-instance", "targets", "{}"), ("mapping-set", "mappings", "{}-mapping")):
                doc = json.loads(named((self.source / self.entries[id_.format(like)]["path"]).read_text(encoding="utf-8"), device, cell, like))
                put(kind, id_.format(device), "1.0.0", f"{folder}/{device}.json", json.dumps(doc, indent=1) + "\n")
        if cells:
            self.rules(put, stream, version, cells, robots, devices, judged)

        files.sort(key=lambda f: (f["kind"], f["id"]))
        proposal = {**self.proposal, "id": f"{stream}-workspace", "version": version, "baseRelease": base, "files": files}
        (out / "proposal.json").write_text(json.dumps(proposal, indent=1) + "\n", encoding="utf-8", newline="\n")
        context = self.submission["context"]
        own = [c for c in context["connections"] if plant and not c["equipmentInstanceId"].startswith("weld-")]
        like = next(c for c in context["connections"] if c["id"] == "plc-weld-cell")
        submission = {**self.submission, "id": f"{stream}-{version}", "streamId": stream, "version": version, "baseRelease": base,
                      "proposalSha256": digest(out / "proposal.json"), "workspaceSha256": digest(out / "proposal.json"),
                      "context": {**context, "equipment": [{"id": n["equipmentInstanceId"], "label": n["label"]} for n in tree["nodes"]],
                                  "connections": own + [{**like, "id": f"plc-{d}", "equipmentInstanceId": d} for d, _, _ in devices]}}
        (out / "submission.json").write_text(json.dumps(submission, indent=1) + "\n", encoding="utf-8", newline="\n")
        return out

    def station_use(self, data, put):
        """The robots of every cell here take orders, and cars are scanned there."""
        doc = load(self.source / self.entries[USE]["path"])
        use = load(self.source / doc["file"]["path"])
        for cell in self.cells:
            for key in ("scannedStations", "toolStations"):
                if path_of(cell) not in use[key]:
                    use[key].append(path_of(cell))
            if cell not in doc["scope"]:
                doc["scope"].append(cell)
        doc["version"] = self.version
        doc["file"].update(data(doc["file"]["path"], json.dumps(use, indent=1) + "\n"))
        put("evidence-artifact", USE, self.version, "evidence/station-use-0.json", json.dumps(doc, indent=1) + "\n")

    def rules(self, put, stream, version, cells, robots, devices, judged):
        rule, impact = (load(self.source / self.entries[k]["path"]) for k in ("weld-attribution", "weld-impact"))
        members = {m["mappingId"].removesuffix("-running"): m for m in rule["members"]}
        where = dict([(cell, path_of(cell)) for cell in cells] + [(r, path_of(cell, r)) for cell, r in robots])
        evidence = [{"artifactId": f"manual-{cells[0]}-running", "locator": {"kind": "text-line", "line": 1}}]
        rule.update(id=f"{stream}-attribution", version=version, label=f"Occupancy-join attribution of {stream}", stations=[path_of(c) for c in cells], evidenceRefs=evidence,
                    equipmentRef={"id": HIERARCHY, "version": self.version},
                    members=[{**members[like], "mappingSetRef": {"id": f"{d}-mapping", "version": "1.0.0"}, "mappingId": f"{d}-running"} for d, _, like in devices],
                    activity=[{"equipmentPath": where[d], "memberRef": f"{d}-running", "activeWhen": True} for d, _, _ in devices])
        rule["temporal"].update(WAIT)
        rule["coverage"]["expectedPeriodMs"] = PERIOD_MS
        impact.update(id=f"{stream}-impact", version=version, label=f"Weld robot incident impact in {stream}", evidenceRefs=evidence,
                      attributionRuleRef={"id": rule["id"], "version": version}, incidentScope=[path_of(c, r) for c, r in robots if judged is None or r in judged])
        put("attribution-rule", rule["id"], version, "attribution-rules/0.json", json.dumps(rule, indent=1) + "\n")
        if impact["incidentScope"]:
            put("impact-rule", impact["id"], version, "impact-rules/0.json", json.dumps(impact, indent=1) + "\n")


# The live line waits this long for late data, as in E25. Two zones share one computer, so their signals are scanned every 1.6 s, not every 0.8 s.
WAIT = {"outOfOrdernessMs": 5000, "allowedLatenessMs": 40000, "enterToleranceMs": 2000, "leaveToleranceMs": 2000}
PERIOD_MS = 1800


# -- what was published ----------------------------------------------------------------------------------


def documents(mappings, stream, version=None):
    """The documents of a release that the questions here need: the head of the stream, or an earlier version."""
    head = load(mappings / f"heads/{stream}.json")
    payload = mappings / "releases" / head["id"] / (version or head["version"]) / "payload"
    return {k: [load(p) for p in sorted((payload / k).glob("*.json"))] for k in ("attribution-rules", "impact-rules", "hierarchy")}


def robots_of(tree):
    """The path of every weld robot in a hierarchy."""
    nodes = {n["equipmentInstanceId"]: n for n in tree["nodes"]}

    def path(id_):
        parent = nodes[id_]["parentEquipmentInstanceId"]
        return f"{path(parent)}:{id_}" if parent else id_

    return sorted(path(i) for i, n in nodes.items() if n["label"].startswith("Weld robot "))


def claims(mappings, plant, zones):
    """{robot: {"attributed": [streams], "judged": [streams]}} for every robot of the plant's release or of a zone's rule.
    zones: {stream: version, or None for the head}."""
    whole = documents(mappings, plant)
    found = {r: {"attributed": [], "judged": []} for r in robots_of(whole["hierarchy"][0])}
    for stream in sorted(zones):
        docs = documents(mappings, stream, zones[stream])
        for rule in docs["attribution-rules"]:
            stations = set(rule["stations"])
            for a in rule["activity"]:
                if a["equipmentPath"] not in stations:
                    found.setdefault(a["equipmentPath"], {"attributed": [], "judged": []})["attributed"].append(stream)
        for rule in docs["impact-rules"]:
            for r in rule["incidentScope"]:
                found.setdefault(r, {"attributed": [], "judged": []})["judged"].append(stream)
    return found


def audit(mappings, plant, zones):
    """What is wrong with the way the plant was split, as sorted lines. Nothing: every robot has one judge, and all speak of one plant."""
    whole = documents(mappings, plant)
    tree, lines = whole["hierarchy"][0], []
    known = set(robots_of(tree))
    for robot, by in claims(mappings, plant, zones).items():
        name = robot.rpartition(":")[2]
        if robot not in known:
            lines.append(f"{name}: not in the plant")
        for what, streams in by.items():
            if len(streams) != 1:
                lines.append(f"{name}: {what} by {' and '.join(streams) or 'nobody'}")
    for stream in zones:
        docs = documents(mappings, stream, zones[stream])
        if docs["hierarchy"][0] != tree:
            lines.append(f"{stream}: hierarchy {docs['hierarchy'][0]['version']} is not the plant's {tree['version']}")
    return sorted(lines)
