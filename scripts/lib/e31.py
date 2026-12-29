"""E31: six welded bodies get their layers of paint, and nobody calls the paint finished while a layer is missing, raw or unchecked.

    python scripts/lib/e31.py --src work/src --gates <bifrost-gates.jar> --out work/e31/runs

Tyr's bundle with the end of the line is approved and published, and then the one with the whole paint line as the next release.
Its station use says that cars are scanned in the dip tank, in both ovens and at the check, and how many are in there at once.
Sindri reads the second. scenarios/e31/plant.json says what it was told, scenarios/e31/answers.json holds the answers, written by
hand: for three moments, and at the end for what is on the cars.

  cars     what Sindri says when somebody asks to let the car go: what its paint lacks, or that only its order is open
  holds    which cars a quality incident concerns: every car that was in an oven then, or the bodies painted in a booth
  layers   which batches each layer of a car came from
  batches  which cars got a batch, and whether that is sure

Every answer is worked out a second time here, from the published files and the definitions in plant.json, and that working-out is
then made wrong in the ways that are easy to get wrong. Each of them must give another answer. The run leaves one recording for
the 3D scene.
"""

import argparse
import copy
import hashlib
import json
import pathlib
import re
import shutil
import sys

from jsonschema import Draft202012Validator

import e19
import e28
from e17 import Commands, body, moment, number, published, short, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e31"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = {k: v for k, v in json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8")).items() if k != "description"}
AT, ASKED, STEPS = PLANT["stations"], PLANT["asked"], PLANT["steps"]
CARS = {int(n): car for n, car in PLANT["cars"].items()}
LAYERS = [w["layer"] for w in PLANT["coats"]]
BUNDLES = (("eol-bundle", "1.0.0"), ("paint-bundle", "1.1.0"))
OPERATIONS = [{"equipment": f"{e28.AT['tools']}:nutrunner1", "joiningProcessId": "TP-10"}]
ADDED = {f"{e19.SITE}:paint-line:{s}": e19.CELL for s in ("pt-ed-cell", "ed-oven", "sealer-cell", "primer-booth", "clear-booth", "paint-inspect")}
USE = "payload/data/station-use-0.json"
SCHEMAS = ("1.1.0", "1.2.0", "1.4.0", "1.5.0")
PAINT, START = "sindri:paint", "sindri:startTime"
DONE = "its paint is finished"


# ---- what the MES is told

def defined(model):
    return {"model": model, "operations": OPERATIONS,
            "coats": [{"layer": w["layer"], "stations": [AT[w["station"]]], **({"cure": {"stations": [AT[w["cure"]["station"]]], "seconds": w["cure"]["seconds"]}} if "cure" in w else {})}
                      for w in PLANT["coats"]],
            "inspections": [{**{k: v for k, v in i.items() if k != "station"}, "stations": [AT[i["station"]]]} for i in PLANT["inspections"][model]]}


def coat(n, layer, start, end, batches, **more):
    station = next(w["station"] for w in PLANT["coats"] if w["layer"] == layer)
    return {"happenedAt": moment(end), "startedAt": moment(start), "station": AT[station], "carrier": urn("skid", f"K{n}"), "layer": layer,
            "batches": [urn("paint", b) for b in batches], **more}


def checked(n, start, end, results):
    return {"happenedAt": moment(end), "startedAt": moment(start), "station": AT["inspect"], "unitId": unit_id(n),
            "results": [{"characteristic": k, "passed" if isinstance(v, bool) else "value": v} for k, v in results.items()]}


