"""E36: the approval of a body shop is split into zones. Is every robot still judged by one release, and does every answer name it?

    python scripts/lib/e36.py --src work/src --python <interpreter with the oracle> --out work/e36
        [--telemetry-port 1901] [--sim-port 48421] [--kafka-port 9101]    # each port and the one after it

Runs with an interpreter that has Sindri installed. Bifrost, Muninn and Forseti must be built under <src>. A body shop has far more
robots than one person can answer for, so each zone gets a release, a rule and an approver of its own, and Sindri a release of the
whole plant (zones.py). Two zones are live, each with a stack like that of E33: the framing cell and the closure cell, four robots
each. Both simulators call their robots Robot1 to Robot4, and one Sindri permits the work of both.

  1. The framing zone and the closure zone run at the same time. The rule of the closure zone takes no incidents of robot 4.
  2. The framing zone's approver may not approve for the closure zone. While car 3 stands in the closure cell, its own approver
     approves version 1.1.0, which takes incidents of robot 4 too. The cell does not stop for it.
  3. What the closure cell sent is judged twice, by each of the two versions. A visit counts as judged by every release that was in
     force during it: cars 1 and 2 by the old one, car 4 and the return of car 1 by the new one, car 3 by both.
  4. Five robots are in doubt, two of them over a time that holds the change. Sindri holds every car that stood there, and lets a car
     go if every release that judges its visit says that the robot did not work on it. A release that refuses the incident gives no
     answer, so that car stays, even if the other version would clear it. Car 3 is suspect in both zones. Somebody checks the framing
     weld, and it stays held for the other.
  5. Another stream asks for the incidents of framing robot 1 as well. Bifrost refuses to approve it and names the stream that has them.
     Without them it is published. It still attributes that robot, with another version of the plant, and the audit here names both.
  6. A shop of 210 robots in six zones and a release for the whole are approved and published, and its audit has to come out empty.

The answers are written by hand in scenarios/e36-answers.json. They are worked out again from the recording, and each wrong way to do
that must give others.
"""

import argparse
import base64
import concurrent.futures
import copy
import datetime
import json
import pathlib
import shutil
import sys
import threading
import time

import e25
import e33
import zones
from e15 import now, read_lines
from e21 import digest
from e25 import ROOT, journal, load, tightenings, write
from e33 import unit

PROGRAMS = ("BW-10", "BW-11", "BW-21", "BW-22")  # the program each robot of the simulator has selected at the start
CELLS = {"framing": ("weld-cell", "weld", "weld-cell-results"), "closure": ("closure-cell", "closure", "closure-results")}
ROBOTS = {zone: [f"{prefix}-robot{n}" for n in (1, 2, 3, 4)] for zone, (_, prefix, _) in CELLS.items()}
RUNS = {"framing": ("framing", "1.0.0"), "closure1": ("closure", "1.0.0"), "closure2": ("closure", "1.1.0")}
LIVE = {"framing": ("framing",), "closure": ("closure1", "closure2")}  # each zone that runs, and the versions that judge it
CHANGE = "C3"  # the visit during which the closure zone's release changes
CARS = (1, 2, 3, 4, 5)
ANSWERS = {k: v for k, v in load(ROOT / "scenarios/e36-answers.json").items() if k != "description"}
VISITS = {v["visitId"]: int(v["unit"][4:]) for zone in LIVE for v in load(ROOT / f"scenarios/e36{zone}.json")["visits"]}
NO_PERMIT = {("C2", "closure-robot3")}
CHECKED = ("framing-tip", 3)  # somebody looked at this weld
PLANT, REWORK = "plant", "body-rework"
WHO = {"body-framing": "approver-framing", "body-closure": "approver-closure", REWORK: "approver-closure", PLANT: "approver"}
SHOP = {"underbody": (12, 5), "side": (16, 4), "framing": (4, 6), "respot": (8, 4), "closure": (4, 6), "finish": (1, 6)}  # cells, and robots in each


