"""E20: eight cars go through press, body, paint, the painted body store and the assembly line in one run.

    python scripts/lib/e20.py --src work/src --forseti <forseti.jar> --gates <bifrost-gates.jar> --twin <control jar> --python <python with Forseti's oracle> --out work/e20/runs

E18 and E19 each show a part of the way, on two releases. Here one release is approved from Tyr's bundle, and Sindri, the
twin and Forseti all work on it. The cars, the shops and the robots are those of scenarios/e19/plant.json, the store is
that of scenarios/e18/store.json. scenarios/e20 adds the orders, and answers.json with every stay of every car.

  places     every place used is approved equipment of the one release, of the right kind
  way        a car takes every step in order, is in one place at a time, and no place holds more than it can
  origin     each car can be traced back to the press work its panels came from
  signals    the robots that report running while a car is in the weld cell are those that welded it
  quality    a fault of one robot is reported while cars are on the line; Sindri names the cars that were in its cell,
             Forseti those the robot worked on, and the way says where each of them is by then
  scene      idavoll's own checkers accept its four buildings, which draw every place used and replay this very recording

The way is put together from three published files: the twin's crossings, Sindri's occupancy and Sindri's genealogy. Every
check is shown to fail on a copy with one thing changed. The run leaves one recording for the 3D scene.
"""

import argparse
import copy
import hashlib
import json
import pathlib
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

from jsonschema import Draft202012Validator

import e17
import e18
import e19
from e17 import Commands, later, moment, number, published, run, unit_id, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e20"
ORDERS = json.loads((SCENARIO / "orders.json").read_text(encoding="utf-8"))
ANSWERS = json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8"))
BUILDINGS = json.loads((SCENARIO / "scene.json").read_text(encoding="utf-8"))
OF_ONE_RELEASE = {"proposal.json", "submission.json"}  # they name the release and its base; the other files are what was approved
SHOPS, STORE, CARS, ROBOTS = e19.PLANT, e18.STORE, e19.CARS, e19.ROBOTS
WELD, BOOTH, OVEN, LIFT = e19.AT["weld"], e19.AT["booth"], e19.AT["oven"], STORE["lift"]["equipment"]
LANES = {x["equipment"]: x["capacity"] for x in STORE["lanes"]}


# ---- what the MES is told

def orders():
    c = Commands("order")
    at = moment(ORDERS["ordersAt"])

    def operations(model):
        return [{"equipment": f"{e17.PLANT['station']}1:{tool}", "joiningProcessId": process} for tool, process in ORDERS["products"][model].items()]

    for model in ORDERS["products"]:
        c.add(at, "define-product", model=model, operations=operations(model))
    for w in SHOPS["recorded"]["weld"]:
        order = f"WO-{w['unit']:03d}"
        c.add(later(at, 1), "create-order", orderId=order, unitId=unit_id(w["unit"]), model=w["model"], operations=operations(w["model"]))
        c.add(later(at, 2), "release-order", orderId=order)
    return c


def with_incident(c):
    """The incident of E19's robot 1, told to the MES while the first cars are on the line."""
    told, incident = ORDERS["incident"], SHOPS["incidents"][ORDERS["incident"]["id"]]
    start, end = map(moment, incident["suspect"])
    c.add(moment(told["reportedAt"]), "report-incident", incidentId=told["id"], source="line-inspection", equipment=incident["equipment"], kind="tool-check-failed",
          detectedAt=end, suspectFrom=start, suspectTo=end, evidenceRef=f"urn:example:inspection:{told['id']}")
    return c


# ---- the way of every car

def ways(crossings, visits, history):
    """[car, place, from, to] of every stay: weld cell and stations from Sindri's visits, booth from its coats, store from the twin."""
    found = e18.stays(crossings, visits)
    found += [[number(e["epcList"][0]), e["readPoint"]["id"].removeprefix("urn:sindri:loc:"), e["sindri:startTime"], e["eventTime"]]
              for e in history if "sindri:paint" in e]
    return found


def seconds(stamp):
    return (e19.millis(stamp) - e19.millis(moment(0))) // 1000


