"""E32: six bodies from the coil to the body check, and every panel is followed through the part it was welded into.

    python scripts/lib/e32.py --src work/src --gates <bifrost-gates.jar> --out work/e32/runs

Tyr's bundle with the paint line is approved and published, and then the one with the whole press and body lines as the next
release. Its station use says that cars are scanned from the framing cell on and that the robots there take work orders.
Sindri reads the second. scenarios/e32/plant.json says what it was told, scenarios/e32/answers.json holds the answers, written by
hand for three moments: before most bodies exist, while a door of car 2 is off, and at the end.

  cars     what each car is made of, with how sure that is
  went     which parts and which cars a panel, a lot of blanks or a coil went into
  holds    which cars a quality incident concerns. In the closure cell a hood is made for the next car while another car
           stands there, so an incident concerns both
  permits  which program each robot was permitted on each visit to the framing cell

Every answer is worked out a second time here, from the published files and the definitions in plant.json, and that working-out is
then made wrong in the ways that are easy to get wrong. Each of them must give another answer. The run leaves one recording for
the 3D scene. What the robots then did is not asked here: that takes their controllers.
"""

import argparse
import copy
import hashlib
import json
import pathlib
import shutil
import sys

from jsonschema import Draft202012Validator

import e19
import e28
import e31
from e17 import Commands, body, moment, number, published, short, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e32"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = {k: v for k, v in json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8")).items() if k != "description"}
AT, ASKED, CARS = PLANT["stations"], PLANT["asked"], {int(n): model for n, model in PLANT["cars"].items()}
BUNDLES = (("paint-bundle", "1.0.0"), ("body-bundle", "1.1.0"))
ADDED = {f"{e19.SITE}:{s}": e19.CELL for s in ("press-line:blanking-cell", *(f"body-line:{c}" for c in ("underbody-cell", "side-lh-cell", "side-rh-cell", "closure-cell", "body-inspect")))}
NUTRUNNER = {"equipment": f"{e28.AT['tools']}:nutrunner1", "joiningProcessId": "TP-10"}
SCHEMAS = ("1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.6.0")
START = "sindri:startTime"
CLOSURES = {"hood": ("HD", "H"), "door-rh": ("DR", "B"), "door-lh": ("DL", "A")}


# ---- what the MES is told

def programs(model, at):
    """The programs of the definition that was the newest one then."""
    return [p[model] for p in PLANT["programs"] if p["from"] <= at and model in p][-1]


def operations(model, at):
    return [*({"equipment": f"{AT['framing']}:{robot}", "joiningProcessId": program} for robot, program in programs(model, at).items()), NUTRUNNER]


def defined(model, at):
    return {"model": model, "operations": operations(model, at),
            "parts": [{"partNumber": f"{name}-{model}", "quantity": 1, "stations": [AT[station]]} for name, station in PLANT["parts"].items()],
            "inspections": [{**{k: v for k, v in i.items() if k != "station"}, "stations": [AT[i["station"]]]} for i in PLANT["inspections"]]}


def made(station, start, end, into, out, **more):
    """A transform: coils, panels and lots go in, and what comes out is given as the fields of the command."""
    lots = {k: v for k, v in into if ":lot:" in k}
    return {"happenedAt": moment(end), "startedAt": moment(start), "station": AT[station], "inputEPCList": [k for k, _ in into if k not in lots],
            "inputQuantityList": [{"epcClass": k, "quantity": v} for k, v in lots.items()], "outputEPCList": [], "outputQuantityList": [], **out, **more}


def panels(names):
    return [(urn("panel", p), 1) for p in names]


def parts(names):
    return {"outputEPCList": [urn("part", p) for p in names]}


def fitting(n, start, end, station, names, op="install"):
    return op, {"happenedAt": moment(end), "startedAt": moment(start), "station": AT[station], "parent": body(n), "parts": [urn("part", p) for p in names]}