def told():
    """Everything that happened, in the order of time."""
    c = Commands("plant")

    def give(op, fields):
        c.did(fields["happenedAt"], op, **{k: v for k, v in fields.items() if k != "happenedAt"})

    for model in PLANT["inspections"]:
        c.add(moment(0), "define-product", **defined(model))
    c.did(moment(0), "receive-coils", epcList=[urn("coil", "C1")])
    for batch, colour in PLANT["paint"].items():
        c.did(moment(0), "receive-paint", batch=urn("paint", batch), colour=colour)
    for n, car in CARS.items():
        made, line = (PLANT[k]["from"] + PLANT[k]["every"] * (n - 1) for k in ("weld", "line"))
        c.did(moment(made + 50), "transform", station=AT["weld"], startedAt=moment(made), model=car["model"], inputEPCList=[urn("coil", "C1")],
              inputQuantityList=[], outputEPCList=[body(n)], outputQuantityList=[])
        c.add(moment(980), "create-order", orderId=f"WO-{n:03d}", unitId=unit_id(n), model=car["model"], operations=OPERATIONS)
        c.add(moment(981), "release-order", orderId=f"WO-{n:03d}")
        c.did(moment(990), "load-carrier", carrier=urn("skid", f"K{n}"), unit=body(n))
        for station in ("dip", "dip-oven", "oven", "inspect"):
            start, end = car.get(station, STEPS[station])
            scans(c, n, station, line + start, line + end)
        for layer, batches in (("e-coat", ["ED1"]), ("sealer", ["SL1"]), ("primer", car.get("primer", ["PR2"])), ("base", [car["base"]]), ("clear", ["CL1"])):
            give("paint", coat(n, layer, *(line + s for s in STEPS[layer]), batches))
        give("inspect", checked(n, *(line + s for s in STEPS["inspection"]), {"film-build": car["film"], "surface": car.get("surface", True)}))
    for x in PLANT["again"]:
        n, (start, end) = x["unit"], x["at"]
        if "coat" in x:
            give("paint", coat(n, x["coat"], start, end, [x["batch"]], repaintReason=x["reason"]))
            continue
        scans(c, n, x.get("stay", "inspect"), start, end)
        if "repair" in x:
            c.did(moment(end - 10), "rework", startedAt=moment(start + 10), station=AT["inspect"], unitId=unit_id(n), characteristics=x["repair"])
        elif "results" in x:
            give("inspect", checked(n, start + 10, end - 10, x["results"]))
    for name, i in PLANT["incidents"].items():
        c.add(moment(i["reported"]), "report-incident", incidentId=name, source="line-inspection", equipment=AT[i["equipment"]], kind=i["kind"],
              detectedAt=moment(i["suspect"][1]), suspectFrom=moment(i["suspect"][0]), suspectTo=moment(i["suspect"][1]), evidenceRef=f"urn:example:inspection:{name}")
    return c


def scans(c, n, station, start, end):
    for op, at in (("arrive", start), ("depart", end)):
        c.add(moment(at), op, unitId=unit_id(n), station=AT[station], scannedAt=moment(at))


# ---- what the MES answers

SAID = ((r"may not leave: (\S+) failed and was not repaired", "{}: failed and not repaired"), (r"may not leave: (\S+) was not baked for \d+ s", "{}: not baked long enough"),
        (r"may not leave: (\S+) was not applied after the last coat of (\S+)", "{}: not applied after {}"), (r"may not leave: (\S+) was not applied$", "{}: not applied"),
        (r"may not leave: (\S+) was not inspected after the last coat", "{}: not inspected after the last coat"), (r"may not leave: (\S+) was not inspected after its repair", "{}: not inspected after its repair"), (r"may not leave: (\S+) was not inspected$", "{}: not inspected"),
        (r"order \S+ is Running$", DONE))