def way_faults(all_stays, equipment, answers=ANSWERS):
    found = [f"car {car} was at {place}, which is not approved" for car, place, _, _ in all_stays if place not in equipment]
    if any(s[2] is None or s[3] is None or s[2] >= s[3] for s in all_stays):
        return [*found, "a stay has no beginning or no end"]
    for car in CARS:
        own = sorted((s for s in all_stays if s[0] == car), key=lambda s: s[2])
        steps = ["lane" if s[1] in LANES else s[1] for s in own]
        coats = steps.count(BOOTH)
        if not coats or steps != [WELD, *[BOOTH] * coats, "lane", LIFT, *e18.STATIONS]:
            found.append(f"car {car} went {steps}")
        found += [f"car {car} was in two places at {b[2]}" for a, b in zip(own, own[1:]) if b[2] < a[3]]
        told = [[s[1].rpartition(":")[2], seconds(s[2]), seconds(s[3])] for s in own]
        if told != answers["ways"][str(car)]:
            found.append(f"car {car} has the way {told}")
    for place in {s[1] for s in all_stays}:
        here = [s for s in all_stays if s[1] == place]
        most = max(sum(1 for b in here if b[2] <= a[2] < b[3]) for a in here)
        if most > LANES.get(place, 1):
            found.append(f"{place} held {most} cars")
    return found


def other_ways(right):
    """Recordings that differ from the right one by one thing, each of which must be noticed."""
    def change(edit):
        other = copy.deepcopy(right)
        edit(other)
        return other

    def of(rows, car, place, n=0):
        return sorted((s for s in rows if s[0] == car and s[1] == place), key=lambda s: s[2])[n]

    lane = next(s[1] for s in right if s[0] == 7 and s[1] in LANES)
    return {"not-welded": change(lambda r: r.remove(of(r, 5, WELD))),
            "not-painted": change(lambda r: r.remove(of(r, 5, BOOTH))),
            "second-coat-lost": change(lambda r: r.remove(of(r, 7, BOOTH, 1))),
            "stored-before-the-last-coat": change(lambda r: of(r, 7, lane).__setitem__(2, moment(2700))),
            "painted-before-it-was-welded": change(lambda r: of(r, 1, BOOTH).__setitem__(slice(2, 4), [moment(500), moment(560)])),
            "weld-cell-holds-two": change(lambda r: of(r, 3, WELD).__setitem__(3, moment(970))),
            "booth-holds-two": change(lambda r: of(r, 3, BOOTH).__setitem__(3, moment(2230))),
            "two-cars-exchanged": change(lambda r: [s.__setitem__(0, {3: 5, 5: 3}.get(s[0], s[0])) for s in r if s[1] == BOOTH]),
            "in-the-oven": change(lambda r: r.append([4, OVEN, moment(2290), moment(2400)])),
            "place-not-approved": change(lambda r: of(r, 2, WELD).__setitem__(1, WELD + "9")),
            "never-left": change(lambda r: of(r, 8, e18.STATIONS[2]).__setitem__(3, None))}


def changed_answers():
    """Every answer sheet that differs from the right one by one second, one place or one stay."""
    for car, way in ANSWERS["ways"].items():
        for i, (place, *_) in enumerate(way):
            for edit in (lambda w: w[i].__setitem__(0, "paint-oven" if place != "paint-oven" else "weld-cell"), lambda w: w[i].__setitem__(1, w[i][1] + 1),
                         lambda w: w[i].__setitem__(2, w[i][2] - 1), lambda w: w.pop(i)):
                other = copy.deepcopy(ANSWERS)
                edit(other["ways"][car])
                yield other


# ---- origin

def pressed_in(history):
    """{car: start of every press work its panels came from}, from the published events alone."""
    works = [e for e in history if e["type"] == "TransformationEvent"]
    made = {}
    for e in works:
        for x in (*e.get("outputEPCList", []), *(q["epcClass"] for q in e.get("outputQuantityList", []))):
            made.setdefault(x, []).append(e)
    found = {}
    for e in works:
        for x in e.get("outputEPCList", []):
            if ":unit:" in x:
                used = (*e.get("inputEPCList", []), *(q["epcClass"] for q in e.get("inputQuantityList", [])))
                found[str(number(x))] = sorted({seconds(p["sindri:startTime"]) for part in used for p in made[part]})
    return found


# ---- signals

def running(recording):
    """[{device, from, to}]: the stretches in which a robot reported that it was running, in the devices' own time."""
    found = []
    for device in (WELD, *ROBOTS):
        told = sorted((m["sourceTs"], m["value"]) for f in (recording / "ot.messages").glob("*.jsonl")
                      for r in map(json.loads, f.read_text(encoding="utf-8").splitlines()) if r["value"].get("device") == device
                      for m in r["value"].get("members", []) if m["metric"] == "Running")
        if device in ROBOTS and not told:
            raise RuntimeError(f"{device} reported nothing")
        begun = last = None
        for at, on in (*told, (None, False)):
            if on:
                begun, last = at if begun is None else begun, at
            elif begun is not None:
                found.append({"device": device, "from": begun, "to": last})
                begun = None
    return [x for x in found if x["device"] in ROBOTS]