def stamp(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Plant:
    """What the zones share: the registry, the people who sign, and Sindri."""

    def __init__(self, a, runner):
        self.a, self.runner, self.lock, self.publishing, self.count = a, runner, threading.Lock(), threading.Lock(), 0
        self.work, self.registry = a.out / "plant", a.out / "plant/registry"
        self.jar = a.src / "bifrost/gates/target/bifrost-gates.jar"
        (self.registry / "identity").mkdir(parents=True)
        people = ("proposer", *dict.fromkeys(WHO.values()))
        lines = [runner("java", "-cp", self.jar, "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", self.work / "keys").stdout.splitlines()[0] for who in people]
        (self.registry / "identity/authorized-keys.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        self.allow(self.registry, WHO)
        self.shop = self.shop_of("1.7.0")

    def shop_of(self, version):
        cells = {cell: (ROBOTS[zone], [results]) for zone, (cell, _, results) in CELLS.items()}
        return zones.Shop(self.a.src / "tyr/fixtures/scene-binding/body-bundle", cells, version)

    @staticmethod
    def allow(registry, who):
        write(registry / "identity/activation-policy.json", {"version": "1.0.0", "default": "deny", "rules": [
            {"id": f"{action}-{stream}", "principal": person, "action": action, "target": "mapping-publication", "kind": "mapping-release", "ref": stream}
            for stream, approver in who.items() for person, action in (("proposer", "publish"), (approver, "approve"))]})

    def publish(self, shop, stream, version, approver=None, registry=None, **what):
        """Bundle, approval and publication. Returns what the refused approver was told, or None."""
        with self.publishing:
            return self.published(shop, stream, version, approver or WHO.get(stream, "approver"), registry or self.registry, **what)

    def published(self, shop, stream, version, approver, registry, **what):
        name = f"{stream}-{version}"
        head = registry / f"mappings/heads/{stream}.json"
        bundle = shop.bundle(self.work / f"bundle-{name}-{approver}", stream, version, base=load(head) if head.exists() else None, **what)
        sign = ("--by", "proposer", "--by-key", self.work / "keys/proposer.key", "--approved-by", approver, "--approved-by-key", self.work / f"keys/{approver}.key")
        done = self.runner("java", "-jar", self.jar, "mapping", "approve", registry, bundle, f"approval-{name}", *sign, ok=(0, 1, 2))
        if done.returncode:
            return (done.stdout + done.stderr).strip()
        self.runner("java", "-jar", self.jar, "mapping", "publish", registry, bundle, f"{stream}-rules", version, "--approval", f"approval-{name}", *sign)
        return None

    # -- Sindri ----------------------------------------------------------------------------------------

    def sindri(self, *verb, ok=(0,)):
        mappings = self.registry / "mappings"
        return self.runner(sys.executable, "-m", "sindri", "--data", self.work / "sindri", "--release", mappings / f"releases/{PLANT}-rules/1.0.0", "--approval",
                           mappings / f"attestations/approval-{PLANT}-1.0.0.dsse.json", "--trusted-keys", self.registry / "identity/authorized-keys.jsonl", *verb, ok=ok)

    def tell(self, *commands, ok=(0,)):
        """Both zones tell the one Sindri. Its clock never goes back."""
        with self.lock:
            lines = []
            for op, fields in commands:
                self.count += 1
                lines.append(json.dumps({"commandId": f"e36-{self.count:04d}", "receivedAt": now(), "op": op, **fields}) + "\n")
            path = self.work / "command.jsonl"
            path.write_text("".join(lines), encoding="utf-8", newline="\n")
            return self.sindri("apply", path, ok=ok)

    def orders(self):
        work = [{"equipment": zones.path_of(CELLS[z][0], r), "joiningProcessId": p} for z in CELLS for r, p in zip(ROBOTS[z], PROGRAMS)]
        self.tell(("define-product", {"model": "sedan", "operations": work}), ("receive-coils", {"happenedAt": now(), "epcList": ["urn:sindri:coil:C1"]}))
        for n in CARS:
            began = now()
            time.sleep(0.01)
            self.tell(("transform", {"startedAt": began, "happenedAt": now(), "station": zones.path_of("underbody-cell"), "inputEPCList": ["urn:sindri:coil:C1"], "inputQuantityList": [],
                                     "outputEPCList": ["urn:sindri:unit:" + unit(n)], "outputQuantityList": [], "model": "sedan"}),
                      ("create-order", {"orderId": f"WO-{n:03d}", "unitId": unit(n), "model": "sedan", "operations": work}), ("release-order", {"orderId": f"WO-{n:03d}"}))


class Zone(e33.E33):
    """One zone's live stack, on the release that is the head of its stream when it starts."""

    compared = (0, 1)

    def __init__(self, a, zone, offset):
        self.zone, self.version = zone, "1.0.0"
        cell, _, results = CELLS[self.zone]
        ports = {k: getattr(a, k) + offset for k in ("telemetry_port", "sim_port", "kafka_port")}
        super().__init__(argparse.Namespace(**{**vars(a), **ports, "out": a.out / "zones" / zone}))
        self.stream, self.station = f"body-{self.zone}", zones.path_of(cell)
        self.streams, self.rule = (self.stream,), f"{self.stream}-attribution@{self.version}"
        self.machines, self.results = [f"{self.station}:{r}" for r in ROBOTS[self.zone]], ((e33.RESULT_EDGE, f"{self.station}:{results}"),)
        self.plant, self.meanwhile = None, {}  # what happens beside the line once an arrival or departure was sent

    def on(self, plant):
        self.plant, self.registry = plant, plant.registry
        return self

    def identities(self):
        shutil.copyfile(self.registry / "identity/authorized-keys.jsonl", self.recording / "trusted-keys.jsonl")

    def publish_rules(self):
        """The release is there already."""

    def line(self, drive):
        for v in load(self.scenario)["visits"]:
            visit, at = v["visitId"], {"unitId": v["unit"], "station": self.station}
            e = self.sent(f"{visit}-arrive", drive)
            self.plant.tell(("arrive", {**at, "scannedAt": stamp(e["eventTime"])}),
                            *(("issue-permit", {"unitId": v["unit"], "equipment": m}) for m in self.machines if (visit, m.rpartition(":")[2]) not in NO_PERMIT))
            self.meanwhile.get(f"{visit}-arrive", bool)()
            e = self.sent(f"{visit}-depart", drive)
            self.plant.tell(("depart", {**at, "scannedAt": stamp(e["eventTime"])}))
            self.meanwhile.get(f"{visit}-depart", bool)()

    def produce(self):
        """Drives the zone and tells Sindri of its incidents. What the zone sent stays in its Kafka."""
        log = self.recording / "drive.jsonl"
        self.drive(log)
        for i in incidents(log):
            self.plant.tell(("report-incident", {"incidentId": i["incidentId"], "source": i["source"], "equipment": i["equipmentRef"], "kind": i["kind"], "evidenceRef": i["evidenceRef"],
                                                 **{k: stamp(i[k]) for k in ("detectedAt", "suspectFrom", "suspectTo")}}))
        time.sleep(self.tail / 1000 + 5)
        self.stop_bridge("bridge")

    def keep_registry(self, folder):
        with self.plant.publishing:
            shutil.copytree(self.registry, folder)
        return folder

    def judged_by(self, runs, registries):
        """One recording per version, made from the same topics. Forseti pins the head of a registry, so the old version is pinned from the registry as it was."""
        views = {}
        for run in runs:
            view = views[run] = copy.copy(self)
            view.version, view.recording = RUNS[run][1], self.recording.with_name(run)
            view.rule = f"{self.stream}-attribution@{view.version}"
            shutil.copytree(self.recording, view.recording)
            view.registry = shutil.copytree(registries[run], view.recording / "registry")
            view.where = ("--registry", view.registry, *self.where[2:])
            view.generation = view.seal(view.recording / "drive.jsonl", view.recording / "capture")
        for view in views.values():
            view.registry = self.registry
            view.judge(view.recording / "drive.jsonl", view.recording / "capture", generation=view.generation)
        return {run: view.recording for run, view in views.items()}


def stack(a, zone, offset):
    return type("E36" + zone, (Zone,), {})(a, zone, offset)


# -- the run --------------------------------------------------------------------------------------------


def story(a, recording):
    steps, zone, judged = {"begun": now()}, {}, {}
    both = concurrent.futures.ThreadPoolExecutor(2)
    try:
        zone["framing"], zone["closure"] = stack(a, "framing", 0), stack(a, "closure", 1)
        plant = Plant(a, zone["framing"].run)
        framing, closure, third = zone["framing"].on(plant), zone["closure"].on(plant), ROBOTS["closure"][:3]
        plant.publish(plant.shop, PLANT, "1.0.0", plant=True)
        plant.publish(plant.shop, "body-framing", "1.0.0", cells=["weld-cell"])
        plant.publish(plant.shop, "body-closure", "1.0.0", cells=["closure-cell"], judged=third)
        list(both.map(lambda z: z.up(), (framing, closure)))
        plant.orders()
        before = closure.keep_registry(a.out / "plant/registry-before")

        def frame():
            framing.produce()
            judged.update(framing.judged_by(LIVE["framing"], {"framing": framing.keep_registry(a.out / "plant/registry-framing")}))

        def refuse():
            steps["refusedApproval"] = plant.publish(plant.shop, "body-closure", "1.1.0", approver="approver-framing", cells=["closure-cell"])

        def change():
            plant.publish(plant.shop, "body-closure", "1.1.0", cells=["closure-cell"])
            steps["changed"] = now()

        first = both.submit(frame)
        while "F2-depart" not in (log.read_text(encoding="utf-8") if (log := framing.recording / "drive.jsonl").exists() else ""):
            if first.done():
                first.result()
            time.sleep(0.5)
        closure.meanwhile = {"C2-depart": refuse, f"{CHANGE}-arrive": change}
        closure.produce()
        judged.update(closure.judged_by(LIVE["closure"], {"closure1": before, "closure2": closure.keep_registry(a.out / "plant/registry-after")}))
        first.result()

        for z in zone.values():
            z.down()
        for name, folder in judged.items():
            shutil.move(folder, recording / name)
        shutil.copytree(plant.registry, recording / "registry")
        plant.sindri("export", "--out", recording / "sindri")
        release_cars(plant, recording, steps)
        for folder in ("sindri", "registry"):
            shutil.rmtree(recording / folder)
        plant.sindri("export", "--out", recording / "sindri")
        rework = {"cells": ["weld-cell"], "only": ROBOTS["framing"][:1]}
        steps["refusedClaim"] = plant.publish(plant.shop_of("1.7.1"), REWORK, "1.0.0", judged=ROBOTS["framing"][:1], **rework)
        steps["withoutTheClaim"] = plant.publish(plant.shop_of("1.7.1"), REWORK, "1.0.1", judged=(), **rework)
        shutil.copytree(plant.registry, recording / "registry")
        steps["ended"] = now()
        write(recording / "steps.json", steps)
        write(recording / "shop.json", whole_shop(plant))
    finally:
        for z in zone.values():
            z.down()
        both.shutdown()
        shutil.rmtree(a.out / "plant/keys", ignore_errors=True)


def release_cars(plant, recording, steps):
    """What a site would do with the answers: let the cars go of which every release that judges them says that the robot did not work on them."""
    for name, i in asked(recording).items():
        for n in i["spared"]:
            plant.tell(("clear-unit", {"incidentId": name, "unitId": unit(n), "evidenceRef": f"urn:forseti:affected:{'+'.join(i['by'][n]).replace(' ', ':')}:{name}:{unit(n)}"}))
    name, n = CHECKED
    plant.tell(("clear-unit", {"incidentId": name, "unitId": unit(n), "evidenceRef": "urn:example:check:framing-weld"}))
    steps["holds"] = {i: json.loads(plant.sindri("hold", i).stdout) for i in ANSWERS["incidents"]}
    steps["ship"] = {}
    for n in CARS:
        plant.tell(("end-order", {"orderId": f"WO-{n:03d}"}))
        steps["ship"][str(n)] = plant.tell(("ship", {"unitId": unit(n), "happenedAt": now()}), ok=(0, 1)).stderr.strip()


def whole_shop(plant):
    """210 robots in six zones. The files are too many for the recording, so what they came to is written down."""
    registry = plant.work / "registry-210"
    shutil.copytree(plant.registry / "identity", registry / "identity")
    cells = {f"{z}-s{i}": ([f"{z}-s{i}-r{k}" for k in range(1, n + 1)], []) for z, (m, n) in SHOP.items() for i in range(1, m + 1)}
    streams = {f"shop-{z}": [c for c in cells if c.startswith(z + "-")] for z in SHOP}
    plant.allow(registry, dict.fromkeys(("shop", *streams), "approver"))
    shop, found = zones.Shop(plant.a.src / "tyr/fixtures/scene-binding/body-bundle", cells, "2.0.0", without=ROBOTS["framing"]), {}
    refused = [plant.publish(shop, "shop", "1.0.0", registry=registry, plant=True)]
    for stream, own in streams.items():
        began = time.monotonic()
        refused.append(plant.publish(shop, stream, "1.0.0", registry=registry, cells=own))
        payload = registry / f"mappings/releases/{stream}-rules/1.0.0/payload"
        files = [p for p in payload.rglob("*") if p.is_file()]
        found[stream] = {"cells": len(own), "robots": sum(len(cells[c][0]) for c in own), "files": len(files), "bytes": sum(p.stat().st_size for p in files),
                         "seconds": round(time.monotonic() - began, 1)}
    split = dict.fromkeys(streams)
    left_out = {k: v for k, v in split.items() if k != "shop-respot"}
    return {"refused": [r for r in refused if r], "zones": found, "robots": len(zones.claims(registry / "mappings", "shop", split)),
            "audit": zones.audit(registry / "mappings", "shop", split), "auditWithoutRespot": len(zones.audit(registry / "mappings", "shop", left_out))}


# -- the answers, from the recording alone ----------------------------------------------------------------


WRONG = ("one-zone-speaks-for-the-plant", "a-refusal-is-no-impact", "the-newest-release-judges-everything", "the-release-at-departure-judges-the-visit",
         "the-release-at-the-start-judges-the-incident", "any-release-that-answers-will-do", "the-robot-number-is-the-robot", "in-the-plant-is-judged",
         "the-first-claim-wins", "suspect-twice-is-two-cars", "cleared-once-is-cleared", "all-visits-of-a-car-are-one")


def number(unit_id):
    return int(unit_id[4:])


def incidents(log):
    return [e for x in read_lines(log) for e in x["sent"] if "incidentId" in e]


def release_of(folder):
    rule = load(folder / "capture/manifest.json")["rule"]
    return f"{rule['releaseId']} {rule['version']}"


def occupancy(folder):
    """Sindri's visits: the zone, the visit of the driver, the car, and from when to when."""
    known, found = [x["data"] for x in read_lines(folder / "sindri/occupancy.jsonl")], {}
    arrived = {(e["unitId"], e["readPoint"], e["eventTime"]): e["eventId"] for e in known if e["bizStep"].endswith(":arriving")}
    for zone, runs in LIVE.items():
        for e in (e for x in read_lines(folder / runs[0] / "drive.jsonl") for e in x["sent"] if "bizStep" in e):
            visit = found.setdefault(e["eventId"].partition("-")[0], {"zone": zone, "car": number(e["unitId"]), "station": e["readPoint"]})
            if e["bizStep"].endswith(":arriving"):
                visit.update(start=e["eventTime"], event=arrived[e["unitId"], e["readPoint"], e["eventTime"]])
            else:
                visit["end"] = e["eventTime"]
    return found


def changed_at(folder):
    """When the closure zone's second version was signed as the head of its stream."""
    head = json.loads(base64.b64decode(load(folder / "registry/mappings/head-attestations/body-closure.dsse.json")["payload"]))["predicate"]
    if (head["headVersion"], head["previous"]["release"]["version"], head["release"]["version"]) != (2, RUNS["closure1"][1], RUNS["closure2"][1]):
        raise RuntimeError("the closure zone did not go from its first version to its second")
    return datetime.datetime.fromisoformat(head["signedAt"]).timestamp() * 1000


def in_force(folder, zone, start, end):
    """The runs whose release was in force at some time from start to end."""
    if len(LIVE[zone]) == 1:
        return list(LIVE[zone])
    old, new = LIVE[zone]
    return [old] * (start < changed_at(folder)) + [new] * (end > changed_at(folder))


def judges(folder, wrong=None):
    """The runs that judge each visit."""
    found = {k: in_force(folder, v["zone"], v["start"], v["end"]) for k, v in occupancy(folder).items()}
    if wrong == "the-newest-release-judges-everything":
        return {k: list(LIVE[v["zone"]][-1:]) for k, v in occupancy(folder).items()}
    return {k: runs[-1:] for k, runs in found.items()} if wrong == "the-release-at-departure-judges-the-visit" else found


def asked(folder, wrong=None):
    """Each incident: the cars that stood there, the releases that judge them, what those answered, and what follows for each car."""
    found, stood, by = {}, occupancy(folder), judges(folder, wrong)
    said = {run: {b["identity"]["incidentId"]: b["reason"] for _, b in journal(folder / run, "forseti.dispositions-stage2")} for run in RUNS}
    sets = {run: {k["incidentId"]: b for k, b in journal(folder / run, "forseti.affected-sets")} for run in RUNS}

    def answer(run, name, n):
        """What this release says of this car: SEEN, OUT, or None where it says nothing that holds."""
        if wrong == "one-zone-speaks-for-the-plant" and run != "framing":
            return e25.OUT
        if said[run][name] != "accepted":
            return e25.OUT if wrong == "a-refusal-is-no-impact" else None
        status = {number(u["unitId"]): u["status"] for u in sets[run][name]["units"]}.get(n)
        return status if status == e25.SEEN or status == e25.OUT and sets[run][name]["coverage"]["settled"] else None

    for zone, runs in LIVE.items():
        for i in incidents(folder / runs[0] / "drive.jsonl"):
            name, cars = i["incidentId"], {}
            for visit, v in stood.items():
                if v["station"] == i["stationRef"] and v["start"] < i["suspectTo"] and v["end"] > i["suspectFrom"]:
                    cars.setdefault(v["car"], set()).update(by[visit])
            if wrong == "the-release-at-the-start-judges-the-incident":
                cars = dict.fromkeys(cars, in_force(folder, zone, i["suspectFrom"], i["suspectFrom"]))
            if wrong == "any-release-that-answers-will-do":
                cars = {n: [r for r in runs if said[r][name] == "accepted"][-1:] or asking for n, asking in cars.items()}
            told = {n: {answer(run, name, n) for run in asking} for n, asking in cars.items()}
            found[name] = {"held": sorted(cars), "answers": {release_of(folder / r): said[r][name] for r in runs if any(r in x for x in cars.values())},
                           "affected": sorted(n for n, x in told.items() if e25.SEEN in x), "spared": sorted(n for n, x in told.items() if x == {e25.OUT}),
                           "unanswered": sorted(n for n, x in told.items() if None in x and e25.SEEN not in x),
                           "by": {n: [release_of(folder / r) for r in runs if r in x] for n, x in cars.items()}}
    return found


def worked_out(folder, wrong=None):
    mappings, stood, by = folder / "registry/mappings", occupancy(folder), judges(folder, wrong)
    permits, welds = {}, {}
    visit_of = {v["event"]: k for k, v in stood.items()}

    def key(visit, robot):
        car = stood[visit]["car"]
        if wrong == "all-visits-of-a-car-are-one":
            visit = [v for v in stood if stood[v]["car"] == car and stood[v]["station"] == stood[visit]["station"]]
        elif wrong == "the-robot-number-is-the-robot":
            visit = [v for v in stood if stood[v]["car"] == car]
        else:
            visit = [visit]
        return [(v, CELLS[stood[v]["zone"]][1] + robot[robot.index("-robot"):]) for v in visit]

    for p in read_lines(folder / "sindri/permits.jsonl"):
        for k in key(visit_of[p["data"]["arrivalEventId"]], p["data"]["equipment"].rpartition(":")[2]):
            permits.setdefault(k, p)
    for run in RUNS:
        for w in tightenings(folder / run):
            visit = w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0]
            for k in key(visit, "-robot" + w["ToolId"].removeprefix("Robot")) if run in by[visit] else ():
                welds.setdefault(k, {})[RUNS[run][0], w["SequenceNumber"]] = w  # two versions may both have judged it
    robots = {v: {} for v in VISITS}
    for v, robot in sorted({*permits, *welds}):
        robots[v][robot] = e33.verdict(permits.get((v, robot)), list(welds.get((v, robot), {}).values()))

    found, cars = {}, {str(n): set() for n in CARS}
    for name, i in asked(folder, wrong).items():
        found[name] = {k: v for k, v in i.items() if k != "by"}
        for n in i["held"]:
            if n not in i["spared"] and (name, n) != CHECKED:
                cars[str(n)].add(name)
            elif wrong == "cleared-once-is-cleared":
                cars[str(n)].add("free")
    if wrong == "cleared-once-is-cleared":
        cars = {n: set() if "free" in names else names for n, names in cars.items()}
    suspects = [n for i in found.values() for n in i["affected"]]

    split = {name: zones.audit(mappings, PLANT, streams) for name, streams in {
        "first": {"body-framing": "1.0.0", "body-closure": "1.0.0"}, "then": {"body-framing": None, "body-closure": None},
        "overlap": {"body-framing": None, "body-closure": None, REWORK: None}}.items()}
    if wrong == "in-the-plant-is-judged":
        split = {k: [x for x in v if "nobody" not in x] for k, v in split.items()}
    if wrong == "the-first-claim-wins":
        split = {k: [x for x in v if " and " not in x] for k, v in split.items()}
    return {"split": split, "judgedWith": {v: [release_of(folder / run) for run in runs] for v, runs in by.items()}, "robots": robots, "incidents": found,
            "cars": {n: sorted(x) for n, x in cars.items()}, "suspectCars": len(suspects) if wrong == "suspect-twice-is-two-cars" else len(set(suspects))}


def zone_checks(a, folder, run):
    """What E33 asks of its one cell, asked of a zone."""
    zone, version = RUNS[run]
    welds, compared, captured = tightenings(folder), load(folder / "compare.json"), load(folder / "capture-report.json")
    coverage = [b for k, b in e25.joining_rows(folder).values() if k["kind"] == "coverage"]
    lineage = e25.Lineage(a, folder, "--trace", unit(VISITS[{"framing": "F1", "closure1": "C1", "closure2": "C3"}[run]]))
    # Forseti's capture carries what the driver expects, and it expects that every incident is taken. Where the zone refuses one, that has to be all that differs.
    refused = [b["identity"]["incidentId"] for _, b in journal(folder, "forseti.dispositions-stage2") if b["reason"] != "accepted"]
    truth = compared["groundTruth"]
    as_expected = compared["outcome"] == "equal" and truth["ok"] is True if not refused else truth["problems"] == 2 * len(refused) and all(any(f'"{n}"' in x or f" {n} " in x for n in refused) for x in truth["problemExamples"]) \
        and any("[rejected outside-incident-scope], expected accepted" in x for x in truth["problemExamples"])
    takes = {"closure1": {"closure-tip"}}.get(run, {i["incidentId"] for i in incidents(folder / "drive.jsonl")})
    return {
        "every-weld-is-given-to-the-visit-of-its-body": len(welds) >= 15 and all(w["row"]["state"] == "attributed"
            and unit(VISITS[w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0]]) == w["VehicleId"] for w in welds),
        "no-weld-is-missing": [int(w["SequenceNumber"]) for w in welds] == list(range(1, len(welds) + 1)) and len(coverage) == 1 and coverage[0]["sequenceGaps"] == [],
        "the-oracle-agrees": (compared["accepted"], compared["differences"], compared["oracleDigestMismatches"]) == (True, 0, 0)
            and compared["cuts"] == compared["cutsCompared"] > 0 and as_expected,
        "only-incidents-outside-the-rule-were-refused": {i["incidentId"] for i in incidents(folder / "drive.jsonl")} - set(refused) == takes,
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0 and captured["counts"]["ot.messages"] > 1000,
        "the-lineage-leads-to-this-release": lineage.code == 0 and all(x in lineage.said for x in (f"body-{zone}-rules {version}", f"signed head body-{zone}")),
    }


