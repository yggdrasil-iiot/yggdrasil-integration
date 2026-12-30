"""The approved definitions of the line in blind/SPEC.md: two stations with two nutrunners each. Forseti's fixture has three
stations and two tools; every document of a new tool is the one of nutrunner 1 or 2 under another name. publish() lets two people
approve and publish it, with keys that are made for the run.

  python scripts/lib/line4.py <bifrost-gates.jar> <payload of line2-rules 1.0.0> <new folder>    writes <new folder>/registry"""

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from e21 import digest

STREAM, RELEASE, SITE = "line4-quality", ("line4-rules", "1.0.0"), "synthetic-site:line2"
# The clocks of the line are right to a second each, and a record counts whenever it came before the shift was closed.
TEMPORAL = {"outOfOrdernessMs": 5000, "allowedLatenessMs": 14_400_000, "enterToleranceMs": 2000, "leaveToleranceMs": 2000}
RULES = {"attribution-rule": "line4-attribution", "impact-rule": "line4-impact"}
TOOLS = {"nutrunner1": "station1", "nutrunner2": "station1", "nutrunner3": "station2", "nutrunner4": "station2"}
RESULTS = "-joining"  # the results of a tool come from a device of their own, called like the tool with this after it
PATHS = {t: f"{SITE}:{s}:{t}" for t, s in TOOLS.items()}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8", newline="\n")


def bundle(source, out):
    """source: the payload of Forseti's fixture release line2-rules 1.0.0."""
    proposal, submission = load(source / "proposal.json"), load(source / "submission.json")
    entries, files = {f["id"]: f for f in proposal["files"]}, []

    def put(entry, doc, path=None):
        path = path or entry["path"]
        if "file" in doc:
            (out / "data").mkdir(parents=True, exist_ok=True)
            doc["file"]["sha256"] = digest(out / doc["file"]["path"])
        write(out / path, doc)
        files.append({**entry, "path": path, "id": doc["id"], "version": doc["version"], "sha256": digest(out / path)})

    def data(path, text):
        (out / path).parent.mkdir(parents=True, exist_ok=True)
        (out / path).write_text(text, encoding="utf-8", newline="\n")

    rows, nodes = ["equipmentInstanceId,label,equipmentLevel,parent"], []
    for id_, label, level, parent in (("synthetic-site", "Synthetic site", "SITE_1", ""), ("line2", "Line 2", "PRODUCTIONLINE_5", "synthetic-site"),
                                      ("station1", "Station 1", "WORKCELL_6", "line2"), ("station2", "Station 2", "WORKCELL_6", "line2"),
                                      *((t, f"Nutrunner {t[-1]}", "WORKUNIT_11", s) for t, s in TOOLS.items()),
                                      *((t + RESULTS, f"Joining results of nutrunner {t[-1]}", "WORKUNIT_11", s) for t, s in TOOLS.items())):
        rows.append(f"{id_},{label},{level},{parent}")
        nodes.append({"equipmentInstanceId": id_, "label": label, "equipmentLevel": level, "parentEquipmentInstanceId": parent or None,
                      "evidenceRefs": [{"artifactId": "hierarchy-plant-register", "locator": {"kind": "text-line", "line": len(rows)}}]})
    data("data/hierarchy-0.csv", "\n".join(rows) + "\n")
    names = [n["equipmentInstanceId"] for n in nodes]
    for id_, change in (("hierarchy-plant-register", {"scope": names}), ("line2-plant", {"nodes": nodes})):
        put(entries[id_], load(source / entries[id_]["path"]) | change)
    for id_ in ("occupancy-binding-line2", "incident-binding-line2"):
        doc = load(source / entries[id_]["path"])
        shutil.copyfile(source / doc["file"]["path"], out / doc["file"]["path"])
        put(entries[id_], doc | {"scope": ["station1", "station2"]})
    put(entries["tool-model"], load(source / entries["tool-model"]["path"]))

    members, rule = [], load(source / entries["line2-attribution"]["path"])
    like_member = {m["mappingId"]: m for m in rule["members"]}
    for tool, station in TOOLS.items():
        like = "nutrunner1" if tool in ("nutrunner1", "nutrunner3") else "nutrunner2"

        def named(value):
            text = json.dumps(value).replace(like, tool).replace("Nutrunner" + like[-1], "Nutrunner" + tool[-1]).replace("Nutrunner " + like[-1], "Nutrunner " + tool[-1])
            return json.loads(text.replace("Station1", "Station" + station[-1]))

        for metric in ("running", "torque"):
            manual = entries[f"manual-{like}-{metric}"]
            doc = named(load(source / manual["path"]))
            text = (source / doc["file"]["path"]).read_text(encoding="utf-8")
            doc["file"]["path"] = f"data/manual-{tool}-{metric}.txt"
            data(doc["file"]["path"], named(text))
            put(manual, doc, f"evidence/{tool}-{metric}.json")
            put(entries[f"{like}-{metric}"], named(load(source / entries[f"{like}-{metric}"]["path"])), f"sources/{tool}-{metric}.json")
            members.append(named(like_member[f"{like}-{metric}"]))
        put(entries[like], named(load(source / entries[like]["path"])), f"targets/{tool}.json")
        put(entries[f"{like}-mapping"], named(load(source / entries[f"{like}-mapping"]["path"])), f"mappings/{tool}.json")

    evidence = [{"artifactId": "manual-nutrunner1-torque", "locator": {"kind": "text-line", "line": 1}}]
    rule.update(id=RULES["attribution-rule"], label="Line with four tools", description="Joins the signals of four nutrunners with the cars at two stations by event time.",
                stations=[f"{SITE}:{s}" for s in ("station1", "station2")], members=members, evidenceRefs=evidence,
                activity=[{"equipmentPath": PATHS[t], "memberRef": f"{t}-running", "activeWhen": True} for t in TOOLS])
    rule["temporal"].update(TEMPORAL)
    put(entries["line2-attribution"], rule)
    impact = load(source / entries["line2-impact"]["path"])
    impact.update(id=RULES["impact-rule"], label="Tool incidents of the line with four tools", evidenceRefs=evidence, incidentScope=list(PATHS.values()),
                  attributionRuleRef={"id": rule["id"], "version": rule["version"]})
    put(entries["line2-impact"], impact)

    write(out / "proposal.json", proposal | {"id": "line4-workspace", "files": sorted(files, key=lambda f: (f["kind"], f["id"]))})
    connection = next(c for c in submission["context"]["connections"] if c["equipmentInstanceId"] == "nutrunner1")
    context = {**submission["context"], "equipment": [{"id": n["equipmentInstanceId"], "label": n["label"]} for n in nodes],
               "connections": [{**connection, "id": f"sim-opcua-{t}", "equipmentInstanceId": t} for t in TOOLS]}
    sha = digest(out / "proposal.json")
    write(out / "submission.json", submission | {"id": "line4-1.0.0", "streamId": STREAM, "version": RELEASE[1], "proposalSha256": sha, "workspaceSha256": sha, "context": context})