def welded_by(stretches, all_stays):
    cell = [s for s in all_stays if s[1] == WELD]
    inside = {str(car): [] for car in CARS}
    outside = []
    for x in stretches:
        cars = [s[0] for s in cell if e19.millis(s[2]) <= x["from"] <= x["to"] < e19.millis(s[3])]
        if len(cars) == 1:
            inside[str(cars[0])].append(ROBOTS.index(x["device"]) + 1)
        else:
            outside.append(x)
    return {car: sorted(robots) for car, robots in inside.items()}, outside


# ---- quality

def judgements(here):
    """Every row in which Forseti judged a car, and when the last message it needed for that had arrived."""
    messages = {f.stem: f.read_text(encoding="utf-8").splitlines() for f in (here / "recording/ot.messages").glob("*.jsonl")}
    arrived = {b["cutId"]: max(json.loads(messages[p][o])["value"]["bridgeReceivedAt"] for p, o in b["throughOffsets"]["ot.messages"].items() if o >= 0)
               for b in json.loads((here / "recording/manifest.json").read_text(encoding="utf-8"))["batches"]}
    found = []
    for f in sorted((here / "judged/core/journals/forseti.affected").glob("*.jsonl")):
        waiting = []  # the rows of a cut come before the record that names the cut
        for line in map(json.loads, f.read_text(encoding="utf-8").splitlines()):
            if line["value"].get("type") == "progress":
                found += [{**row, "cutId": line["value"]["cutId"], "knownAt": arrived[line["value"]["cutId"]]} for row in waiting]
                waiting = []
            else:
                body = line["value"]["body"]
                waiting.append({"incidentId": line["key"]["incidentId"], "incidentRevision": body["incident"]["revision"], "unitId": line["key"]["unitId"],
                                "status": body["status"], "reason": body["reason"], "basis": [b["visitRef"]["arrivalEventId"] for b in body["basis"]]})
        if waiting:
            raise RuntimeError(f"{f.name}: rows after the last cut")
    return sorted(found, key=lambda x: (x["cutId"], x["unitId"]))


def by_now(all_stays, at):
    """{car: the last place it had reached by then, and whether it was still there}."""
    last = {car: max((s for s in all_stays if s[0] == car and s[2] <= at), key=lambda s: s[2]) for car in CARS}
    return {str(car): [s[1].rpartition(":")[2], s[3] > at] for car, s in last.items()}


# ---- scene

def differing(one, other):
    """The approved files that two releases do not have in common."""
    files = [{p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()} for root in (one, other)]
    return sorted(name for name in files[0].keys() | files[1].keys() if name not in OF_ONE_RELEASE and files[0].get(name) != files[1].get(name))


def judge_scene(scene):
    """idavoll's buildings, judged and composed by its own programs. It has the same approved files in a release of its own."""
    examples, at = scene.root / "public/examples", BUILDINGS["checkedAt"]
    fresh = scene.export()

    def building(b):
        judged = [(e, *scene.binding(e["sceneId"], e, examples / e["layer"], at)) for e in b["layers"]]
        composed, told = scene.composition(f"{pathlib.Path(b['shown']).name}-composition", [(e, report) for e, _, report, _ in judged], b["stage"], b["shown"])
        shown = all(json.loads(report.read_text(encoding="utf-8")) == json.loads((examples / e["example"]).read_text(encoding="utf-8")) for e, _, report, _ in judged)
        return [code for _, code, _, _ in judged], composed, shown, scene.drawn(b["shown"]), [t for _, code, _, t in judged if code] + [told] * bool(composed)

    with ThreadPoolExecutor(4) as pool:
        codes, composed, shown, drawn, told = zip(*pool.map(building, BUILDINGS["stages"]), strict=True)
    body = next(e for b in BUILDINGS["stages"] for e in b["layers"] if e["sceneId"] == "body-shop")
    text = (examples / body["layer"]).read_text(encoding="utf-8")
    exchanged = scene.out / "exchanged.usda"
    exchanged.write_text(text.replace('"weld-robot1"', '"?"').replace('"weld-robot2"', '"weld-robot1"').replace('"?"', '"weld-robot2"'), encoding="utf-8", newline="\n")
    refused, _, _ = scene.binding("exchanged", body, exchanged, at)
    expired, _, _ = scene.binding("expired", body, examples / body["layer"], BUILDINGS["afterTheHeadExpired"])
    return {
        "scene-is-the-published-one": fresh,
        "scene-layers-follow-the-release": all(c == 0 for x in codes for c in x) and sum(map(len, codes)) == 5,
        "scene-reports-are-the-ones-shown": all(shown),
        "scene-is-composed-of-its-layers": not any(composed),
        "control-exchanged-robots-are-refused": exchanged.read_text(encoding="utf-8") != text and refused == 1,
        "control-expired-head-is-not-verifiable": expired == 2,
    }, set().union(*drawn), [t for x in told for t in x]


