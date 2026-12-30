"""E34: twelve cars go through the whole plant in one run, from the coil to the gate, and every question is asked of that one run.

    python scripts/lib/e34.py --src work/src --twin <control jar> --python <interpreter with the oracle> --out work/e34
        [--telemetry-port 1898] [--sim-port 48418] [--kafka-port 9098]

E19 to E33 each show one shop or one question. Here one release is approved from Tyr's body bundle, and Sindri, Forseti and the
twin all work on it. The framing cell is live, as in E33: Bifrost's simulator, Muninn, Kafka and Forseti, with a controller that
selects the programs by itself. Around it the other shops keep the same clock, so while the robots weld one car, Sindri is told
that another is in the closure cell and a third in the dip tank. What comes after the last weld is told with the times of the
plan. The twin gets the painted bodies from Sindri and decides in which order they reach the assembly line.

scenarios/e34.json holds the visits to the framing cell, scenarios/e34/plant.json everything else. One thing goes wrong with most
cars, and each time it is another thing. scenarios/e34/answers.json holds the answers, written by hand for three moments:
while the bodies are painted, while they are assembled, and at the end.

  cars    what Sindri says when somebody asks to ship the car: why not, or that it has left
  holds   which cars a quality incident concerns, who was cleared, and who had left already
  where   the last place each car had reached, and whether it was still there
  went    which cars a panel, a lot, a coil or a batch of paint went into
  robots  what each robot did on each visit, compared with its permit

Every answer is worked out a second time here, from the published files and the definitions in plant.json, and that working-out is
then made wrong in the ways that are easy to get wrong. Each of them must give another answer.
"""

import argparse
import concurrent.futures
import copy
import json
import pathlib
import re
import shutil
import sys
import time

from jsonschema import Draft202012Validator

import e17
import e19
import e25
import e28
import e30
import e31
import e32
import e33
from e15 import now, read_lines
from e17 import body, moment, number, published, run, short, unit_id, urn, valid
from e21 import digest
from e25 import ROOT, journal, load, tightenings, write

LIVE, PLANT = load(ROOT / "scenarios/e34.json"), load(ROOT / "scenarios/e34/plant.json")
ANSWERS = {k: v for k, v in load(ROOT / "scenarios/e34/answers.json").items() if k != "description"}
AT, CARS, LINE, STORE = PLANT["stations"], {int(n): car for n, car in PLANT["cars"].items()}, PLANT["line"], PLANT["store"]
VISITS = {v["visitId"]: number(v["unit"]) for v in LIVE["visits"]}
CELL = {v["visitId"]: [v["enter"] / 1000, v["leave"] / 1000] for v in LIVE["visits"]}
FORGOTTEN = "V2"  # nobody selects the program for this visit
ASKED = PLANT["asked"]
LAYERS = [w["layer"] for w in PLANT["coats"]]
TIMES = ("happenedAt", "startedAt", "scannedAt", "detectedAt", "suspectFrom", "suspectTo")
SCHEMAS = ("1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.5.0", "1.6.0")
NUMBER = "sindri:partNumber"
CAPACITY = {**dict.fromkeys((AT["dip-oven"], AT["oven"]), 3), AT["dip"]: 2, **{x["equipment"]: x["capacity"] for x in STORE["lanes"]}}

# The classes and functions of E33 work on the visits, cars and names of this run.
e33.VISITS, e33.CARS, e33.RELEASE = VISITS, {n: car["model"] for n, car in CARS.items()}, ("whole-plant", "1.0.0")


# ---- what the MES is told

class Told:
    """Commands with the second at which they are told. Times are seconds until a command is given, because the start of the run is known late."""

    def __init__(self):
        self.found = []

    def add(self, at, op, **fields):
        self.found.append((at, op, fields))

    def did(self, start, end, op, station, **fields):
        self.add(end, op, happenedAt=end, startedAt=start, station=AT[station], **fields)

    def scans(self, n, station, start, end):
        for op, at in (("arrive", start), ("depart", end)):
            self.add(at, op, unitId=unit_id(n), station=AT[station], scannedAt=at)

    def until(self, at):
        """Takes out what is told by then, in the order of time."""
        first = sorted((x for x in self.found if x[0] <= at), key=lambda x: x[0])
        self.found = [x for x in self.found if x[0] > at]
        return first


def operations(model):
    return [*({"equipment": f"{AT['framing']}:{robot}", "joiningProcessId": program} for robot, program in PLANT["programs"][model].items()),
            {"equipment": f"{AT['tools']}:nutrunner1", "joiningProcessId": "TP-10"}]


def defined(model):
    def stations(x):
        return {**x, "stations": [AT[s] for s in x["stations"]]}

    return {"model": model, "operations": operations(model), "parts": [stations(p) for p in (*PLANT["parts"]["both"], *PLANT["parts"][model])],
            "inspections": [stations(i) for i in PLANT["inspections"][model]],
            "coats": [{**stations({"layer": w["layer"], "stations": [w["station"]]}),
                       **({"cure": stations({"stations": [w["cure"]["station"]], "seconds": w["cure"]["seconds"]})} if "cure" in w else {})} for w in PLANT["coats"]]}


def bought(n):
    """The parts of the car that come from elsewhere, by part number."""
    own = ("engine", "EN") if CARS[n]["model"] == "sedan" else ("battery-pack", "BT")
    return {"window-lift-lh": [f"VL{n}"], "window-lift-rh": [f"VR{n}"], "cockpit": [f"CP{n}"], "seat": [f"S{n}a", f"S{n}b"], "windshield": [f"G{n}"],
            "wheel": [f"W{n}{x}" for x in "abcd"], own[0]: [f"{own[1]}{n}"]}


def parts(names):
    return [urn("part", p) for p in names]


def results(given):
    return [{"characteristic": k, "passed" if isinstance(v, bool) else "value": v} for k, v in given.items()]