class Mes(e28.Mes):
    """Sindri on one of the two releases approved here."""

    def __init__(self, registry, data, version="1.1.0", release=None):
        super().__init__(registry, data, version="1.1.0", release=release or registry / f"mappings/releases/{e19.RELEASE}/{version}")
        n = [v for _, v in BUNDLES].index(version) + 1
        self.base[self.base.index("--approval") + 1] = registry / f"mappings/attestations/approval-{n}.dsse.json"

    def cars(self, at):
        """Ask to ship every body. Its order is still open, so it is refused either way, and no refusal leaves a record."""
        found = {}
        for n in CARS:
            said = self.one(f"ask-{n}-{at}", "ship", at, happenedAt=moment(at), unitId=unit_id(n))
            found[str(n)] = next((code.format(*m.groups()) for pattern, code in SAID if (m := re.search(pattern, said))), said)
        return found

    def holds(self, at):
        found = {}
        for i in (i for i, x in PLANT["incidents"].items() if x["reported"] <= at):
            said = self.hold(i)
            found[i] = {"sure": [number(u) for u in said["confirmed"]], "maybe": [number(u) for u in said["candidate"]]} if "confirmed" in said else {"seen": [number(u) for u in said["units"]]}
        return found

    def layers(self):
        return {str(n): {layer: [[short(b) for b in c["batches"]] for c in self.trace(body(n))["coats"] if c["layer"] == layer] for layer in LAYERS} for n in CARS}

    def batches(self):
        said = {b: self.trace(urn("paint", b))["madeInto"] for b in ANSWERS["batches"]}
        return {b: {"sure": sorted(map(number, s["confirmed"])), "maybe": sorted(map(number, s["candidate"]))} for b, s in said.items()}


# ---- the same answers worked out here

WRONG = ("first-coat-counts", "time-since-the-coat-is-enough", "a-stay-before-the-coat-counts", "stays-are-added-up", "the-layer-above-may-stay", "inspections-last-for-ever", "a-repair-is-enough",
         "limits-of-the-other-model", "one-car-in-an-oven", "partly-is-sure", "booths-hold-nobody", "a-mixed-batch-is-sure", "end-included")


def seconds(a, b):
    """From one time of the published files to another; those are stamps in one file and milliseconds in the other."""
    return (b - a) / 1000


def why_not(n, events, visits, wrong=None):
    """What the paint of the car lacks, from its published events and the definitions in plant.json."""
    mine = [e for e in events if e.get("epcList") == [body(n)]]
    last, stays = {}, [v for v in visits if v["unit"] == n and v["left"]]
    for e in mine:
        if PAINT in e and not (wrong == "first-coat-counts" and e[PAINT]["layer"] in last):
            last[e[PAINT]["layer"]] = e
    below = None
    for w in PLANT["coats"]:
        name = w["layer"]
        if name not in last:
            return f"{name}: not applied"
        done = e19.millis(last[name]["eventTime"])
        if below and done < below[1] and wrong != "the-layer-above-may-stay":
            return f"{name}: not applied after {below[0]}"
        if "cure" in w:
            baked = [seconds(v["came"] if wrong == "a-stay-before-the-coat-counts" else max(v["came"], done), v["left"]) for v in stays
                     if v["station"] == AT[w["cure"]["station"]]]
            if wrong == "time-since-the-coat-is-enough":
                baked = [seconds(done, v["left"]) for v in stays]
            if (sum(b for b in baked if b > 0) if wrong == "stays-are-added-up" else max(baked, default=0)) < w["cure"]["seconds"]:
                return f"{name}: not baked long enough"
        below = name, done
    painted = max(e19.millis(e["eventTime"]) for e in last.values())
    model = CARS[n]["model"] if wrong != "limits-of-the-other-model" else {"sedan": "suv", "suv": "sedan"}[CARS[n]["model"]]
    for i in PLANT["inspections"][model]:
        name, state, began = i["characteristic"], "not inspected", 0
        for e in mine:
            if e.get("bizStep") == "repairing" and name in e["sindri:repaired"]:
                state = "good" if wrong == "a-repair-is-enough" else "not inspected after its repair"
                began = e19.millis(e[START])
            for r in (e["sensorElementList"][0]["sensorReport"] if e.get("bizStep") == "inspecting" else ()):
                if r["type"].rpartition(":")[2] != name:
                    continue
                passed = r["booleanValue"] if "booleanValue" in r else i.get("min", r["value"]) <= r["value"] <= i.get("max", r["value"])
                if not passed:
                    state = "failed and not repaired"
                elif state != "failed and not repaired":
                    state, began = "good", e19.millis(e[START])
        if state == "good" and began < painted and wrong != "inspections-last-for-ever":
            state = "not inspected after the last coat"
        if state != "good":
            return f"{name}: {state}"
    return DONE


