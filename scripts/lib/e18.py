"""E18: eight painted bodies go through the approved store and its lift to the assembly line, and the 3D scene shows
that same equipment.

    python scripts/lib/e18.py --src work/src --twin <control jar> --out work/e18/runs

The cars come from E17's plant: Sindri records them up to paint. scenarios/e18/store.json says which approved equipment
each lane and the lift of the twin is; this gate compares that with the release before anything runs. The twin says where
every body is in the store, Sindri says where it is on the line. scenarios/e18/answers.json holds the answers.

  places     every lane, lift and station is approved equipment of the release, and the store is whole
  movement   one car is in one place at a time, a place holds no more than it can, and the order is the one asked for
  scene      idavoll's own checkers accept the two binding layers and the exported scene, which draws every place used

Every check is shown to fail on a copy with one thing changed.
"""

import argparse
import copy
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from jsonschema import Draft202012Validator

import e17
from e17 import CARS, Commands, Mes, body, later, moment, number, published, run, stamp, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e18"
STORE = json.loads((SCENARIO / "store.json").read_text(encoding="utf-8"))
ANSWERS = json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8"))
STATIONS = [f"{e17.PLANT['station']}{n}" for n in (1, 2, 3)]
LANE, LIFT, STATION = "STORAGEUNIT_9", "WORKUNIT_11", "WORKCELL_6"  # ISA-95 levels in the hierarchy's vocabulary


# ---- places

def approved(registry):
    """{path: (level, path of the parent)} of the current release, and the bytes of its hierarchy."""
    head = json.loads((registry / "mappings/heads/line2.json").read_text(encoding="utf-8"))
    found, = (registry / f"mappings/releases/{head['id']}/{head['version']}/payload/hierarchy").glob("*.json")
    nodes = {n["equipmentInstanceId"]: n for n in json.loads(found.read_bytes())["nodes"]}

    def path(name):
        parent = nodes[name]["parentEquipmentInstanceId"]
        return name if parent is None else f"{path(parent)}:{name}"

    return {path(n): (node["equipmentLevel"], path(n).rpartition(":")[0]) for n, node in nodes.items()}, found.read_bytes(), head


def place_faults(store, stations, equipment):
    lanes, lift = [x["equipment"] for x in store["lanes"]], store["lift"]["equipment"]
    found = [f"{p} is not approved" for p in (*lanes, lift, *stations) if p not in equipment]
    found += [f"{p} is {equipment[p][0]}, not {level}" for level, paths in ((LANE, lanes), (LIFT, [lift]), (STATION, stations))
              for p in paths if p in equipment and equipment[p][0] != level]
    if len(set(lanes)) != len(lanes):
        found.append("two lanes are one piece of equipment")
    zone = lift.rpartition(":")[0]
    missing = {p for p, (level, parent) in equipment.items() if level == LANE and parent == zone} - set(lanes)
    return found + [f"no lane is {p}" for p in sorted(missing)]


def other_places():
    """Store descriptions that differ from the right one by one thing, each of which must be refused."""
    def change(edit):
        other = copy.deepcopy(STORE)
        edit(other)
        return other

    return {"unknown-lane": change(lambda s: s["lanes"][3].update(equipment="synthetic-site:pbs:pbs-lane9")),
            "lane-of-another-zone": change(lambda s: s["lanes"][3].update(equipment="synthetic-site:line2:pbs-lane4")),
            "station-as-lane": change(lambda s: s["lanes"][3].update(equipment=STATIONS[0])),
            "one-lane-twice": change(lambda s: s["lanes"][3].update(equipment=s["lanes"][2]["equipment"])),
            "lane-left-out": change(lambda s: s["lanes"].pop()),
            "lane-as-lift": change(lambda s: s["lift"].update(equipment=s["lanes"][0]["equipment"]))}


# ---- movement

