"""E35: 24 painted bodies in a store of four lanes with ten places, while the assembly line stands still.

    python scripts/lib/e35.py --src work/src --twin <control jar> --out work/e35/runs

The store keeps a colour in one lane. Twelve of the 24 cars are red, so their lane fills up and the last two go to
another one: from then on neither the colour nor the lane tells which car it is. scenarios/e35/plant.json says what
Sindri was told and what is really on each skid, scenarios/e35/answers.json holds the answers.

  normal     every skid carries the body that Sindri recorded
  swapped    two red bodies, next to each other in the full lane, are on each other's skid; the record is then corrected
  unread     swapped, but nobody hands the readings over (negative control)
  narrow     lanes with five places: the whole store is full and cars wait in front of it

The way of each car, its coils and its paint are compared with the answers. The lanes and the order are also worked
out here from the rule that the twin describes, and every check is shown to fail on something wrong.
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
from e17 import Commands, Mes, body, later, mismatches, moment, number, published, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e35"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8"))
STORE, CARS = PLANT["store"], range(1, 25)
LANES = {x["equipment"]: x["id"] for x in STORE["lanes"]}
RUNS = ("normal", "swapped")

e17.PLANT, e17.CARS, e18.STORE, e18.CARS = PLANT, CARS, STORE, CARS


def twin(jar, here, name, genealogy, places=None):
    """The twin's events, from two runs that must be the same."""
    lanes = [{**x, "capacity": places or x["capacity"]} for x in STORE["lanes"]]
    loads = {**PLANT["recorded"]["loads"], **PLANT["floor"][name]}
    here.mkdir(parents=True, exist_ok=True)
    scenario = {"run": f"e35-{name}", "t0": moment(STORE["bufferAt"]), "taktMs": STORE["taktMs"], "policy": STORE["policy"], "lanes": lanes, "lift": STORE["lift"],
                 "releaseFrom": STORE["releaseFrom"],
                 "entering": [{"carrier": urn("skid", s), "unitId": unit_id(n), "step": step} for (s, n), step in zip(loads.items(), STORE["steps"], strict=True)],
                 "assemblyOrder": [unit_id(n) for n in STORE["assemblyOrder"]]}
    (here / "floor.json").write_text(json.dumps(scenario, indent=2) + "\n", encoding="utf-8", newline="\n")
    outputs = []
    for copy_ in ("buffer", "buffer-again"):
        e17.run("java", "-cp", jar, "-Dloader.main=com.resequencetwin.control.buffer.BufferRunKt",
                "org.springframework.boot.loader.launch.PropertiesLauncher", genealogy, here / "floor.json", here / copy_)
        outputs.append((here / copy_ / "buffer.jsonl").read_bytes())
    if outputs[0] != outputs[1]:
        raise RuntimeError("the twin gave two answers to one question")
    return [json.loads(x)["data"] for x in outputs[0].decode("utf-8").splitlines()]


# ---- the lanes and the order, worked out from the rule of the store

def rule(name, places):
    """{lane: cars in the order they came}, the order in which they left, {car: steps it waited in front of the store}."""
    r = PLANT["recorded"]
    # The twin reads the colour of a body from the record, so of two bodies on each other's skid it has the recorded one.
    colour = {r["loads"][c["carrier"]]: r["paint"][c["batches"][0]] for c in r["coats"]}
    coming = list(zip({**r["loads"], **PLANT["floor"][name]}.values(), STORE["steps"], strict=True))
    due = {n: i for i, n in enumerate(STORE["assemblyOrder"])}
    inside, came, left, waited = {x["id"]: [] for x in STORE["lanes"]}, {x["id"]: [] for x in STORE["lanes"]}, [], {}
    step = 0
    while len(left) < len(CARS):
        while coming and coming[0][1] <= step and any(len(cars) < places for cars in inside.values()):
            n, wanted = coming.pop(0)
            free = [x for x in inside if len(inside[x]) < places]
            alike = [x for x in free if any(colour[m] == colour[n] for m in inside[x])]
            lane = min(alike or free, key=lambda x: len(inside[x]))
            inside[lane].append(n)
            came[lane].append(n)
            if step > wanted:
                waited[n] = step - wanted
        if step >= STORE["releaseFrom"]:
            fronts = {x: cars[0] for x, cars in inside.items() if cars}
            late = [x for x, n in fronts.items() if due[n] <= len(left)]

            def worth(x):
                n = fronts[x]
                return 4 * bool(left and colour[left[-1]] == colour[n]) + 3 * max(0, 1 - (due[n] - len(left)) / 20)

            lane = min(late, key=lambda x: due[fronts[x]]) if late else max(fronts, key=worth)
            left.append(inside[lane].pop(0))
        step += 1
    return {"lanes": came, "departures": left, "waited": {str(n): w for n, w in waited.items()}}


