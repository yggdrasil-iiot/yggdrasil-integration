"""E43: the inquiry of E42 reads what the state codes of the machines mean from approved releases instead of a table of its own.

    python scripts/lib/e43.py --src work/src --out work/e43 [--shifts 8] [--jobs 4]

Runs with an interpreter that has Tyr's requirements. The jar of Bifrost's gates must be built under <src>.

The shifts come from the test plant of blind3/ with a seed of this gate. In most of them a code changes its meaning during the shift.
For every shift:

  1. Tyr makes the definitions of the five stations from an equipment type: raw code -> value, and value -> state of OPC 40001-1.
  2. Bifrost approves and publishes them. When a code changes its meaning, the type gets a new version and a second release follows.
  3. The folder that the inquiry gets has no codes.csv. It has in-force.csv: which release the site used from when on.
  4. The inquiry verifies the registry, follows the releases back from the signed head, and reads the meanings from the definitions.
     Its answers must be those that it gives with the table of the test plant.

Then what must not pass: a new meaning under the old version of a definition, a code without a meaning, a published definition that was
edited, and an inquiry that only knows the newest release.
"""

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lib"))
import flow  # noqa: E402

SEED, LINE, STREAM = "e43-approved-meanings", 80, "hidden-line"
STATIONS = ("S1", "S2", "S3", "S4", "S5")
STANDARD = "OPC 40001-1 MachineryItemState"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.write_text(json.dumps(value, indent=1), encoding="utf-8", newline="\n")