def concerned(i, events, visits, wrong):
    start, end, seen = i["suspectFrom"], i["suspectTo"], [v for v in visits if v["station"] == i["stationRef"]]
    if seen:
        units = sorted({v["unit"] for v in seen if v["came"] < end and (not v["left"] or v["left"] > start)})
        return {"seen": units[:1] if wrong == "one-car-in-an-oven" else units}
    if wrong == "booths-hold-nobody":
        return {"seen": []}
    sure, maybe = set(), set()
    for e in events:
        if PAINT not in e or not e["readPoint"]["id"].endswith(i["stationRef"]):
            continue
        began, ended = e19.millis(e[START]), e19.millis(e["eventTime"])
        if (began <= end if wrong == "end-included" else began < end) and ended > start:
            (sure if start <= began and ended <= end or wrong == "partly-is-sure" else maybe).add(number(e["epcList"][0]))
    return {"sure": sorted(sure), "maybe": sorted(maybe - sure)}


def stays_of(records):
    scans = published(records, "occupancy.jsonl")
    left = {v["arrivalEventId"]: v["eventTime"] for v in scans if v["bizStep"].endswith(":departing")}
    return [{"unit": number(v["unitId"]), "station": v["readPoint"], "came": v["eventTime"], "left": left.get(v["eventId"])} for v in scans if v["bizStep"].endswith(":arriving")]


def worked_out(records, wrong=None):
    events, visits = valid(published(records)), stays_of(records)
    return {"cars": {str(n): why_not(n, events, visits, wrong) for n in CARS},
            "holds": {i["incidentId"]: concerned(i, events, visits, wrong) for i in published(records, "incidents.jsonl")}}


def on_the_cars(records, wrong=None):
    """The layers of every car and the cars of every batch, at the end."""
    coats = [e for e in valid(published(records)) if PAINT in e]
    layers = {str(n): {layer: [[short(b) for b in e[PAINT]["batches"]] for e in coats if e["epcList"] == [body(n)] and e[PAINT]["layer"] == layer] for layer in LAYERS} for n in CARS}
    batches = {}
    for b in ANSWERS["batches"]:
        got = [e for e in coats if urn("paint", b) in e[PAINT]["batches"]]
        sure = {number(e["epcList"][0]) for e in got if len(e[PAINT]["batches"]) == 1 or wrong == "a-mixed-batch-is-sure"}
        batches[b] = {"sure": sorted(sure), "maybe": sorted({number(e["epcList"][0]) for e in got} - sure)}
    return {"layers": layers, "batches": batches}


def cells(sheet):
    """Every single answer of a sheet, by its place in it."""
    return {f"{a}/{b}/{c}": x for a, part in sheet.items() for b, inner in part.items() for c, x in inner.items()}


# ---- the judgement