def twin(jar, here, genealogy, store, schema):
    """The twin's events, from two runs that must be the same."""
    scenario = {"run": "e18", "t0": moment(store["bufferAt"]), "taktMs": store["taktMs"], "policy": store["policy"], "lanes": store["lanes"], "lift": store["lift"],
                "entering": [{"carrier": urn("skid", s), "unitId": unit_id(n)} for s, n in e17.PLANT["recorded"]["loads"].items()],
                "assemblyOrder": [unit_id(n) for n in store["assemblyOrder"]]}
    here.mkdir(parents=True, exist_ok=True)
    (here / "floor.json").write_text(json.dumps(scenario, indent=2) + "\n", encoding="utf-8", newline="\n")
    outputs = []
    for copy_ in ("buffer", "buffer-again"):
        run("java", "-cp", jar, "-Dloader.main=com.resequencetwin.control.buffer.BufferRunKt",
            "org.springframework.boot.loader.launch.PropertiesLauncher", genealogy, here / "floor.json", here / copy_)
        outputs.append((here / copy_ / "buffer.jsonl").read_bytes())
    if outputs[0] != outputs[1]:
        raise RuntimeError("the twin gave two answers to one question")
    events = [json.loads(x)["data"] for x in outputs[0].decode("utf-8").splitlines()]
    for e in events:
        schema.validate(e)
    return events


def on_the_line(events, stations=STATIONS):
    """What Sindri is told: a reading when a skid enters or leaves the store, then the car's way down the line."""
    c, after, lanes = Commands("line"), STORE["afterLift"], {x["equipment"] for x in STORE["lanes"]}
    for e in events:
        (skid, unit), at = e["epcList"], e["eventTime"]
        if e["readPoint"]["id"] in lanes:
            c.did(at, "read-identity", carrier=skid, unit=unit, readingRef=e["eventID"])
        elif e["bizStep"] == "departing":
            c.did(later(at, after["unload"]), "unload-carrier", carrier=skid)
            for station, (enter, leave) in zip(stations, after["stations"], strict=True):
                for op, seconds in (("arrive", enter), ("depart", leave)):
                    when = later(at, seconds)
                    c.add(when, op, unitId=unit_id(number(unit)), station=station, scannedAt=when)
    return c


def stays(events, visits):
    """[car, place, from, to] of every stay, from what the twin and Sindri published."""
    seen = [(number(e["epcList"][1]), e["readPoint"]["id"], e["bizStep"], e["eventTime"]) for e in events]
    seen += [(number(v["unitId"]), v["readPoint"], v["bizStep"].rsplit(":", 1)[1], stamp(e17.datetime.datetime.fromtimestamp(v["eventTime"] / 1000, e17.datetime.UTC)))
             for v in visits]
    found = []
    for car, place, step, at in sorted(seen, key=lambda x: (x[3], x[2] != "departing")):  # stable: the twin's order holds within one instant
        if step == "arriving":
            found.append([car, place, at, None])
        else:
            stay = next((s for s in found if s[:2] == [car, place] and s[3] is None), None)
            found.append([car, place, None, at]) if stay is None else stay.__setitem__(3, at)
    return found