def table(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write(path, head, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([head, *rows])


def call(*argv, ok=(0,)):
    done = subprocess.run([str(x) for x in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if done.returncode not in ok:
        raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}\n{done.stdout[-3000:]}{done.stderr[-3000:]}")
    return done


class Approved(flow.Shift):
    """The inquiry with the meanings of approved releases. rows("codes") is the only thing that is different."""

    def __init__(self, folder, meanings):
        self.meanings = meanings
        super().__init__(folder)

    def rows(self, name):
        return self.meanings if name == "codes" else super().rows(name)


class Site:
    """The governance of one line: Tyr's workspace, Bifrost's registry, and the keys of two people."""

    def __init__(self, src, folder):
        self.jar, self.tyr, self.folder = src / "bifrost/gates/target/bifrost-gates.jar", src / "tyr", folder
        self.inputs, self.registry, self.keys = (folder / n for n in ("inputs", "registry", "keys"))
        for d in (self.inputs, self.registry / "identity", self.keys):
            d.mkdir(parents=True)
        keys = [call("java", "-cp", self.jar, "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", self.keys).stdout.splitlines()[0]
                for who in ("proposer", "approver")]
        (self.registry / "identity/authorized-keys.jsonl").write_text("\n".join(keys) + "\n", encoding="utf-8", newline="\n")
        save(self.registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": a, "principal": w, "action": a, "target": "mapping-publication", "kind": "mapping-release", "ref": STREAM}
            for w, a in (("proposer", "publish"), ("approver", "approve"))]})

    def gates(self, *argv, ok=(0,)):
        return call("java", "-jar", self.jar, "mapping", *argv, ok=ok)

    def signers(self):
        return ("--by", "proposer", "--by-key", self.keys / "proposer.key", "--approved-by", "approver", "--approved-by-key", self.keys / "approver.key")

    def describe(self, meaning, version):
        """The equipment type and the register: every station reports the same codes."""
        value = {code: f"C{code}" for code in sorted(meaning)}
        no_unit = {"status": "not-applicable"}
        save(self.inputs / "station.type.json", {
            "kind": "equipment-type", "schemaVersion": "1.0.0", "id": "station", "version": version, "evidence": f"State codes of the test plant, edition {version}",
            "semanticDefinition": {"kind": "semantic-definition", "schemaVersion": "2.34.0", "id": "station-model", "version": version, "members": [{
                "memberId": "state", "name": "State", "semanticId": "urn:yggdrasil:e43:station-state", "description": "State of the station as its controller names it",
                "valueType": "String", "unit": no_unit, "role": "status", "range": None,
                "states": {"standard": STANDARD, "entries": [{"value": value[c], "state": meaning[c]} for c in sorted(meaning)]}}]},
            "temporalPolicy": {"timestampBasis": "source", "maxAgeMs": 5000, "maxSkewMs": 0, "uncertainInput": "reject", "missingInput": "reject", "badInput": "propagate", "assembly": "latest"},
            "signals": [{"id": "state", "memberId": "state", "nodeSuffix": ".State", "valueType": "Int32", "inputStage": "already-engineered", "unit": no_unit,
                         "transform": [{"op": "enum-map", "entries": [{"raw": c, "value": value[c]} for c in sorted(meaning)], "onUnknown": "bad-quality"}]}],
            "workOrderMethod": None})
        save(self.inputs / "setup.json", {
            "kind": "line-setup", "schemaVersion": "1.0.0", "streamId": STREAM, "hierarchyId": "test-plant", "label": "Test plant", "reviewer": "line-engineer", "origin": "synthetic",
            "register": {"path": "register.csv", "capturedAt": "2026-12-31T00:00:00Z"}, "types": ["station.type.json"],
            "servers": [{"id": "plc", "label": "Line controller", "accessProfileRef": "s7-1500-opcua-v1", "namespaceUri": "urn:yggdrasil:e43:plc", "certificate": None}], "command": None})
        write(self.inputs / "register.csv", "equipmentInstanceId,label,equipmentLevel,parent,type,server,nodePrefix,overrides,hold".split(","),
              [["test-site", "Test site", "SITE_1"] + [""] * 6, [STREAM, "Line", "PRODUCTIONLINE_5", "test-site"] + [""] * 5,
               *([s.lower(), f"Station {s}", "WORKUNIT_11", STREAM, f"station@{version}", "plc", s, "", ""] for s in STATIONS)])

    def onboard(self, verb, *argv, ok=(0,)):
        return call(sys.executable, self.tyr / "backend/line_onboarding.py", verb, "--db", self.folder / "line.sqlite3", *argv, ok=ok)

    def submit(self, name):
        setup = ("--setup", self.inputs / "setup.json")
        plan = json.loads(self.onboard("plan", *setup).stdout)
        self.onboard("apply", *setup, "--plan-sha256", plan["planSha256"])
        done = json.loads(self.onboard("submit", "--id", name, "--by", "proposer", "--bifrost-jar", self.jar, "--mapping-registry", self.registry).stdout)
        if done["preflightFindings"]:
            raise RuntimeError(f"Tyr finds {done['preflightFindings']}")
        return Path(done["path"])

    def publish(self, bundle, version):
        self.gates("approve", self.registry, bundle, f"approval-{version}", *self.signers())
        self.gates("publish", self.registry, bundle, "line-states", version, "--approval", f"approval-{version}", *self.signers())

    def releases(self):
        """Bifrost verifies the signed head and the whole history. Then every release from the head back, newest first, by the digests that they name."""
        self.gates("verify-head", self.registry, STREAM)
        self.gates("catalog", self.registry)
        pin, out = json.loads(self.gates("status", self.registry, STREAM).stdout.splitlines()[-1])["head"], []
        while pin:
            folder = self.registry / "mappings/releases" / pin["id"] / pin["version"]
            if digest(folder / "release.json") != pin["sha256"]:
                raise RuntimeError(f"release {pin['version']} is not the one that was named")
            out.append((pin, folder / "payload"))
            pin = load(folder / "release.json")["baseRelease"]
        return out


def meanings(payload):
    """raw code -> state, as the definitions of a release say it. All five stations must say the same, because the table of the inquiry has no station."""
    documents = [load(payload / e["path"]) for e in load(payload / "proposal.json")["files"]]
    models = {(d["id"], d["version"]): d for d in documents if d["kind"] == "semantic-definition"}
    targets = {(d["id"], d["version"]): d for d in documents if d["kind"] == "target-instance"}
    told = {}
    for d in documents:
        if d["kind"] != "mapping-set":
            continue
        model = targets[d["targetInstanceRef"]["id"], d["targetInstanceRef"]["version"]]["semanticDefinitionRef"]
        members = {m["memberId"]: m for m in models[model["id"], model["version"]]["members"]}
        for m in d["mappings"]:
            states = members[m["memberPath"][0]["memberId"]].get("states")
            if states:
                state = {e["value"]: e["state"] for e in states["entries"]}
                told[d["equipmentInstanceId"]] = {e["raw"]: state[e["value"]] for t in m["transform"] if t["op"] == "enum-map" for e in t["entries"]}
    if sorted(told) != [s.lower() for s in STATIONS] or any(t != told["s1"] for t in told.values()):
        raise RuntimeError(f"the stations {sorted(told)} do not all have the same meanings")
    return told["s1"]


def approved(site, folder, newest=False):
    """The rows that codes.csv would have, from the releases and the site's own record of when each came into force."""
    force = {r["sha256"]: r["from"] for r in table(folder / "in-force.csv")}
    releases = site.releases()[::-1]
    if len(force) != len(releases) or any(pin["sha256"] not in force for pin, _ in releases):
        raise RuntimeError("the releases in force and the releases of the registry differ")
    first = force[releases[0][0]["sha256"]]
    return [{"version": pin["version"], "code": code, "state": state, "from": first if newest else force[pin["sha256"]]}
            for pin, payload in (releases[-1:] if newest else releases) for code, state in meanings(payload).items()]


def altered(bundle, to, kinds, change):
    """A copy of a submission with documents changed and every digest made right again, as someone without Tyr could send it."""
    shutil.copytree(bundle, to)
    proposal = load(to / "proposal.json")
    for e in proposal["files"]:
        if e["kind"] in kinds:
            d = load(to / e["path"])
            change(e, d)
            save(to / e["path"], d)
        e["sha256"] = digest(to / e["path"])
    save(to / "proposal.json", proposal)
    submission = load(to / "submission.json")
    submission["proposalSha256"] = submission["workspaceSha256"] = digest(to / "proposal.json")
    save(to / "submission.json", submission)
    return to


def refused(site, bundle):
    done = site.gates("approve", site.registry, bundle, "approval-altered", *site.signers(), ok=range(1, 256))
    return (done.stdout + done.stderr).strip()[-600:]


def shift(src, out, records):
    name, work = records.name, out / "sites" / records.name
    site, codes, folder = Site(src, work), table(records / "codes.csv"), work / "records"
    shutil.copytree(records, folder)
    (folder / "codes.csv").unlink()
    editions, bundles = sorted({(int(r["version"]), r["from"]) for r in codes}), []
    if len(editions) > 2:
        raise RuntimeError("the test plant changes the meanings once in a shift at most")
    for n, (edition, _) in enumerate(editions):
        site.describe({r["code"]: r["state"] for r in codes if int(r["version"]) == edition}, f"1.{n}.0")
        bundles.append(site.submit(f"states-{n + 1}"))
        site.publish(bundles[-1], f"1.{n}.0")
    write(folder / "in-force.csv", ("release", "version", "sha256", "from"),
          [(pin["id"], pin["version"], pin["sha256"], since) for (pin, _), (_, since) in zip(site.releases()[::-1], editions)])
    right, mine = flow.Shift(records).answers(), Approved(folder, approved(site, folder)).answers()
    result = {"shift": name, "releases": len(editions), "questions": len(right), "different": sum(a != b for a, b in zip(right, mine)) + abs(len(right) - len(mine)),
              "meaningGiven": sum("meaning" in a[6].split() for a in mine)}
    if len(editions) == 2:
        newest = Approved(folder, approved(site, folder, newest=True)).answers()
        result["newestOnlyDifferent"] = sum(a != b for a, b in zip(right, newest))
        result["newestOnlyMeaningGiven"] = sum("meaning" in a[6].split() for a in newest)
    return result, site, bundles, folder


def mistakes(site, bundles, folder, out):
    """What must not pass, on a line whose codes changed their meaning."""
    def old_version(entry, d):  # the new meanings under the version that is already published
        if d["kind"] == "semantic-definition":
            d["version"] = entry["version"] = "1.0.0"
        else:
            d["semanticDefinitionRef"]["version"] = "1.0.0"

    def forgotten(_, d):
        d["members"][0]["states"]["entries"].pop()

    head = json.loads(site.gates("status", site.registry, STREAM).stdout.splitlines()[-1])["head"]
    told = {"sameVersion": None, "noMeaning": None}
    for key, kinds, change in (("sameVersion", ("semantic-definition", "target-instance"), old_version), ("noMeaning", ("semantic-definition",), forgotten)):
        bundle = altered(bundles[-1], out / f"altered-{key}", kinds, change)
        for name in ("proposal.json", "submission.json"):  # the base is the head of now, so that nothing but the change is wrong
            d = load(bundle / name)
            d["baseRelease"] = head
            save(bundle / name, d)
        s = load(bundle / "submission.json")
        s["id"], s["proposalSha256"], s["workspaceSha256"] = f"altered-{key.lower()}", digest(bundle / "proposal.json"), digest(bundle / "proposal.json")
        save(bundle / "submission.json", s)
        told[key] = refused(site, bundle)
    model = json.loads((site.inputs / "station.type.json").read_text(encoding="utf-8"))
    model["semanticDefinition"]["members"][0]["states"]["entries"][0]["state"] = "NotAvailable" if model["semanticDefinition"]["members"][0]["states"]["entries"][0]["state"] != "NotAvailable" else "Executing"
    save(site.inputs / "station.type.json", model)
    told["sameVersionInTyr"] = site.onboard("plan", "--setup", site.inputs / "setup.json", ok=(1,)).stderr.strip()
    published = next(p for p in (site.registry / "mappings/releases/line-states/1.0.0/payload").rglob("*.json") if load(p).get("kind") == "semantic-definition")
    published.write_bytes(published.read_bytes().replace(b"NotExecuting", b"Executing", 1))
    try:
        approved(site, folder)
        told["editedDefinition"] = ""
    except RuntimeError as e:
        told["editedDefinition"] = str(e)[-600:]
    return told


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--shifts", type=int, default=8)
    p.add_argument("--jobs", type=int, default=4)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    a.out.mkdir(parents=True)
    call(sys.executable, ROOT / "blind3/plant/plant.py", "--seed", SEED, "--shifts", LINE, "--breached", 0, "--out", a.out / "plant", "--jobs", a.jobs)
    folders = sorted(d for d in (a.out / "plant/public/context").iterdir() if d.is_dir())
    asked = {r["shift"] for r in table(a.out / "plant/sealed/truth.csv") if "meaning" in r["codes"].split()}
    changed = [f for f in folders if f.name in asked]
    steady = [f for f in folders if len({r["version"] for r in table(f / "codes.csv")}) == 1]
    chosen = changed[:a.shifts - 2] + steady[:2]
    with ThreadPoolExecutor(a.jobs) as pool:
        done = list(pool.map(lambda f: shift(a.src, a.out, f), chosen))
    results = [d[0] for d in done]
    told = mistakes(*done[0][1:], a.out)
    for d in done:
        shutil.rmtree(d[1].keys)  # private keys live for this run only
    two = [r for r in results if r["releases"] == 2]
    checks = {
        "enough shifts with a change of meaning": len(two) == a.shifts - 2 and len(results) == a.shifts,
        "every answer is the one that the table of the test plant gives": all(r["different"] == 0 for r in results),
        "the change of meaning is given as a reason in every shift that has one": all(r["meaningGiven"] for r in two),
        "an inquiry that knows the newest release only misses that reason": all(r["newestOnlyMeaningGiven"] == 0 and r["newestOnlyDifferent"] for r in two),
        "Bifrost refuses a new meaning under the old version": "mapping.state-meaning-changed:station-model@1.0.0" in told["sameVersion"],
        "Tyr refuses it too": "changed without a new version" in told["sameVersionInTyr"],
        "Bifrost refuses a code without a meaning": "state.value-undeclared" in told["noMeaning"],
        "the inquiry stops at a published definition that was edited": bool(told["editedDefinition"]),
    }
    report = {"gate": "E43", "verdict": "PASS" if all(checks.values()) else "FAIL", "seed": SEED, "checks": checks, "shifts": results, "refusals": told,
              "questions": sum(r["questions"] for r in results), "releases": sum(r["releases"] for r in results)}
    save(a.out / "report.json", report)
    print(json.dumps(report, indent=1))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
