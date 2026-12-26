"""E17: eight cars go from coil to assembly without a screen, and each can be traced back to its coils.

    python scripts/lib/e17.py --src work/src --twin <control jar> --out work/e17/runs

scenarios/e17/plant.json says what the MES (Sindri) was told and what is really on each skid. The floor part goes to
the twin only. The twin's crossings of the paint buffer come back as identity readings, and its departures decide
which car reaches the assembly line next. scenarios/e17/answers.json holds the answers, written by hand.

  normal     every skid carries the body the MES recorded
  swapped    two bodies are on each other's skid from the start; the record is then corrected
  unread     swapped, but nobody hands the readings over (negative control)

Two traces are compared with the answers: Sindri's own, and one worked out here from the published events alone.
"""

import argparse
import copy
import datetime
import json
import pathlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e17"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8"))
START = datetime.datetime.fromisoformat(PLANT["start"].replace("Z", "+00:00"))
CARS = range(1, 9)


def stamp(at):
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


def moment(seconds):
    return stamp(START + datetime.timedelta(seconds=seconds))


def later(time, seconds):
    return stamp(datetime.datetime.fromisoformat(time.replace("Z", "+00:00")) + datetime.timedelta(seconds=seconds))


def unit_id(n):
    return f"UNIT{n:013d}"


def body(n):
    return "urn:sindri:unit:" + unit_id(n)


def urn(kind, name):
    return f"urn:sindri:{kind}:{name}"


def number(name):
    return int(name[-13:])


def short(name):
    return name.rsplit(":", 1)[1]


# ---- what the MES is told

class Commands:
    def __init__(self, prefix):
        self.prefix, self.found = prefix, []

    def add(self, time, op, **fields):
        self.found.append({"commandId": f"{self.prefix}-{len(self.found) + 1:03d}", "receivedAt": time, "op": op, **fields})

    def did(self, time, op, **fields):
        self.add(time, op, happenedAt=time, **fields)

    def write(self, path):
        path.write_text("".join(json.dumps(c) + "\n" for c in sorted(self.found, key=lambda c: c["receivedAt"])), encoding="utf-8", newline="\n")
        return path


def operations(model):
    return [{"equipment": f"{PLANT['station']}1:{tool}", "joiningProcessId": process} for tool, process in PLANT["recorded"]["products"][model].items()]


def until_paint():
    r, c = PLANT["recorded"], Commands("shop")
    for model in r["products"]:
        c.add(moment(0), "define-product", model=model, operations=operations(model))
    c.did(moment(0), "receive-coils", epcList=[urn("coil", x) for x in r["coils"]])
    for batch, colour in r["paint"].items():
        c.did(moment(0), "receive-paint", batch=urn("paint", batch), colour=colour)
    for p in r["press"]:
        c.did(moment(p["at"]), "transform", inputEPCList=[urn("coil", x) for x in p["coils"]], inputQuantityList=[],
              outputEPCList=[urn("panel", x) for x in p.get("panels", [])],
              outputQuantityList=[{"epcClass": urn("lot", p["lot"]), "quantity": p["quantity"]}] if "lot" in p else [])
    for w in r["weld"]:
        c.did(moment(w["at"]), "transform", inputEPCList=[urn("panel", x) for x in w["panels"]],
              inputQuantityList=[{"epcClass": urn("lot", w["lot"]), "quantity": 1}] if "lot" in w else [],
              outputEPCList=[body(w["unit"])], outputQuantityList=[], model=w["model"])
    for skid, n in r["loads"].items():
        c.did(moment(r["loadAt"]), "load-carrier", carrier=urn("skid", skid), unit=body(n))
    for p in r["coats"]:
        reason = {"repaintReason": p["repaintReason"]} if "repaintReason" in p else {}
        c.did(moment(p["at"]), "paint", carrier=urn("skid", p["carrier"]), batches=[urn("paint", b) for b in p["batches"]], **reason)
    return c