def made(c, station, start, end, panels, out, **more):
    c.did(start, end, "transform", station, inputEPCList=[m for m in panels if ":lot:" not in m],
          inputQuantityList=[{"epcClass": m, "quantity": len(out)} for m in panels if ":lot:" in m], outputEPCList=out, outputQuantityList=[], **more)


def fitting(c, n, start, end, station, names, op="install"):
    c.did(start, end, op, station, parent=body(n) if isinstance(n, int) else urn("part", n), parts=parts(names))


def checked(c, n, start, end, station):
    """Every characteristic the station inspects, with the value that was found there first."""
    model = CARS[n]["model"]
    names = [i["characteristic"] for i in PLANT["inspections"][model] if station in i["stations"]]
    found = {**PLANT["good"][model], **(PLANT["found"].get(str(n), {}) if (n, station) != (7, "final") else {})}
    c.did(start, end, "inspect", station, unitId=unit_id(n), results=results({k: found[k] for k in names}))


def painted(c, n, start, end, layer, batches, **more):
    station = next(w["station"] for w in PLANT["coats"] if w["layer"] == layer)
    c.did(start, end, "paint", station, carrier=urn("skid", f"K{n}"), layer=layer, batches=[urn("paint", b) for b in batches], **more)


def again(c, visits):
    """Visits that are not on the way of every car, each with what is done there."""
    for v in visits:
        n, station = v["unit"], v["station"]
        if "stay" in v:
            c.scans(n, station, *v["stay"])
        for op, start, end, what, *more in v.get("do", ()):
            if op in ("install", "remove"):
                fitting(c, n, start, end, station, what, op)
            elif op == "paint":
                painted(c, n, start, end, station, what, repaintReason=more[0])
            else:
                c.did(start, end, op, station, unitId=unit_id(n), **({"characteristics": what} if op == "rework" else {"results": results(what)}))


def report(c, name, equipment, start, end, at):
    c.add(at, "report-incident", incidentId=name, source="line-inspection", equipment=equipment, kind="tool-check-failed", detectedAt=end, suspectFrom=start, suspectTo=end,
          evidenceRef=f"urn:example:inspection:{name}")


def until_the_store():
    """Press, body and paint. What happens in the framing cell is told by who watches it."""
    c, make, side, coat = Told(), PLANT["body"], PLANT["sides"], PLANT["coat"]
    for model in PLANT["programs"]:
        c.add(-1600, "define-product", **defined(model))
    c.add(-1500, "receive-coils", happenedAt=-1500, epcList=[urn("coil", x) for x in PLANT["coils"]])
    for batch, colour in PLANT["paint"].items():
        c.add(-1500, "receive-paint", happenedAt=-1500, batch=urn("paint", batch), colour=colour)
    received = {}
    for n in CARS:
        for name, names in bought(n).items():
            received.setdefault(name, []).extend(names)
    for name, names in received.items():
        c.add(-1500, "receive-parts", happenedAt=-1500, epcList=parts(names), partNumber=name)
    for b in PLANT["blanks"]:
        c.did(*b["at"], "transform", "blanking", inputEPCList=[urn("coil", b["coil"])], inputQuantityList=[], outputEPCList=[],
              outputQuantityList=[{"epcClass": urn("lot", b["lot"]), "quantity": b["quantity"]}])
    for p in PLANT["press"]:
        source = [urn("lot" if p["from"].startswith("BL") else "coil", p["from"])]
        if "roofs" in p:
            made(c, "press", *p["at"], source, parts(f"T{n}" for n in CARS if CARS[n]["model"] == p["roofs"]), partNumber="roof")
        else:
            made(c, "press", *p["at"], source, [urn("panel", f"{p['makes']}{n}") for n in CARS])
    for n in CARS:
        start = side["from"] + side["every"] * (n - 1 + (n > side["pauseAfter"]))
        for name, hand in (("side-lh", "L"), ("side-rh", "R")):
            made(c, name, start, start + side["takes"], [urn("panel", f"O{hand}{n}"), urn("panel", f"I{hand}{n}")], parts([f"{hand}{n}"]), partNumber=name)
    seen = set()
    for visit, n in VISITS.items():
        if n in seen:
            continue
        seen.add(n)
        at, model = {k: [CELL[visit][0] + t for t in v] for k, v in make.items() if isinstance(v, list)}, CARS[n]["model"]
        made(c, "underbody", *at["underbody"], [urn("panel", f"F{n}")], [body(n)], model=model)
        c.add(CELL[visit][0] + make["order"], "create-order", orderId=f"WO-{n:03d}", unitId=unit_id(n), model=model, operations=operations(model))
        c.add(CELL[visit][0] + make["order"] + 1, "release-order", orderId=f"WO-{n:03d}")
        fitting(c, n, *at["fitting"], "framing", [side["fitted"].get(str(n), f"L{n}"), f"R{n}", f"T{n}"])
        for name, (panel, part) in e32.CLOSURES.items():
            made(c, "closure", *at[name], [urn("panel", f"{panel}{n}")], parts([f"{part}{n}"]), partNumber=name)
        c.scans(n, "closure", *at["closure"])
        fitting(c, n, *at["hanging"], "closure", [f"A{n}", f"B{n}", f"H{n}"])
        c.scans(n, "body-inspect", *at["body-inspect"])
        checked(c, n, *at["checking"], "body-inspect")
        dip = PLANT["dipped"][str(n)]
        c.add(dip - 8, "load-carrier", happenedAt=dip - 8, carrier=urn("skid", f"K{n}"), unit=body(n))
        own = coat | PLANT["coatOf"].get(str(n), {})
        for station in ("dip", "dip-oven", "oven", "paint-inspect"):
            c.scans(n, station, *(dip + t for t in own[station]))
        for layer, batch in (("e-coat", "ED1"), ("sealer", "SL1"), ("primer", "PR1"), ("base", CARS[n]["base"]), ("clear", "CL1")):
            painted(c, n, *(dip + t for t in coat[layer]), layer, [batch])
        checked(c, n, *(dip + t for t in own["checking"]), "paint-inspect")
    again(c, PLANT["again"])
    return c