def checked(n, start, end, results):
    return "inspect", {"happenedAt": moment(end), "startedAt": moment(start), "station": AT["inspect"], "unitId": unit_id(n),
                       "results": [{"characteristic": k, "passed" if isinstance(v, bool) else "value": v} for k, v in results.items()]}


def repaired(n, start, end, station, name):
    return "rework", {"happenedAt": moment(end), "startedAt": moment(start), "station": AT[station], "unitId": unit_id(n), "characteristics": [name]}


def told():
    """Everything that happened. Work that ends when a car leaves is told before the car leaves."""
    c = Commands("plant")

    def give(op, fields):
        c.did(fields["happenedAt"], op, **{k: v for k, v in fields.items() if k != "happenedAt"})

    def permits(n, at):
        for k, robot in enumerate(programs(CARS[n], PLANT["body"]["order"] + PLANT["takt"] * (n - 1))):
            c.add(moment(at + k), "issue-permit", unitId=unit_id(n), equipment=f"{AT['framing']}:{robot}")

    for p in PLANT["programs"]:
        for model in (m for m in p if m != "from"):
            c.add(moment(p["from"]), "define-product", **defined(model, p["from"]))
    c.did(moment(0), "receive-coils", epcList=[urn("coil", x) for x in PLANT["coils"]])
    for b in PLANT["blanks"]:
        give("transform", made("blanking", *b["at"], [(urn("coil", b["coil"]), 1)], {"outputQuantityList": [{"epcClass": urn("lot", b["lot"]), "quantity": b["quantity"]}]}))
    for p in PLANT["press"]:
        out = p.get("panels") or p["parts"]
        into = [(urn("coil", p["coil"]), 1)] if "coil" in p else [(urn("lot", p["lot"]), len(out))]
        give("transform", made("press", *p["at"], into, {"outputEPCList": [urn("panel", x) for x in out]} if "panels" in p else parts(out),
                               **({"partNumber": p["number"]} if "number" in p else {})))
    for s in PLANT["sides"]:
        give("transform", made(s["side"], *s["at"], panels(s["panels"]), parts(s["parts"]), partNumber=f"{s['side']}-{s['model']}"))
    for n, model in CARS.items():
        late = PLANT["takt"] * (n - 1)
        at = {k: [x + late for x in v] for k, v in {**{k: v for k, v in PLANT["body"].items() if k != "order"}, **PLANT["closures"]}.items()}
        give("transform", made("underbody", *at["underbody"], panels([f"F{n}"]), {"outputEPCList": [body(n)]}, model=model))
        ordered = PLANT["body"]["order"] + late
        c.add(moment(ordered), "create-order", orderId=f"WO-{n:03d}", unitId=unit_id(n), model=model, operations=operations(model, ordered))
        c.add(moment(ordered + 1), "release-order", orderId=f"WO-{n:03d}")
        for name, (panel, part) in CLOSURES.items():
            give("transform", made("closure", *at[name], panels([f"{panel}{n}"]), parts([f"{part}{n}"]), partNumber=f"{name}-{model}"))
        for station in ("framing", "closure", "inspect"):
            scans(c, n, station, *at[station])
        permits(n, at["framing"][0] + 2)
        give(*fitting(n, at["framing"][0] + 10, at["framing"][1] - 10, "framing", [PLANT["fitted"].get(str(n), f"L{n}"), f"R{n}", f"T{n}"]))
        give(*fitting(n, at["closure"][0] + 10, at["closure"][1] - 10, "closure", [f"A{n}", f"B{n}", f"H{n}"]))
        give(*checked(n, at["inspect"][0] + 10, at["inspect"][1] - 10, PLANT["found"].get(str(n), PLANT["good"])))
    # The spots of car 4 are welded again. The left door of car 2 comes off, is set and goes back.
    scans(c, 4, "framing", 1840, 1900)
    permits(4, 1842)
    give(*repaired(4, 1850, 1890, "framing", "welds"))
    scans(c, 4, "inspect", 2012, 2060)
    give(*checked(4, 2020, 2050, PLANT["good"]))
    scans(c, 2, "closure", 1960, 2070)
    give(*fitting(2, 1970, 1990, "closure", ["A2"], "remove"))
    give(*fitting(2, 2030, 2050, "closure", ["A2"]))
    give(*repaired(2, 2052, 2062, "closure", "gap"))
    scans(c, 2, "inspect", 2080, 2130)
    give(*checked(2, 2090, 2120, PLANT["good"]))
    for name, i in PLANT["incidents"].items():
        c.add(moment(i["reported"]), "report-incident", incidentId=name, source="line-inspection", equipment=AT[i["equipment"]], kind="tool-check-failed",
              detectedAt=moment(i["suspect"][1]), suspectFrom=moment(i["suspect"][0]), suspectTo=moment(i["suspect"][1]), evidenceRef=f"urn:example:inspection:{name}")
    return c