# ---- the run

def main():
    p = argparse.ArgumentParser()
    for name in ("src", "forseti", "gates", "twin", "out"):
        p.add_argument(f"--{name}", type=lambda x: pathlib.Path(x).resolve(), required=True)
    p.add_argument("--python", required=True)
    a = p.parse_args()
    shutil.rmtree(a.out, ignore_errors=True)
    a.out.mkdir(parents=True)

    if SHOPS["recorded"]["loads"] != e17.PLANT["recorded"]["loads"]:
        raise RuntimeError("the store would take other skids than the shops loaded")
    registry = e19.approve(a)
    equipment, hierarchy, head = e18.approved(registry)
    places = e18.place_faults(STORE, e18.STATIONS, equipment)
    places += [f"{x} is not an approved cell" for x in (e19.AT["press"], WELD, BOOTH) if equipment.get(x, [None])[0] != e19.CELL]
    if places:
        raise RuntimeError(f"the plant is not the approved one: {places}")

    scene = e18.Scene(a.src, a.out, "plant")
    released = scene.registry / "mappings/releases/line2-release"
    here = registry / "mappings/releases" / head["id"] / head["version"] / "payload"
    other_files = {v.name: differing(here, v / "payload") for v in sorted(released.iterdir())}
    current = json.loads((scene.registry / "mappings/heads/line2.json").read_text(encoding="utf-8"))["version"]

    mes = e19.Mes(registry, a.out / "data")
    mes.apply(e19.shop_work().write(a.out / "shop.jsonl"))
    mes.apply(orders().write(a.out / "orders.jsonl"))
    genealogy = mes.export(a.out / "painted") / "genealogy.jsonl"
    schema = Draft202012Validator(json.loads((a.src / "resequence-twin-lab/docs/contracts/buffer-1.1.0.schema.json").read_text(encoding="utf-8")))
    robots = SHOPS["floor"]["robots"]
    exchanged = {**robots, "4": robots["5"], "5": robots["4"]}

    def signals(name, who):
        report = e19.judged(a, registry, a.out / name, records, who)
        return running(a.out / name / "recording"), report

    with ThreadPoolExecutor(4) as pool:
        scene_ = pool.submit(judge_scene, scene)
        crossings_ = pool.submit(e18.twin, a.twin, a.out / "twin", genealogy, STORE, schema)
        crossings = crossings_.result()
        mes.apply(with_incident(e18.on_the_line(crossings)).write(a.out / "line.jsonl"))
        records = mes.export(a.out / "records")
        told = {name: pool.submit(signals, name, who) for name, who in (("cell", robots), ("cell-exchanged", exchanged))}
        stretches, compared = ({name: x.result()[i] for name, x in told.items()} for i in (0, 1))
        scene_cases, drawn, scene_told = scene_.result()

    history, visits = valid(published(records)), published(records, "occupancy.jsonl")
    all_stays = ways(crossings, visits, history)
    faults = way_faults(all_stays, equipment)
    noticed = {name: way_faults(other, equipment) for name, other in other_ways(all_stays).items()}
    sheets = list(changed_answers())
    unnoticed = sum(not way_faults(all_stays, equipment, s) for s in sheets)
    origin = pressed_in(history)
    who = {name: welded_by(x, all_stays) for name, x in stretches.items()}
    incident = ORDERS["incident"]["id"]
    in_cell = sorted(int(u[-13:]) for u in mes.hold(incident)["units"])
    forseti = {name: e19.by_forseti(a.out / name) for name in told}
    rows, answer = judgements(a.out / "cell"), ANSWERS["quality"]
    arrivals = {v["eventId"]: (number(v["unitId"]), v["readPoint"]) for v in visits if v["bizStep"].endswith(":arriving")}
    models = {str(number(e["outputEPCList"][0])): e["ilmd"]["sindri:model"] for e in history if "ilmd" in e}
    pressed = [e for e in history if e["type"] == "TransformationEvent" and e["readPoint"]["id"].endswith(e19.AT["press"])]
    everywhere = {s[1] for s in all_stays} | {e["readPoint"]["id"].removeprefix("urn:sindri:loc:") for e in history if "readPoint" in e and ":loc:" in e["readPoint"]["id"]}

    recording = a.out / "recording"
    recording.mkdir()
    for source, name in ((a.out / "twin/buffer/buffer.jsonl", "buffer.jsonl"), (records / "occupancy.jsonl", "occupancy.jsonl"), (records / "genealogy.jsonl", "genealogy.jsonl"),
                         (records / "incidents.jsonl", "incidents.jsonl")):
        shutil.copyfile(source, recording / name)
    (recording / "affected.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8", newline="\n")
    (recording / "running.jsonl").write_text("".join(json.dumps(x) + "\n" for x in stretches["cell"]), encoding="utf-8", newline="\n")
    replayed = scene.root / "replay/sources-plant"

    cases = {
        "one-release": sorted(p.name for p in (registry / "mappings/heads").glob("*.json")) == [f"{e19.STREAM}.json"] and (head["id"], head["version"]) == (e19.RELEASE, e19.VERSION),
        "places-are-approved": everywhere <= set(equipment),
        "every-car-takes-the-whole-way": not faults,
        "cars-are-traced-to-their-press-work": origin == ANSWERS["pressedIn"] and len(pressed) == len(SHOPS["recorded"]["press"]),
        "robots-run-only-on-their-cars": who["cell"] == (ANSWERS["robots"], []),
        "sindri-names-the-cars-in-the-cell": in_cell == answer["inCell"],
        "forseti-names-the-cars-of-the-robot": forseti["cell"][0] == {incident: answer["workedOn"]} and forseti["cell"][1] == {incident: answer["inCell"]}
            and not forseti["cell"][2] and set(answer["workedOn"]) < set(answer["inCell"]),
        "oracle-agrees": all(r["outcome"] == "equal" and r["differences"] == 0 and r["cutsCompared"] == r["cuts"] > 0 for r in compared.values()),
        "each-judgement-stands-on-a-visit": len(rows) >= len(answer["inCell"]) and all(x["basis"] and all(arrivals[b] == (number(x["unitId"]), WELD) for b in x["basis"]) for x in rows)
            and all(x["knownAt"] >= e19.millis(moment(ORDERS["incident"]["reportedAt"])) for x in rows),
        "the-way-says-where-they-are-by-then": by_now(all_stays, moment(ORDERS["incident"]["reportedAt"])) == answer["byThen"],
        "readings-agree-with-the-record": e17.mismatches(history) == [] and sum("sindri:identity" in e for e in history) == 2 * len(CARS),
        "cars-keep-their-models": models == ANSWERS["models"],
        "nothing-is-recorded-in-the-oven": OVEN in equipment and OVEN not in everywhere,
        **scene_cases,
        "scene-has-the-approved-files": other_files[current] == [],
        "scene-draws-every-place-used": {x.rpartition(":")[2] for x in everywhere | set(ROBOTS)} <= drawn,
        "scene-replays-this-recording": all((replayed / f.name).is_file() and (replayed / f.name).read_bytes() == f.read_bytes() for f in recording.iterdir()),
        "control-earlier-releases-have-other-files": len(other_files) > 1 and all(files for v, files in other_files.items() if v != current),
        "control-other-ways-are-noticed": all(noticed.values()) and len(noticed) == 11,
        "control-changed-answer-fails": len(sheets) == 228 and unnoticed == 0,
        "control-exchanged-robots-are-noticed": who["cell-exchanged"][0] != ANSWERS["robots"],
        "control-exchanged-robots-change-the-cars": forseti["cell-exchanged"][0] == {incident: answer["ifExchanged"]},
    }
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(recording.iterdir())}
    (recording / "recording.json").write_text(json.dumps(
        {"id": "E20", "release": {k: head[k] for k in ("id", "version", "sha256")}, "hierarchySha256": hashlib.sha256(hierarchy).hexdigest(), "files": files}, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    report = {"id": "E20", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "way": faults, "pressedIn": origin, "robots": who["cell"],
              "quality": {"inCell": in_cell, "workedOn": {n: f[0] for n, f in forseti.items()}, "rows": len(rows)}, "noticedWays": noticed, "changedAnswers": len(sheets), "unnoticed": unnoticed,
              "scene": scene_told, "differingFiles": {v: len(files) for v, files in other_files.items()}}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
