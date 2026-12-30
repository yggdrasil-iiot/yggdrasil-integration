"""Turns the files of one shift of blind/SPEC.md into a recording that Forseti reads. What the files do not say is not filled in: a
departure whose arrival was never scanned stays out, and convert() returns how much was left out."""

import csv
import datetime
import hashlib
import json
import uuid

from line4 import PATHS, RELEASE, RESULTS, RULES, SITE, STREAM, TEMPORAL, TOOLS

NAMES = dict(zip(("T11", "T12", "T21", "T22"), TOOLS))  # the tools of the plant, in the approved hierarchy
STATIONS = {"S1": f"{SITE}:station1", "S2": f"{SITE}:station2"}
RAW = {t: n + 1 for n, t in enumerate(TOOLS)}
MES, QMS, GROUP, AROUND_MS, PARTITIONS = "mes-line2", "qms-line2", "line2", 150_000, 6
TAIL_MS = TEMPORAL["allowedLatenessMs"] + TEMPORAL["outOfOrdernessMs"] + 10_000
STEP = {"arrive": "urn:epcglobal:cbv:bizstep:arriving", "depart": "urn:epcglobal:cbv:bizstep:departing"}
ERROR = "urn:epcglobal:cbv:er:"
TYPES = {"ResultId": "String", "SequenceNumber": "String", "IsPartial": "Boolean", "IsSimulated": "Boolean", "ResultEvaluation": "Int32", "VehicleId": "String",
         "JointId": "String", "ProgramId": "String", "ToolId": "String", "Torque": "Double", "TorqueLow": "Double", "TorqueHigh": "Double"}
DEFINITION = json.dumps({"templateRef": "joining-result", "version": "1.0.0", "members": [
    {"name": n, "type": t, "semanticId": f"urn:bifrost:sem:JoiningResult/{n}", "range": None} for n, t in TYPES.items()], "params": [], "conformsTo": None})