def scans(c, n, station, start, end):
    for op, at in (("arrive", start), ("depart", end)):
        c.add(moment(at), op, unitId=unit_id(n), station=AT[station], scannedAt=moment(at))


# ---- what the MES answers

def graded(said):
    return {"sure": sorted(map(number, said["confirmed"])), "maybe": sorted(map(number, said["candidate"]))}


class Mes(e31.Mes):
    """Sindri on one of the two releases approved here."""

    def cars(self, records):
        found = {}
        for n in bodies(records):
            said = self.trace(body(n))["madeOf"]
            found[str(n)] = {"sure": sorted(map(short, said["confirmed"])), "maybe": sorted(map(short, said["candidate"]))}
        return found

    def went(self):
        found = {}
        for m in PLANT["followed"]:
            said = self.trace(material(m))["madeInto"]
            cars = graded({k: [x for x in v if ":unit:" in x] for k, v in said.items()})
            found[m] = {"parts": sorted(short(x) for v in said.values() for x in v if ":part:" in x), **cars}
        return found

    def holds(self, at):
        found = {}
        for i in (i for i, x in PLANT["incidents"].items() if x["reported"] <= at):
            said = self.hold(i)
            if "confirmed" in said:
                found[i] = graded(said)
            else:
                found[i] = {"seen": sorted(map(number, said["units"]))}
                if AT[PLANT["incidents"][i]["equipment"]] == AT["closure"]:
                    found[i]["holding"] = sorted(map(number, said.get("holdingParts", [])))
        return found


def material(name):
    return urn("lot" if name.startswith("BL") else "coil" if name.startswith("C") else "panel", name)


# ---- the same answers worked out here

WRONG = ("stops-at-the-part", "lots-are-sure", "many-to-many-is-sure", "pairs-by-position", "the-same-number-goes-together", "what-was-taken-off-is-on",
         "only-the-cars-that-were-there", "only-the-cars-that-hold-parts", "the-part-is-for-the-car-that-was-there", "a-part-that-is-off-is-forgotten", "when-it-was-put-on",
         "doubt-about-the-panel-is-kept", "partly-is-sure", "end-included",
         "the-newest-definition", "one-visit-per-car", "every-robot-of-the-cell", "programs-of-the-other-model")


def bodies(records):
    return sorted(number(e["outputEPCList"][0]) for e in valid(published(records)) if "sindri:model" in e.get("ilmd", {}))


def into(e):
    return [*e.get("inputEPCList", []), *(q["epcClass"] for q in e.get("inputQuantityList", []))]


def out_of(e):
    return [*e.get("outputEPCList", []), *(q["epcClass"] for q in e.get("outputQuantityList", []))]


