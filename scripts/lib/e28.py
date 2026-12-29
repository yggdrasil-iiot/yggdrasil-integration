"""E28: parts are put on six cars, and their doors are worked on elsewhere and come back.

    python scripts/lib/e28.py --src work/src --gates <bifrost-gates.jar> --out work/e28/runs

Tyr's bundle for the four shops is approved and published, and then the one with seven more stations as the next release.
Sindri reads the second. scenarios/e28/plant.json says what it was told, scenarios/e28/answers.json holds the answers, written
by hand for two moments: while the doors of a car are still off, and at the end.

  parts   what is on each car, with what is in the doors only while the doors are on
  holds   which cars a quality incident concerns, at the door station that no car ever visits and at the marriage

Every answer is worked out a second time here, from the published files alone, and that working-out is then made wrong in the
ways that are easy to get wrong. Each of them must give another answer. The run leaves one recording for the 3D scene.
"""

import argparse
import copy
import hashlib
import json
import pathlib
import shutil
import sys

from jsonschema import Draft202012Validator

import e17
import e19
from e17 import Commands, body, later, moment, number, published, run, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e28"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8"))
AT, CARS, ASKED = PLANT["stations"], {c["unit"]: c for c in PLANT["cars"]}, PLANT["asked"]
BUNDLES, NEXT = (("shops-bundle", "1.0.0"), ("assembly-bundle", "1.1.0")), "1.1.0"
OPERATIONS = [{"equipment": f"{AT['tools']}:nutrunner1", "joiningProcessId": "TP-10"}]
LINE2, DOORS = f"{e19.SITE}:line2", f"{e19.SITE}:door-line"
ADDED = {**{f"{LINE2}:{s}": e19.CELL for s in ("trim-doors-off", "glass-cell", "marriage", "wheel-station", "fluid-fill", "doors-on")},
         DOORS: e19.LINE, f"{DOORS}:door-station1": e19.CELL}


def part(name):
    return urn("part", name)


# ---- what the MES is told

def work(c, op, station, start, end, parent, parts):
    c.did(moment(end), op, startedAt=moment(start), station=AT[station], parent=body(parent) if isinstance(parent, int) else part(parent),
          parts=[part(p) for p in parts])


def scans(c, n, station, start, end):
    for op, at in (("arrive", start), ("depart", end)):
        c.add(moment(at), op, unitId=unit_id(n), station=AT[station], scannedAt=moment(at))


def defined(model):
    return {"model": model, "operations": OPERATIONS, "parts": [{**p, "stations": [AT[s] for s in p["stations"]]} for p in PLANT["products"][model]]}


def shop():
    """Everything until car 6 leaves the line without its second seat."""
    c, late = Commands("shop"), PLANT["late"]
    for model in PLANT["products"]:
        c.add(moment(0), "define-product", **defined(model))
    c.did(moment(0), "receive-coils", epcList=[urn("coil", "C1")])
    received = {}
    for car in CARS.values():
        for name, parts in car["parts"].items():
            received.setdefault(name, []).extend(parts)
    for name, spare in PLANT["spare"].items():
        received[name].append(spare)
    for name, parts in received.items():
        c.did(moment(0), "receive-parts", epcList=[part(p) for p in parts], partNumber=name)
    for n, car in CARS.items():
        made, parts, start = car["weld"], car["parts"], car["line"]
        doors = [*parts["door-lh"], *parts["door-rh"]]
        c.did(moment(made + 60), "transform", station=AT["weld"], startedAt=moment(made), model=car["model"], inputEPCList=[urn("coil", "C1")],
              inputQuantityList=[], outputEPCList=[body(n)], outputQuantityList=[])
        work(c, "install", "weld", made + 30, made + 60, n, doors)
        c.add(moment(1500), "create-order", orderId=f"WO-{n:03d}", unitId=unit_id(n), model=car["model"], operations=OPERATIONS)
        c.add(moment(1501), "release-order", orderId=f"WO-{n:03d}")
        for k, station in enumerate(PLANT["route"]):
            enter, leave = start + PLANT["takt"] * k, start + PLANT["takt"] * k + PLANT["stay"]
            scans(c, n, station, enter, leave)
            fitted = [p for want in PLANT["products"][car["model"]] if station in want["stations"] for p in parts[want["partNumber"]]
                      if (n, p) != (late["unit"], late["part"])]
            if station == "off":
                work(c, "remove", station, enter + 10, leave - 10, n, doors)
            elif fitted:
                work(c, "install", station, enter + 10, leave - 10, n, fitted)
        for door, (began, ended) in PLANT["doorWork"].items():
            work(c, "install", "door", start + began, start + ended, parts[door][0], parts[door.replace("door", "window-lift")])
    return c


