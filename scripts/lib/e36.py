"""E36: the approval of a body shop is split into zones. Is every robot still judged by one release, and does every answer name it?

    python scripts/lib/e36.py --src work/src --python <interpreter with the oracle> --out work/e36
        [--telemetry-port 1901] [--sim-port 48421] [--kafka-port 9101]    # each port and the one after it

Runs with an interpreter that has Sindri installed. Bifrost, Muninn and Forseti must be built under <src>. A body shop has far more
robots than one person can answer for, so each zone gets a release, a rule and an approver of its own, and Sindri a release of the
whole plant (zones.py). Two zones are live, each with a stack like that of E33: the framing cell and the closure cell, four robots
each. Both simulators call their robots Robot1 to Robot4, and one Sindri permits the work of both.

  1. The framing zone and the closure zone run at the same time. The rule of the closure zone takes no incidents of robot 4.
  2. The closure zone's capture is sealed. The framing zone's approver may not approve for it. Its own approver approves version
     1.1.0, which takes incidents of robot 4 too. The visits before the change are judged afterwards, with the version they were made under.
  3. The closure zone runs on with 1.1.0. Car 1 comes back.
  4. Four robots are in doubt. Sindri holds every car that stood there, and lets a car go if the zone's Forseti says that the robot did
     not work on it. An incident that a zone refuses is no answer: those cars stay. Car 3 is suspect in both zones. Somebody checks the
     framing weld, and it stays held for the other.
  5. Another stream claims framing robot 1 as well, with another version of the plant. Bifrost publishes it. The audit here names it.
  6. A shop of 210 robots in six zones and a release for the whole are approved and published, and its audit has to come out empty.

The answers are written by hand in scenarios/e36-answers.json. They are worked out again from the recording, and each wrong way to do
that must give others.
"""

import argparse
import concurrent.futures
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
CARS = (1, 2, 3, 4, 5)
ANSWERS = {k: v for k, v in load(ROOT / "scenarios/e36-answers.json").items() if k != "description"}
VISITS = {v["visitId"]: int(v["unit"][4:]) for run in RUNS for v in load(ROOT / f"scenarios/e36{run}.json")["visits"]}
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
        self.a, self.runner, self.lock, self.count = a, runner, threading.Lock(), 0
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
        registry, approver, name = registry or self.registry, approver or WHO.get(stream, "approver"), f"{stream}-{version}"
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

    def __init__(self, a, run, offset):
        self.run_name, (self.zone, self.version) = run, RUNS[run]
        cell, _, results = CELLS[self.zone]
        ports = {k: getattr(a, k) + offset for k in ("telemetry_port", "sim_port", "kafka_port")}
        super().__init__(argparse.Namespace(**{**vars(a), **ports, "out": a.out / "zones" / run}))
        self.stream, self.station = f"body-{self.zone}", zones.path_of(cell)
        self.streams, self.rule = (self.stream,), f"{self.stream}-attribution@{self.version}"
        self.machines, self.results = [f"{self.station}:{r}" for r in ROBOTS[self.zone]], ((e33.RESULT_EDGE, f"{self.station}:{results}"),)
        self.plant = None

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
            e = self.sent(f"{visit}-depart", drive)
            self.plant.tell(("depart", {**at, "scannedAt": stamp(e["eventTime"])}))

    def produce(self):
        """Drives the zone, tells Sindri of its incidents, and seals what was captured."""
        log, capture = self.recording / "drive.jsonl", self.recording / "capture"
        self.drive(log)
        for i in incidents(log):
            self.plant.tell(("report-incident", {"incidentId": i["incidentId"], "source": i["source"], "equipment": i["equipmentRef"], "kind": i["kind"], "evidenceRef": i["evidenceRef"],
                                                 **{k: stamp(i[k]) for k in ("detectedAt", "suspectFrom", "suspectTo")}}))
        time.sleep(self.tail / 1000 + 5)
        self.stop_bridge("bridge")
        self.generation = self.seal(log, capture)
        shutil.copytree(self.registry, self.recording / "registry")  # as it was when the generation was made

    def judge_sealed(self):
        self.judge(self.recording / "drive.jsonl", self.recording / "capture", generation=self.generation)