def fitted_to(events, wrong=None):
    """What each part was put on first, and what it is on now."""
    first, now = {}, {}
    for e in (e for e in events if e["type"] == "AssociationEvent"):
        for part in e["childEPCs"]:
            if e["action"] == "ADD":
                first.setdefault(part, e["parentID"])
                now[part] = e["parentID"]
            elif wrong != "what-was-taken-off-is-on":
                now.pop(part)
    return first, now


def links(events, wrong):
    """From each material to what was made of it, or to what it is on, and whether that is sure."""
    found = {}
    for e in (e for e in events if e["type"] == "TransformationEvent"):
        ins, outs = into(e), out_of(e)
        for i, a in enumerate(ins):
            for k, b in enumerate(outs):
                sure = (len(ins) == 1 or len(outs) == 1 or wrong == "many-to-many-is-sure") and (":lot:" not in a + b or wrong == "lots-are-sure")
                if wrong == "pairs-by-position" and len(ins) > 1 and len(outs) > 1:
                    if i * len(outs) // len(ins) != k:
                        continue
                    sure = True
                found.setdefault(a, {})[b] = sure
    for part, thing in fitted_to(events, wrong)[1].items():
        if wrong != "stops-at-the-part":
            found[part] = {thing: True}
    return found


def follow(start, found):
    seen, todo = {}, [(start, True)]
    while todo:
        at, sure = todo.pop()
        for to, good in found.get(at, {}).items():
            if to not in seen or sure and good and not seen[to]:
                seen[to] = sure and good
                todo.append((to, sure and good))
    return seen


def followed(name, found, wrong):
    seen = follow(material(name), found)
    cars = {number(m): sure for m, sure in seen.items() if ":unit:" in m}
    if wrong == "the-same-number-goes-together" and material(name).startswith("urn:sindri:panel:") and cars:
        cars = {int(name[-1]): True}
    return {"parts": sorted(short(m) for m in seen if ":part:" in m), "sure": sorted(n for n, s in cars.items() if s), "maybe": sorted(n for n, s in cars.items() if not s)}


def made_of(records, found):
    things, cars = {m: follow(m, found) for m in found}, {}
    for n in bodies(records):
        mine = {m: seen[body(n)] for m, seen in things.items() if body(n) in seen}
        cars[str(n)] = {"sure": sorted(short(m) for m, s in mine.items() if s), "maybe": sorted(short(m) for m, s in mine.items() if not s)}
    return cars


def concerned(i, events, visits, scanned, wrong):
    """The cars of an incident: those that were in the station, or those that hold what was made there."""
    start, end, station = i["suspectFrom"], i["suspectTo"], i["stationRef"]
    first, now = fitted_to(events)
    put_on = {p: e19.millis(e[START]) for e in reversed(events) if e["type"] == "AssociationEvent" and e["action"] == "ADD" for p in e["childEPCs"]}
    suspect = {}
    for e in (e for e in events if e["type"] == "TransformationEvent"):  # in the order of recording, so what went in is known before
        began, ended = e19.millis(e[START]), e19.millis(e["eventTime"])
        if wrong == "when-it-was-put-on" and out_of(e)[0] in put_on:
            began = ended = put_on[out_of(e)[0]]
        mine = e["readPoint"]["id"].endswith(":" + station) and (began <= end if wrong == "end-included" else began < end) and ended > start
        whole = mine and (start <= began and ended <= end or wrong == "partly-is-sure")
        before = [suspect[m] for m in into(e) if m in suspect]
        for m in out_of(e):
            if mine or before:
                sure = whole or any(before) and (len(into(e)) == 1 or len(out_of(e)) == 1)
                suspect[m] = sure and not (wrong == "doubt-about-the-panel-is-kept" and len(into(e)) > 1 and len(out_of(e)) > 1)
    cars = {}
    for m, sure in suspect.items():
        car = m if ":unit:" in m else first.get(m)
        if car and not (wrong == "a-part-that-is-off-is-forgotten" and m in first and m not in now):
            cars[number(car)] = cars.get(number(car), False) or sure and (m not in first or m in now)
    if station not in scanned:
        return {"sure": sorted(n for n, s in cars.items() if s), "maybe": sorted(n for n, s in cars.items() if not s)}
    there = {v["unit"] for v in visits if v["station"] == station and v["came"] < end and (not v["left"] or v["left"] > start)}
    holding = {"only-the-cars-that-were-there": set(), "the-part-is-for-the-car-that-was-there": there if cars else set()}.get(wrong, set(cars))
    seen = holding if wrong == "only-the-cars-that-hold-parts" else there | holding
    return {"seen": sorted(seen), **({"holding": sorted(holding)} if station == AT["closure"] else {})}