def reports():
    c = Commands("quality")
    for name, incident in PLANT["incidents"].items():
        start, end = incident["suspect"]
        c.add(moment(ASKED), "report-incident", incidentId=name, source="line-inspection", equipment=AT[incident["equipment"]], kind="tool-check-failed",
              detectedAt=moment(end), suspectFrom=moment(start), suspectTo=moment(end), evidenceRef=f"urn:example:inspection:{name}")
    return c


def split(commands, until):
    first, rest = Commands(""), Commands("")
    first.found = [x for x in commands.found if x["receivedAt"] <= until]
    rest.found = [x for x in commands.found if x["receivedAt"] > until]
    return first, rest


class Mes(e19.Mes):
    """Sindri on one of the two releases approved here."""

    def __init__(self, registry, data, version=NEXT, release=None):
        release, n = release or registry / f"mappings/releases/{e19.RELEASE}/{version}", [v for _, v in BUNDLES].index(version) + 1
        self.data = data
        self.base = [sys.executable, "-m", "sindri", "--data", data, "--release", release, "--approval",
                     registry / f"mappings/attestations/approval-{n}.dsse.json", "--trusted-keys", registry / "identity/authorized-keys.jsonl"]

    def trace(self, thing):
        return json.loads(run(*self.base, "trace", thing).stdout)

    def one(self, name, op, at, expect=1, **fields):
        """Give one command that is to be refused (or not), and see that a refused one leaves no record."""
        journal, path = self.data / "journal.jsonl", self.data.parent / f"{name}.jsonl"
        before = journal.read_bytes() if journal.exists() else b""
        path.write_text(json.dumps({"commandId": name, "receivedAt": moment(at), "op": op, **fields}) + "\n", encoding="utf-8", newline="\n")
        said = self.apply(path, expect=expect).stderr.strip()
        return said if (journal.read_bytes() if journal.exists() else b"") == before or expect == 0 else f"recorded although refused: {said}"

    def parts(self):
        return {str(n): sorted(m.rpartition(":")[2] for m in self.trace(body(n))["madeOf"]["confirmed"] if ":part:" in m) for n in CARS}

    def holds(self):
        found = {}
        for i in PLANT["incidents"]:
            told = self.hold(i)
            found[i] = {"sure": [number(u) for u in told["confirmed"]], "maybe": [number(u) for u in told["candidate"]]} if "confirmed" in told else \
                {"seen": [number(u) for u in told["units"]]}
        return found


# ---- the same answers worked out here, from the published files alone

WRONG = ("removals-ignored", "only-what-was-put-on-the-car", "place-ignored", "end-included", "partly-is-sure", "a-part-that-is-off-is-sure",
         "only-stations-that-cars-visit")


def attached(events, wrong=None):
    """(part -> what it is on now, part -> what it was first put on)"""
    on, first = {}, {}
    for e in events:
        if e["type"] == "AssociationEvent":
            for p in e["childEPCs"]:
                if e["action"] == "ADD":
                    on[p] = e["parentID"]
                    first.setdefault(p, e["parentID"])
                elif wrong != "removals-ignored":
                    del on[p]
    return on, first


def climb(thing, up):
    while thing in up:
        thing = up[thing]
    return thing


def parts_of(records, wrong=None):
    on, _ = attached(valid(published(records)), wrong)
    cars = {body(n): [] for n in CARS}
    for p in on:
        car = on[p] if wrong == "only-what-was-put-on-the-car" else climb(p, on)
        if car in cars:
            cars[car].append(p.rpartition(":")[2])
    return {str(number(car)): sorted(parts) for car, parts in cars.items()}


def hold(records, incident, wrong=None):
    station, _, start, end = e19.interval(records, incident)
    events, visits = valid(published(records)), published(records, "occupancy.jsonl")
    left = {v["arrivalEventId"]: v["eventTime"] for v in visits if v["bizStep"].endswith(":departing")}
    here = [v for v in visits if v["readPoint"] == station and v["bizStep"].endswith(":arriving")]
    if here or wrong == "only-stations-that-cars-visit":
        over = (lambda t: t >= start) if wrong == "end-included" else (lambda t: t > start)
        return {"seen": sorted({number(v["unitId"]) for v in here if v["eventTime"] < end and over(left.get(v["eventId"], end))})}
    on, first = attached(events)
    cars = {}
    for e in events:
        if e["type"] != "AssociationEvent" or e["readPoint"]["id"] != f"urn:sindri:loc:{station}" and wrong != "place-ignored":
            continue
        began, ended = e19.millis(e["sindri:startTime"]), e19.millis(e["eventTime"])
        if began >= end or ended < start or ended == start and wrong != "end-included":
            continue
        car = climb(e["parentID"], first)
        there = climb(e["parentID"], on) == car or wrong == "a-part-that-is-off-is-sure"
        cars[number(car)] = cars.get(number(car), False) or there and (start <= began and ended <= end or wrong == "partly-is-sure")
    return {"sure": sorted(n for n, s in cars.items() if s), "maybe": sorted(n for n, s in cars.items() if not s)}