def in_the_cell(n):
    """What is asked when a car has arrived in the framing cell."""
    return [("issue-permit", {"unitId": unit_id(n), "equipment": f"{AT['framing']}:{robot}"}) for robot in PLANT["programs"][CARS[n]["model"]]]


def seconds(text):
    return (e19.millis(text) - e19.millis(moment(0))) / 1000


def after_the_store(c, crossings):
    """The way from the store to the gate, in the order the twin gave."""
    lanes, left = {x["equipment"] for x in STORE["lanes"]}, {}
    for e in crossings:
        (skid, unit), at, place = e["epcList"], seconds(e["eventTime"]), e["readPoint"]["id"]
        if place in lanes:
            c.add(at, "read-identity", happenedAt=at, carrier=skid, unit=unit, readingRef=e["eventID"])
        elif e["bizStep"] == "departing":
            left[number(unit)] = at
            c.add(at + LINE["unload"], "unload-carrier", happenedAt=at + LINE["unload"], carrier=skid)
    stays = {}
    for n, out in left.items():
        mine, model = {**bought(n)}, CARS[n]["model"]
        for k, station in enumerate(LINE["route"]):
            start = out + LINE["from"] + LINE["takt"] * k
            c.scans(n, station, start, start + LINE["stay"])
            work, stays[n] = [start + t for t in LINE["work"]], start + LINE["stay"]
            fitted = [x for p in (*PLANT["parts"]["both"], *PLANT["parts"][model]) if station in p["stations"] and "into" not in p for x in mine.get(p["partNumber"], [])
                      if x != PLANT["missing"].get(str(n))]
            if station in ("off", "on"):
                fitting(c, n, *work, station, [f"A{n}", f"B{n}"], "remove" if station == "off" else "install")
            elif station == "tools":
                c.add(start + 2, "issue-permit", unitId=unit_id(n), equipment=f"{AT['tools']}:nutrunner1")
            elif station in ("align", "roll", "final"):
                checked(c, n, *work, station)
            elif fitted:
                fitting(c, n, *work, station, fitted)
        for hand, door in (("lh", "A"), ("rh", "B")):
            fitting(c, f"{door}{n}", *(out + t for t in LINE["doors"][hand]), "door", mine[f"window-lift-{hand}"])
    again(c, PLANT["late"])
    for op, plan, late in (("end-order", PLANT["ended"], 10), ("ship", PLANT["shipped"], 20)):
        for n, at in (*((n, stays[n] + late) for n in plan["atTheGate"]), *((int(n), t) for n, t in plan["late"].items())):
            c.add(at, op, **({"orderId": f"WO-{n:03d}"} if op == "end-order" else {"happenedAt": at, "unitId": unit_id(n)}))
    for name, i in PLANT["incidents"].items():
        if name != "robot-tip":
            base = left[i["car"]] if "car" in i else 0
            report(c, name, AT[i["equipment"]], *(base + t for t in i["suspect"]), i["reported"] + (base if name == "door-tool" else 0))
    for x in PLANT["cleared"]["late"]:
        c.add(x["at"], "clear-unit", incidentId=x["incident"], unitId=unit_id(x["unit"]), evidenceRef=f"urn:example:check:{x['unit']}")


# ---- what the MES answers

SAID = (*e30.SAID, *(x for x in e31.SAID if x[1] != e31.DONE))


class Mes(e28.Mes):
    """Sindri on the release that was approved here. Its clock never goes back: a command of the plan may be told late."""

    def __init__(self, stack, data):
        self.stack, self.data, self.last, self.count, self.name = stack, data, "", 0, data.name
        release = stack.registry / "mappings/releases" / "/".join(e33.RELEASE)
        self.base = [sys.executable, "-m", "sindri", "--data", data, "--release", release, "--approval", stack.registry / "mappings/attestations/approval-e33.dsse.json",
                     "--trusted-keys", stack.registry / "identity/authorized-keys.jsonl"]

    def give(self, told, at=None):
        """at: now, while the run is live. Otherwise a command is told at its own time."""
        lines = []
        for second, op, fields in told:
            self.last, self.count = max(self.last, at or moment(second)), self.count + 1
            lines.append({"commandId": f"plant-{self.count:04d}", "receivedAt": self.last, "op": op,
                          **{k: moment(v) if k in TIMES and not isinstance(v, str) else v for k, v in fields.items()}})
        path = self.stack.commands / f"{self.name}-{self.count:04d}.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8", newline="\n")
        if lines:
            self.apply(path)

    def copy(self, name):
        other = Mes(self.stack, self.data.with_name(name))
        shutil.copytree(self.data, other.data)
        other.last, other.count = self.last, self.count
        return other

    def cars(self, at):
        """Asked of copies, four at a time. Nothing is recorded: every car is refused, or has left."""
        def asked(n):
            said = self.copy(f"asked-{n}-{int(at)}").one(f"ask-{n}-{int(at)}", "ship", at, happenedAt=moment(at), unitId=unit_id(n))
            return str(n), next((code.format(*m.groups()) for pattern, code in SAID if (m := re.search(pattern, said))), said)

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            return dict(pool.map(asked, CARS))

    def holds(self, names):
        return {i: tidy({("seen" if k == "units" else k): list(map(number, v)) for k, v in self.hold(i).items() if k != "incident"}) for i in names}

    def went(self):
        found = {}
        for m in ANSWERS["went"]:
            said = self.trace(material(m))["madeInto"]
            found[m] = {word: sorted(number(x) for x in said[k] if ":unit:" in x) for word, k in (("sure", "confirmed"), ("maybe", "candidate"))}
        return found


