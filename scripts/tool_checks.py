"""What a tool did between its last good check and the one it failed: how often it ran, and which of those runs left no result.

    python scripts/tool_checks.py <records of Sindri> <recording> --incident <id> [--source <who reported it>]

Reads files only. <records> has Sindri's exports genealogy.jsonl, incidents.jsonl, incident-checks.jsonl, counter-breaks.jsonl and
occupancy.jsonl; <recording> has samples/counter.jsonl, what was read of the tool at each check, samples/tools.json, which node each tool has on
the server, and samples/ot.messages.jsonl, what Muninn sent of the tool and of its results.

Exit 0 with an answer, 3 with one that is not verified, 1 if the records do not lead to a number, 2 if the files cannot be read. No cycle
at all is an answer too.

The count comes from the tool, and it is the work between the checks only if one component counted at both. What speaks against that is
looked for here once more, with the rules Sindri has and none of its code. It is not verified if the component gives no productInstanceUri.
Every reading is held against the line it was taken from. That the tool ran is seen a second time in the signal Running, which came another
way: it may miss a run, but it cannot show more than were counted. If nobody saw a run end, no result is taken for its own.

A run without a result is work nobody recorded or a run without work; which of the two it was, the records do not say. Nothing here releases
a car: a run without a result is one more reason to hold.
"""

import argparse
import datetime
import hashlib
import itertools
import json
import pathlib
import re
import sys

CHECK, COUNTER, READING, START = "sindri:check", "sindri:counter", "sindri:reading", "sindri:startTime"
CYCLES = "/OperationCounters.OperationCycleCounter"
ARRIVING = "arriving"
URI, SERIAL = "productInstanceUri", "serialNumber"
NAMES = {URI: "ProductInstanceUri", SERIAL: "SerialNumber", "manufacturer": "Manufacturer", "model": "Model"}
NOW, STARTED = "i=2258", "i=2257"  # CurrentTime and StartTime of the server
NO_SUCH_NODE = "0x80340000"
# What a folder may lack: a link is written once there is one. A break that is missing with its file would look like no break.
OPTIONAL = ("incident-checks",)


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def data(folder, name):
    path = folder / f"{name}.jsonl"
    return [] if name in OPTIONAL and not path.is_file() else [e["data"] for e in rows(path)]


def unix(text):
    """Milliseconds, cut and not rounded: Muninn cuts the times of the signals, and one moment has to stay one moment."""
    whole, _, rest = text.rstrip("Z").partition(".")
    return (datetime.datetime.fromisoformat(f"{whole}.{rest[:6]:0<6}+00:00") - datetime.datetime.fromtimestamp(0, datetime.UTC)) // datetime.timedelta(milliseconds=1)