def worked_out(records, wrong=None):
    return {"parts": parts_of(records, wrong), "holds": {i: hold(records, i, wrong) for i in PLANT["incidents"]}}


# ---- the judgement

def refusals(registry, data, here):
    """What Sindri must refuse, and record nothing: asked while car 3 stands in doors-on and the doors of cars 3 to 6 are off."""
    shutil.copytree(data, here / "data")
    mes, at = Mes(registry, here / "data"), ASKED
    now = {"happenedAt": moment(at), "startedAt": moment(at - 20)}
    asked = {
        "door-of-another-car": ("install", {**now, "station": AT["on"], "parent": body(3), "parts": [part("D104")]}, "belongs to"),
        "door-that-was-never-on": ("install", {**now, "station": AT["on"], "parent": body(3), "parts": [part("D199")]}, "those that were taken off go back"),
        "wheel-at-the-doors": ("install", {**now, "station": AT["on"], "parent": body(3), "parts": [part("W17")]}, "is not put on"),
        "battery-in-a-sedan": ("install", {**now, "station": AT["on"], "parent": body(3), "parts": [part("B3")]}, "puts no battery-pack on"),
        "car-that-is-elsewhere": ("install", {**now, "station": AT["on"], "parent": body(4), "parts": [part("D104")]}, "was not in"),
        "part-never-received": ("install", {**now, "station": AT["on"], "parent": body(3), "parts": [part("X1")]}, "was not received"),
        "end-in-a-station": ("end-order", {"orderId": "WO-004"}, "is still in a station")}
    return {name: why in mes.one(name, op, at, **fields) for name, (op, fields, why) in asked.items()}


def changed_answers():
    """Every answer sheet that differs from the right one by one part or one car."""
    for moment_, sheet in ANSWERS["parts"].items():
        for n, parts in sheet.items():
            for p in parts:
                other = copy.deepcopy(ANSWERS)
                other["parts"][moment_][n].remove(p)
                yield other
                other = copy.deepcopy(other)
                other["parts"][moment_][str(int(n) % len(CARS) + 1)].append(p)
                yield other
    for moment_, sheet in ANSWERS["holds"].items():
        for i, cell in sheet.items():
            for kind in cell:
                for n in CARS:
                    other = copy.deepcopy(ANSWERS)
                    found = other["holds"][moment_][i][kind]
                    found.remove(n) if n in found else found.append(n)
                    yield other


def agrees(answers, found):
    same = {"parts": lambda a, b: {n: sorted(x) for n, x in a.items()} == b, "holds": lambda a, b: {i: {k: sorted(x) for k, x in c.items()} for i, c in a.items()} == b}
    return all(same[what](sheet, found[moment_][what]) for what in same for moment_, sheet in answers[what].items())