def tidy(cell):
    """Where Sindri says how sure it is, the plain list of all of them adds nothing."""
    if "confirmed" in cell:
        cell = {"sure": cell["confirmed"], "maybe": cell["candidate"], **{k: v for k, v in cell.items() if k in ("cleared", "shipped")}}
    return {k: sorted(v) for k, v in cell.items()}


def material(name):
    kind = "lot" if name.startswith("BL") else "paint" if name in PLANT["paint"] else "coil" if name in PLANT["coils"] else "panel" if name[:-1].rstrip("0123456789") in ("OL", "IL", "OR", "IR", "F") else "part"
    return urn(kind, name)


# ---- the same answers worked out here

WRONG = {
    "every-later-work-doubts-every-inspection": "cars", "no-later-work-doubts-an-inspection": "cars", "a-good-result-heals-a-failure": "cars", "a-repair-is-enough": "cars",
    "limits-of-the-other-model": "cars", "time-since-the-coat-is-enough": "cars", "holds-do-not-keep-a-car": "cars",
    "the-same-number-goes-together": "went", "the-cell-is-the-robot": "holds", "one-car-in-an-oven": "holds", "a-door-that-is-off-is-sure": "holds",
    "the-permit-is-the-work": "robots", "all-visits-of-a-car-are-one": "robots", "a-car-is-where-it-was-worked-on": "where"}


def coats_of(events, n):
    return [e for e in events if e31.PAINT in e and e["epcList"] == [body(n)]]


def paint_lacks(n, events, visits, at, wrong):
    last, below = {e[e31.PAINT]["layer"]: e for e in coats_of(events, n)}, None
    for w in PLANT["coats"]:
        name = w["layer"]
        if name not in last:
            return f"{name}: not applied"
        done = e19.millis(last[name]["eventTime"])
        if below and done < below[1]:
            return f"{name}: not applied after {below[0]}"
        if "cure" in w:
            baked = max((v["left"] - max(v["came"], done) for v in visits if v["unit"] == n and v["left"] and v["station"] == AT[w["cure"]["station"]]), default=0)
            if (e19.millis(moment(at)) - done if wrong == "time-since-the-coat-is-enough" else baked) < w["cure"]["seconds"] * 1000:
                return f"{name}: not baked long enough"
        below = name, done
    return None


def work_on(events, n):
    """[time, part numbers] of all work on the parts of the car. Work on a door is work on what it was hung on."""
    numbers = {m: e["ilmd"][NUMBER] for e in events if NUMBER in e.get("ilmd", {}) for m in e["outputEPCList"]}
    numbers |= {m: e[NUMBER] for e in events if NUMBER in e for m in e["epcList"]}
    on, found = {}, []
    for e in (e for e in events if e["type"] == "AssociationEvent"):
        if e28.climb(e["parentID"], on) == body(n):
            found.append((e19.millis(e["eventTime"]), {numbers.get(m) for m in (e["parentID"], *e["childEPCs"])}))
        for m in e["childEPCs"]:
            if e["action"] == "ADD":
                on[m] = e["parentID"]
            else:
                del on[m]
    return found


def why_not(n, events, visits, holds, ended, at, wrong=None):
    """Why the car may not leave."""
    mine = [e for e in events if e.get("epcList") == [body(n)]]
    if any(e.get("bizStep") == "shipping" for e in mine):
        return "has left"
    if lacks := paint_lacks(n, events, visits, at, wrong):
        return lacks
    work, coats = work_on(events, n), [(e19.millis(e["eventTime"]), e[e31.PAINT]["layer"]) for e in coats_of(events, n)]
    model = CARS[n]["model"] if wrong != "limits-of-the-other-model" else {"sedan": "suv", "suv": "sedan"}[CARS[n]["model"]]
    for i in PLANT["inspections"][model]:
        name, bears, state, began = i["characteristic"], i["doubtedBy"], "not inspected", 0
        for e in mine:
            if e.get("bizStep") == "repairing" and name in e["sindri:repaired"]:
                state, began = "good" if wrong == "a-repair-is-enough" else "not inspected after its repair", e19.millis(e[e31.START])
            for r in (e["sensorElementList"][0]["sensorReport"] if e.get("bizStep") == "inspecting" else ()):
                if r["type"].rpartition(":")[2] == name:
                    if not (r["booleanValue"] if "booleanValue" in r else i.get("min", r["value"]) <= r["value"] <= i.get("max", r["value"])):
                        state = "failed and not repaired"
                    elif state != "failed and not repaired" or wrong == "a-good-result-heals-a-failure":
                        state, began = "good", e19.millis(e[e31.START])
        everything = wrong == "every-later-work-doubts-every-inspection"
        if state == "good" and wrong != "no-later-work-doubts-an-inspection":
            if any(at > began and (everything or numbers & set(bears["parts"])) for at, numbers in work):
                state = "not inspected after work on its parts"
            elif any(at > began and (everything or layer in bears["coats"]) for at, layer in coats):
                state = "not inspected after the last coat"
        if state != "good":
            return f"{name}: {state}"
    if n not in ended:
        return "its order has not ended"
    kept = [i for i, x in holds.items() if n in x.get("seen", [*x.get("sure", []), *x.get("maybe", [])]) and n not in x.get("cleared", [])]
    return f"held: {kept[0]}" if kept and wrong != "holds-do-not-keep-a-car" else "may leave"