def check(a, folder):
    steps, shop, answers = load(folder / "steps.json"), load(folder / "shop.json"), worked_out(folder)
    others = {w: worked_out(folder, w) for w in WRONG}
    said = {n: [] if text == "1 recorded" else ["held"] if "is held for incident" in text else [text] for n, text in steps["ship"].items()}
    holds = {i: {"held": sorted(map(number, h["units"])), "left": sorted(number(u) for u in h["units"] if u not in h.get("cleared", []))} for i, h in steps["holds"].items()}
    numbers = {run: {w["SequenceNumber"] for w in tightenings(folder / run)} for run in RUNS}
    stood, changed = occupancy(folder), changed_at(folder)
    given = {run: {w["SequenceNumber"]: w["row"]["attributedTo"]["arrivalEventId"] for w in tightenings(folder / run)} for run in LIVE["closure"]}
    return {
        **{f"the-{k}-are-those-of-the-answers": answers[k] == ANSWERS[k] for k in ANSWERS},
        **{f"wrong-way-{w}": x != ANSWERS for w, x in others.items()},
        "each-wrong-way-is-another": len({json.dumps(x, sort_keys=True) for x in others.values()}) == len(WRONG),
        "sindri-holds-the-same-cars": all(holds[i]["held"] == x["held"] for i, x in ANSWERS["incidents"].items())
            and {str(n): sorted(i for i in holds if n in holds[i]["left"]) for n in CARS} == ANSWERS["cars"],
        "only-the-cars-nobody-holds-left": said == {n: ["held"] if x else [] for n, x in ANSWERS["cars"].items()},
        "another-zones-approver-was-refused": "mapping.approve-denied" in (steps["refusedApproval"] or ""),
        "a-second-judge-was-refused": f"mapping.incident-scope-taken:{zones.path_of('weld-cell', 'weld-robot1')} is judged by stream body-framing" in (steps["refusedClaim"] or "")
            and steps["withoutTheClaim"] is None,
        "the-zones-give-out-the-same-numbers": bool(numbers["framing"] & numbers["closure1"]),
        "both-zones-worked-at-the-same-time": any(x["start"] < y["end"] and y["start"] < x["end"] for x in stood.values() if x["zone"] == "framing" for y in stood.values() if y["zone"] == "closure"),
        "the-release-changed-while-a-car-stood-there": [k for k, v in stood.items() if v["zone"] == "closure" and v["start"] < changed < v["end"]] == [CHANGE]
            and datetime.datetime.fromisoformat(steps["changed"]).timestamp() * 1000 < stood[CHANGE]["end"],
        "both-versions-judged-the-same-messages": given["closure1"] == given["closure2"]
            and len({json.dumps(load(folder / run / "capture-report.json")["terminalOffsets"], sort_keys=True) for run in LIVE["closure"]}) == 1,
        "210-robots-have-one-judge-each": shop["refused"] == [] and shop["audit"] == [] and shop["robots"] == 210
            and [z["robots"] for z in shop["zones"].values()] == [m * n for m, n in SHOP.values()],
        "a-forgotten-zone-is-found": shop["auditWithoutRespot"] == 2 * SHOP["respot"][0] * SHOP["respot"][1],
        **{f"{run}-{k}": v for run in RUNS for k, v in zone_checks(a, folder / run, run).items()},
    }


