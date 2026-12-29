"""E30: six cars are inspected at the end of the line, repaired where they failed, and shipped only if nothing speaks against it.

    python scripts/lib/e30.py --src work/src --gates <bifrost-gates.jar> --out work/e30/runs

Tyr's bundle with the whole assembly line is approved and published, and then the one with the end of the line as the next
release. That one also holds the station use, which says that cars are scanned there too. Sindri reads the second.
scenarios/e30/plant.json says what it was told, scenarios/e30/answers.json holds the answers, written by hand for three moments.

  cars    what Sindri says when somebody asks to ship the car: why not, or that it has left
  holds   which cars a quality incident holds, which of them were cleared, and which have left already

Every answer is worked out a second time here, from the published files and the limits in plant.json, and that working-out is then
made wrong in the ways that are easy to get wrong. Each of them must give another answer. The run leaves one recording for the
3D scene.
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
from e17 import Commands, body, moment, number, published, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e30"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = {k: v for k, v in json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8")).items() if k != "description"}
AT, ASKED = PLANT["stations"], PLANT["asked"]
CARS = {int(n): model for n, model in PLANT["cars"].items()}
BUNDLES = (("assembly-bundle", "1.0.0"), ("eol-bundle", "1.1.0"))
OPERATIONS = [{"equipment": f"{e28.AT['tools']}:nutrunner1", "joiningProcessId": "TP-10"}]
EOL = f"{e19.SITE}:eol-line"
ADDED = {EOL: e19.LINE, **{f"{EOL}:{s}": e19.CELL for s in ("eol-align", "eol-roll", "eol-final", "eol-rework")}}
USE = "payload/data/station-use-0.json"
SCHEMAS = ("1.1.0", "1.2.0", "1.3.0", "1.4.0")


# ---- what the MES is told

def seat(n):
    return urn("part", f"S{n}")


def defined(model):
    return {"model": model, "operations": OPERATIONS, "parts": [{"partNumber": "seat", "quantity": 1, "stations": [AT["seats"], AT["rework"]]}],
            "inspections": [{**i, "stations": [AT[s] for s in i["stations"]]} for i in PLANT["inspections"][model]]}


def in_station(n, station, start, end):
    return {"startedAt": moment(start), "station": AT[station], "unitId": unit_id(n)}, moment(end)


def results(given):
    return [{"characteristic": k, "passed" if isinstance(v, bool) else "value": v} for k, v in given.items()]


def told():
    """Everything that happened, in the order of time."""
    c = Commands("plant")
    for model in PLANT["inspections"]:
        c.add(moment(0), "define-product", **defined(model))
    c.did(moment(0), "receive-coils", epcList=[urn("coil", "C1")])
    c.did(moment(0), "receive-parts", epcList=[seat(n) for n in CARS], partNumber="seat")

    def put(op, n, station, start, end):
        c.did(moment(end), op, startedAt=moment(start), station=AT[station], parent=body(n), parts=[seat(n)])

    for n, model in CARS.items():
        made, line = (PLANT[k]["from"] + PLANT[k]["every"] * (n - 1) for k in ("weld", "seats"))
        c.did(moment(made + 60), "transform", station=AT["weld"], startedAt=moment(made), model=model, inputEPCList=[urn("coil", "C1")],
              inputQuantityList=[], outputEPCList=[body(n)], outputQuantityList=[])
        c.add(moment(1500), "create-order", orderId=f"WO-{n:03d}", unitId=unit_id(n), model=model, operations=OPERATIONS)
        c.add(moment(1501), "release-order", orderId=f"WO-{n:03d}")
        scans(c, n, "seats", line)
        put("install", n, "seats", line + 10, line + 40)
    for v in PLANT["visits"]:
        n, station, start = v["unit"], v["station"], v["at"]
        scans(c, n, station, start)
        if "seatOffAndOn" in v:
            put("remove", n, station, start + 10, start + 20)
            put("install", n, station, start + 25, start + 40)
            continue
        where, end = in_station(n, station, start + 10, start + 40)
        if "repairs" in v:
            c.did(end, "rework", characteristics=v["repairs"], **where)
        else:
            c.did(end, "inspect", results=results(v["results"]), **where)
    for name, i in PLANT["incidents"].items():
        c.add(moment(i["reported"]), "report-incident", incidentId=name, source="line-inspection", equipment=AT[i["equipment"]], kind=i["kind"],
              detectedAt=moment(i["suspect"][1]), suspectFrom=moment(i["suspect"][0]), suspectTo=moment(i["suspect"][1]), evidenceRef=f"urn:example:inspection:{name}")
    for x in PLANT["cleared"]:
        c.add(moment(x["at"]), "clear-unit", incidentId=x["incident"], unitId=unit_id(x["unit"]), evidenceRef=f"urn:example:check:{x['unit']}")
    for n, at in PLANT["ended"].items():
        c.add(moment(at), "end-order", orderId=f"WO-{int(n):03d}")
    for n, at in PLANT["shipped"].items():
        c.did(moment(at), "ship", unitId=unit_id(int(n)))
    return c


def scans(c, n, station, start):
    for op, at in (("arrive", start), ("depart", start + 50)):
        c.add(moment(at), op, unitId=unit_id(n), station=AT[station], scannedAt=moment(at))


# ---- what the MES answers

SAID = (("has left already", "has left"), (r"may not leave: (\S+) failed and was not repaired", r"{}: failed and not repaired"),
        (r"may not leave: (\S+) was not inspected after its repair", r"{}: not inspected after its repair"),
        (r"may not leave: (\S+) was not inspected after the last work on its parts", r"{}: not inspected after work on its parts"),
        (r"may not leave: (\S+) was not inspected$", r"{}: not inspected"), (r"order \S+ is Running$", "its order has not ended"), (r"is held for incident (\S+)$", r"held: {}"))


class Mes(e28.Mes):
    """Sindri on one of the two releases approved here."""

    def __init__(self, registry, data, version="1.1.0", release=None):
        super().__init__(registry, data, version="1.1.0", release=release or registry / f"mappings/releases/{e19.RELEASE}/{version}")
        n = [v for _, v in BUNDLES].index(version) + 1
        self.base[self.base.index("--approval") + 1] = registry / f"mappings/attestations/approval-{n}.dsse.json"

    def cars(self, at):
        """Ask to ship every car. A refusal leaves no record, so the cars can be asked one after another."""
        found = {}
        for n in CARS:
            said = self.one(f"ask-{n}-{at}", "ship", at, happenedAt=moment(at), unitId=unit_id(n))
            found[str(n)] = next((code.format(*m.groups()) for pattern, code in SAID if (m := re.search(pattern, said))), said)
        return found

    def holds(self, at):
        return {i: {k: [number(u) for u in v] for k, v in self.hold(i).items() if k != "incident"} for i, x in PLANT["incidents"].items() if x["reported"] <= at}


# ---- the same answers worked out here

WRONG = ("last-result-is-enough", "a-repair-is-enough", "work-on-parts-ignored", "first-result-counts", "limits-of-the-other-model",
         "what-is-not-inspected-is-good", "holds-ignored", "end-included")


def why_not(n, events, held, at, wrong=None):
    """Why the car may not leave, from its published events, and the limits and the ends of the orders in plant.json."""
    mine = [e for e in events if body(n) in (e.get("epcList") or [e.get("parentID")])]
    if any(e.get("bizStep") == "shipping" for e in mine):
        return "has left"
    model = CARS[n] if wrong != "limits-of-the-other-model" else {"sedan": "suv", "suv": "sedan"}[CARS[n]]
    work = max(e["eventTime"] for e in mine if e["type"] == "AssociationEvent")
    for i in PLANT["inspections"][model]:
        name, failed, good, repaired = i["characteristic"], False, None, False
        for e in (e for e in mine if e.get("bizStep") in ("inspecting", "repairing")):
            if e["bizStep"] == "repairing":
                if name in e["sindri:repaired"]:
                    failed, repaired, good = False, True, e["sindri:startTime"] if wrong == "a-repair-is-enough" else None
                continue
            for r in e["sensorElementList"][0]["sensorReport"]:
                if r["type"].rpartition(":")[2] != name or wrong == "first-result-counts" and (failed or good):
                    continue
                passed = r["booleanValue"] if "booleanValue" in r else i.get("min", r["value"]) <= r["value"] <= i.get("max", r["value"])
                if passed:
                    good, failed = e["sindri:startTime"], failed and wrong != "last-result-is-enough"
                else:
                    failed = True
        if failed:
            return f"{name}: failed and not repaired"
        if good is None and wrong != "what-is-not-inspected-is-good":
            return f"{name}: not inspected" + (" after its repair" if repaired else "")
        if good is not None and good < work and wrong != "work-on-parts-ignored":
            return f"{name}: not inspected after work on its parts"
    if PLANT["ended"].get(str(n), at + 1) > at:
        return "its order has not ended"
    return next((f"held: {i}" for i, x in held.items() if n in x["units"] and n not in x.get("cleared", [])), "may leave") if wrong != "holds-ignored" else "may leave"


def worked_out(records, at, wrong=None):
    events, visits = valid(published(records)), published(records, "occupancy.jsonl")
    left = {v["arrivalEventId"]: v["eventTime"] for v in visits if v["bizStep"].endswith(":departing")}
    gone = {number(e["epcList"][0]) for e in events if e.get("bizStep") == "shipping"}
    holds = {}
    for i in published(records, "incidents.jsonl"):
        start, end = i["suspectFrom"], i["suspectTo"]
        units = sorted({number(v["unitId"]) for v in visits if v["bizStep"].endswith(":arriving") and v["readPoint"] == i["stationRef"] and v["eventTime"] < end
                        and (left.get(v["eventId"], end) > start or wrong == "end-included" and left[v["eventId"]] == start)})
        cleared = [x["unit"] for x in PLANT["cleared"] if x["incident"] == i["incidentId"] and x["at"] <= at]
        holds[i["incidentId"]] = {"units": units, **({"cleared": cleared} if cleared else {}), **({"shipped": s} if (s := [n for n in units if n in gone]) else {})}
    return {"cars": {str(n): why_not(n, events, holds, at, wrong) for n in CARS}, "holds": holds}


# ---- the judgement

def refusals(registry, data, here):
    """What Sindri must refuse, and record nothing: asked at the end, when car 4 waits for a repair and car 5 is held."""
    shutil.copytree(data, here / "data")
    mes, at = Mes(registry, here / "data"), ASKED["final"]
    failed = "failed and was not repaired" in mes.one("end-with-a-failure", "end-order", at - 60, orderId="WO-004")
    mes.apply(scan_in(4, "roll", at - 50).write(here / "in.jsonl"))
    now = {"happenedAt": moment(at), "startedAt": moment(at - 20)}
    rolled = {**now, "station": AT["roll"], "unitId": unit_id(4)}
    asked = {
        "ship-twice": ("ship", {"happenedAt": moment(at), "unitId": unit_id(1)}, "has left already"),
        "clear-a-car-that-is-not-held": ("clear-unit", {"incidentId": "aligner-drift", "unitId": unit_id(4), "evidenceRef": "urn:x"}, "is not held"),
        "clear-a-car-twice": ("clear-unit", {"incidentId": "aligner-drift", "unitId": unit_id(6), "evidenceRef": "urn:x"}, "already cleared"),
        "inspected-at-the-wrong-station": ("inspect", {**rolled, "results": results({"front-toe": 0.1})}, "inspects no front-toe"),
        "inspected-while-elsewhere": ("inspect", {**rolled, "station": AT["align"], "results": results({"front-toe": 0.1})}, "was not in"),
        "limits-from-the-tester": ("inspect", {**rolled, "results": [{"characteristic": "brake-force", "value": 4650, "min": 4000}]}, "takes a value"),
        "verdict-instead-of-a-value": ("inspect", {**rolled, "results": [{"characteristic": "brake-force", "passed": True}]}, "takes a value"),
        "repair-of-what-did-not-fail": ("rework", {**rolled, "characteristics": ["lamps"]}, "did not fail"),
        "inspected-after-the-order-ended": ("inspect", {**now, "station": AT["align"], "unitId": unit_id(5), "results": results({"front-toe": 0.1})}, "is Ended"),
        "seat-off-after-the-order-ended": ("remove", {"happenedAt": moment(2730), "startedAt": moment(2715), "station": AT["final"], "parent": body(5), "parts": [seat(5)]}, "has ended")}
    return {"end-with-a-failure": failed, **{name: why in mes.one(name, op, at, **fields) for name, (op, fields, why) in asked.items()}}


def scan_in(n, station, at):
    c = Commands("in")
    c.add(moment(at), "arrive", unitId=unit_id(n), station=AT[station], scannedAt=moment(at))
    return c


def of_releases(registry, out):
    """The station use is what was approved: a release without it, or with a changed one, does not do the same."""
    old = Mes(registry, out / "old/data", "1.0.0")
    old.data.parent.mkdir()
    changed = out / "changed/release"
    shutil.copytree(registry / f"mappings/releases/{e19.RELEASE}/1.1.0", changed)
    use = changed / USE
    use.write_bytes(use.read_bytes().replace(b'"toolStations": [', b'"toolStations":  ['))
    return {"stations-of-the-next-release": "the stations of seat are approved stations" in old.one("sedan", "define-product", 0, **defined("sedan")),
            "changed-station-use": "is not the approved file" in Mes(registry, out / "changed/data", release=changed).one("sedan", "define-product", 0, expect=2, **defined("sedan"))}


def changed_answers():
    """Every answer sheet that differs from the right one by one car."""
    for m, sheet in ANSWERS.items():
        for n, said in sheet["cars"].items():
            for other in {x for s in ANSWERS.values() for x in s["cars"].values()} - {said}:
                yield {**ANSWERS, m: {**sheet, "cars": {**sheet["cars"], n: other}}}
        for i, cell in sheet["holds"].items():
            for kind in ("units", "cleared", "shipped"):
                for n in CARS:
                    other = copy.deepcopy(ANSWERS)
                    found = other[m]["holds"][i].setdefault(kind, [])
                    found.remove(n) if n in found else found.append(n)
                    yield {**other, m: {**other[m], "holds": {**other[m]["holds"], i: {k: sorted(v) for k, v in other[m]["holds"][i].items() if v}}}}


def record(out, registry, records, found):
    """What the 3D scene replays: the files Sindri published by the end, and what it answered at the three moments."""
    out.mkdir()
    for name in ("genealogy.jsonl", "occupancy.jsonl", "incidents.jsonl"):
        shutil.copyfile(records["final"] / name, out / name)
    (out / "answers.json").write_text(json.dumps({m: {"askedAt": moment(at), **found[m]} for m, at in ASKED.items()}, indent=2) + "\n", encoding="utf-8", newline="\n")
    head = json.loads((registry / f"mappings/heads/{e19.STREAM}.json").read_text(encoding="utf-8"))
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.iterdir())}
    (out / "recording.json").write_text(json.dumps({"id": "E30", "release": {k: head[k] for k in ("id", "version", "sha256")}, "files": files}, indent=2) + "\n",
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
    (a.out / "refused").mkdir()
    refused = {**refusals(registry, mes.data, a.out / "refused"), **of_releases(registry, a.out)}
    story = {n: [("repaired" if "repaired" in q else "good" if all(q["passed"].values()) else "bad") for q in mes.trace(body(n)).get("quality", [])] for n in CARS}

    again = {m: worked_out(r, ASKED[m]) for m, r in records.items()}
    wrong = {w: sorted(f"{m}/{what}/{k}" for m, r in records.items() for what, sheet in worked_out(r, ASKED[m], w).items() for k, x in sheet.items() if x != again[m][what][k])
             for w in WRONG}
    sheets = list(changed_answers())
    clouds = [json.loads(x) for x in (records["final"] / "genealogy.jsonl").read_text(encoding="utf-8").splitlines()]
    schemas = {v: Draft202012Validator(json.loads((a.src / f"sindri/sindri/schemas/genealogy-{v}.schema.json").read_text(encoding="utf-8"))) for v in SCHEMAS}
    of_quality = [x for x in clouds if x["data"].get("bizStep") in ("inspecting", "repairing", "shipping")]
    whole = (records["final"] / "genealogy.jsonl").read_bytes()
    published_use = (registry / f"mappings/releases/{e19.RELEASE}/1.1.0" / USE).read_bytes()

    cases = {
        "five-pieces-added-and-the-rest-unchanged": now == {**before, **ADDED} and not set(before) & set(ADDED),
        "the-station-use-is-tyrs-file": published_use == (a.src / "tyr/fixtures/scene-binding/eol-bundle/data/station-use-0.json").read_bytes(),
        "sindri-says-why-a-car-may-not-leave": found == ANSWERS,
        "worked-out-again-the-same": again == ANSWERS,
        "each-car-has-its-story": story == {1: ["good"] * 3, 2: ["bad", "good", "good", "repaired", "good", "good", "good"], 3: ["good", "good", "bad", "repaired", "good"],
                                            4: ["good", "bad", "good", "good", "good"], 5: ["good"] * 6, 6: ["good"] * 3},
        "the-earlier-records-are-only-continued": all(whole.startswith(x) and x for x in ((records[m] / "genealogy.jsonl").read_bytes() for m in ("early", "middle"))),
        "events-of-quality-name-the-new-schema": len(of_quality) == len(PLANT["visits"]) - 1 + len(PLANT["shipped"]) and all(
            (x["dataschema"] == "urn:sindri:schema:genealogy:1.4.0") == (x in of_quality) and schemas[x["dataschema"][-5:]].is_valid(x["data"]) for x in clouds),
        "refusals": all(refused.values()) and len(refused) == 13,
        "control-each-wrong-way-is-noticed": all(wrong.values()),
        "control-changed-answer-fails": len(sheets) > 0 and not any(s in (found, again) for s in sheets),
    }
    report = {"id": "E30", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "sindri": found, "workedOut": again, "stories": story,
              "wrongWays": wrong, "refused": refused, "changedAnswers": len(sheets), "events": len(clouds), "eventsOfQuality": len(of_quality)}
    record(a.out / "recording", registry, records, found)
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