def concerned(i, events, visits, cleared, robots, wrong):
    start, end, station = i["suspectFrom"], i["suspectTo"], i["stationRef"]
    there = [v for v in visits if v["station"] == station]
    if there:
        cars = sorted({v["unit"] for v in there if v["came"] < end and (not v["left"] or v["left"] > start)})
        if wrong == "the-cell-is-the-robot" and "robot" in i["equipmentRef"]:
            cars = [n for n in cars if any(i["equipmentRef"].rpartition(":")[2] in robots[v] for v in VISITS if VISITS[v] == n)]
        found = {"seen": cars[:1] if wrong == "one-car-in-an-oven" and "oven" in station else cars}
    else:
        on, first = e28.attached(events)
        suspect, sure = {}, {}
        for e in (e for e in events if e.get("readPoint", {}).get("id", "").endswith(station)):
            began, ended = e19.millis(e[e31.START]), e19.millis(e["eventTime"])
            if began < end and ended > start:
                for m in (e["outputEPCList"] if e["type"] == "TransformationEvent" else [e["parentID"]]):
                    suspect[m] = start <= began and ended <= end
        for m, whole in suspect.items():
            car, now_on = e28.climb(m, first), e28.climb(m, on)
            if ":unit:" in car:
                sure[number(car)] = sure.get(number(car), False) or whole and (now_on == car or wrong == "a-door-that-is-off-is-sure")
        found = {"sure": sorted(n for n, s in sure.items() if s), "maybe": sorted(n for n, s in sure.items() if not s)}
    everyone = [n for x in found.values() for n in x]
    gone = {number(e["epcList"][0]) for e in events if e.get("bizStep") == "shipping"}
    more = {"cleared": sorted(n for n in everyone if n in cleared), "shipped": sorted(n for n in everyone if n in gone)}
    return {**found, **{k: v for k, v in more.items() if v}}


def followed(events, wrong):
    """The cars each material went into, and whether that is sure."""
    links, on = {}, e28.attached(events)[0]
    for e in (e for e in events if e["type"] == "TransformationEvent"):
        for a in e32.into(e):
            links.setdefault(a, {}).update({b: ":lot:" not in a + b for b in e32.out_of(e)})
    for part, thing in on.items():
        links[part] = {thing: True}
    for e in (e for e in events if e31.PAINT in e):
        for b in e[e31.PAINT]["batches"]:
            links.setdefault(b, {})[e["epcList"][0]] = len(e[e31.PAINT]["batches"]) == 1
    found = {}
    for m in ANSWERS["went"]:
        cars = {number(x): sure for x, sure in e32.follow(material(m), links).items() if ":unit:" in x}
        if wrong == "the-same-number-goes-together" and ":panel:" in material(m):
            cars = {int(re.sub(r"\D", "", m)): True}
        found[m] = {"sure": sorted(n for n, s in cars.items() if s), "maybe": sorted(n for n, s in cars.items() if not s)}
    return found


def stays(records, crossings):
    """[car, place, from, to] of every stay, in milliseconds: Sindri's visits, the coats in the booths, and the twin's lanes and lift."""
    found = [[v["unit"], v["station"], v["came"], v["left"]] for v in e31.stays_of(records)]
    booths = {AT[w["station"]] for w in PLANT["coats"]} - {AT["dip"]}
    for e in valid(published(records)):
        place = e.get("readPoint", {}).get("id", "").rpartition("urn:sindri:loc:")[2]
        if e31.PAINT in e and place in booths:
            found.append([number(e["epcList"][0]), place, e19.millis(e[e31.START]), e19.millis(e["eventTime"])])
    here = {}
    for e in crossings:
        key = number(e["epcList"][1]), e["readPoint"]["id"]
        if e["bizStep"] == "arriving":
            here[key] = e19.millis(e["eventTime"])
        else:
            found.append([*key, here.pop(key), e19.millis(e["eventTime"])])
    return sorted(found, key=lambda s: s[2])


def places(records, crossings, at, wrong=None):
    """The last place each car had reached by then, and whether it was still there."""
    found, at = {}, e19.millis(moment(at))
    booths_only = {AT[k] for k in ("base", "clear", "primer", "sealer")}
    for car, place, came, left in stays(records, crossings):
        if came <= at and not (wrong == "a-car-is-where-it-was-worked-on" and place not in booths_only | set(AT.values())):
            found[str(car)] = [short(place), left is None or left > at]
    return {str(n): found.get(str(n), ["not made yet", False]) for n in CARS}


def way_faults(all_stays, equipment):
    """No car is in two places, no place holds more than it can, and the shops come in their order."""
    order = ("body-line", "paint-line", "pbs", "line2", "eol-line")
    found = [f"{place} is not approved" for _, place, _, _ in all_stays if place not in equipment]
    for n in CARS:
        own = [s for s in all_stays if s[0] == n]
        found += [f"car {n} was in two places at {b[2]}" for a, b in zip(own, own[1:]) if a[3] is None or b[2] < a[3]]
        shops = [order.index(s[1].split(":")[1]) for s in own]
        if shops != sorted(shops) or set(shops) != set(range(len(order))):
            found.append(f"car {n} took the shops {shops}")
    for place in {s[1] for s in all_stays}:
        here = [s for s in all_stays if s[1] == place]
        most = max(sum(b[2] <= a[2] < (b[3] or a[2] + 1) for b in here) for a in here)
        if most > CAPACITY.get(place, 1):
            found.append(f"{place} held {most} cars")
    return found


def worked_out(run_, wrong=None):
    """The whole sheet once more. run_ holds the published files of the three moments and what was done by then."""
    robots, sheet = run_["robots"](wrong), {}
    for m, x in run_["moments"].items():
        events, visits = valid(published(x["records"])), e31.stays_of(x["records"])
        holds = {i["incidentId"]: concerned(i, events, visits, x["cleared"].get(i["incidentId"], ()), robots, wrong) for i in published(x["records"], "incidents.jsonl")}
        sheet[m] = {"cars": {str(n): why_not(n, events, visits, holds, x["ended"], x["at"], wrong) for n in CARS}, "holds": holds,
                    "where": places(x["records"], run_["crossings"], x["at"], wrong)}
    return {**sheet, "went": followed(valid(published(run_["moments"]["end"]["records"])), wrong), "robots": robots}


# ---- the run