def refusals(registry, data, here):
    """What Sindri must refuse, and record nothing: asked at the end, when car 4 waits for its inspection."""
    shutil.copytree(data, here / "data")
    mes, at = Mes(registry, here / "data"), ASKED["final"]
    asked = {
        "end-before-the-paint-is-finished": ("end-order", {"orderId": "WO-004"}, "film-build was not inspected after the last coat"),
        "a-layer-that-is-not-defined": ("paint", {**coat(4, "base", at - 20, at, ["W2"], repaintReason="x"), "layer": "varnish"}, "has no layer varnish"),
        "a-coat-without-its-layer": ("paint", {k: v for k, v in coat(4, "base", at - 20, at, ["W2"], repaintReason="x").items() if k != "layer"}, "has no layer None"),
        "a-layer-in-another-booth": ("paint", {**coat(4, "base", at - 20, at, ["W2"], repaintReason="x"), "station": AT["clear"]}, "base is not applied at"),
        "a-repaint-without-a-reason": ("paint", coat(4, "base", at - 20, at, ["W2"]), "a repaint has a reason"),
        "a-reason-without-a-first-coat": ("paint", coat(4, "base", at - 20, at, ["W2", "R1"], repaintReason="x"), "differ in colour"),
        "dipped-without-being-there": ("paint", coat(4, "e-coat", at - 20, at, ["ED1"], repaintReason="x"), "was not in"),
        "paint-that-never-came": ("paint", coat(4, "base", at - 20, at, ["W9"], repaintReason="x"), "was not received yet")}
    found = {name: why in mes.one(name, op, at, **fields) for name, (op, fields, why) in asked.items()}
    # Three cars fit into an oven. The fourth has to wait.
    full = Commands("in")
    for k, n in enumerate((1, 3, 5)):
        full.add(moment(at + k), "arrive", unitId=unit_id(n), station=AT["oven"], scannedAt=moment(at + k))
    mes.apply(full.write(here / "in.jsonl"))
    found["a-fourth-car-in-the-oven"] = "is occupied" in mes.one("fourth", "arrive", at + 5, unitId=unit_id(6), station=AT["oven"], scannedAt=moment(at + 5))
    return found


def of_the_first_layer(registry, here):
    """A body without its e-coat gets no other layer. Asked of a line that has painted nothing yet."""
    c, _ = e28.split(told(), moment(995))
    mes = Mes(registry, here / "fresh")
    mes.apply(c.write(here / "fresh.jsonl"))
    return {"a-layer-over-nothing": "goes over e-coat" in mes.one("over-nothing", "paint", 1100, **coat(1, "base", 1050, 1090, ["R1"]))}


def of_releases(registry, out):
    """The station use is what was approved: before the paint line was in it, nobody was scanned in an oven."""
    old = Mes(registry, out / "old/data", "1.0.0")
    old.data.parent.mkdir()
    painted = {k: v for k, v in defined("sedan").items() if k != "inspections"}
    return {"ovens-of-the-next-release": "applied at approved stations and baked where cars are scanned" in old.one("sedan", "define-product", 0, **painted)}


def changed_answers():
    """Every answer sheet that differs from the right one by one answer."""
    said = {x for m in ASKED for x in ANSWERS[m]["cars"].values()}
    for m in ASKED:
        for n, right in ANSWERS[m]["cars"].items():
            for other in said - {right}:
                sheet = copy.deepcopy(ANSWERS)
                sheet[m]["cars"][n] = other
                yield sheet
        for i, cell in ANSWERS[m]["holds"].items():
            for kind in cell:
                for n in CARS:
                    sheet = copy.deepcopy(ANSWERS)
                    found = sheet[m]["holds"][i][kind]
                    sheet[m]["holds"][i][kind] = sorted(set(found) ^ {n})
                    yield sheet
    for n in ANSWERS["layers"]:
        for layer in LAYERS:
            sheet = copy.deepcopy(ANSWERS)
            sheet["layers"][n][layer][-1] = ["other"]
            yield sheet


def record(out, registry, records, found, cars):
    """What the 3D scene replays: the files Sindri published by the end, and what it answered."""
    out.mkdir()
    for name in ("genealogy.jsonl", "occupancy.jsonl", "incidents.jsonl"):
        shutil.copyfile(records["final"] / name, out / name)
    (out / "answers.json").write_text(json.dumps({**{m: {"askedAt": moment(at), **found[m]} for m, at in ASKED.items()}, "batches": cars["batches"]}, indent=2) + "\n",
                                      encoding="utf-8", newline="\n")
    head = json.loads((registry / f"mappings/heads/{e19.STREAM}.json").read_text(encoding="utf-8"))
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.iterdir())}
    (out / "recording.json").write_text(json.dumps({"id": "E31", "release": {k: head[k] for k in ("id", "version", "sha256")}, "files": files}, indent=2) + "\n",
                                        encoding="utf-8", newline="\n")