def controls(recording, out):
    """An answer has to change on a copy with one thing changed."""
    def edit(path, old, new):
        def damage(folder):
            files = [p for p in sorted(folder.glob(path)) if old in p.read_text(encoding="utf-8")]
            for p in files:
                p.write_text(p.read_text(encoding="utf-8").replace(old, new), encoding="utf-8", newline="\n")
            if not files:
                raise RuntimeError(f"nothing to change in {path}")
        return damage

    def later(folder):
        path = folder / "registry/mappings/head-attestations/body-closure.dsse.json"
        head = load(path)
        said = json.loads(base64.b64decode(head["payload"]))
        said["predicate"]["signedAt"] = stamp(occupancy(folder)[CHANGE]["end"] + 1000)
        write(path, {**head, "payload": base64.b64encode(json.dumps(said).encode()).decode()})

    path = zones.path_of("closure-cell", "closure-robot4")
    cases = {
        "a-robot-was-taken-out-of-a-rule": (edit("registry/mappings/releases/body-closure-rules/1.1.0/payload/impact-rules/0.json", path, path + "x"), "split"),
        "the-refused-incident-was-accepted": (edit("closure1/judged/journals/forseti.dispositions-stage2/*.jsonl", "outside-incident-scope", "definition-mismatch"), "incidents"),
        "a-run-names-the-other-version": (edit("closure1/capture/manifest.json", '"version": "1.0.0"', '"version": "1.1.0"'), "judgedWith"),
        "the-release-changed-after-the-car-had-left": (later, "judgedWith"),
        "a-permit-names-another-program": (edit("sindri/permits.jsonl", "BW-22", "BW-99"), "robots"),
    }

    def run(name):
        damage, part = cases[name]
        shutil.copytree(recording, out / name)
        damage(out / name)
        said = worked_out(out / name)[part]
        shutil.rmtree(out / name)
        return "control-" + name, said != ANSWERS[part]

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        return dict(pool.map(run, cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--telemetry-port", type=int, default=1901)
    p.add_argument("--sim-port", type=int, default=48421)
    p.add_argument("--kafka-port", type=int, default=9101)
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    recording = a.out / "recording"
    recording.mkdir(parents=True)
    story(a, recording)
    files = {p.relative_to(recording).as_posix(): digest(p) for p in sorted(recording.rglob("*")) if p.is_file()}
    write(recording / "recording.json", {"id": "E36", "files": files})
    cases = {**check(a, recording), **controls(recording, a.out / "controls")}
    outcome = all(v is True for v in cases.values())
    report = {"id": "E36", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "answers": worked_out(recording), "shop": load(recording / "shop.json"),
              "welds": {run: len(tightenings(recording / run)) for run in RUNS}}
    write(a.out / "report.json", report)
    print(json.dumps(report, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