def stack(a, run, offset):
    return type("E36" + run, (Zone,), {})(a, run, offset)


# -- the run --------------------------------------------------------------------------------------------


def story(a, recording):
    steps, zone = {"begun": now()}, {}
    both = concurrent.futures.ThreadPoolExecutor(2)
    try:
        zone["framing"], zone["closure1"] = stack(a, "framing", 0), stack(a, "closure1", 1)
        plant = Plant(a, zone["framing"].run)
        framing, closure, third = zone["framing"].on(plant), zone["closure1"].on(plant), ROBOTS["closure"][:3]
        plant.publish(plant.shop, PLANT, "1.0.0", plant=True)
        plant.publish(plant.shop, "body-framing", "1.0.0", cells=["weld-cell"])
        plant.publish(plant.shop, "body-closure", "1.0.0", cells=["closure-cell"], judged=third)
        list(both.map(lambda z: z.up(), (framing, closure)))
        plant.orders()

        def frame():
            framing.produce()
            framing.judge_sealed()

        first = both.submit(frame)
        while "F2-depart" not in (log.read_text(encoding="utf-8") if (log := framing.recording / "drive.jsonl").exists() else ""):
            if first.done():
                first.result()
            time.sleep(0.5)
        closure.produce()
        steps["refusedApproval"] = plant.publish(plant.shop, "body-closure", "1.1.0", approver="approver-framing", cells=["closure-cell"])
        plant.publish(plant.shop, "body-closure", "1.1.0", cells=["closure-cell"])
        steps["changed"] = now()
        closure.judge_sealed()
        closure.down()
        later = zone["closure2"] = stack(a, "closure2", 1).on(plant)
        later.up()
        later.produce()
        later.judge_sealed()
        first.result()

        for name, z in zone.items():
            z.down()
            shutil.move(z.recording, recording / name)
        release_cars(plant, recording, steps)
        plant.sindri("export", "--out", recording / "sindri")
        plant.publish(plant.shop_of("1.7.1"), REWORK, "1.0.0", cells=["weld-cell"], judged=ROBOTS["framing"][:1], only=ROBOTS["framing"][:1])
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
    """What a site would do with the answers of the zones: let the cars go that a zone says the robot did not work on."""
    for name, i in asked(recording).items():
        for n in i["spared"]:
            plant.tell(("clear-unit", {"incidentId": name, "unitId": unit(n), "evidenceRef": f"urn:forseti:affected:{i['asked'].replace(' ', ':')}:{name}:{unit(n)}"}))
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


WRONG = ("one-zone-speaks-for-the-plant", "a-refusal-is-no-impact", "the-newest-release-judges-everything", "the-robot-number-is-the-robot", "in-the-plant-is-judged",
         "the-first-claim-wins", "suspect-twice-is-two-cars", "cleared-once-is-cleared", "all-visits-of-a-car-are-one")


def number(unit_id):
    return int(unit_id[4:])


def incidents(log):
    return [e for x in read_lines(log) for e in x["sent"] if "incidentId" in e]


def release_of(folder):
    rule = load(folder / "capture/manifest.json")["rule"]
    return f"{rule['releaseId']} {rule['version']}"


def occupancy(folder):
    """Sindri's visits: the run, the visit of the driver, the car, and from when to when."""
    known, found = [x["data"] for x in read_lines(folder / "sindri/occupancy.jsonl")], {}
    arrived = {(e["unitId"], e["readPoint"], e["eventTime"]): e["eventId"] for e in known if e["bizStep"].endswith(":arriving")}
    for run in RUNS:
        for e in (e for x in read_lines(folder / run / "drive.jsonl") for e in x["sent"] if "bizStep" in e):
            visit = found.setdefault(e["eventId"].partition("-")[0], {"run": run, "car": number(e["unitId"]), "station": e["readPoint"]})
            if e["bizStep"].endswith(":arriving"):
                visit.update(start=e["eventTime"], event=arrived[e["unitId"], e["readPoint"], e["eventTime"]])
            else:
                visit["end"] = e["eventTime"]
    return found