class E34(e33.E33):
    def __init__(self, a):
        super().__init__(a)
        self.commands = self.work / "commands"
        self.commands.mkdir()
        self.mes, self.cell = Mes(self, self.work / "sindri"), {}

    def pending(self):
        """Everything of the plan whose time has come."""
        return self.told.until(seconds(now()) - 0.5)

    def line(self, drive):
        """The framing cell is told as it happens, and the rest of the plant as its time comes."""
        program = PLANT["programs"]["sedan"]["weld-robot1"]
        for visit, n in VISITS.items():
            arrival = self.seen(f"{visit}-arrive", drive)
            if not self.cell:
                e17.START = e17.START + e17.datetime.timedelta(seconds=seconds(arrival) - CELL[visit][0])
                self.steps["start"] = moment(0)
            self.mes.give([(0, "arrive", self.scan_of(visit, "arrive")), *((0, op, fields) for op, fields in in_the_cell(n))], now())
            self.mes.give(self.pending(), now())
            left = self.seen(f"{visit}-depart", drive)
            self.cell[visit] = [arrival, left]
            self.mes.give([*self.pending(), (0, "depart", self.scan_of(visit, "depart"))], now())
            after = list(VISITS)[list(VISITS).index(visit) + 1:][:1]
            wanted = PLANT["programs"][CARS[VISITS[after[0]]]["model"]]["weld-robot1"] if after else program
            if wanted != program and after != [FORGOTTEN]:
                self.select(1, wanted)
                program = wanted

    def seen(self, event, drive):
        self.scanned = self.sent(event, drive)
        return e17.stamp(e17.datetime.datetime.fromtimestamp(self.scanned["eventTime"] / 1000, e17.datetime.UTC))

    def scan_of(self, visit, op):
        at = e17.stamp(e17.datetime.datetime.fromtimestamp(self.scanned["eventTime"] / 1000, e17.datetime.UTC))
        return {"unitId": self.scanned["unitId"], "station": self.scanned["readPoint"], "scannedAt": at}

    def story(self):
        steps = self.steps = {"begun": now(), "selected": []}
        log, capture = self.recording / "drive.jsonl", self.recording / "capture"
        self.told = until_the_store()
        e17.START = e17.datetime.datetime.now(e17.datetime.UTC) + e17.datetime.timedelta(seconds=20)
        self.mes.give(self.told.until(CELL["V1"][0] + PLANT["body"]["order"] + 1), now())
        time.sleep(max(0, -4 - seconds(now())))
        self.drive(log)
        steps["driven"] = now()
        time.sleep(self.tail / 1000 + 5)  # the rule keeps waiting for late data after the last event
        self.stop_bridge("bridge")
        self.judge(log, capture)
        steps["judged"] = now()
        write(self.recording / "steps.json", steps)

    def rehearse(self):
        """The same run without the live cell: its visits have the times of the plan."""
        e17.START = e17.datetime.datetime(2026, 12, 31, tzinfo=e17.datetime.UTC)
        self.told, self.cell = until_the_store(), {v: [moment(t) for t in stay] for v, stay in CELL.items()}
        for visit, n in VISITS.items():
            self.told.scans(n, "framing", *CELL[visit])
            for op, fields in in_the_cell(n):
                self.told.add(CELL[visit][0] + 2, op, **fields)
        self.mes.give(self.told.until(CELL[list(VISITS)[-1]][1]))


def affected(folder):
    """What Forseti said last of each car the incident could concern."""
    return {number(key["unitId"]): body_["status"] for key, body_ in journal(folder, "forseti.affected")}


def twin(a, stack, records):
    """The twin's crossings of the store and the lift, from two runs that must be the same."""
    here, outputs = stack.work / "twin", []
    here.mkdir()
    write(here / "store.json", {"run": "e34", "t0": moment(STORE["from"]), "taktMs": STORE["taktMs"], "policy": STORE["policy"], "lanes": STORE["lanes"], "lift": STORE["lift"],
                                "colourLayer": "base", "releaseFrom": STORE["releaseFrom"],
                                "entering": [{"carrier": urn("skid", f"K{n}"), "unitId": unit_id(n), "step": s} for n, s in zip(STORE["entering"], STORE["steps"], strict=True)],
                                "assemblyOrder": [unit_id(n) for n in STORE["assemblyOrder"]]})
    for name in ("buffer", "buffer-again"):
        run("java", "-cp", a.twin, "-Dloader.main=com.resequencetwin.control.buffer.BufferRunKt", "org.springframework.boot.loader.launch.PropertiesLauncher",
            records / "genealogy.jsonl", here / "store.json", here / name)
        outputs.append((here / name / "buffer.jsonl").read_bytes())
    if outputs[0] != outputs[1]:
        raise RuntimeError("the twin gave two answers to one question")
    return here / "buffer/buffer.jsonl"


def the_rest(a, stack, spared):
    """Everything after the last weld. spared: the cars that Forseti says the robot did not work on."""
    c, mes = stack.told, stack.mes
    tip = PLANT["incidents"]["robot-tip"]
    report(c, "robot-tip", f"{AT['framing']}:weld-robot3", stack.cell[tip["suspect"][0]][0], stack.cell[tip["suspect"][1]][1], tip["reported"])
    by = PLANT["cleared"]["byForseti"]
    for n in spared:
        c.add(by["at"], "clear-unit", incidentId=by["incident"], unitId=unit_id(n), evidenceRef=f"urn:forseti:affected:{by['incident']}:{unit_id(n)}")
    painting = Told()
    painting.found = list(c.found)
    ahead = mes.copy("painted")
    ahead.give(painting.until(float("inf")))
    lines = twin(a, stack, ahead.export(stack.work / "painted-records"))
    crossings = [x["data"] for x in read_lines(lines)]
    after_the_store(c, crossings)
    moments, found, known = {}, {}, list(c.found)
    refused = refusals(mes, c)
    for m, at in ASKED.items():
        mes.give(c.until(at))
        done = [x for x in known if x[0] <= at]
        reported = [f["incidentId"] for _, op, f in sorted(done, key=lambda x: x[0]) if op == "report-incident"]
        records = mes.export(stack.work / f"records-{m}")
        cleared = {i: [number(f["unitId"]) for _, op, f in done if op == "clear-unit" and f["incidentId"] == i] for i in reported}
        moments[m] = {"at": at, "records": records, "cleared": cleared, "ended": {int(f["orderId"][-3:]) for _, op, f in done if op == "end-order"}}
        found[m] = {"cars": mes.cars(at), "holds": mes.holds(reported)}
    found["went"] = mes.went()
    return {"crossings": crossings, "moments": moments, "buffer": lines}, found, refused