def record(out, registry, records, found):
    """What the 3D scene replays: the files Sindri published by the end, and what it answered at the two moments."""
    out.mkdir()
    for name in ("genealogy.jsonl", "occupancy.jsonl", "incidents.jsonl"):
        shutil.copyfile(records["final"] / name, out / name)
    asked = {"early": ASKED, "final": PLANT["late"]["to"] + 10}
    (out / "answers.json").write_text(json.dumps({m: {"askedAt": moment(asked[m]), **found[m]} for m in asked}, indent=2) + "\n", encoding="utf-8", newline="\n")
    head = json.loads((registry / f"mappings/heads/{e19.STREAM}.json").read_text(encoding="utf-8"))
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.iterdir())}
    (out / "recording.json").write_text(json.dumps({"id": "E28", "release": {k: head[k] for k in ("id", "version", "sha256")}, "files": files}, indent=2) + "\n",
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
    first, rest = split(shop(), moment(ASKED))
    mes.apply(first.write(commands / "first.jsonl"))
    mes.apply(reports().write(commands / "quality.jsonl"))
    records = {"early": mes.export(a.out / "early")}
    found = {"early": {"parts": mes.parts(), "holds": mes.holds()}}
    (a.out / "refused").mkdir()
    refused = refusals(registry, mes.data, a.out / "refused")
    mes.apply(rest.write(commands / "rest.jsonl"))

    last, late = max(c["receivedAt"] for c in rest.found), PLANT["late"]
    ended = {n: mes.one(f"end-{n}", "end-order", 3700, expect=int(n == late["unit"]), orderId=f"WO-{n:03d}") for n in CARS}
    refused["end-without-a-seat"] = "lacks seat" in ended[late["unit"]] and last < moment(3700)
    back = Commands("back")
    scans(back, late["unit"], "seats", late["from"], late["to"])
    work(back, "install", "seats", late["from"] + 10, late["to"] - 10, late["unit"], [late["part"]])
    back.add(moment(late["to"] + 10), "end-order", orderId=f"WO-{late['unit']:03d}")
    mes.apply(back.write(commands / "back.jsonl"))
    records["final"] = mes.export(a.out / "final")
    found["final"] = {"parts": mes.parts(), "holds": mes.holds()}
    into = {p: sorted(mes.trace(part(p))["madeInto"]["confirmed"]) for p in ("D105", "L15", "W20", "S12", "D199")}

    old = Mes(registry, a.out / "old/data", "1.0.0")
    old.data.parent.mkdir()
    refused["stations-of-the-next-release"] = "the stations of door-lh are approved stations" in old.one("sedan", "define-product", 0, **defined("sedan"))
    changed = a.out / "changed/release"
    shutil.copytree(registry / f"mappings/releases/{e19.RELEASE}/{NEXT}", changed)
    hierarchy = changed / "payload/hierarchy/0.json"
    hierarchy.write_bytes(hierarchy.read_bytes().replace(b"door-station1", b"door-station2"))
    refused["changed-hierarchy"] = "is not the approved file" in Mes(registry, a.out / "changed/data", release=changed).one("sedan", "define-product", 0, expect=2, **defined("sedan"))

    again = {m: worked_out(r) for m, r in records.items()}
    wrong = {w: sorted(f"{m}/{what}/{k}" for m, r in records.items() for what, sheet in worked_out(r, w).items() for k, x in sheet.items() if x != again[m][what][k])
             for w in WRONG}
    sheets = list(changed_answers())
    unnoticed = sum(agrees(s, found) or agrees(s, again) for s in sheets)
    clouds = [json.loads(x) for x in (records["final"] / "genealogy.jsonl").read_text(encoding="utf-8").splitlines()]
    schemas = {v: json.loads((a.src / f"sindri/sindri/schemas/genealogy-{v}.schema.json").read_text(encoding="utf-8")) for v in ("1.1.0", "1.2.0", "1.3.0")}
    of_parts = [x for x in clouds if x["data"]["type"] == "AssociationEvent" or "sindri:partNumber" in x["data"]]
    early = (records["early"] / "genealogy.jsonl").read_bytes()

    cases = {
        "eight-pieces-added-and-the-rest-unchanged": now == {**before, **ADDED} and not set(before) & set(ADDED),
        "sindri-names-the-parts-and-the-cars": agrees(ANSWERS, found),
        "worked-out-again-the-same": agrees(ANSWERS, again),
        "each-part-leads-to-its-car": into == {"D105": [body(2)], "L15": [part("D203"), body(3)], "W20": [body(5)], "S12": [body(6)], "D199": []},
        "the-early-record-is-only-continued": (records["final"] / "genealogy.jsonl").read_bytes().startswith(early) and len(early) > 0,
        "events-of-parts-name-the-new-schema": len(of_parts) > 0 and all((x["dataschema"] == "urn:sindri:schema:genealogy:1.3.0") == (x in of_parts)
                                                                        and Draft202012Validator(schemas[x["dataschema"][-5:]]).is_valid(x["data"]) for x in clouds),
        "refusals": all(refused.values()) and len(refused) == 10,
        "control-each-wrong-way-is-noticed": all(wrong.values()),
        "control-changed-answer-fails": len(sheets) > 0 and unnoticed == 0,
    }
    report = {"id": "E28", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "sindri": found, "workedOut": again, "madeInto": into,
              "wrongWays": wrong, "refused": refused, "changedAnswers": len(sheets), "unnoticed": unnoticed, "events": len(clouds), "eventsOfParts": len(of_parts)}
    record(a.out / "recording", registry, records, found)
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
