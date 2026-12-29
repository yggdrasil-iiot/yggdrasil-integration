"""E19: a quality incident in each shop before assembly, and the cars it concerns.

    python scripts/lib/e19.py --src work/src --forseti <forseti.jar> --gates <bifrost-gates.jar> --python <interpreter with the oracle> --out work/e19/runs

One release is approved here from Tyr's bundle: twelve pieces of equipment for the press, body and paint shops. Sindri and
Forseti both read that release. scenarios/e19/plant.json says what the MES was told and what only the plant knows;
scenarios/e19/answers.json holds the answers, written by hand.

  press, booth   Sindri's hold list follows the work done in the station during the suspect time to the cars
  weld robot     Sindri records which body was in the cell, the robots' own signals say who welded, and Forseti joins them

Every answer is worked out a second time here, from the published files alone. For the robots Forseti's oracle is a third.
The second working-out is then made wrong in the ways that are easy to get wrong, and each of them must give another answer.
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
from e17 import Commands, body, later, moment, number, published, run, unit_id, urn, valid

SCENARIO = pathlib.Path(__file__).resolve().parents[2] / "scenarios/e19"
PLANT = json.loads((SCENARIO / "plant.json").read_text(encoding="utf-8"))
ANSWERS = json.loads((SCENARIO / "answers.json").read_text(encoding="utf-8"))
AT, CARS = PLANT["stations"], range(1, 9)
STREAM, RELEASE, VERSION = "line2", "plant-shops", "1.0.0"
ROBOTS = [f"{AT['weld']}:weld-robot{n}" for n in (1, 2, 3, 4)]
LINE, CELL, UNIT = "PRODUCTIONLINE_5", "WORKCELL_6", "WORKUNIT_11"  # ISA-95 levels in the hierarchy's vocabulary
SITE = "synthetic-site"
WITHOUT_ROBOTS = ("press", "press-long", "booth", "first-coat")
SHOPS = {f"{SITE}:press-line": LINE, AT["press"]: CELL, f"{AT['press']}:press1": UNIT, f"{SITE}:body-line": LINE, AT["weld"]: CELL,
         **dict.fromkeys(ROBOTS, UNIT), f"{SITE}:paint-line": LINE, AT["booth"]: CELL, AT["oven"]: CELL}
LOCATED = "urn:sindri:schema:genealogy:1.2.0"


# ---- the release

def approve(a, bundles=(("shops-bundle", VERSION),)):
    """Tyr's bundles, each approved and published by two people whose private keys live for this function only."""
    registry, keys = a.out / "registry", a.out / "keys"
    (registry / "identity").mkdir(parents=True)
    keys.mkdir()
    lines = [run("java", "-cp", a.gates, "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", keys).stdout.splitlines()[0]
             for who in ("proposer", "approver")]
    (registry / "identity/authorized-keys.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    rules = [{"id": who, "principal": who, "action": action, "target": "mapping-publication", "kind": "mapping-release", "ref": STREAM}
             for who, action in (("proposer", "publish"), ("approver", "approve"))]
    (registry / "identity/activation-policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": rules}), encoding="utf-8")
    signers = ("--by", "proposer", "--by-key", keys / "proposer.key", "--approved-by", "approver", "--approved-by-key", keys / "approver.key")
    try:
        for n, (name, version) in enumerate(bundles, 1):
            bundle = a.src / "tyr/fixtures/scene-binding" / name
            if n > 1:
                bundle = on_the_head(registry, bundle, a.out / f"bundle-{version}", version)
            run("java", "-jar", a.gates, "mapping", "approve", registry, bundle, f"approval-{n}", *signers)
            run("java", "-jar", a.gates, "mapping", "publish", registry, bundle, RELEASE, version, "--approval", f"approval-{n}", *signers)
    finally:
        shutil.rmtree(keys)
    return registry