def asked(folder, wrong=None):
    """Each incident: the release that was asked, what it answered, and the cars it names."""
    found = {}
    for run in RUNS:
        said = {b["identity"]["incidentId"]: b["reason"] for _, b in journal(folder / run, "forseti.dispositions-stage2")}
        sets = {k["incidentId"]: b for k, b in journal(folder / run, "forseti.affected-sets")}
        for i in incidents(folder / run / "drive.jsonl"):
            name, reason = i["incidentId"], said[i["incidentId"]]
            silent = wrong == "one-zone-speaks-for-the-plant" and run != "framing"
            units = [] if silent else sets[name]["units"] if reason == "accepted" else [] if wrong == "a-refusal-is-no-impact" else None
            settled = reason == "accepted" and sets[name]["coverage"]["settled"]
            found[name] = {"asked": "body-framing-rules 1.0.0" if silent else release_of(folder / run), "answer": reason, "incident": i,
                           "affected": None if units is None else sorted(number(u["unitId"]) for u in units if u["status"] == e25.SEEN),
                           "spared": list(CARS) if units == [] else sorted(number(u["unitId"]) for u in units if u["status"] == e25.OUT) if settled else []}
    return found


def worked_out(folder, wrong=None):
    mappings, stood = folder / "registry/mappings", occupancy(folder)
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
        return [(v, CELLS[RUNS[stood[v]["run"]][0]][1] + robot[robot.index("-robot"):]) for v in visit]

    for p in read_lines(folder / "sindri/permits.jsonl"):
        for k in key(visit_of[p["data"]["arrivalEventId"]], p["data"]["equipment"].rpartition(":")[2]):
            permits.setdefault(k, p)
    for run in RUNS:
        for w in tightenings(folder / run):
            for k in key(w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0], "-robot" + w["ToolId"].removeprefix("Robot")):
                welds.setdefault(k, []).append(w)
    robots = {v: {} for v in VISITS}
    for v, robot in sorted({*permits, *welds}):
        robots[v][robot] = e33.verdict(permits.get((v, robot)), welds.get((v, robot), []))

    found, cars = {}, {str(n): set() for n in CARS}
    for name, i in asked(folder, wrong).items():
        x = i["incident"]
        held = sorted({v["car"] for v in stood.values() if v["station"] == x["stationRef"] and v["start"] < x["suspectTo"] and v["end"] > x["suspectFrom"]})
        found[name] = {"asked": i["asked"], "answer": i["answer"], "held": held, "affected": i["affected"]}
        for n in held:
            if n not in i["spared"] and (name, n) != CHECKED:
                cars[str(n)].add(name)
            elif wrong == "cleared-once-is-cleared":
                cars[str(n)].add("free")
    if wrong == "cleared-once-is-cleared":
        cars = {n: set() if "free" in names else names for n, names in cars.items()}
    suspects = [n for i in found.values() for n in i["affected"] or ()]
    newest = {run: release_of(folder / run) for run in RUNS}
    if wrong == "the-newest-release-judges-everything":
        newest["closure1"] = newest["closure2"]

    split = {name: zones.audit(mappings, PLANT, streams) for name, streams in {
        "first": {"body-framing": "1.0.0", "body-closure": "1.0.0"}, "then": {"body-framing": None, "body-closure": None},
        "overlap": {"body-framing": None, "body-closure": None, REWORK: None}}.items()}
    if wrong == "in-the-plant-is-judged":
        split = {k: [x for x in v if "nobody" not in x] for k, v in split.items()}
    if wrong == "the-first-claim-wins":
        split = {k: [x for x in v if " and " not in x] for k, v in split.items()}
    return {"split": split, "judgedWith": {v: newest[x["run"]] for v, x in stood.items()}, "robots": robots, "incidents": found,
            "cars": {n: sorted(x) for n, x in cars.items()}, "suspectCars": len(suspects) if wrong == "suspect-twice-is-two-cars" else len(set(suspects))}