def ms(text):
    return round(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def rows(folder, name):
    with open(folder / name, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def id_of(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, "/".join(map(str, parts))))


def scans(folder):
    """The scans that stand after all corrections, {first event: row}, and every row in the order it came with the first event it speaks of."""
    root, told = {}, []
    for r in sorted(rows(folder, "occupancy.csv"), key=lambda r: ms(r["receivedAt"])):
        if r["eventId"] in root:
            continue  # the same row twice
        root[r["eventId"]] = root.get(r["replaces"], r["replaces"]) or r["eventId"]
        told.append((r, root[r["eventId"]]))
    return {of: r for of, r in {of: r for r, of in told}.items() if r["step"] != "cancel"}, told


def visits(folder):
    """Arrivals, each with the departure that is the next scan of the station if it is of the same car. Departures without one are left over."""
    found, over = [], []
    for station in STATIONS:
        there = None
        for of, r in sorted(((o, r) for o, r in scans(folder)[0].items() if r["station"] == station), key=lambda x: (ms(x[1]["scannedAt"]), x[1]["step"] == "arrive")):
            if r["step"] == "arrive":
                there = {"unit": r["unit"], "station": station, "arrival": of, "enter": ms(r["scannedAt"]), "departure": None, "leave": None}
                found.append(there)
            elif there and there["unit"] == r["unit"] and there["leave"] is None:
                there.update(departure=of, leave=ms(r["scannedAt"]))
            else:
                over.append(r)
    return found, over


def convert(folder, out, definition_sha, incident):
    """definition_sha: of the approved definition of a tool. The recording holds one incident of a tool check and AROUND_MS of the shift before
    and after it: a visit that is cut has too few observations, which Forseti says."""
    low, high = ms(incident["suspectFrom"]) - AROUND_MS, ms(incident["suspectTo"]) + AROUND_MS
    topics = {t: {} for t in ("ot.messages", "ot.sessions", "mfg.occupancy", "quality.incidents")}
    readings, sessions, birth = {}, rows(folder, "sessions.csv"), {}

    def put(topic, partition, at, value, key=None):
        topics[topic].setdefault(partition, []).append((at, key or value["device"], value))

    for r in rows(folder, "signals.csv"):
        if not low <= ms(r["sourceTime"]) <= high:
            continue
        v = readings.setdefault((r["tool"], r["session"]), {}).setdefault(int(r["sequence"]), {"source": ms(r["sourceTime"]), "received": ms(r["receivedAt"])})
        v[r["signal"]] = (r["value"], r["quality"] == "good")
    for r in sorted(sessions, key=lambda r: ms(r["receivedAt"])):
        if r["event"] == "start":
            birth.setdefault((r["tool"], r["session"]), ms(r["sourceTime"]))
    birth = {id_: at for id_, at in birth.items() if id_ in readings}
    for id_, of in readings.items():  # a session whose start was lost is known from its first reading
        birth.setdefault(id_, min(v["source"] for v in of.values()))
    number = {id_: n for n, id_ in enumerate(birth)}

    def head(id_, suffix=""):
        name = NAMES[id_[0]]
        return {"edge": f"line2-{name}{suffix}", "device": PATHS[name] + suffix, "birthPublishTs": birth[id_], "bdSeq": number[id_] % 256}

    def member(metric, value, at):
        return {"metric": metric, "value": value, "sourceTs": at, **({"missingReason": "not-provided"} if value is None else {}), "type": TYPES.get(metric, "String")}

    def result(id_, n, at, received, kind, members, **more):
        put("ot.messages", RAW[NAMES[id_[0]]], received, {**head(id_, RESULTS), "seq": (2 + n) % 256, "publishTs": received, "bridgeReceivedAt": received, "definitionSha256": sha(DEFINITION),
            "sampleStream": id_of(folder.name, *id_), "sampleSeq": n, **more, "group": GROUP, "recordKind": kind, "members": members})

    def session(id_, kind, at, seq, payload, suffix=""):
        put("ot.sessions", RAW[NAMES[id_[0]]], at, {**head(id_, suffix), "kind": kind, "atSeq": seq, "payload": payload})

    for id_, at in birth.items():
        for suffix in ("", RESULTS):
            session(id_, "session-up", at, 1, {"at": at, "rebirth": False}, suffix)
        result(id_, 0, at, at, "intake-coverage", [member("Intake/Entry", "opened", at), member("Intake/ConfigSha256", sha("blind"), at)], isHistorical=True)
        before = None
        for n, v in sorted(readings.get(id_, {}).items()):
            if before and n > before[0] + 1:
                session(id_, "seq-gap", v["received"], n % 256, {"from": before[1] + 1, "to": max(v["source"] - 1, before[1] + 1), "missing": n - before[0] - 1})
            before, members = (n, v["source"]), []
            for signal, read in (("Torque", float), ("Running", lambda x: x == "1")):
                if signal in v:
                    value, good = v[signal]
                    members.append({"metric": signal, "value": read(value) if value else None, "uaStatusCode": 0 if good else 0x80000000, "quality": 192 if good else 0,
                                    "sourceTs": v["source"], "serverTs": v["received"]})
            if members:
                put("ot.messages", RAW[NAMES[id_[0]]], v["received"], {**head(id_), "seq": n % 256, "publishTs": v["received"], "bridgeReceivedAt": v["received"],
                                                                        "definitionSha256": definition_sha, "members": members})
        for r in sessions:
            if (r["tool"], r["session"]) == id_ and r["event"] != "start":
                session(id_, "session-down", ms(r["receivedAt"]), 3, {"from": before[1] + 1 if r["event"] == "lost" and before else ms(r["sourceTime"])})

    seen, orphans = set(), 0
    for r in rows(folder, "tightenings.csv"):
        id_, n = (r["tool"], r["session"]), int(r["sequence"])
        if (id_, n) in seen:
            continue
        seen.add((id_, n))
        if id_ not in birth:
            orphans += 1
            continue
        values = {"ResultId": id_of(folder.name, *id_, n), "SequenceNumber": r["sequence"], "IsPartial": False, "ProgramId": r["program"], "ToolId": r["tool"],
                  "Torque": float(r["torque"]) if r["torque"] else None}
        at = ms(r["startedAt"])
        if not low <= at <= high:
            continue
        result(id_, n, at, ms(r["receivedAt"]), "joining-result", [member(m, values.get(m), at) for m in TYPES])

    # Forseti is told a scan when it came. A corrected one is taken back under its id, and told again under the id of the row that stands
    # for it. A departure names its arrival, which only the end of the shift settles.
    pairs, over = visits(folder)
    arrival = {v["departure"]: v["arrival"] for v in pairs if v["departure"]}
    order, (standing, told), known = {v["arrival"]: n for n, v in enumerate(pairs, 1)}, scans(folder), {}

    def occupancy(value, at):
        put("mfg.occupancy", list(STATIONS.values()).index(value["readPoint"]), at, value, value["readPoint"])

    near = {id_ for v in pairs if v["enter"] <= high and (v["leave"] or high) >= low for id_ in (v["arrival"], v["departure"])}
    for r, of in told:
        at = ms(r["receivedAt"])
        if of in standing and of not in near:
            continue
        if of in known:
            gone = r["step"] == "cancel"
            occupancy({**known.pop(of), "recordTime": at, "errorDeclaration": {"declarationTime": at, "reason": ERROR + ("did_not_occur" if gone else "incorrect_data"),
                                                                              "correctiveEventIDs": [] if gone else [r["eventId"]]}}, at)
        if r["step"] == "cancel" or r["step"] == "depart" and of not in arrival:
            continue
        first = of if r["step"] == "arrive" else arrival[of]
        known[of] = {"eventId": r["eventId"], "eventTime": ms(r["scannedAt"]), "recordTime": at, "unitId": r["unit"], "action": "OBSERVE", "bizStep": STEP[r["step"]],
                     "readPoint": STATIONS[r["station"]], "visitSeq": order.get(first, 0), **({"arrivalEventId": standing[first]["eventId"]} if r["step"] == "depart" else {}), "source": MES}
        occupancy(known[of], at)

    for r in rows(folder, "incidents.csv"):
        if r["incidentId"] == incident["incidentId"]:
            name, at = NAMES[r["tool"]], ms(r["receivedAt"])
            put("quality.incidents", RAW[name], at, {"incidentId": r["incidentId"], "revision": int(r["revision"]), "stationRef": PATHS[name].rpartition(":")[0], "equipmentRef": PATHS[name],
                "kind": "tool-check-failed", "detectedAt": ms(r["suspectTo"]), "revisionEventTime": ms(r["suspectTo"]) if r["revision"] == "1" else max(at, ms(r["suspectTo"])), "suspectFrom": ms(r["suspectFrom"]), "suspectTo": ms(r["suspectTo"]),
                "status": r["status"], "evidenceRef": f"urn:line2:qms:{r['incidentId']}", "source": QMS}, PATHS[name])
    # Forseti calls a visit settled once the signals of the station have gone on for longer than a late record may take. By the time anyone asks they
    # have, though the cut left that out: every tool gets a session of its own after everything else, with one reading of a tool
    # that stands still, hours after the incident.
    end = max(at for of in topics.values() for told in of.values() for at, _, _ in told) + TAIL_MS
    for n, tool in enumerate(NAMES):
        id_ = (tool, "after")
        birth[id_], number[id_] = end, len(number)
        session(id_, "session-up", end, 1, {"at": end, "rebirth": False})
        put("ot.messages", RAW[NAMES[tool]], end, {**head(id_), "seq": 1, "publishTs": end, "bridgeReceivedAt": end, "definitionSha256": definition_sha, "members": [
            {"metric": m, "value": value, "uaStatusCode": 0, "quality": 192, "sourceTs": end, "serverTs": end} for m, value in (("Torque", 0.0), ("Running", False))]})
    record(out, f"{folder.name}/{incident['incidentId']}", topics, definition_sha)
    return {"departures": len(over), "results": orphans}


def record(out, name, topics, definition_sha):
    """Writes the topics as a recording of two batches."""
    subscribed = {"ot.messages": sorted(RAW.values()), "ot.sessions": sorted(RAW.values()), "mfg.occupancy": [0, 1], "quality.incidents": list(range(PARTITIONS))}
    digests, times, sources, begun = {}, {}, {}, {}
    for topic, partitions in subscribed.items():
        (out / topic).mkdir(parents=True, exist_ok=True)
        for p in partitions:
            told = sorted(topics[topic].get(p, []), key=lambda x: x[0])
            text = "".join(json.dumps({"offset": n, "timestamp": at, "key": key, "headers": {}, "value": value}, separators=(",", ":")) + "\n" for n, (at, key, value) in enumerate(told))
            (out / topic / f"{p}.jsonl").write_text(text, encoding="utf-8", newline="\n")
            digests[f"{topic}/{p}.jsonl"], times[topic, p] = sha(text), [at for at, _, _ in told]
            for n, (_, _, value) in enumerate(told if topic == "ot.messages" else ()):
                if "recordKind" not in value:
                    begun.setdefault(str(p), n)
                    a, b = sources.get(value["device"], (1 << 50, 0))
                    sources[value["device"]] = (min(a, value["members"][0]["sourceTs"]), max(b, value["members"][0]["sourceTs"]))
    first, last = min(t[0] for t in times.values() if t), max(t[-1] for t in times.values() if t)
    # All has come by the time anyone asks, so Forseti reads where the cars were first and the signals after the first one of each tool later:
    # it then places each signal once.
    known = {t: {str(p): len(times[t, p]) - 1 for p in ps} for t, ps in subscribed.items()}
    batches = [{"cutId": 1, "throughOffsets": {**known, "ot.messages": begun}, "idleInputs": []}, {"cutId": 2, "throughOffsets": known, "idleInputs": []}]
    routing = {"partitions": PARTITIONS, "stations": {path: n for n, path in enumerate(STATIONS.values())},
               "devices": {PATHS[t]: {"station": PATHS[t].rpartition(":")[0], "rawPartition": RAW[t]} for t in TOOLS}, "subscribed": subscribed}
    routing["routingDigest"] = sha(json.dumps(routing, sort_keys=True, separators=(",", ":")))
    text = json.dumps(routing, indent=2) + "\n"
    (out / "routing.json").write_text(text, encoding="utf-8", newline="\n")
    digests["routing.json"] = sha(text)
    results = {PATHS[t] + RESULTS: DEFINITION for t in TOOLS}
    manifest = {"recordingVersion": 1, "name": name, "synthetic": True, "source": {"scenario": name, "stream": STREAM},
                "rule": {"stream": STREAM, "releaseId": RELEASE[0], "version": RELEASE[1], "attributionRuleId": RULES["attribution-rule"], "attributionRuleVersion": RELEASE[1]},
                "definitions": {**{PATHS[t]: {"templateRef": "tool-model", "version": "1.0.0", "sha256": definition_sha} for t in TOOLS},
                                **{d: {"templateRef": "joining-result", "version": "1.0.0", "sha256": sha(DEFINITION)} for d in results}},
                "joiningDefinitions": results, "T0": first, "scanMs": 1000, "evidenceRange": {d: {"from": a, "to": b} for d, (a, b) in sorted(sources.items())},
                "batches": batches, "deadlines": [], "settleTargetW": last - TEMPORAL["outOfOrdernessMs"], "tailMs": TAIL_MS, "digests": dict(sorted(digests.items()))}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")