def on_the_head(registry, bundle, out, version):
    """The bundle, said to follow the release that is now the head. The rest of it stays as Tyr exported it."""
    shutil.copytree(bundle, out)
    proposal, submission = (json.loads((bundle / f"{name}.json").read_bytes()) for name in ("proposal", "submission"))
    proposal["baseRelease"] = submission["baseRelease"] = json.loads((registry / f"mappings/heads/{STREAM}.json").read_bytes())
    text = (json.dumps(proposal, indent=2, ensure_ascii=False) + "\n").encode()
    (out / "proposal.json").write_bytes(text)
    submission.update(version=version, proposalSha256=hashlib.sha256(text).hexdigest())
    (out / "submission.json").write_text(json.dumps(submission, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return out


def equipment(registry, version=VERSION):
    nodes = {n["equipmentInstanceId"]: n for n in json.loads((registry / f"mappings/releases/{RELEASE}/{version}/payload/hierarchy/0.json").read_bytes())["nodes"]}

    def path(name):
        parent = nodes[name]["parentEquipmentInstanceId"]
        return name if parent is None else f"{path(parent)}:{name}"

    return {path(n): node["equipmentLevel"] for n, node in nodes.items()}


# ---- what the MES is told

def shop_work(unplaced=()):
    """The commands up to paint. ``unplaced`` holds the start times of press work whose place is left out."""
    r, c = PLANT["recorded"], Commands("shop")

    def place(station, work):
        return {} if work["from"] in unplaced else {"station": AT[station], "startedAt": moment(work["from"])}

    c.did(moment(0), "receive-coils", epcList=[urn("coil", x) for x in r["coils"]])
    for batch, colour in r["paint"].items():
        c.did(moment(0), "receive-paint", batch=urn("paint", batch), colour=colour)
    for p in r["press"]:
        c.did(moment(p["to"]), "transform", inputEPCList=[urn("coil", x) for x in p["coils"]], inputQuantityList=[],
              outputEPCList=[urn("panel", x) for x in p.get("panels", [])],
              outputQuantityList=[{"epcClass": urn("lot", p["lot"]), "quantity": p["quantity"]}] if "lot" in p else [], **place("press", p))
    for w in r["weld"]:
        c.did(moment(w["to"]), "transform", inputEPCList=[urn("panel", x) for x in w["panels"]],
              inputQuantityList=[{"epcClass": urn("lot", w["lot"]), "quantity": 1}] if "lot" in w else [],
              outputEPCList=[body(w["unit"])], outputQuantityList=[], model=w["model"], **place("weld", w))
    for skid, n in r["loads"].items():
        c.did(moment(r["loadAt"]), "load-carrier", carrier=urn("skid", skid), unit=body(n))
    for p in r["coats"]:
        reason = {"repaintReason": p["repaintReason"]} if "repaintReason" in p else {}
        c.did(moment(p["to"]), "paint", carrier=urn("skid", p["carrier"]), batches=[urn("paint", b) for b in p["batches"]], **reason, **place("booth", p))
    return c


def readings(moved):
    c = Commands("read")
    for i, (skid, n) in enumerate({**PLANT["recorded"]["loads"], **moved}.items()):
        c.did(moment(PLANT["recorded"]["readAt"] + i), "read-identity", carrier=urn("skid", skid), unit=body(n), readingRef=f"reader-{skid}")
    return c


def reports():
    c = Commands("quality")
    for i, (name, incident) in enumerate(PLANT["incidents"].items()):
        start, end = incident["suspect"]
        c.add(moment(3600 + i), "report-incident", incidentId=name, source="line-inspection", equipment=incident["equipment"], kind="tool-check-failed",
              detectedAt=moment(end), suspectFrom=moment(start), suspectTo=moment(end), evidenceRef=f"urn:example:inspection:{name}")
    return c


class Mes(e17.Mes):
    """Sindri on the release approved above."""

    def __init__(self, registry, data):
        release = registry / f"mappings/releases/{RELEASE}/{VERSION}"
        self.data = data
        self.base = [sys.executable, "-m", "sindri", "--data", data, "--release", release, "--approval", registry / "mappings/attestations/approval-1.dsse.json",
                     "--trusted-keys", registry / "identity/authorized-keys.jsonl"]

    def hold(self, incident, expect=0):
        done = run(*self.base, "hold", incident, expect=expect)
        return json.loads(done.stdout) if expect == 0 else done.stderr.strip()

    def places(self, incidents=WITHOUT_ROBOTS):
        found = {}
        for i in incidents:
            told = self.hold(i)
            found[i] = {"sure": [int(u[-13:]) for u in told["confirmed"]], "maybe": [int(u[-13:]) for u in told["candidate"]]}
            if sorted(told["units"]) != sorted(told["confirmed"] + told["candidate"]):
                raise RuntimeError(f"{i}: the hold list and its two parts differ")
        return found


def told(registry, here, moved=(), unplaced=(), quality=True):
    here.mkdir(parents=True)
    mes = Mes(registry, here / "data")
    for name, c in (("shop", shop_work(unplaced)), ("read", readings(dict(moved))), *([("quality", reports())] if quality else [])):
        mes.apply(c.write(here / f"{name}.jsonl"))
    return mes, mes.export(here / "records")


# ---- the weld cell, judged by Forseti

def physical(robots):
    """What the cell did, in the form Forseti turns into signals: every visit and the robots that welded during it."""
    return {
        "scenarioVersion": 1, "name": "weld-cell-physical", "mode": "occupancy-join", "T0": millis(moment(0)), "seed": 20261109, "scanMs": 1000,
        "rule": {"stream": STREAM, "releaseId": RELEASE, "version": VERSION, "attributionRuleId": "weld-attribution", "attributionRuleVersion": "1.0.0"},
        "edge": "edge-body", "telemetryFrom": 0, "telemetryTo": 3700000, "batchMs": 60000, "tailMs": 751000, "injections": [],
        "devices": {AT["weld"]: {"model": "station-model", "members": {"Running": "Boolean"}},
                    **{r: {"model": "robot-model", "members": {"Running": "Boolean"}} for r in ROBOTS}},
        "visits": [{"unit": unit_id(w["unit"]), "station": AT["weld"], "enter": w["from"] * 1000, "leave": w["to"] * 1000,
                    "tools": [f"weld-robot{n}" for n in robots[str(w["unit"])]]} for w in PLANT["recorded"]["weld"]],
        "toolActivity": {"startAfterEnter": 5000, "endBeforeLeave": 1000, "torque": {"min": 0, "max": 0}}}


def millis(stamp):
    return round(e17.datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000)


def of_the_cell(records, out):
    """The records of the weld cell. The rule Forseti applies is about that one station."""
    out.mkdir(parents=True)
    for name, field in (("occupancy", "readPoint"), ("incidents", "stationRef")):
        lines = (records / f"{name}.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
        (out / f"{name}.jsonl").write_text("".join(x for x in lines if json.loads(x)["data"][field] == AT["weld"]), encoding="utf-8", newline="\n")
    return out


def judged(a, registry, here, records, robots):
    here.mkdir(parents=True, exist_ok=True)
    (here / "physical.json").write_text(json.dumps(physical(robots), indent=1), encoding="utf-8", newline="\n")
    run("java", "-jar", a.forseti, "recordings", "assemble", "--physical", here / "physical.json", "--records", of_the_cell(records, here / "cell"),
        "--registry", registry, "--out", here / "recording")
    report = json.loads(run("java", "-jar", a.forseti, "recordings", "compare", here / "recording", "--registry", registry,
                            "--trusted-keys", registry / "identity/authorized-keys.jsonl", "--python", a.python, "--out", here / "judged").stdout)
    return report


def by_forseti(here):
    """The cars whose newest judgement says the robot worked on them, and the cars that were judged, for each incident."""
    newest = {}
    for f in sorted((here / "judged/core/journals/forseti.affected").glob("*.jsonl")):
        for r in map(json.loads, f.read_text(encoding="utf-8").splitlines()):
            if "body" in r["value"]:
                key, revision = (r["key"]["incidentId"], number(r["key"]["unitId"])), int(r["value"]["envelope"]["revision"])
                if revision >= newest.get(key, (0,))[0]:
                    newest[key] = revision, r["value"]["body"]["status"], r["value"]["body"]["reason"]
    states = {"affected-candidate": "equipment-activity", "not-affected-within-scope": "no-equipment-activity"}
    odd = [f"{k}: {v}" for k, v in newest.items() if states.get(v[1]) != v[2]]
    incidents = sorted({i for i, _ in newest})
    return ({i: sorted(n for (j, n), v in newest.items() if j == i and v[1] == "affected-candidate") for i in incidents},
            {i: sorted(n for j, n in newest if j == i) for i in incidents}, odd)


# ---- the same answers worked out here, from the published files alone

# Ways to get it wrong. Each of them must give an answer that differs from the right one somewhere.
WRONG = ("place-ignored", "end-included", "partly-is-sure", "follows-the-coil-or-batch", "material-doubt-kept", "last-coat-only", "readings-ignored",
         "declared-errors-used")


def interval(records, incident):
    last = [d for d in published(records, "incidents.jsonl") if d["incidentId"] == incident][-1]
    return last["stationRef"], last["equipmentRef"], last["suspectFrom"], last["suspectTo"]


def worked_out(records, incident, wrong=None):
    """{'sure', 'maybe'} for an incident of the press or the booth."""
    everything = published(records)
    events = everything if wrong == "declared-errors-used" else valid(everything)
    station, _, start, end = interval(records, incident)
    paint = station == AT["booth"]
    works = [e for e in events if (("sindri:paint" in e) if paint else e["type"] == "TransformationEvent") and "errorDeclaration" not in e]

    def grade(e):
        there = e.get("readPoint", {}).get("id")
        if there not in (None, f"urn:sindri:loc:{station}") and wrong != "place-ignored":
            return None
        began, ended = millis(e.get("sindri:startTime", e["eventTime"])), millis(e["eventTime"])
        if not (began < end and (ended > start or began == ended == start or wrong == "end-included" and ended == start)):
            return None
        return there is not None and (start <= began and ended <= end or wrong == "partly-is-sure")

    suspect = [(e, g) for e in works if (g := grade(e)) is not None]
    if wrong == "follows-the-coil-or-batch":
        def used(e):
            return set(e["sindri:paint"]["batches"] if paint else [m for m in e.get("inputEPCList", []) if ":coil:" in m])
        bad = set().union(*(used(e) for e, _ in suspect))
        suspect = [(e, True) for e in works if used(e) & bad]
    cars = {}

    def hit(car, sure):
        cars[car] = cars.get(car, False) or sure

    if paint:
        for e, sure in suspect:
            car, skid = number(e["epcList"][0]), e["sindri:paint"]["carrier"]
            if wrong == "last-coat-only" and any(o["epcList"] == e["epcList"] and o["eventTime"] > e["eventTime"] for o in works):
                continue
            if wrong == "material-doubt-kept" and len(e["sindri:paint"]["batches"]) > 1:
                sure = False
            read = {number(r["sindri:identity"]["unit"]) for r in events if r.get("sindri:identity", {}).get("carrier") == skid and r["eventTime"] >= e["eventTime"]}
            seen = {car} if wrong == "readings-ignored" else {car, *read}
            for n in seen:
                hit(n, sure and len(seen) == 1)
    else:
        for e, sure in suspect:
            for made in [*e.get("outputEPCList", []), *(q["epcClass"] for q in e.get("outputQuantityList", []))]:
                if ":unit:" in made:
                    hit(number(made), sure)
                for w in works:
                    parts = {*w.get("inputEPCList", []), *(q["epcClass"] for q in w.get("inputQuantityList", []))}
                    if made in parts:
                        hit(number(w["outputEPCList"][0]), sure and not (wrong == "material-doubt-kept" and ":lot:" in made))
    return {"sure": sorted(n for n, s in cars.items() if s), "maybe": sorted(n for n, s in cars.items() if not s)}


def by_signals(here, incident):
    """Cars that were in the cell while the suspect robot reported that it was running, inside the suspect time."""
    station, robot, start, end = interval(here / "cell", incident)
    ran = [m["sourceTs"] for f in (here / "recording/ot.messages").glob("*.jsonl") for r in map(json.loads, f.read_text(encoding="utf-8").splitlines())
           if r["value"].get("device") == robot for m in r["value"].get("members", []) if m["metric"] == "Running" and m["value"] is True]
    visits = published(here / "cell", "occupancy.jsonl")
    into = {v["eventId"]: v for v in visits if v["bizStep"].endswith(":arriving")}
    stays = [(number(v["unitId"]), into[v["arrivalEventId"]]["eventTime"], v["eventTime"]) for v in visits if v["bizStep"].endswith(":departing")]
    return sorted({n for n, enter, leave in stays if any(max(enter, start) <= t < min(leave, end) for t in ran)})


# ---- the judgement

def refusals(mes, here):
    """What the MES must refuse, and record nothing: work in a place that is not one, and a robot as a tool of an order."""
    at, more = moment(3590), {"inputEPCList": [urn("coil", "C1")], "inputQuantityList": [], "outputEPCList": [urn("panel", "Z1")], "outputQuantityList": []}
    work = {"op": "transform", "happenedAt": moment(3580), **more}
    asked = {
        "unknown-place": ({**work, "station": AT["press"] + "9", "startedAt": moment(3570)}, "not an approved station for this work"),
        "place-on-the-line": ({**work, "station": f"{SITE}:line2:station1", "startedAt": moment(3570)}, "not an approved station for this work"),
        "no-start": ({**work, "station": AT["press"]}, "given together"),
        "scan-in-the-booth": ({"op": "arrive", "unitId": unit_id(1), "station": AT["booth"], "scannedAt": moment(3580)}, "not an approved station of the line"),
        "robot-as-tool": ({"op": "define-product", "model": "sedan", "operations": [{"equipment": ROBOTS[0], "joiningProcessId": "TP-10"}]}, "not an approved tool"),
        "body-without-place": ({**work, "outputEPCList": [body(9)], "model": "suv"}, "bodies are recorded with their station")}
    found = {}
    for name, (command, why) in asked.items():
        before, path = (mes.data / "journal.jsonl").read_bytes(), here / f"{name}.jsonl"
        path.write_text(json.dumps({"commandId": name, "receivedAt": at, **command}) + "\n", encoding="utf-8", newline="\n")
        said = mes.apply(path, expect=1).stderr.strip()
        found[name] = why in said and (mes.data / "journal.jsonl").read_bytes() == before
    return found


def changed_answers():
    """Every answer sheet that differs from the right one by one car in one cell."""
    cells = [("places", state, i, kind) for state, sheet in ANSWERS["places"].items() for i, cell in sheet.items() for kind in cell]
    cells += [("robots", state, i, None) for state, sheet in ANSWERS["robots"].items() for i in sheet]
    for part, state, i, kind in cells:
        for n in CARS:
            other = copy.deepcopy(ANSWERS)
            cell = other[part][state][i] if kind is None else other[part][state][i][kind]
            cell.remove(n) if n in cell else cell.append(n)
            yield other


def agrees(answers, places, robots):
    same = lambda a, b: a.keys() == b.keys() and all(sorted(a[k]) == sorted(b[k]) for k in a)
    return all(same(places[state][i], cell) for state, sheet in answers["places"].items() for i, cell in sheet.items()) and \
        all(same(robots[state], sheet) for state, sheet in answers["robots"].items())


def main():
    p = argparse.ArgumentParser()
    for name in ("src", "forseti", "gates", "out"):
        p.add_argument(f"--{name}", type=pathlib.Path, required=True)
    p.add_argument("--python", required=True)
    a = p.parse_args()
    a.src, a.forseti, a.gates, a.out = (x.resolve() for x in (a.src, a.forseti, a.gates, a.out))
    shutil.rmtree(a.out, ignore_errors=True)
    a.out.mkdir(parents=True)
    registry = approve(a)
    now, before = equipment(registry), json.loads((a.src / "sindri/fixtures/line2/payload/hierarchy/0.json").read_bytes())["nodes"]
    known = {n["equipmentInstanceId"]: n["equipmentLevel"] for n in before}
    robots = PLANT["floor"]["robots"]
    exchanged = {**robots, "4": robots["5"], "5": robots["4"]}

    with ThreadPoolExecutor(4) as pool:
        runs = {"normal": {}, "swapped": {"moved": PLANT["floor"]["swapped"]}, "unplaced": {"unplaced": (180,)}}
        made = dict(zip(runs, pool.map(lambda n: told(registry, a.out / n, **runs[n]), runs)))
        cells = {"normal": robots, "exchanged": exchanged}
        reports_ = dict(zip(cells, pool.map(lambda n: judged(a, registry, a.out / f"cell-{n}", made["normal"][1], cells[n]), cells)))
        refused = pool.submit(lambda: refusals(told(registry, a.out / "refused", quality=False)[0], a.out / "refused")).result()

    mes, records = {n: m for n, (m, _) in made.items()}, {n: r for n, (_, r) in made.items()}
    product = {n: m.places() for n, m in mes.items()}
    in_cell = {i: sorted(int(u[-13:]) for u in mes["normal"].hold(i)["units"]) for i in ("robot1", "robot3")}
    oven = mes["normal"].hold("oven", expect=1)

    c = Commands("later")
    c.add(moment(3700), "revise-incident", incidentId="press", suspectFrom=moment(PLANT["incidents"]["press"]["revised"][0]),
          suspectTo=moment(PLANT["incidents"]["press"]["revised"][1]))
    mes["normal"].apply(c.write(a.out / "normal/later.jsonl"))
    product["revised"], records["revised"] = mes["normal"].places(("press",)), mes["normal"].export(a.out / "normal/revised")
    c = Commands("withdraw")
    c.add(moment(3710), "withdraw-incident", incidentId="press")
    mes["normal"].apply(c.write(a.out / "normal/withdraw.jsonl"))
    withdrawn = mes["normal"].hold("press")
    c = Commands("fix")
    c.add(moment(3700), "correct-carriers", happenedAt=moment(PLANT["recorded"]["loadAt"]),
          carried=[{"carrier": urn("skid", s), "unit": body(n)} for s, n in PLANT["floor"]["swapped"].items()])
    mes["swapped"].apply(c.write(a.out / "swapped/fix.jsonl"))
    product["corrected"], records["corrected"] = mes["swapped"].places(), mes["swapped"].export(a.out / "swapped/corrected")

    places = {state: {i: worked_out(records[state], i) for i in sheet} for state, sheet in ANSWERS["places"].items()}
    forseti = {n: by_forseti(a.out / f"cell-{n}") for n in cells}
    signals = {n: {i: by_signals(a.out / f"cell-{n}", i) for i in ("robot1", "robot3")} for n in cells}
    wrong = {w: sorted(f"{state}/{i}" for state, sheet in ANSWERS["places"].items() for i, right in sheet.items() if worked_out(records[state], i, w) != right)
             for w in WRONG}
    sheets = list(changed_answers())
    unnoticed = sum(agrees(s, product, {n: f[0] for n, f in forseti.items()}) or agrees(s, places, signals) for s in sheets)
    schemas = {v: json.loads((a.src / f"sindri/sindri/schemas/genealogy-{v}.schema.json").read_text(encoding="utf-8")) for v in ("1.1.0", "1.2.0")}
    clouds = [json.loads(x) for n in records for x in (records[n] / "genealogy.jsonl").read_text(encoding="utf-8").splitlines()]

    cases = {
        "twelve-pieces-approved": {e: v for e, v in now.items() if e.rpartition(":")[2] not in known} == SHOPS
        and {e.rpartition(":")[2]: v for e, v in now.items() if e not in SHOPS} == known,
        "sindri-names-the-cars": agrees({**ANSWERS, "robots": {}}, product, {}),
        "worked-out-again-the-same": agrees(ANSWERS, places, signals),
        "forseti-names-the-cars-of-the-robot": agrees({**ANSWERS, "places": {}}, {}, {n: f[0] for n, f in forseti.items()}) and not any(f[2] for f in forseti.values()),
        "oracle-agrees": all(r["outcome"] == "equal" and r["differences"] == 0 and r["cutsCompared"] == r["cuts"] > 0 for r in reports_.values()),
        "robot-narrows-the-cell": all(cars == ANSWERS["inCell"] for cars in (*in_cell.values(), *(x for f in forseti.values() for x in f[1].values())))
        and all(set(cars) < set(ANSWERS["inCell"]) for f in forseti.values() for cars in f[0].values()),
        "withdrawn-holds-nothing": withdrawn["units"] == withdrawn["confirmed"] == withdrawn["candidate"] == [],
        "oven-has-no-answer-rather-than-none": oven.startswith("refused: no work is recorded at"),
        "each-event-names-its-schema": all(x["dataschema"] == (LOCATED if "readPoint" in x["data"] else "urn:sindri:schema:genealogy:1.1.0")
                                           and Draft202012Validator(schemas[x["dataschema"][-5:]]).is_valid(x["data"]) for x in clouds),
        "refusals": all(refused.values()) and len(refused) == 6,
        "control-each-wrong-way-is-noticed": all(wrong.values()),
        "control-changed-answer-fails": len(sheets) == 304 and unnoticed == 0,
    }
    report = {"id": "E19", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "sindri": product, "forseti": {n: f[0] for n, f in forseti.items()},
              "odd": {n: f[2] for n, f in forseti.items()}, "workedOut": places, "signals": signals, "inCell": in_cell, "wrongWays": wrong, "refused": refused,
              "changedAnswers": len(sheets), "unnoticed": unnoticed, "hierarchySha256":
              hashlib.sha256((registry / f"mappings/releases/{RELEASE}/{VERSION}/payload/hierarchy/0.json").read_bytes()).hexdigest()}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