def movement_faults(all_stays, answers, equipment):
    lanes, lift = {x["equipment"]: x["capacity"] for x in STORE["lanes"]}, STORE["lift"]["equipment"]
    found = [f"car {car} was at {place}, which is not approved" for car, place, _, _ in all_stays if place not in equipment]
    if any(s[2] is None or s[3] is None or s[2] >= s[3] for s in all_stays):
        return [*found, "a stay has no beginning or no end"]
    for car in CARS:
        own = sorted((s for s in all_stays if s[0] == car), key=lambda s: s[2])
        way = ["lane" if s[1] in lanes else s[1] for s in own]
        if way != ["lane", lift, *STATIONS]:
            found.append(f"car {car} went {way}")
        found += [f"car {car} was in two places at {b[2]}" for a, b in zip(own, own[1:]) if b[2] < a[3]]
    for place in {s[1] for s in all_stays}:
        here = sorted((s for s in all_stays if s[1] == place), key=lambda s: s[2])
        most = max(sum(1 for b in here if b[2] <= a[2] < b[3]) for a in here)
        if most > lanes.get(place, 1):
            found.append(f"{place} held {most} cars")
        if [s[0] for s in here] != [s[0] for s in sorted(here, key=lambda s: s[3])]:
            found.append(f"{place} is not first in, first out")
        if place not in lanes and [s[0] for s in here] != answers["departures"]:
            found.append(f"{place} saw {[s[0] for s in here]}")
    held = {place: [s[0] for s in sorted(all_stays, key=lambda s: s[2]) if s[1] == place] for place in lanes}
    if held != answers["lanes"]:
        found.append(f"the lanes held {held}")
    left = [s[3] for s in sorted((s for s in all_stays if s[1] in lanes), key=lambda s: s[3])]
    if [x[:19] for x in left] != [moment(s)[:19] for s in answers["leavesLane"]]:
        found.append(f"cars left the lanes at {left}")
    return found


def other_movements(right):
    """Recordings that differ from the right one by one thing, each of which must be noticed."""
    def change(edit):
        other = copy.deepcopy(right)
        edit(other)
        return other

    def of(rows, place, n=0):
        return sorted((s for s in rows if s[1] == place), key=lambda s: s[2])[n]

    lane, lift = STORE["lanes"][0]["equipment"], STORE["lift"]["equipment"]

    def same_lane(rows):
        for s in rows:
            if ":pbs-lane" in s[1]:
                s[1] = lane

    def overtake(rows):
        a, b = of(rows, lane), of(rows, lane, 1)
        a[3], b[3] = b[3], a[3]

    return {"lift-holds-two": change(lambda r: of(r, lift).__setitem__(3, later(of(r, lift, 1)[2], 1))),
            "station-holds-two": change(lambda r: of(r, STATIONS[1]).__setitem__(3, later(of(r, STATIONS[1], 1)[2], 1))),
            "car-in-two-places": change(lambda r: of(r, lift).__setitem__(2, later(of(r, lift)[2], -16))),
            "all-in-one-lane": change(same_lane),
            "overtaking-in-a-lane": change(overtake),
            "lift-skipped": change(lambda r: r.remove(of(r, lift))),
            "place-not-approved": change(lambda r: of(r, lift).__setitem__(1, "synthetic-site:pbs:pbs-lift2")),
            "never-left": change(lambda r: of(r, STATIONS[2], 7).__setitem__(3, None))}


# ---- scene

AT = ("import sys, datetime; from checker.check_binding import main; "
      "sys.exit(main(sys.argv[2:], now=datetime.datetime.fromisoformat(sys.argv[1])))")