def refusals(mes, c):
    """What Sindri must refuse, and record nothing: asked of a copy before car 8 comes to the rework station, while it is there, and at the end."""
    other, plan = mes.copy("refused"), Told()
    plan.found = list(c.found)
    before, there, late = 3050, 3065, 3700
    asked = {
        "the-end-of-a-car-without-its-seat": (before, "end-order", {"orderId": "WO-008"}, "lacks seat"),
        "a-held-car-at-the-gate": (before, "ship", {"happenedAt": moment(before), "unitId": unit_id(3)}, "is held for incident left-gun"),
        "a-car-back-in-the-framing-cell-without-a-visit": (before, "issue-permit", {"unitId": unit_id(12), "equipment": f"{AT['framing']}:weld-robot1"}, "is not at"),
        "a-seat-of-another-car": (there, "install", {"happenedAt": moment(there), "startedAt": moment(there - 1), "station": AT["rework"], "parent": body(8), "parts": parts(["S9a"])}, "S9a is on"),
        "the-end-of-a-car-with-a-failure": (late, "end-order", {"orderId": "WO-010"}, "brake-force failed and was not repaired")}
    found = {}
    for name, (at, op, fields, why) in asked.items():
        other.give(plan.until(at - 1))
        said = other.one(name, op, at, **fields)
        found[name] = why in said or said
    return found


def changed_answers():
    """Every answer sheet that differs from the right one by one car, one place or one robot."""
    def other(*path, value):
        sheet = copy.deepcopy(ANSWERS)
        at = sheet
        for k in path[:-1]:
            at = at[k]
        at[path[-1]] = value
        return sheet

    said = {x for m in ASKED for x in ANSWERS[m]["cars"].values()}
    for m in ASKED:
        for n, right in ANSWERS[m]["cars"].items():
            yield from (other(m, "cars", n, value=x) for x in said - {right})
        for n, (place, there) in ANSWERS[m]["where"].items():
            yield from (other(m, "where", n, value=x) for x in (["other", there], [place, not there]))
        for i, cell in ANSWERS[m]["holds"].items():
            yield from (other(m, "holds", i, kind, value=sorted({*right} ^ {n})) for kind, right in cell.items() for n in CARS)
    for m, cell in ANSWERS["went"].items():
        yield from (other("went", m, kind, value=sorted({*right} ^ {n})) for kind, right in cell.items() for n in CARS)
    for v, robots in ANSWERS["robots"].items():
        yield from (other("robots", v, r, value="other") for r in robots)


def cells(sheet):
    found = {}
    for a, inner in sheet.items():
        for b, x in inner.items():
            found |= {f"{a}/{b}/{c}": y for c, y in x.items()} if isinstance(x, dict) else {f"{a}/{b}": x}
    return found


def judged(a, stack, run_, found, refused):
    """The checks that hold with and without the live cell."""
    again_ = worked_out(run_)
    others = {w: worked_out(run_, w) for w in WRONG}
    right = cells(again_)
    wrong = {w: sorted(k for k in {*right, *cells(other)} if right.get(k) != cells(other).get(k)) for w, other in others.items()}
    sheets, final = list(changed_answers()), run_["moments"]["end"]["records"]
    hierarchy = {n["equipmentInstanceId"]: n for n in load(stack.registry / "mappings/releases" / "/".join(e33.RELEASE) / "payload/hierarchy/0.json")["nodes"]}

    def path(name):
        parent = hierarchy[name]["parentEquipmentInstanceId"]
        return name if parent is None else f"{path(parent)}:{name}"

    all_stays, equipment = stays(final, run_["crossings"]), {path(n) for n in hierarchy}
    clouds = read_lines(final / "genealogy.jsonl")
    schemas = {v: Draft202012Validator(load(a.src / f"sindri/sindri/schemas/genealogy-{v}.schema.json")) for v in SCHEMAS}
    whole = (final / "genealogy.jsonl").read_bytes()
    history = valid(published(final))
    kept = {m: {k: v for k, v in ANSWERS[m].items() if k != "where"} for m in ASKED}
    swapped = copy.deepcopy(all_stays)
    next(s for s in swapped if s[0] == 5 and s[1] == AT["oven"])[3] += 10**6
    cases = {
        "sindri-answers-every-question": found == {**kept, "went": ANSWERS["went"]},
        "worked-out-again-the-same": again_ == ANSWERS,
        "every-car-takes-the-whole-way": not way_faults(all_stays, equipment) and {s[1] for s in all_stays} >= {AT[k] for k in AT if k not in ("blanking", "press", "side-lh", "side-rh", "door")},
        "every-station-of-the-plan-was-used": {e["readPoint"]["id"].rpartition("urn:sindri:loc:")[2] for e in history if "readPoint" in e} >= set(AT.values()) - {AT[k] for k in ("tools", "oven", "dip-oven", "off", "fluids")},
        "the-twin-changed-the-order": [number(e["epcList"][1]) for e in run_["crossings"] if e["readPoint"]["id"] == STORE["lift"]["equipment"] and e["bizStep"] == "departing"] != STORE["entering"],
        "the-store-and-the-record-name-the-same-bodies": e17.mismatches(history) == [] and sum("sindri:identity" in e for e in history) == 2 * len(CARS),
        "every-event-fits-its-schema": all(schemas[x["dataschema"][-5:]].is_valid(x["data"]) for x in clouds) and {x["dataschema"][-5:] for x in clouds} == set(SCHEMAS),
        "the-earlier-records-are-only-continued": all(whole.startswith((x["records"] / "genealogy.jsonl").read_bytes()) for x in run_["moments"].values()),
        "refusals": list(refused.values()) == [True] * 5,
        "control-each-wrong-way-is-noticed": all(any(k.split("/")[0] == part or f"/{part}/" in k for k in wrong[w]) for w, part in WRONG.items()),
        "control-changed-answer-fails": len(sheets) > 300 and again_ not in sheets,
        "control-a-car-in-two-places-is-noticed": bool(way_faults(swapped, equipment)),
    }
    return cases, {"sindri": found, "workedOut": again_, "wrongWays": wrong, "refused": refused, "changedAnswers": len(sheets), "events": len(clouds), "stays": len(all_stays),
                   "way": way_faults(all_stays, equipment)}