def seen(events):
    """The same, from what the twin published."""
    step = {n: s for (n), s in zip([number(e["epcList"][1]) for e in sorted((e for e in events if "twin:buffer" in e and e["bizStep"] == "arriving"),
                                                                           key=lambda e: e["eventTime"])], STORE["steps"], strict=True)}
    came, left, waited = {x["id"]: [] for x in STORE["lanes"]}, [], {}
    for e in events:
        if "twin:buffer" in e:
            n, at = number(e["epcList"][1]), e["twin:buffer"]
            if e["bizStep"] == "departing":
                left.append(n)
            else:
                came[LANES[e["readPoint"]["id"]]].append(n)
                if at["step"] > step[n]:
                    waited[str(n)] = at["step"] - step[n]
    return {"lanes": came, "departures": left, "waited": waited}


# ---- questions to the record

def inside(all_stays, seconds):
    """{lane: cars that were in it at a moment, the front one first}."""
    at = moment(seconds)
    return {lane: [s[0] for s in sorted(all_stays, key=lambda s: s[2]) if s[1] == place and s[2] <= at and (s[3] is None or at < s[3])] for place, lane in LANES.items()}


def wet(all_stays, wrong=None):
    """The cars that water could have reached while it dripped on one lane."""
    w = PLANT["wet"]
    if wrong == "the-colour-is-the-lane":
        r = PLANT["recorded"]
        colour = {r["loads"][c["carrier"]]: r["paint"][c["batches"][0]] for c in r["coats"]}
        first = next(s[0] for s in sorted(all_stays, key=lambda s: s[2]) if LANES.get(s[1]) == w["lane"])
        return [n for n in CARS if colour[n] == colour[first]]
    if wrong == "who-is-there-now":
        return sorted(inside(all_stays, PLANT["asked"]["emptying"])[w["lane"]])
    if wrong == "who-came-while-it-dripped":
        return sorted(s[0] for s in all_stays if LANES.get(s[1]) == w["lane"] and moment(w["from"]) <= s[2] < moment(w["to"]))
    return sorted(s[0] for s in all_stays if LANES.get(s[1]) == w["lane"] and s[2] < moment(w["to"]) and (s[3] is None or s[3] > moment(w["from"])))


WRONG = ("the-colour-is-the-lane", "who-is-there-now", "who-came-while-it-dripped")