class Scene:
    """idavoll's checkers, run as programs in its own checkout. The registry is the one its fixtures carry."""

    def __init__(self, src, out, fixture="pbs-exit"):
        self.root, self.out = src / "idavoll", out / "scene"
        self.registry = self.root / f"checker/tests/fixtures/{fixture}/registry"
        self.out.mkdir(parents=True)
        policy = json.loads((self.registry / "identity/activation-policy.json").read_text(encoding="utf-8"))["rules"]
        who = {action: [r["principal"] for r in policy if r["action"] == action] for action in ("publish", "approve")}
        (self.out / "authorized-keys.jsonl").write_bytes((self.registry / "identity/authorized-keys.jsonl").read_bytes())
        (self.out / "head-trust.json").write_text(json.dumps(
            {"authorizedKeys": "authorized-keys.jsonl", "streams": {"line2": {"publishers": who["publish"], "approvers": who["approve"]}}}), encoding="utf-8")

    def python(self, *argv):
        done = subprocess.run([sys.executable, *map(str, argv)], cwd=self.root, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout + done.stderr

    def export(self):
        code, told = self.python("-m", "scene.export")
        if code:
            raise RuntimeError(f"idavoll did not export its scene\n{told[-2000:]}")
        return not run("git", "status", "--porcelain", "--", "public", "scene", cwd=self.root).stdout

    def binding(self, name, entry, layer, at):
        report = self.out / f"{name}.json"
        code, told = self.python("-c", AT, at, layer, "--registry", self.registry, "--stream", "line2", "--scene-id", entry["sceneId"],
                                 "--scope-root", entry["scopeRoot"], "--head-trust", self.out / "head-trust.json",
                                 "--trusted-heads", self.out / f"{name}.trusted-heads.json", "--out", report)
        return code, report, told

    def composition(self, name, reports, stage="scene/hall/root.usda", shown="public/hall/hall"):
        bindings = [x for entry, report in reports for x in ("--binding", entry["sceneId"], f"public/examples/{entry['layer']}", report)]
        return self.python("-m", "checker.check_composition", "--stage", stage, "--index", f"{shown}.json", "--glb", f"{shown}.glb",
                           *bindings, "--out", self.out / f"{name}.json")

    def drawn(self, shown="public/hall/hall"):
        index = json.loads((self.root / f"{shown}.json").read_text(encoding="utf-8"))
        return {row["equipmentInstanceId"] for b in index["bindings"] for row in b["equipment"]}


def judge_scene(scene, used):
    spec, examples = STORE["scene"], scene.root / "public/examples"
    fresh = scene.export()
    layers = spec["layers"]
    judged = [scene.binding(e["sceneId"], e, examples / e["layer"], spec["checkedAt"]) for e in layers]
    pairs = [(e, report) for e, (_, report, _) in zip(layers, judged, strict=True)]
    composed, told = scene.composition("composition", pairs)

    store = layers[1]
    text = (examples / store["layer"]).read_text(encoding="utf-8")
    swapped = scene.out / "swapped.usda"
    swapped.write_text(text.replace('"pbs-lane2"', '"?"').replace('"pbs-lane3"', '"pbs-lane2"').replace('"?"', '"pbs-lane3"'), encoding="utf-8", newline="\n")
    refused, refused_report, _ = scene.binding("swapped", store, swapped, spec["checkedAt"])
    expired, _, _ = scene.binding("expired", store, examples / store["layer"], spec["afterTheHeadExpired"])
    stale, _ = scene.composition("composition-of-swapped", [pairs[0], (store, refused_report)])
    drawn = scene.drawn()
    return {
        "scene-is-the-published-one": fresh,
        "scene-layers-follow-the-release": [code for code, _, _ in judged] == [0, 0],
        "scene-reports-are-the-ones-shown": all(json.loads(r.read_text(encoding="utf-8")) == json.loads((examples / e["example"]).read_text(encoding="utf-8")) for e, r in pairs),
        "scene-is-composed-of-its-layers": composed == 0,
        "scene-draws-every-place-used": used <= drawn,
        "control-swapped-lanes-are-refused": swapped.read_text(encoding="utf-8") != text and refused == 1,
        "control-expired-head-is-not-verifiable": expired == 2,
        "control-scene-without-a-match-is-not-accepted": stale != 0,
    }, [t for code, _, t in judged if code] + ([told] if composed else [])


# ---- the run

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--twin", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    a = p.parse_args()
    a.src, a.twin, a.out = a.src.resolve(), a.twin.resolve(), a.out.resolve()
    shutil.rmtree(a.out, ignore_errors=True)
    a.out.mkdir(parents=True)
    scene = Scene(a.src, a.out)
    equipment, hierarchy, head = approved(scene.registry)
    places = place_faults(STORE, STATIONS, equipment)
    refused_places = {name: place_faults(other, STATIONS, equipment) for name, other in other_places().items()}
    if places:
        raise RuntimeError(f"the store is not the approved one: {places}")

    mes = Mes(a.src, a.out / "data")
    mes.apply(e17.until_paint().write(a.out / "shop.jsonl"))
    mes.apply(e17.orders().write(a.out / "orders.jsonl"))
    genealogy = mes.export(a.out / "painted") / "genealogy.jsonl"
    schema = Draft202012Validator(json.loads((a.src / "resequence-twin-lab/docs/contracts/buffer-1.1.0.schema.json").read_text(encoding="utf-8")))
    one = {**STORE, "lanes": [{**STORE["lanes"][0], "capacity": len(CARS)}]}
    with ThreadPoolExecutor(3) as pool:
        events_, single_ = pool.submit(twin, a.twin, a.out / "twin", genealogy, STORE, schema), pool.submit(twin, a.twin, a.out / "one-lane", genealogy, one, schema)
        used = {x["equipment"].rpartition(":")[2] for x in (*STORE["lanes"], STORE["lift"])} | {s.rpartition(":")[2] for s in STATIONS}
        scene_ = pool.submit(judge_scene, scene, used)
        events, single = events_.result(), single_.result()
        mes.apply(on_the_line(events).write(a.out / "line.jsonl"))
        out = mes.export(a.out / "records")
        wrong = Commands("wrong")
        wrong.add(later(max(e["eventTime"] for e in events), 600), "arrive", unitId=unit_id(1), station=STORE["lanes"][0]["equipment"], scannedAt=later(max(e["eventTime"] for e in events), 600))
        lane_as_station = mes.apply(wrong.write(a.out / "wrong.jsonl"), expect=1).stderr.strip()
        scene_cases, scene_told = scene_.result()

    history = valid(published(out))
    all_stays = stays(events, published(out, "occupancy.jsonl"))
    movement = movement_faults(all_stays, ANSWERS, equipment)
    noticed = {name: movement_faults(other, ANSWERS, equipment) for name, other in other_movements(all_stays).items()}
    models = {str(number(e["outputEPCList"][0])): e["ilmd"]["sindri:model"] for e in history if "ilmd" in e}
    through_one_lane = [number(e["epcList"][1]) for e in single if e["readPoint"]["id"] == STORE["lift"]["equipment"] and e["bizStep"] == "departing"]

    cases = {
        "places-are-approved": not places,
        "sindri-reads-the-same-hierarchy": (a.src / "sindri/fixtures/line2/payload/hierarchy/0.json").read_bytes() == hierarchy,
        "movement-is-possible-and-in-order": not movement,
        "readings-agree-with-the-record": e17.mismatches(history) == [] and sum("sindri:identity" in e for e in history) == 16,
        "cars-keep-their-models": models == ANSWERS["models"],
        **scene_cases,
        "control-other-places-are-refused": all(refused_places.values()) and len(refused_places) == 6,
        "control-other-movements-are-noticed": all(noticed.values()) and len(noticed) == 8,
        "control-one-lane-cannot-give-the-order": through_one_lane == list(CARS) != ANSWERS["departures"],
        "control-sindri-takes-no-lane-for-a-station": "station" in lane_as_station,
    }
    recording = a.out / "recording"
    recording.mkdir()
    for source, name in ((a.out / "twin/floor.json", "floor.json"), (a.out / "twin/buffer/buffer.jsonl", "buffer.jsonl"),
                         (out / "occupancy.jsonl", "occupancy.jsonl"), (out / "genealogy.jsonl", "genealogy.jsonl")):
        shutil.copyfile(source, recording / name)
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(recording.iterdir())}
    (recording / "recording.json").write_text(json.dumps({"id": "E18", "release": {k: head[k] for k in ("id", "version", "sha256")}, "files": files}, indent=2) + "\n",
                                              encoding="utf-8", newline="\n")
    report = {"id": "E18", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "release": f"{head['id']} {head['version']}", "movement": movement,
              "scene": scene_told, "refusedPlaces": refused_places, "noticedMovements": noticed, "throughOneLane": through_one_lane, "laneAsStation": lane_as_station}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