def stamp(text):
    """The same in the form Sindri takes."""
    return None if text is None else datetime.datetime.fromtimestamp(unix(text) / 1000, datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def is_good(value):
    """Both have to say so, the status code and what ToolCounter made of it. Good is 00 in the two highest bits."""
    return value["good"] is True and not int(value.get("status") or "0x0", 16) >> 30


def of_the_component(nodes):
    """Whether the line is from since the component is read too. An older one has the count and the signal alone, without a status."""
    return any(n in (NOW, STARTED) or "/Identification." in n for n in nodes)


# -- what the line of a reading says ----------------------------------------------------------------------


def taken(raw):
    """(counter, reading) for the command check-tool, of one line that ToolCounter printed. The counter is None if there is no count."""
    values, source = json.loads(raw)["values"], "urn:sha256:" + hashlib.sha256(raw).hexdigest()
    (name, value), = [(k, v) for k, v in values.items() if k.endswith(CYCLES)]
    if of_the_component(values) and not all(re.fullmatch("0x[0-9A-F]{8}", v.get("status") or "") for v in values.values()):
        raise ValueError(f"a value without a status code in {source}")
    counter = None
    if type(value["value"]) is int and value["sourceTime"] is not None:
        counter = {"operationCycles": value["value"], "readAt": stamp(value["sourceTime"]), "quality": "good" if is_good(value) else "bad", "source": source}
    identity, unread = {}, {}
    for field, node in NAMES.items():
        identity[field], why = _kept(values.get(f"{name.removesuffix(CYCLES)}/Identification.{node}"), field in (URI, SERIAL))
        if why:
            unread[field] = why
    at = {k: stamp(values[k]["value"]) if k in values and is_good(values[k]) else None for k in (NOW, STARTED)}
    return counter, {"observedAt": at[NOW], **({"serverStartedAt": at[STARTED]} if at[STARTED] else {}), "source": source, "identity": identity, "unread": unread}


def _kept(value, plain):
    """(what is recorded, why nothing is although something was there). A component that does not give a value has no node, or an empty one."""
    if value is None or value["status"] == NO_SUCH_NODE:
        return None, None
    if not is_good(value):
        return None, "bad-quality"
    given = value["value"]
    text, locale = (given, None) if plain else (given["text"], given["locale"]) if isinstance(given, dict) and "text" in given else (given, None)
    if text is None or text == "":
        return None, None
    if not isinstance(text, str):
        return None, "bad-quality"
    if not text.isprintable() or not (locale or "").isprintable():  # Sindri refuses the whole command for one such character
        return None, "not-printable"
    return text if plain else {"text": text, "locale": locale}, None


def lines(recording):
    return {"urn:sha256:" + hashlib.sha256(raw).hexdigest(): raw for raw in (recording / "samples/counter.jsonl").read_bytes().splitlines()}


def named(read, check):
    """The line the check says it was taken from. None if it names none, two, or one that is not there."""
    sources = {part["source"] for part in (check.get(COUNTER), check.get(READING)) if part}
    return read.get(sources.pop()) if len(sources) == 1 else None


def two_lines(check):
    return None not in (check.get(COUNTER), check.get(READING)) and check[COUNTER]["source"] != check[READING]["source"]


def as_read(read, check):
    """The check with what its line says in place of what it says itself."""
    raw = named(read, check)
    return check if raw is None else check | dict(zip((COUNTER, READING), taken(raw)))


def differs(read, tools, check):
    """Why the check cannot be relied on: the line it names is not there, is of another tool, or says something else. None if it says the same,
    or names none."""
    counter, reading = check.get(COUNTER), check.get(READING)
    if counter is None and reading is None:
        return None
    if two_lines(check):
        return "the check names two readings"
    raw = named(read, check)
    if raw is None:
        return "the reading that the check names is not there"
    nodes = json.loads(raw)["values"]
    if check[CHECK]["equipment"] not in tools:
        return "nobody says which node this tool has"
    if f"{tools[check[CHECK]['equipment']]}{CYCLES}" not in nodes:
        return "the reading is of another tool"
    count, rest = taken(raw)
    if not of_the_component(nodes):
        rest = None  # a line from before the component was read
    same = {k: v for k, v in (counter or {}).items() if k != "resultId"} == (count or {}) and reading == rest
    return None if same else "the reading says something else than the check"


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
    """(good check, failed check, every check that stands, None) of the incident as it is, or (None, None, None, why there are not two)."""
    revisions = [d for d in data(records, "incidents") if (d["source"], d["incidentId"]) == (source, incident_id)]
    if not revisions:
        return None, None, None, "the incident is not recorded"
    incident = max(revisions, key=lambda d: d["revision"])
    if incident["status"] == "withdrawn":
        return None, None, None, "the incident is withdrawn"
    links = [d for d in data(records, "incident-checks") if (d["source"], d["incidentId"]) == (source, incident_id)]
    if not links:
        return None, None, None, "no failed check is linked"
    link, checks = links[-1], {}
    for e in data(records, "genealogy"):
        if CHECK in e:
            checks[e["eventID"]] = e
            if "errorDeclaration" in e:
                del checks[e["eventID"]]
    if link["revision"] != incident["revision"]:
        return None, None, None, "it was made for another revision of the incident"
    if link["failedCheck"] not in checks:
        return None, None, None, "the failed check is withdrawn"
    failed = checks[link["failedCheck"]]
    if failed["disposition"] != "non_conformant":
        return None, None, None, "the linked check is not a failed one"
    if failed[CHECK]["equipment"] != incident["equipmentRef"]:
        return None, None, None, "the linked check is of another tool than the incident"
    good = last_good(checks, failed)
    if (good and good["eventID"]) != link["passedCheck"]:
        return None, None, None, "another check is the last good one now"
    return (good, failed, list(checks.values()), None) if good else (None, None, None, "no good check of this tool is known before it")


# -- did one component count at both ------------------------------------------------------------------------


def facts(e):
    """A check in plain values, times in milliseconds."""
    counter, reading = e.get(COUNTER), e.get(READING)
    at = reading and reading["observedAt"]
    return {"id": e["eventID"], "begun": unix(e[START]), "ended": unix(e["eventTime"]), "recorded": unix(e["recordTime"]), "passed": e["disposition"] == "conformant",
            "equipment": e[CHECK]["equipment"], "asset": e["epcList"][0], "read": unix(at) if at else None, "made": unix(counter["readAt"]) if counter else None,
            "count": counter["operationCycles"] if counter and counter["quality"] == "good" else None, "collected": reading is not None,
            "identity": reading["identity"] if reading else dict.fromkeys(NAMES), "unread": reading["unread"] if reading else {}}


def span(good, failed):
    """The longest time the two counts may be apart, whichever clock is right."""
    last = failed["recorded"] if failed["read"] is None else failed["read"]
    return min(t for t in (good["begun"], good["made"], good["read"]) if t is not None), max(t for t in (failed["ended"], failed["made"], last) if t is not None)


def middle(good, failed, checks):
    """Every other check of this tool or this place that may have read a count between the two."""
    first, last = span(good, failed)
    for c in checks:
        if c["id"] in (good["id"], failed["id"]) or c["equipment"] != failed["equipment"] and c["asset"] != failed["asset"]:
            continue
        c["inside"] = not c["passed"] and good["ended"] <= c["ended"] <= failed["begun"]
        if None not in (c["read"], good["read"], failed["read"]):
            reading = good["read"] <= c["read"] <= failed["read"]
        else:
            earliest = c["read"] if c["read"] is not None else min(c["begun"], c["begun"] if c["made"] is None else c["made"])
            reading = earliest <= last and (c["recorded"] if c["read"] is None else c["read"]) >= first
        if c["inside"] or reading:
            yield c


def against(good, failed, between):
    """(what shows two components, what shows that the count did not only go up), each with the checks that show it."""
    seen, parts, order = [good, *between, failed], [], []
    for name in (URI, SERIAL):
        if len({c["identity"][name] for c in seen} - {None}) > 1:
            parts.append(f"{name} differs: " + ", ".join(f"{c['identity'][name]} ({c['id']})" for c in seen if c["identity"][name] is not None))
    low, high = good["count"], failed["count"]
    counted = [c for c in between if c["count"] is not None]
    order += [f"{high} ({failed['id']}) is less than {low} ({good['id']})"] * (None not in (low, high) and high < low)
    order += [f"{c['count']} ({c['id']}) is less than {low} ({good['id']})" for c in counted if low is not None and c["count"] < low]
    order += [f"{high} ({failed['id']}) is less than {c['count']} ({c['id']})" for c in counted if high is not None and c["count"] > high]
    for a, b in itertools.combinations([c for c in seen if c["count"] is not None], 2):
        timed = None not in (a["read"], b["read"])
        if timed and a["read"] == b["read"] and a["count"] != b["count"]:
            order.append(f"{a['count']} ({a['id']}) and {b['count']} ({b['id']}) were read at the same time")
        elif a in counted and b in counted:
            when = (lambda c: (c["read"],)) if timed else (lambda c: (c["ended"], c["id"]))
            if (when(a) < when(b) and a["count"] > b["count"]) or (when(a) > when(b) and a["count"] < b["count"]):
                order.append(f"{a['count']} ({a['id']}) and {b['count']} ({b['id']}) are in the wrong order")
    if None not in (good["read"], failed["read"]):
        order += [f"{good['id']} was read after {failed['id']}"] if good["read"] > failed["read"] else [
            f"{c['id']} ended between the two checks and was not read between them" for c in between
            if c["inside"] and c["read"] is not None and not good["read"] <= c["read"] <= failed["read"]]
    return parts, order


def unproven(good, failed, between):
    """Why it is not certain that one component counted at both."""
    why, both = [], all(c["identity"][URI] is not None for c in (good, failed))
    for c in (good, failed):
        if c["identity"][URI] is None:
            why.append(f"no {URI} at {c['id']}: " + ("not collected" if not c["collected"] else c["unread"].get(URI, "the component gives none")))
        if c["read"] is None:
            why.append(f"nobody knows when {c['id']} was read")
    if not both:
        pairs = {n: [v["text"] if isinstance(v, dict) else v for v in (good["identity"][n], failed["identity"][n])] for n in NAMES}
        for said, found in (("the same", [n for n, (a, b) in pairs.items() if a is not None and a == b]), ("not the same", [n for n, (a, b) in pairs.items() if None not in (a, b) and a != b])):
            why += [f"{said} at both: {', '.join(found)}"] * bool(found)
    why += [f"{c['id']} in between has no {URI}" for c in between if both and c["collected"] and c["identity"][URI] is None and URI not in c["unread"]]
    return why + [f"{name} at {c['id']} cannot be compared: not-printable" for c in (good, *between, failed) for name in (URI, SERIAL)
                  if c["unread"].get(name) == "not-printable" and (name, c["id"]) not in ((URI, good["id"]), (URI, failed["id"]))]


def remarks(good, failed, between):
    """What does not keep the answer back."""
    told = [f"{c['id']} in between has no identity on record" for c in between if not c["collected"]] + [f"{c['id']} in between has no good count" for c in between if c["count"] is None]
    for c in (good, *between, failed):
        told += [f"{name} at {c['id']}: {why}" for name, why in c["unread"].items()]
        told += [f"{c['id']}: the count is from later than the time of the server it was read at"] * (None not in (c["read"], c["made"]) and c["read"] < c["made"])
        told += [f"{c['id']}: {clock} is ahead of its record" for clock, t in (("the clock of the server", c["read"]), ("the time of its count", c["made"])) if t is not None and t > c["recorded"]]
    for name in ("manufacturer", "model"):
        if len({(c["identity"][name] or {}).get("text") for c in (good, *between, failed)} - {None}) > 1:
            told.append(f"{name} is not the same at every check")
    return told


# -- what the tool did ----------------------------------------------------------------------------------------


def runs(recording, tool, start, end):
    """[from, to, whether it was seen to begin] of every run that begins after the first time and not after the second, as Muninn saw the signal.
    The count of the first time has the run in it that began then. If the signal is on from its first message, the run began before that,
    and nobody knows when."""
    found, running, still = [], None, False
    messages = [m for m in rows(recording / "samples/ot.messages.jsonl") if m.get("device") == tool]
    sent = [(x["sourceTs"], x["value"]) for m in messages for x in m["members"] if x["metric"] == "Running" and x["quality"] == 192]
    if any(type(at) is not int or type(value) is not bool for at, value in sent):
        raise ValueError("a signal Running that is not true or false at a time")
    seen = sorted(dict.fromkeys(sent), key=lambda x: x[0])  # each value once, and those of one millisecond in the order they came in
    for at, value in seen:
        if value and running is None:
            running = [at, None, still]
            found.append(running)
        elif not value:
            if running is not None:
                running[1] = at
            running, still = None, True
    return [r for r in found if start < r[0] <= end]


def results(recording, tool):
    """Time and id of every result of the tool, each once."""
    found = {}
    for m in rows(recording / "samples/ot.messages.jsonl"):
        if m.get("device") == tool + "-joining" and m.get("recordKind") == "joining-result":
            x, = [x for x in m["members"] if x["metric"] == "ResultId"]
            if type(x["value"]) is not str or not x["value"] or type(x["sourceTs"]) is not int:
                raise ValueError("a result without an id or a time")
            found[x["value"]] = x["sourceTs"]
    return sorted((at, i) for i, at in found.items())


def standing_breaks(rows):
    """The breaks that are reported and not withdrawn. A line that is neither is an error: passed over, it would look like no break."""
    found = {}
    for b in rows:
        if b["status"] == "reported" and b["breakId"] not in found and unix(b["happenedFrom"]) <= unix(b["happenedTo"]):
            found[b["breakId"]] = b
        elif b["status"] == "withdrawn" and found.get(b["breakId"]):
            found[b["breakId"]] = None
        else:
            raise ValueError(f"the break {b['breakId']} cannot be {b['status']} here")
    return [b for b in found.values() if b]


def cars(records, station, begun, ended):
    """Who may have stood in the station during the run. If nobody saw it end, everybody who came after is among them."""
    inside = {}
    for d in data(records, "occupancy"):
        if d["readPoint"] == station and "errorDeclaration" not in d:
            visit = inside.setdefault(d["visitSeq"], [d["unitId"], None, None])
            visit[1 if d["bizStep"].endswith(ARRIVING) else 2] = d["eventTime"]
    return sorted(u for u, came, left in inside.values() if came is not None and (ended is None or came < ended) and (left is None or left > begun))


def answer(records, recording, source, incident_id):
    breaks, read = standing_breaks(data(records, "counter-breaks")), lines(recording)
    tools = json.loads((recording / "samples/tools.json").read_text(encoding="utf-8"))
    none = {"incident": incident_id, "cycles": None, "unverified": None}
    good, failed, checks, why = pair(records, source, incident_id)
    if why:
        return none | {"why": why}
    if why := next((w for w in (differs(read, tools, e) for e in (good, failed)) if w), None):
        return none | {"why": why}
    raw, tool, station = {e["eventID"]: e for e in checks}, failed[CHECK]["equipment"], failed["readPoint"]["id"].removeprefix("urn:sindri:loc:")
    good, failed = facts(good), facts(failed)
    own = [e for e in checks if e[CHECK]["equipment"] == failed["equipment"] or e["epcList"][0] == failed["asset"]]
    between = sorted(middle(good, failed, [facts(e) for e in own]), key=lambda c: (c["ended"], c["id"]))
    # a check that says it was read at another time may hide that it belongs here
    for i in sorted({c["id"] for c in between} | {c["id"] for c in middle(good, failed, [facts(as_read(read, e)) for e in own])} | {e["eventID"] for e in own if two_lines(e)}):
        if why := differs(read, tools, raw[i]):
            return none | {"why": f"{why}: {i}"}
    parts, order = against(good, failed, between)
    none |= {"goodCheck": good["id"], "failedCheck": failed["id"], "contradictions": parts + order, "notes": remarks(good, failed, between)}
    if None in (good["count"], failed["count"]):
        return none | {"why": "the count was not read"}
    first, last = span(good, failed)
    if any((b["equipment"] == failed["equipment"] or b["asset"] == failed["asset"])
           and unix(b["happenedFrom"]) <= last and unix(b["happenedTo"]) >= first for b in breaks):
        return none | {"why": "a break of the count is reported"}
    if parts:
        return none | {"why": "more than one component counted"}
    if order:
        return none | {"why": "the counts are out of order"}

    cycles, ran = failed["count"] - good["count"], runs(recording, tool, good["made"], failed["made"])
    counted = sorted((c for c in (good, *between, failed) if c["count"] is not None), key=lambda c: (c["made"], c["count"]))
    for a, b in [(good, failed), *itertools.pairwise(counted)]:
        if b["count"] < a["count"]:
            return none | {"why": "the times of the counts are in another order than the counts, and the signal cannot be held against them",
                           "contradictions": [f"{a['count']} ({a['id']}) is from before {b['count']} ({b['id']})"]}
        begun = sum(known and a["made"] < at <= b["made"] for at, _, known in ran)
        if begun > b["count"] - a["count"]:
            said = f"from {a['id']} to {b['id']} the tool counted {b['count'] - a['count']} and was seen to begin {begun} times"
            return none | {"why": "the tool ran more often than it counted", "contradictions": [said]}
    left, told = results(recording, tool), []
    for begun, ended, known in ran:
        own = [] if ended is None else [i for at, i in left if begun <= at <= ended]
        left = [x for x in left if x[1] not in own]  # one result is of one run, and of the first where two meet
        told.append({"from": begun, "to": ended, "units": cars(records, station, begun, ended), "results": own, **({} if known else {"beganBefore": True})})
    sure = [r for r in told if "beganBefore" not in r]
    numbers = {"cycles": cycles, "unexplained": cycles - sum(bool(r["results"]) for r in sure), "runsNotSeen": cycles - len(sure)}
    if doubts := unproven(good, failed, between):
        return none | {"unexplained": None, "runsNotSeen": None, "unverified": numbers | {"why": doubts}, "runs": told}
    return none | numbers | {"runs": told}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("records", type=pathlib.Path)
    p.add_argument("recording", type=pathlib.Path)
    p.add_argument("--incident", required=True)
    p.add_argument("--source", default="qms-line2")
    a = p.parse_args()
    try:
        said = answer(a.records, a.recording, a.source, a.incident)
    except Exception as e:  # whatever is wrong with the files, it is no answer
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(json.dumps(said, indent=2))
    return 0 if said["cycles"] is not None else 3 if said["unverified"] else 1


if __name__ == "__main__":
    sys.exit(main())