def publish(gates, source, work, registry):
    """Returns the file with the two keys that whoever judges trusts."""
    def java(*argv):
        done = subprocess.run(["java", "-cp", str(gates), *map(str, argv)], capture_output=True, text=True, encoding="utf-8")
        if done.returncode:
            raise RuntimeError(f"{argv[:3]}: {done.stdout}{done.stderr}")
        return done.stdout

    people = ("proposer", "approver")
    (registry / "identity").mkdir(parents=True)
    lines = [java("yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", work / "keys").splitlines()[0] for who in people]
    trusted = registry / "identity/authorized-keys.jsonl"
    trusted.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    write(registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
        {"id": f"{who}-{action}", "principal": who, "action": action, "target": "mapping-publication", "kind": "mapping-release", "ref": STREAM}
        for who, action in zip(people, ("publish", "approve"))]})
    bundle(source, work / "bundle")
    signers = [x for flag, who in (("--by", "proposer"), ("--approved-by", "approver")) for x in (flag, who, f"{flag}-key", work / f"keys/{who}.key")]
    main = main_class(gates)
    java(main, "mapping", "approve", registry, work / "bundle", "approval-line4", *signers)
    java(main, "mapping", "publish", registry, work / "bundle", *RELEASE, "--approval", "approval-line4", *signers)
    return trusted


def main_class(gates):
    with zipfile.ZipFile(gates) as z:
        manifest = z.read("META-INF/MANIFEST.MF").decode()
    return next(line.split(": ")[1].strip() for line in manifest.splitlines() if line.startswith("Main-Class"))


if __name__ == "__main__":
    jar, payload, folder = map(Path, sys.argv[1:])
    folder.mkdir(parents=True)
    publish(jar, payload, folder, folder / "registry")