def worked_out(records, scanned, wrong=None):
    events, visits = valid(published(records)), e31.stays_of(records)
    found = links(events, wrong)
    return {"cars": made_of(records, found), "went": {m: followed(m, found, wrong) for m in PLANT["followed"]},
            "holds": {i["incidentId"]: concerned(i, events, visits, scanned, wrong) for i in published(records, "incidents.jsonl")}}


def permitted(records):
    """The permits Sindri published, by the visits they were given for."""
    visits = [v for v in published(records, "occupancy.jsonl") if v["bizStep"].endswith(":arriving") and v["readPoint"] == AT["framing"]]
    found = {}
    for v in visits:
        mine = [p for p in published(records, "permits.jsonl") if p["arrivalEventId"] == v["eventId"]]
        if any(p["unitId"] != v["unitId"] or not p["equipment"].startswith(AT["framing"] + ":") for p in mine):
            raise RuntimeError("a permit names another car or another cell than its visit")
        found.setdefault(str(number(v["unitId"])), []).append({short(p["equipment"]): p["joiningProcessId"] for p in mine})
    return found


def expected(records, wrong=None):
    """The programs each visit should have got: those of the definition that was the newest when the car got its order."""
    found = {}
    for v in sorted((v for v in e31.stays_of(records) if v["station"] == AT["framing"]), key=lambda v: v["came"]):
        n, at = v["unit"], PLANT["body"]["order"] + PLANT["takt"] * (v["unit"] - 1)
        model = {"sedan": "suv", "suv": "sedan"}[CARS[n]] if wrong == "programs-of-the-other-model" else CARS[n]
        mine = dict(programs(model, 10**6 if wrong == "the-newest-definition" else at))
        if wrong == "every-robot-of-the-cell":
            mine = {f"weld-robot{k}": mine.get(f"weld-robot{k}", mine["weld-robot1"]) for k in (1, 2, 3, 4)}
        if wrong != "one-visit-per-car" or str(n) not in found:
            found.setdefault(str(n), []).append(mine)
    return found


def cells(sheet):
    """Every single answer of a sheet, by its place in it."""
    return {f"{a}/{b}/{c}": x for a, part in sheet.items() for b, inner in part.items() for c, x in (inner.items() if isinstance(inner, dict) else enumerate(inner))}


# ---- the judgement

