"""What a tool did between its last good check and the one it failed: how often it ran, and which of those runs left no result.

    python scripts/tool_checks.py <records of Sindri> <recording> --incident <id> [--source <who reported it>]

Reads files only. <records> has Sindri's exports genealogy.jsonl, incidents.jsonl, incident-checks.jsonl and occupancy.jsonl; <recording>
has samples/counter.jsonl, what was read of the tool at each check, and samples/ot.messages.jsonl, what Muninn sent of the tool and of
its results. Exit 0 with an answer, 1 if the records do not lead to two counts, 2 if the files cannot be read.

The count comes from the tool. That it ran is seen a second time in the signal Running, which came another way. A run without a result
is work nobody recorded or a run without work; which of the two it was, the records do not say. Nothing here releases a car: a run
without a result is one more reason to hold.
"""

import argparse
import datetime
import hashlib
import json
import pathlib
import sys

CHECK, COUNTER, START = "sindri:check", "sindri:counter", "sindri:startTime"
CYCLES = "/OperationCounters.OperationCycleCounter"
ARRIVING = "arriving"


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def data(folder, name):
    return [e["data"] for e in rows(folder / f"{name}.jsonl")]


def unix(text):
    whole, _, rest = text.rstrip("Z").partition(".")
    return round(datetime.datetime.fromisoformat(f"{whole}.{rest[:6]:0<6}+00:00").timestamp() * 1000)


def last_good(checks, failed):
    """The last good check of the tool before this one, unless a tool was exchanged in between."""
    tool = (failed[CHECK]["equipment"], failed["epcList"][0])
    before = sorted((e for e in checks.values() if e["eventTime"] <= failed[START] and e is not failed
                     and (e[CHECK]["equipment"] == tool[0] or e["epcList"][0] == tool[1])), key=lambda e: (e["eventTime"], e["eventID"]))
    for e in reversed(before):
        if (e[CHECK]["equipment"], e["epcList"][0]) != tool:
            return None
        if e["disposition"] == "conformant":
            return e
    return None


def pair(records, source, incident_id):
    """(good check, failed check, None) of the incident as it stands, or (None, None, why there are not two)."""
    revisions = [d for d in data(records, "incidents") if (d["source"], d["incidentId"]) == (source, incident_id)]
    if not revisions:
        return None, None, "the incident is not recorded"
    incident = max(revisions, key=lambda d: d["revision"])
    if incident["status"] == "withdrawn":
        return None, None, "the incident is withdrawn"
    links = [d for d in data(records, "incident-checks") if (d["source"], d["incidentId"]) == (source, incident_id)]
    if not links:
        return None, None, "no failed check is linked"
    link, checks = links[-1], {}
    for e in data(records, "genealogy"):
        if CHECK in e:
            checks[e["eventID"]] = e
            if "errorDeclaration" in e:
                del checks[e["eventID"]]
    if link["revision"] != incident["revision"]:
        return None, None, "it was made for another revision of the incident"
    if link["failedCheck"] not in checks:
        return None, None, "the failed check is withdrawn"
    failed = checks[link["failedCheck"]]
    good = last_good(checks, failed)
    if (good and good["eventID"]) != link["passedCheck"]:
        return None, None, "another check is the last good one now"
    return (good, failed, None) if good else (None, None, "no good check of this tool is known before it")


def count(recording, check):
    """What the tool had counted, if the reading the check names is there and says the same. Otherwise why not."""
    noted = check.get(COUNTER)
    if not noted or noted["quality"] != "good":
        return None, "the count was not read"
    for raw in (recording / "samples/counter.jsonl").read_bytes().splitlines():
        if noted["source"] == "urn:sha256:" + hashlib.sha256(raw).hexdigest():
            (_, value), = [(k, v) for k, v in json.loads(raw)["values"].items() if k.endswith(CYCLES)]
            same = value["good"] and value["value"] == noted["operationCycles"] and unix(value["sourceTime"]) == unix(noted["readAt"])
            return (value["value"], None) if same else (None, "the reading says something else than the check")
    return None, "the reading that the check names is not there"


def runs(recording, tool, start, end):
    """[from, to] of every run of the tool that begins between the two times, as Muninn saw the signal."""
    found, running = [], None
    messages = [m for m in rows(recording / "samples/ot.messages.jsonl") if m.get("device") == tool]
    seen = sorted((x["sourceTs"], x["value"]) for m in messages for x in m["members"] if x["metric"] == "Running" and x["quality"] == 192)
    for at, value in seen:
        if value and running is None:
            running = at
        elif not value and running is not None:
            found.append([running, at])
            running = None
    if running is not None:
        found.append([running, None])
    return [r for r in found if start <= r[0] <= end]


def results(recording, tool):
    """Time and id of every result of the tool, each once."""
    found = {}
    for m in rows(recording / "samples/ot.messages.jsonl"):
        if m.get("device") == tool + "-joining" and m.get("recordKind") == "joining-result":
            x, = [x for x in m["members"] if x["metric"] == "ResultId"]
            found[x["value"]] = x["sourceTs"]
    return sorted((at, i) for i, at in found.items())


def cars(records, station, begun, ended):
    """Who stood in the station at some time of the run."""
    inside = {}
    for d in data(records, "occupancy"):
        if d["readPoint"] == station and "errorDeclaration" not in d:
            visit = inside.setdefault(d["visitSeq"], [d["unitId"], None, None])
            visit[1 if d["bizStep"].endswith(ARRIVING) else 2] = d["eventTime"]
    return sorted(u for u, came, left in inside.values() if came is not None and (ended is None or came < ended) and (left is None or left > begun))


def answer(records, recording, source, incident_id):
    good, failed, why = pair(records, source, incident_id)
    if why:
        return {"incident": incident_id, "cycles": None, "why": why}
    counts = [count(recording, e) for e in (good, failed)]
    if why := next((why for _, why in counts if why), None):
        return {"incident": incident_id, "cycles": None, "why": why}
    (before, _), (after, _) = counts
    if after < before:
        return {"incident": incident_id, "cycles": None, "why": f"the count went from {before} back to {after}"}
    tool, station = failed[CHECK]["equipment"], failed["readPoint"]["id"].removeprefix("urn:sindri:loc:")
    left, told = results(recording, tool), []
    for begun, ended in runs(recording, tool, *(unix(e[COUNTER]["readAt"]) for e in (good, failed))):
        own = [i for at, i in left if begun <= at and (ended is None or at <= ended)]
        told.append({"from": begun, "to": ended, "units": cars(records, station, begun, ended), "results": own})
    explained = sum(bool(r["results"]) for r in told)
    return {"incident": incident_id, "goodCheck": good["eventID"], "failedCheck": failed["eventID"], "cycles": after - before, "runs": told,
            "unexplained": after - before - explained, "runsNotSeen": after - before - len(told)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("records", type=pathlib.Path)
    p.add_argument("recording", type=pathlib.Path)
    p.add_argument("--incident", required=True)
    p.add_argument("--source", default="qms-line2")
    a = p.parse_args()
    try:
        said = answer(a.records, a.recording, a.source, a.incident)
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(json.dumps(said, indent=2))
    return 0 if said["cycles"] is not None else 1


if __name__ == "__main__":
    sys.exit(main())