def answers_of(name):
    """The answers of a run in the form that E18 compares the movement with."""
    first = STORE["bufferAt"] + STORE["releaseFrom"] * STORE["taktMs"] // 1000
    right = ANSWERS["store"][name]
    return {"lanes": {place: right["lanes"][lane] for place, lane in LANES.items()}, "departures": right["departures"],
            "leavesLane": [first + i * STORE["taktMs"] // 1000 for i in range(len(CARS))]}


# ---- the run

def line(a, name, read=True):
    here = a.out / (name if read else "unread")
    here.mkdir(parents=True)
    mes = Mes(a.src, here / "data")
    mes.apply(e17.until_paint().write(here / "shop.jsonl"))
    mes.apply(e17.orders().write(here / "orders.jsonl"))
    painted = mes.export(here / "painted") / "genealogy.jsonl"
    events = twin(a.twin, here, name, painted)
    told = e18.on_the_line(events)
    if not read:
        told.found = [c for c in told.found if c["op"] != "read-identity"]
    mes.apply(told.write(here / "line.jsonl"))
    out = mes.export(here / "records")
    return {"mes": mes, "here": here, "painted": painted, "buffer": events, "all": published(out), "events": valid(published(out)),
            "stays": e18.stays(events, published(out, "occupancy.jsonl")), "traces": mes.traces()}


def corrected(run_):
    """Someone looks at the two skids and tells Sindri which body each has carried since it was loaded."""
    last = max(json.loads(x)["receivedAt"] for x in (run_["here"] / "line.jsonl").read_text(encoding="utf-8").splitlines())
    fix, at = Commands("fix"), later(last, 60)
    fix.add(at, "correct-carriers", happenedAt=moment(PLANT["recorded"]["loadAt"]),
            carried=[{"carrier": urn("skid", s), "unit": body(n)} for s, n in PLANT["floor"]["swapped"].items()])
    run_["mes"].apply(fix.write(run_["here"] / "fix.jsonl"))
    now = published(run_["mes"].export(run_["here"] / "corrected"))
    # The readings stay as they were taken. Compared with the corrected loads they agree, so they cast no doubt.
    loads = {(e["parentID"], e["childEPCs"][0]) for e in valid(now) if e["type"] == "AggregationEvent" and e["action"] == "ADD"}
    settled = [e for e in valid(now) if e.get("disposition") != "mismatch_instance" or (e["sindri:identity"]["carrier"], e["sindri:identity"]["unit"]) not in loads]
    traces = run_["mes"].traces()
    return now, settled, traces, {"before": told(last, run_["traces"]), "after": told(at, traces)}


def told(at, traces):
    """What Sindri said of the paint of every body when it was asked."""
    paint = lambda found: [x.rsplit(":", 1)[1] for x in found if ":paint:" in x]
    return {"askedAt": at, "paint": {str(n): {"sure": paint(t["madeOf"]["confirmed"]), "maybe": paint(t["madeOf"]["candidate"])} for n, t in traces.items()}}


def other_answers(right):
    """Every sheet that differs from the right one by two cars of one lane or two neighbours of the order."""
    for lane, cars in right["lanes"].items():
        for i in range(len(cars) - 1):
            other = copy.deepcopy(right)
            other["lanes"][lane][i:i + 2] = cars[i + 1], cars[i]
            yield other
    for i in range(len(CARS) - 1):
        other = copy.deepcopy(right)
        other["departures"][i:i + 2] = right["departures"][i + 1], right["departures"][i]
        yield other


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--twin", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    a = p.parse_args()
    a.src, a.twin, a.out = a.src.resolve(), a.twin.resolve(), a.out.resolve()
    shutil.rmtree(a.out, ignore_errors=True)
    a.out.mkdir(parents=True)
    release = a.src / "sindri/fixtures/line2"
    nodes = {n["equipmentInstanceId"]: n for n in json.loads((release / "payload/hierarchy/0.json").read_text(encoding="utf-8"))["nodes"]}

    def path(name):
        parent = nodes[name]["parentEquipmentInstanceId"]
        return name if parent is None else f"{path(parent)}:{name}"

    equipment = {path(n): (x["equipmentLevel"], path(n).rpartition(":")[0]) for n, x in nodes.items()}
    places = e18.place_faults(STORE, e18.STATIONS, equipment)
    if places:
        raise RuntimeError(f"the store is not the approved one: {places}")

    with ThreadPoolExecutor(3) as pool:
        normal, swapped, unread = pool.map(lambda x: line(a, *x), [("normal", True), ("swapped", True), ("swapped", False)])
    runs = {"normal": normal, "swapped": swapped}
    narrow = twin(a.twin, a.out / "narrow", "normal", normal["painted"], PLANT["narrow"])
    now, settled, corrected_traces, asked = corrected(swapped)

    schema = Draft202012Validator(json.loads((a.src / "resequence-twin-lab/docs/contracts/buffer-1.1.0.schema.json").read_text(encoding="utf-8")))
    traced = {"normal": e17.faults(ANSWERS, "normal", normal["events"], normal["traces"]),
              "swapped": e17.faults(ANSWERS, "swapped", swapped["events"], swapped["traces"]),
              "corrected": e17.faults(ANSWERS, "corrected", settled, corrected_traces)}
    movement = {name: e18.movement_faults(r["stays"], answers_of(name), equipment) for name, r in runs.items()}
    store = {**{name: seen(r["buffer"]) for name, r in runs.items()}, "narrow": seen(narrow)}
    held = {name: {m: inside(r["stays"], at) for m, at in PLANT["asked"].items()} for name, r in runs.items()}
    noticed = {k: e18.movement_faults(x, answers_of("normal"), equipment) for k, x in e18.other_movements(normal["stays"]).items()}
    crowd = e18.stays([e for e in narrow if e["readPoint"]["id"] in LANES], [])
    most = {lane: max(sum(b[2] <= s[2] < b[3] for b in crowd if b[1] == place) for s in crowd if s[1] == place) for place, lane in LANES.items()}
    twice = {k: sorted(m for m in ANSWERS["mismatches"][k] for _ in range(2)) for k in RUNS}  # read on the way in and on the way out
    seen_wrong = {"normal": mismatches(normal["events"]), "swapped": mismatches(swapped["events"]), "unread": mismatches(unread["events"])}
    moved = list(PLANT["floor"]["swapped"].values())
    believed, real = e17.paint_of(unread["events"]), e17.expected_paint(ANSWERS, "corrected")
    sheets = list(other_answers(ANSWERS["store"]["normal"]))

    cases = {
        "every-car-is-traced-to-its-coils-and-paint": not traced["normal"],
        "movement-is-possible-and-in-order": not any(movement.values()),
        "the-store-did-what-the-answers-say": store == ANSWERS["store"],
        "the-rule-gives-the-same": all(rule("swapped" if n == "swapped" else "normal", PLANT["narrow"] if n == "narrow" else STORE["lanes"][0]["capacity"]) == x
                                       for n, x in ANSWERS["store"].items()),
        "the-lanes-held-the-cars-of-the-answers": held == ANSWERS["held"],
        "one-lane-was-full-and-its-colour-went-on-elsewhere": len(held["normal"]["full"]["L1"]) == STORE["lanes"][0]["capacity"] and len(ANSWERS["wet"]) == 10,
        "the-cars-under-the-wet-lane": {name: wet(r["stays"]) for name, r in runs.items()} == dict.fromkeys(RUNS, ANSWERS["wet"]),
        "no-mismatch-when-normal": seen_wrong["normal"] == twice["normal"] == [],
        "the-swap-in-the-full-lane-is-found": seen_wrong["swapped"] == twice["swapped"] != [],
        "the-swap-lowers-only-its-two-cars": not traced["swapped"],
        "the-correction-gives-the-real-paint": not traced["corrected"],
        "the-correction-keeps-what-was-recorded": {e["eventID"] for e in swapped["all"]} <= {e["eventID"] for e in now},
        "a-full-store-lets-cars-wait-and-loses-none": set(most.values()) == {PLANT["narrow"]} and len(store["narrow"]["waited"]) == 4
            and sorted(store["narrow"]["departures"]) == list(CARS),
        "every-event-fits-its-schema": all(schema.is_valid(e) for r in (normal["buffer"], swapped["buffer"], narrow) for e in r),
        "control-unread-swap-is-missed": seen_wrong["unread"] == [] and all(believed[n]["sure"] and believed[n]["sure"] != real[n]["sure"] for n in moved),
        "control-other-movements-are-noticed": all(noticed.values()) and len(noticed) == 8,
        "control-each-wrong-way-gives-other-cars": all(wet(normal["stays"], w) != ANSWERS["wet"] for w in WRONG),
        "control-changed-answer-fails": len(sheets) == 43 and store["normal"] not in sheets,
    }
    recording = a.out / "recording"
    recording.mkdir()
    for name, r in runs.items():
        shutil.copyfile(r["here"] / "floor.json", recording / f"{name}-floor.json")
        shutil.copyfile(r["here"] / "buffer/buffer.jsonl", recording / f"{name}-buffer.jsonl")
        for kind in ("occupancy", "genealogy"):
            shutil.copyfile(r["here"] / f"records/{kind}.jsonl", recording / f"{name}-{kind}.jsonl")
    shutil.copyfile(swapped["here"] / "corrected/genealogy.jsonl", recording / "corrected-genealogy.jsonl")
    # The questions and what was answered, for a reader of the recording. The cars are the ones that the gate checked above.
    said = {"wet": {"lane": PLANT["wet"]["lane"], "from": moment(PLANT["wet"]["from"]), "to": moment(PLANT["wet"]["to"]), "cars": wet(swapped["stays"])}, "swapped": asked}
    (recording / "answers.json").write_text(json.dumps(said, indent=2) + "\n", encoding="utf-8", newline="\n")
    files = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(recording.iterdir())}
    (recording / "recording.json").write_text(json.dumps({"id": "E35", "files": files}, indent=2) + "\n", encoding="utf-8", newline="\n")
    report = {"id": "E35", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "traced": traced, "movement": movement, "store": store, "held": held,
              "wet": {"answer": wet(normal["stays"]), **{w: wet(normal["stays"], w) for w in WRONG}}, "mismatches": seen_wrong, "mostInANarrowLane": most, "noticedMovements": noticed}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