def refusals(registry, data, here):
    """What Sindri must refuse, and record nothing: asked at the end, with car 6 back in the closure cell."""
    shutil.copytree(data, here / "data")
    mes, at = Mes(registry, here / "data"), ASKED["final"] + 100
    back = Commands("back")
    back.add(moment(at - 90), "arrive", unitId=unit_id(6), station=AT["closure"], scannedAt=moment(at - 90))
    mes.apply(back.write(here / "back.jsonl"))
    coil, span = [(urn("coil", "C3"), 1)], (at - 20, at - 10)
    asked = {
        "a-part-without-its-number": ("transform", made("side-lh", *span, coil, parts(["X1"])), "have a part number"),
        "a-part-with-a-model": ("transform", made("side-lh", *span, coil, parts(["X1"]), partNumber="side-lh-suv", model="suv"), "only bodies have a model"),
        "a-part-made-of-a-part": ("transform", made("side-lh", *span, [(urn("part", "L7"), 1)], parts(["X1"]), partNumber="side-lh-suv"), "genealogy"),
        "a-panel-twice": ("transform", made("side-lh", *span, panels(["OL7"]), parts(["X1"]), partNumber="side-lh-suv"), "is already used"),
        "a-body-made-in-the-framing-cell": ("transform", made("framing", *span, coil, {"outputEPCList": [body(9)]}, model="suv"), "not an approved station for this work"),
        "a-side-put-on-in-the-closure-cell": (*fitting(6, *span, "closure", ["L7"]), "is not put on at"),
        "a-door-of-another-car": (*fitting(6, *span, "closure", ["A2"]), "A2 is on"),
        "a-part-for-a-car-that-is-not-there": (*fitting(5, *span, "closure", ["L7"]), "was not in"),
        "a-program-for-a-robot-without-work": ("issue-permit", {"unitId": unit_id(4), "equipment": f"{AT['framing']}:weld-robot3"}, "has no operation for"),
        "a-program-for-a-car-that-is-not-there": ("issue-permit", {"unitId": unit_id(4), "equipment": f"{AT['framing']}:weld-robot1"}, "is not at"),
        "the-programs-of-another-model": ("define-product", {**defined("suv", 0), "operations": [{"equipment": f"{AT['side-lh']}:weld-robot1", "joiningProcessId": "BW-10"}]}, "is not an approved tool")}
    return {name: why in mes.one(name, op, at, **fields) for name, (op, fields, why) in asked.items()}


def of_a_door_that_is_off(registry, here):
    """Car 2 does not go on without its door."""
    c, _ = e28.split(told(), moment(ASKED["middle"]))
    mes = Mes(registry, here / "off")
    mes.apply(c.write(here / "off.jsonl"))
    mes.one("left", "depart", ASKED["middle"], expect=0, unitId=unit_id(2), station=AT["closure"], scannedAt=moment(ASKED["middle"]))
    return {"ending-an-order-without-a-door": "lacks door-lh-suv" in mes.one("end", "end-order", ASKED["middle"], orderId="WO-002")}


def of_releases(registry, out):
    """The station use is what was approved: before the body line was in it, no order gave a program to a weld robot."""
    old = Mes(registry, out / "old/data", "1.0.0")
    old.data.parent.mkdir()
    return {"weld-robots-of-the-next-release": "is not an approved tool" in old.one("sedan", "define-product", 0, model="sedan", operations=operations("sedan", 0))}


def changed_answers():
    """Every answer sheet that differs from the right one by one car, one material or one program."""
    for m in ASKED:
        for part, inner in ANSWERS[m].items():
            for name, cell in inner.items():
                for kind, right in cell.items():
                    for other in (range(1, 7) if kind != "parts" and part != "cars" else {*right, "X9"}):
                        sheet = copy.deepcopy(ANSWERS)
                        sheet[m][part][name][kind] = sorted({*right} ^ {other})
                        yield sheet
    for n, visits in ANSWERS["permits"].items():
        for k, visit in enumerate(visits):
            for robot in visit:
                sheet = copy.deepcopy(ANSWERS)
                sheet["permits"][n][k][robot] = "BW-99"
                yield sheet