def check_cell(a, folder):
    """The checks of the live cell."""
    welds, compared, captured = tightenings(folder), load(folder / "compare.json"), load(folder / "capture-report.json")
    coverage = [b for k, b in e25.joining_rows(folder).values() if k["kind"] == "coverage"]
    return {
        "every-weld-is-given-to-the-visit-of-its-body": len(welds) >= 100 and all(w["row"]["state"] == "attributed"
            and unit_id(VISITS[w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0]]) == w["VehicleId"] for w in welds),
        "no-weld-is-missing": [int(w["SequenceNumber"]) for w in welds] == list(range(1, len(welds) + 1)) and len(coverage) == 1 and coverage[0]["sequenceGaps"] == [],
        "forseti-names-the-car-the-robot-welded": affected(folder) == {7: e25.OUT, 8: e25.SEEN, 9: e25.OUT},
        "the-oracle-agrees": (compared["outcome"], compared["accepted"], compared["differences"], compared["oracleDigestMismatches"]) == ("equal", True, 0, 0)
            and compared["cuts"] == compared["cutsCompared"] > 0 and compared["groundTruth"]["ok"] is True,
        "no-message-was-refused": captured["rates"]["rejected"] == 0 and captured["counts"]["ot.dead-letter"] == 0 and captured["counts"]["ot.messages"] > 5000,
        "the-lineage-holds": e25.Lineage(a, folder, "--trace", unit_id(8)).code == 0,
    }


def record(stack, run_, sheet):
    """What the 3D scene replays: the published files, the welds as Forseti gave them to the visits, and every answer."""
    out = stack.a.out / "scene"
    out.mkdir()
    for name in ("genealogy.jsonl", "occupancy.jsonl", "incidents.jsonl", "permits.jsonl"):
        shutil.copyfile(run_["moments"]["end"]["records"] / name, out / name)
    shutil.copyfile(run_["buffer"], out / "buffer.jsonl")
    rows = [{"visit": w["row"]["attributedTo"]["arrivalEventId"].partition("-")[0], "unitId": w["VehicleId"], "robot": "weld-robot" + w["ToolId"].removeprefix("Robot"),
             "program": w["ProgramId"], "at": int(w["at"].timestamp() * 1000), "ok": w["ResultEvaluation"] == "1"} for w in tightenings(stack.recording)]
    (out / "welds.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8", newline="\n")
    write(out / "answers.json", {**{m: {"askedAt": moment(x["at"]), **sheet[m]} for m, x in run_["moments"].items()}, "went": sheet["went"], "robots": sheet["robots"],
                                 "affected": {str(n): s for n, s in affected(stack.recording).items()}})
    head = load(stack.registry / f"mappings/heads/{stack.stream}.json")
    write(out / "recording.json", {"id": "E34", "release": {k: head[k] for k in ("id", "version", "sha256")}, "files": {f.name: digest(f) for f in sorted(out.iterdir())}})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--twin", type=lambda x: pathlib.Path(x).resolve(), required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--telemetry-port", type=int, default=1898)
    p.add_argument("--sim-port", type=int, default=48418)
    p.add_argument("--kafka-port", type=int, default=9098)
    p.add_argument("--rehearse", action="store_true", help="without the live cell: only to try a change of the scenario")
    a = p.parse_args()
    a.src, a.out = a.src.resolve(), a.out.resolve()
    stack = E34(a)
    if a.rehearse:
        stack.identities()
        stack.publish_rules()
        stack.rehearse()
        spared, robots = [7, 9], lambda wrong: ANSWERS["robots"] if wrong not in ("the-permit-is-the-work", "all-visits-of-a-car-are-one") else {}
    else:
        try:
            stack.up()
            stack.story()
        finally:
            stack.down()
        spared = sorted(n for n, said in affected(stack.recording).items() if said == e25.OUT)
        robots = lambda wrong: e33.worked_out(stack.recording, wrong)
    run_, found, refused = the_rest(a, stack, spared)
    if not a.rehearse:
        for name in ("occupancy", "permits", "genealogy"):
            shutil.copyfile(run_["moments"]["end"]["records"] / f"{name}.jsonl", stack.recording / f"sindri/{name}.jsonl")
    run_["robots"] = robots
    cases, told = judged(a, stack, run_, found, refused)
    if not a.rehearse:
        cases |= check_cell(a, stack.recording)
        record(stack, run_, told["workedOut"])
    outcome = all(v is True for v in cases.values())
    report_ = {"id": "E34", "outcome": "PASS" if outcome else "FAIL", "live": not a.rehearse, "cases": cases, **told, "jarSha256": {n: digest(j) for n, j in stack.jar.items() if j.exists()}}
    write(a.out / "report.json", report_)
    print(json.dumps(report_, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