def main():
    p = argparse.ArgumentParser()
    for name in ("src", "gates", "out"):
        p.add_argument(f"--{name}", type=pathlib.Path, required=True)
    a = p.parse_args()
    a.src, a.gates, a.out = (x.resolve() for x in (a.src, a.gates, a.out))
    shutil.rmtree(a.out, ignore_errors=True)
    a.out.mkdir(parents=True)
    registry = e19.approve(a, BUNDLES)
    before, now = (e19.equipment(registry, v) for _, v in BUNDLES)

    mes, commands = Mes(registry, a.out / "data"), a.out / "commands"
    commands.mkdir()
    records, found, rest = {}, {}, told()
    for m, at in ASKED.items():
        first, rest = e28.split(rest, moment(at))
        mes.apply(first.write(commands / f"{m}.jsonl"))
        records[m] = mes.export(a.out / m)
        found[m] = {"cars": mes.cars(at), "holds": mes.holds(at)}
    cars = {"layers": mes.layers(), "batches": mes.batches()}
    (a.out / "refused").mkdir()
    refused = {**refusals(registry, mes.data, a.out / "refused"), **of_the_first_layer(registry, a.out / "refused"), **of_releases(registry, a.out)}

    again = {**{m: worked_out(r) for m, r in records.items()}, **on_the_cars(records["final"])}
    wrong = {}
    for w in WRONG:
        other = {**{m: worked_out(r, w) for m, r in records.items()}, **on_the_cars(records["final"], w)}
        right, given = cells(again), cells(other)
        wrong[w] = sorted(k for k in right if given.get(k) != right[k])
    sheets = list(changed_answers())
    clouds = [json.loads(x) for x in (records["final"] / "genealogy.jsonl").read_text(encoding="utf-8").splitlines()]
    schemas = {v: Draft202012Validator(json.loads((a.src / f"sindri/sindri/schemas/genealogy-{v}.schema.json").read_text(encoding="utf-8"))) for v in SCHEMAS}
    coats = [x for x in clouds if PAINT in x["data"]]
    visits = stays_of(records["final"])
    together = max(sum(v["station"] == w["station"] and v["came"] <= w["came"] < v["left"] for v in visits) for w in visits)
    whole = (records["final"] / "genealogy.jsonl").read_bytes()

    cases = {
        "six-stations-added-and-the-rest-unchanged": now == {**before, **ADDED} and not set(before) & set(ADDED),
        "the-station-use-is-tyrs-file": (registry / f"mappings/releases/{e19.RELEASE}/1.1.0" / USE).read_bytes()
        == (a.src / "tyr/fixtures/scene-binding/paint-bundle/data/station-use-0.json").read_bytes(),
        "sindri-says-what-the-paint-lacks": {**found, **cars} == ANSWERS,
        "worked-out-again-the-same": again == ANSWERS,
        "three-cars-were-in-one-oven": together == 3,
        "the-earlier-records-are-only-continued": all(whole.startswith(x) and x for x in ((records[m] / "genealogy.jsonl").read_bytes() for m in ("early", "middle"))),
        "coats-name-the-new-schema": len(coats) == len(CARS) * len(LAYERS) + sum("coat" in x for x in PLANT["again"]) and all(
            (x["dataschema"] == "urn:sindri:schema:genealogy:1.5.0") == (x in coats) and schemas[x["dataschema"][-5:]].is_valid(x["data"]) for x in clouds),
        "refusals": all(refused.values()) and len(refused) == 11,
        "control-each-wrong-way-is-noticed": all(wrong.values()),
        "control-changed-answer-fails": len(sheets) > 0 and not any(s in ({**found, **cars}, again) for s in sheets),
    }
    report = {"id": "E31", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "sindri": {**found, **cars}, "workedOut": again,
              "wrongWays": wrong, "refused": refused, "changedAnswers": len(sheets), "events": len(clouds), "coats": len(coats)}
    record(a.out / "recording", registry, records, found, cars)
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