def zone_checks(a, folder, run):
    """What E33 asks of its one cell, asked of a zone."""
    zone, version = RUNS[run]
    welds, compared, captured = tightenings(folder), load(folder / "compare.json"), load(folder / "capture-report.json")
    coverage = [b for k, b in e25.joining_rows(folder).values() if k["kind"] == "coverage"]
    lineage = e25.Lineage(a, folder, "--trace", unit(VISITS[{"framing": "F1", "closure1": "C1", "closure2": "C3"}[run]]))
    # Forseti's capture carries what the driver expects, and it expects that every incident is taken. Where the zone refuses one, that has to be all that differs.
    refused = [n for n, i in ANSWERS["incidents"].items() if i["affected"] is None and n in {i["incidentId"] for i in incidents(folder / "drive.jsonl")}]
    truth = compared["groundTruth"]
    as_expected = compared["outcome"] == "equal" and truth["ok"] is True if not refused else truth["problems"] == 2 and all(refused[0] in x for x in truth["problemExamples"]) \
        and any("[rejected outside-incident-scope], expected accepted" in x for x in truth["problemExamples"])
    return {
        "every-weld-is-given-to-the-visit-of-its-body": len(welds) >= 15 and all(w["row"]["state"] == "attributed"
            and unit(VISITS[w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0]]) == w["VehicleId"] for w in welds),
        "no-weld-is-missing": [int(w["SequenceNumber"]) for w in welds] == list(range(1, len(welds) + 1)) and len(coverage) == 1 and coverage[0]["sequenceGaps"] == [],
        "the-oracle-agrees": (compared["accepted"], compared["differences"], compared["oracleDigestMismatches"]) == (True, 0, 0)
            and compared["cuts"] == compared["cutsCompared"] > 0 and as_expected,
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0 and captured["counts"]["ot.messages"] > 1000,
        "the-lineage-leads-to-this-release": lineage.code == 0 and all(x in lineage.said for x in (f"body-{zone}-rules {version}", f"signed head body-{zone}")),
    }


def check(a, folder):
    steps, shop, answers = load(folder / "steps.json"), load(folder / "shop.json"), worked_out(folder)
    others = {w: worked_out(folder, w) for w in WRONG}
    said = {n: [] if text == "1 recorded" else ["held"] if "is held for incident" in text else [text] for n, text in steps["ship"].items()}
    holds = {i: {"held": sorted(map(number, h["units"])), "left": sorted(number(u) for u in h["units"] if u not in h.get("cleared", []))} for i, h in steps["holds"].items()}
    numbers = {run: {w["SequenceNumber"] for w in tightenings(folder / run)} for run in RUNS}
    changed = datetime.datetime.fromisoformat(steps["changed"]).timestamp() * 1000
    stood = occupancy(folder)
    return {
        **{f"the-{k}-are-those-of-the-answers": answers[k] == ANSWERS[k] for k in ANSWERS},
        **{f"wrong-way-{w}": x != ANSWERS for w, x in others.items()},
        "each-wrong-way-is-another": len({json.dumps(x, sort_keys=True) for x in others.values()}) == len(WRONG),
        "sindri-holds-the-same-cars": all(holds[i]["held"] == x["held"] for i, x in ANSWERS["incidents"].items())
            and {str(n): sorted(i for i in holds if n in holds[i]["left"]) for n in CARS} == ANSWERS["cars"],
        "only-the-cars-nobody-holds-left": said == {n: ["held"] if x else [] for n, x in ANSWERS["cars"].items()},
        "another-zones-approver-was-refused": "mapping.approve-denied" in (steps["refusedApproval"] or ""),
        "the-zones-give-out-the-same-numbers": bool(numbers["framing"] & numbers["closure1"]),
        "both-zones-worked-at-the-same-time": any(x["start"] < y["end"] and y["start"] < x["end"] for x in stood.values() if x["run"] == "framing" for y in stood.values() if y["run"] == "closure1"),
        "the-release-changed-between-two-visits": max(v["end"] for v in stood.values() if v["run"] == "closure1") < changed < min(v["start"] for v in stood.values() if v["run"] == "closure2"),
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

    path = zones.path_of("closure-cell", "closure-robot4")
    cases = {
        "a-robot-was-taken-out-of-a-rule": (edit("registry/mappings/releases/body-closure-rules/1.1.0/payload/impact-rules/0.json", path, path + "x"), "split"),
        "the-refused-incident-was-accepted": (edit("closure1/judged/journals/forseti.dispositions-stage2/*.jsonl", "outside-incident-scope", "definition-mismatch"), "incidents"),
        "a-run-names-the-other-version": (edit("closure1/capture/manifest.json", '"version": "1.0.0"', '"version": "1.1.0"'), "judgedWith"),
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