def orders():
    r, c = PLANT["recorded"], Commands("order")
    for w in r["weld"]:
        c.add(moment(r["ordersAt"]), "create-order", orderId=f"WO-{w['unit']:03d}", unitId=unit_id(w["unit"]), model=w["model"],
              operations=operations(w["model"]))
        c.add(moment(r["ordersAt"] + 1), "release-order", orderId=f"WO-{w['unit']:03d}")
    return c


def wrong_orders():
    """Orders the MES must refuse: a sedan with the wagon's joining program, and a car whose model is wrong or left out."""
    at, order = moment(PLANT["recorded"]["ordersAt"] - 1), {"unitId": unit_id(1), "orderId": "WO-900"}
    return {"wrong-program": {**order, "model": "sedan", "operations": operations("wagon")},
            "wrong-model": {**order, "model": "wagon", "operations": operations("wagon")},
            "no-model": {**order, "operations": operations("wagon")}}, at


def after_buffer(crossings, read):
    c, a = Commands("line"), PLANT["assembly"]
    for x in crossings:
        if read:
            c.did(x["time"], "read-identity", carrier=x["carrier"], unit=x["unit"], readingRef=x["id"])
        if x["out"]:
            c.did(later(x["time"], a["unloadAfter"]), "unload-carrier", carrier=x["carrier"])
            for station, (enter, leave) in enumerate(a["stations"], 1):
                for op, seconds in (("arrive", enter), ("depart", leave)):
                    at = later(x["time"], seconds)
                    c.add(at, op, unitId=unit_id(number(x["unit"])), station=f"{PLANT['station']}{station}", scannedAt=at)
    return c


# ---- the two products