def record(out, registry, records, found, permits):
    """What the 3D scene replays: the files Sindri published by the end, and what it answered."""
    out.mkdir()
    for name in ("genealogy.jsonl", "occupancy.jsonl", "incidents.jsonl", "permits.jsonl"):
        shutil.copyfile(records["final"] / name, out / name)
    (out / "answers.json").write_text(json.dumps({**{m: {"askedAt": moment(at), **found[m]} for m, at in ASKED.items()}, "permits": permits}, indent=2) + "\n",
                                      encoding="utf-8", newline="\n")
    head = json.loads((registry / f"mappings/heads/{e19.STREAM}.json").read_text(encoding="utf-8"))
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.iterdir())}
    (out / "recording.json").write_text(json.dumps({"id": "E32", "release": {k: head[k] for k in ("id", "version", "sha256")}, "files": files}, indent=2) + "\n",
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
    use = registry / f"mappings/releases/{e19.RELEASE}/1.1.0" / e31.USE
    scanned = json.loads(use.read_text(encoding="utf-8"))["scannedStations"]

    mes, commands = Mes(registry, a.out / "data"), a.out / "commands"
    commands.mkdir()
    records, found, rest = {}, {}, told()
    for m, at in ASKED.items():
        first, rest = e28.split(rest, moment(at))
        mes.apply(first.write(commands / f"{m}.jsonl"))
        records[m] = mes.export(a.out / m)
        found[m] = {"cars": mes.cars(records[m]), "went": mes.went(), "holds": mes.holds(at)}
    permits = permitted(records["final"])
    (a.out / "refused").mkdir()
    refused = {**refusals(registry, mes.data, a.out / "refused"), **of_a_door_that_is_off(registry, a.out / "refused"), **of_releases(registry, a.out)}

    def sheet(wrong=None):
        return {**{m: worked_out(r, scanned, wrong) for m, r in records.items()}, "permits": expected(records["final"], wrong)}

    again = sheet()
    others = {w: sheet(w) for w in WRONG}
    wrong = {w: sorted(k for k, right in cells(again).items() if cells(other).get(k) != right) for w, other in others.items()}
    alike = [(v, w) for i, v in enumerate(WRONG) for w in WRONG[i + 1:] if others[v] == others[w]]
    sheets = list(changed_answers())
    clouds = [json.loads(x) for x in (records["final"] / "genealogy.jsonl").read_text(encoding="utf-8").splitlines()]
    schemas = {v: Draft202012Validator(json.loads((a.src / f"sindri/sindri/schemas/genealogy-{v}.schema.json").read_text(encoding="utf-8"))) for v in SCHEMAS}
    makes_parts = [x for x in clouds if any(":part:" in m for m in x["data"].get("outputEPCList", []))]
    whole = (records["final"] / "genealogy.jsonl").read_bytes()

    cases = {
        "six-stations-added-and-the-rest-unchanged": now == {**before, **ADDED} and not set(before) & set(ADDED),
        "the-station-use-is-tyrs-file": use.read_bytes() == (a.src / "tyr/fixtures/scene-binding/body-bundle/data/station-use-0.json").read_bytes(),
        "sindri-follows-the-panels": {**found, "permits": permits} == ANSWERS,
        "worked-out-again-the-same": again == ANSWERS,
        "a-car-was-in-the-cell-while-the-hood-of-another-was-made": found["final"]["holds"]["hood-hem"] == {"seen": [2, 3], "holding": [3]},
        "the-earlier-records-are-only-continued": all(whole.startswith(x) and x for x in ((records[m] / "genealogy.jsonl").read_bytes() for m in ("early", "middle"))),
        "only-parts-name-the-new-schema": len(makes_parts) == 2 + len(PLANT["sides"]) + 3 * len(CARS) and all(
            (x["dataschema"] == "urn:sindri:schema:genealogy:1.6.0") == (x in makes_parts) and schemas[x["dataschema"][-5:]].is_valid(x["data"]) for x in clouds),
        "refusals": all(refused.values()) and len(refused) == 13,
        "control-each-wrong-way-is-noticed": all(wrong.values()) and not alike,
        "control-changed-answer-fails": len(sheets) > 0 and not any(s in ({**found, "permits": permits}, again) for s in sheets),
    }
    report = {"id": "E32", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "sindri": {**found, "permits": permits}, "workedOut": again,
              "wrongWays": wrong, "alike": alike, "refused": refused, "changedAnswers": len(sheets), "events": len(clouds), "partsMade": len(makes_parts)}
    record(a.out / "recording", registry, records, found, permits)
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