def run(*argv, cwd=None, expect=0):
    done = subprocess.run([str(a) for a in argv], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode != expect:
        raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}, not {expect}\n{done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done


class Mes:
    def __init__(self, src, data):
        release = src / "sindri/fixtures/line2"
        self.data = data
        self.base = [sys.executable, "-m", "sindri", "--data", data, "--release", release, "--approval", release / "approval.dsse.json",
                     "--trusted-keys", release / "trusted-keys.jsonl"]

    def apply(self, path, expect=0):
        return run(*self.base, "apply", path, expect=expect)

    def export(self, out):
        run(*self.base, "export", "--out", out)
        return out

    def traces(self):
        return {n: json.loads(run(*self.base, "trace", body(n)).stdout) for n in CARS}  # one at a time: the journal has one reader


def twin(jar, here, name, genealogy):
    f, loads = PLANT["floor"], {**PLANT["recorded"]["loads"], **PLANT["floor"][name]}
    scenario = {"run": f"e17-{name}", "t0": moment(f["bufferAt"]), "taktMs": f["taktMs"], "policy": f["policy"], "lanes": f["lanes"],
                "entering": [{"carrier": urn("skid", s), "unitId": unit_id(n)} for s, n in loads.items()],
                "assemblyOrder": [unit_id(n) for n in f["assemblyOrder"]]}
    (here / "floor.json").write_text(json.dumps(scenario), encoding="utf-8")
    outputs = []
    for copy_ in ("buffer", "buffer-again"):
        run("java", "-cp", jar, "-Dloader.main=com.resequencetwin.control.buffer.BufferRunKt",
            "org.springframework.boot.loader.launch.PropertiesLauncher", genealogy, here / "floor.json", here / copy_)
        outputs.append((here / copy_ / "buffer.jsonl").read_bytes())
    if outputs[0] != outputs[1]:
        raise RuntimeError("the twin gave two answers to one question")
    found = []
    for e in (json.loads(x)["data"] for x in outputs[0].decode("utf-8").splitlines()):
        skid, unit = e["epcList"]
        found.append({"id": e["eventID"], "time": e["eventTime"], "out": e["bizStep"] == "departing", "carrier": skid, "unit": unit,
                      "lane": e["twin:buffer"]["lane"]})
    return found


# ---- the trace worked out here, from the published events alone

def published(folder, name="genealogy.jsonl"):
    return [json.loads(x)["data"] for x in (folder / name).read_text(encoding="utf-8").splitlines()]


def valid(events):
    wrong = {e["eventID"] for e in events if "errorDeclaration" in e}
    return [e for e in events if e["eventID"] not in wrong]


def coils_of(events, n):
    """{'sure', 'maybe', 'broken'} for one car, walking back from the body to the coils."""
    made, received = {}, set()
    for e in events:
        if e["type"] == "TransformationEvent":
            ins = [(m, True) for m in e.get("inputEPCList", [])] + [(q["epcClass"], False) for q in e.get("inputQuantityList", [])]
            outs = [(m, True) for m in e.get("outputEPCList", [])] + [(q["epcClass"], False) for q in e.get("outputQuantityList", [])]
            only = len(ins) == 1 or len(outs) == 1
            for m, single in outs:
                made[m] = [(i, only and single and one) for i, one in ins]
        elif e.get("bizStep") == "receiving":
            received |= set(e.get("epcList", []))
    sure, maybe, broken = set(), set(), []

    def back(m, certain):
        if m in received:
            (sure if certain else maybe).add(short(m))
        elif m not in made:
            broken.append(m)
        else:
            for i, one in made[m]:
                back(i, certain and one)

    back(body(n), True)
    return {"sure": sorted(sure), "maybe": sorted(maybe - sure), "broken": broken}


def paint_of(events):
    """The paint of every car. A coat on a skid that a reading contradicts may be on either of the two bodies."""
    doubt = {}
    for e in events:
        if e.get("disposition") == "mismatch_instance":
            seen = e["sindri:identity"]
            doubt.setdefault(seen["carrier"], set()).update({seen["unit"], seen["recordedUnit"]})
    found = {n: (set(), set()) for n in CARS}
    for e in events:
        if "sindri:paint" in e:
            coat = e["sindri:paint"]
            others = doubt.get(coat["carrier"], set())
            for unit in {e["epcList"][0], *others}:
                found[number(unit)][0 if not others and len(coat["batches"]) == 1 else 1].update(map(short, coat["batches"]))
    return {n: {"sure": sorted(s), "maybe": sorted(m - s)} for n, (s, m) in found.items()}


def mismatches(events):
    return sorted([short(e["sindri:identity"]["carrier"]), number(e["sindri:identity"]["recordedUnit"]), number(e["sindri:identity"]["unit"])]
                  for e in events if e.get("disposition") == "mismatch_instance")


# ---- the judgement

def expected_paint(answers, name):
    return {n: answers["paint"]["normal"][str(n)] | answers["paint"].get(name, {}).get(str(n), {}) for n in CARS}


def same(a, b):
    return all(sorted(a[k]) == sorted(b[k]) for k in ("sure", "maybe"))


def faults(answers, name, events, traces):
    """Everything that differs from the answers, as text."""
    found = []
    paint = paint_of(events)
    models = {number(e["outputEPCList"][0]): e["ilmd"]["sindri:model"] for e in events if "ilmd" in e}
    for n in CARS:
        coils, trace = coils_of(events, n), traces[n]["madeOf"]
        told = {kind: {"sure": [short(m) for m in trace["confirmed"] if f":{kind}:" in m], "maybe": [short(m) for m in trace["candidate"] if f":{kind}:" in m]}
                for kind in ("coil", "paint")}
        for what, given, right in (("coils", coils, answers["coils"][str(n)]), ("coils in Sindri's trace", told["coil"], answers["coils"][str(n)]),
                                   ("paint", paint[n], expected_paint(answers, name)[n]), ("paint in Sindri's trace", told["paint"], expected_paint(answers, name)[n])):
            if not same(given, right):
                found.append(f"car {n}: {what} {given}, not {right}")
        found += [f"car {n}: nothing is known about {m}" for m in coils["broken"]]
        if models.get(n) != answers["models"][str(n)]:
            found.append(f"car {n}: model {models.get(n)}")
    return found


def buffer_faults(answers, name, crossings, events, visits):
    """The buffer holds its rules, and the assembly line saw the cars in the order they left it."""
    into, out = [x for x in crossings if not x["out"]], [x for x in crossings if x["out"]]
    left = [number(x["unit"]) for x in out]
    found = []
    if sorted(left) != list(CARS) or sorted(number(x["unit"]) for x in into) != list(CARS):
        found.append("a car did not cross the buffer once each way")
    for lane in {x["lane"] for x in crossings}:
        if [x["unit"] for x in into if x["lane"] == lane] != [x["unit"] for x in out if x["lane"] == lane]:
            found.append(f"lane {lane} is not first in, first out")
    if left != answers["departures"][name]:
        found.append(f"departures {left}")
    if left == [number(x["unit"]) for x in into]:
        found.append("the buffer changed nothing")
    for station in (1, 2, 3):
        seen = [number(v["unitId"]) for v in visits if v["readPoint"] == f"{PLANT['station']}{station}" and v["bizStep"].endswith(":arriving")]
        if seen != left:
            found.append(f"station {station} saw {seen}")
    painted = {n: max(e["eventTime"] for e in events if "sindri:paint" in e and number(e["epcList"][0]) == n) for n in CARS}
    found += [f"car {number(x['unit'])} entered before its paint" for x in into if x["time"] < painted[number(x["unit"])]]
    return found


def changed_answers(answers):
    """Every answer sheet that differs from the right one by one coil or batch of one car."""
    for part, sheet, names in [("coils", answers["coils"], PLANT["recorded"]["coils"]), ("paint", answers["paint"]["normal"], list(PLANT["recorded"]["paint"]))]:
        for n in sheet:
            for kind in ("sure", "maybe"):
                for name in names:
                    other = copy.deepcopy(answers)
                    cell = (other["coils"] if part == "coils" else other["paint"]["normal"])[n][kind]
                    cell.remove(name) if name in cell else cell.append(name)
                    yield f"{part} {n} {kind} {name}", other


def line(a, name, read=True):
    here = a.out / (name if read else "unread")
    here.mkdir(parents=True)
    mes = Mes(a.src, here / "data")
    mes.apply(until_paint().write(here / "shop.jsonl"))
    refused = {}
    if name == "normal":
        wrong, at = wrong_orders()
        for kind, order in wrong.items():
            before = (here / "data/journal.jsonl").read_bytes()
            path = here / f"{kind}.jsonl"
            path.write_text(json.dumps({"commandId": kind, "receivedAt": at, "op": "create-order", **order}) + "\n", encoding="utf-8")
            told = mes.apply(path, expect=1).stderr.strip()
            refused[kind] = told if (here / "data/journal.jsonl").read_bytes() == before else "something was recorded"
    mes.apply(orders().write(here / "orders.jsonl"))
    crossings = twin(a.twin, here, name, mes.export(here / "painted") / "genealogy.jsonl")
    mes.apply(after_buffer(crossings, read).write(here / "line.jsonl"))
    out = mes.export(here / "records")
    return {"mes": mes, "here": here, "crossings": crossings, "events": valid(published(out)), "all": published(out), "visits": published(out, "occupancy.jsonl"),
            "traces": mes.traces(), "refused": refused}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--twin", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    a = p.parse_args()
    a.src, a.twin, a.out = a.src.resolve(), a.twin.resolve(), a.out.resolve()
    shutil.rmtree(a.out, ignore_errors=True)
    with ThreadPoolExecutor(3) as pool:
        normal, swapped, unread = pool.map(lambda x: line(a, *x), [("normal", True), ("swapped", True), ("swapped", False)])

    found = {"normal": faults(ANSWERS, "normal", normal["events"], normal["traces"]),
             "swapped": faults(ANSWERS, "swapped", swapped["events"], swapped["traces"]),
             "buffer": [f for name, r in (("normal", normal), ("swapped", swapped))
                        for f in buffer_faults(ANSWERS, name, r["crossings"], r["events"], r["visits"])]}
    seen = {"normal": mismatches(normal["events"]), "swapped": mismatches(swapped["events"]), "unread": mismatches(unread["events"])}

    # Someone looks at the two skids and tells the MES which body each has carried since it was loaded.
    end, moved = max(c["receivedAt"] for c in map(json.loads, (swapped["here"] / "line.jsonl").read_text(encoding="utf-8").splitlines())), PLANT["floor"]["swapped"]
    fix = Commands("fix")
    fix.add(later(end, 60), "correct-carriers", happenedAt=moment(PLANT["recorded"]["loadAt"]),
            carried=[{"carrier": urn("skid", s), "unit": body(n)} for s, n in moved.items()])
    swapped["mes"].apply(fix.write(swapped["here"] / "fix.jsonl"))
    kept = swapped["all"]
    now = published(swapped["mes"].export(swapped["here"] / "corrected"))
    corrected_traces = swapped["mes"].traces()
    # The readings stay as they were taken. Compared with the corrected loads they agree, so they cast no doubt.
    loads = {(e["parentID"], e["childEPCs"][0]) for e in valid(now) if e["type"] == "AggregationEvent" and e["action"] == "ADD"}
    settled = [e for e in valid(now) if e.get("disposition") != "mismatch_instance"
               or (e["sindri:identity"]["carrier"], e["sindri:identity"]["unit"]) not in loads]
    found["corrected"] = faults(ANSWERS, "corrected", settled, corrected_traces)

    broken = {}
    for p_ in PLANT["recorded"]["press"]:
        less = [e for e in normal["events"] if not (e["type"] == "TransformationEvent" and e["eventTime"] == moment(p_["at"]))]
        broken[str(p_["at"])] = [n for n in CARS if coils_of(less, n)["broken"]] if len(less) == len(normal["events"]) - 1 else None
    sheets = list(changed_answers(ANSWERS))
    unnoticed = [what for what, sheet in sheets if not faults(sheet, "normal", normal["events"], normal["traces"])]
    real = expected_paint(ANSWERS, "corrected")
    believed = {n: paint_of(unread["events"])[n] for n in (3, 4)}

    twice = [[m for m in ANSWERS["mismatches"][k] for _ in range(2)] for k in ("normal", "swapped")]  # read on the way in and on the way out
    cases = {
        "traced-to-coils": not found["normal"],
        "buffer-and-assembly-order": not found["buffer"],
        "no-mismatch-when-normal": seen["normal"] == sorted(twice[0]) == [],
        "swap-is-found": seen["swapped"] == sorted(twice[1]) != [],
        "swap-lowers-only-its-cars": not found["swapped"],
        "correction-gives-the-real-paint": not found["corrected"],
        "correction-keeps-what-was-recorded": {e["eventID"] for e in kept} <= {e["eventID"] for e in now},
        "wrong-orders-are-refused": all(why in normal["refused"][kind] for kind, why in ANSWERS["refused"].items()) and len(normal["refused"]) == 3,
        "control-unread-swap-is-missed": seen["unread"] == [] and all(b["sure"] and b["sure"] != real[n]["sure"] for n, b in believed.items()),
        "control-lost-press-breaks-its-cars": broken == ANSWERS["broken"],
        "control-changed-answer-fails": len(sheets) == 112 and not unnoticed,
    }
    report = {"id": "E17", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "faults": found, "mismatches": seen, "broken": broken,
              "departures": {k: [number(x["unit"]) for x in r["crossings"] if x["out"]] for k, r in (("normal", normal), ("swapped", swapped))},
              "refused": normal["refused"], "changedAnswers": len(sheets), "unnoticed": unnoticed}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
