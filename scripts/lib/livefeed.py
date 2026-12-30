"""Turns a recording of the running products into the files of blind/SPEC.md, so that lib/inquiry.py is asked the same way there.

What stands for what: the reader's number of a scan is Sindri's visitSeq (two scans a visit); the running signal is what Muninn read of the
tool, the selected program what its other Muninn read of the joining process, each with the number of its message; a tightening is a result event
of the tool, which in this simulator names the moment it ended and the program selected then; the commands are Heimdall's ledger."""

import csv
import datetime

from e15 import instant, read_lines

STATION, TOOL, SESSION = "synthetic-site:line2:station1", "synthetic-site:line2:station1:nutrunner1", "A"
CLOCKS = ("plc", "tool", "mes", "gateway", "qms")  # all on the one machine that ran the products
EVENT = {"reserved": "approved", "applied": "applied", "denied": "refused"}


def iso(at):
    return datetime.datetime.fromtimestamp(at / 1000, datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def unix(text):
    return round(instant(text).timestamp() * 1000)


def numbered(messages):
    """The messages of a device with the wrapped sequence number of Sparkplug counted on."""
    n = before = None
    for m in messages:
        n = m["seq"] if n is None else n + (m["seq"] - before) % 256
        before = m["seq"]
        yield n + 1, m


def convert(recording, out, asked):
    """asked: the incidents about a wrong program, as rows of incidents.csv."""
    import json
    out.mkdir(parents=True)

    def table(name, head, rows):
        with open(out / f"{name}.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(head.split(","))
            w.writerows(rows)

    topic = lambda name, device: [x["value"] for p in sorted((recording / "capture" / name).glob("*.jsonl")) for x in read_lines(p) if x["key"] == device]
    signal = "tool,signal,value,sourceTime,receivedAt,quality,session,sequence"

    def readings(messages, names, when):
        for n, m in numbered(messages):
            for x in m["members"]:
                if x["metric"] in names:
                    value = x["value"] if not isinstance(x["value"], bool) else int(x["value"])
                    yield TOOL, names[x["metric"]], value, iso(x[when]), iso(m["bridgeReceivedAt"]), "good" if x["quality"] == 192 else "bad", SESSION, n

    running, joining = topic("ot.messages", TOOL), read_lines(recording / "samples/joining.messages.jsonl")
    table("signals", signal, readings(running, {"Running": "Running", "Torque": "Torque"}, "sourceTs"))
    # The source time of a selection is when it was made; the value was read, and true, at the server's time.
    table("selections", signal, readings(joining, {"SelectedJoiningProcessId": "Program", "SelectionCount": "SelectionCount"}, "serverTs"))
    begun = min(m["birthPublishTs"] for m in (*running, *joining))
    table("sessions", "tool,session,event,sourceTime,receivedAt", [(TOOL, SESSION, "start", iso(begun), iso(begun))])
    table("equipment", "station,tool,periodMs,signalClock,resultClock", [(STATION, TOOL, 500, "plc", "tool")])
    table("clock", "clock,status,at", [(c, "synced", iso(begun - 60_000)) for c in CLOCKS])

    results = []
    for m in topic("ot.messages", TOOL + "-joining"):
        if m.get("recordKind") == "joining-result":
            of = {x["metric"]: x for x in m["members"]}
            results.append((TOOL, SESSION, of["SequenceNumber"]["value"], iso(of["ResultId"]["sourceTs"]), iso(m["bridgeReceivedAt"]), of["ProgramId"]["value"], of["Torque"]["value"], ""))
    table("tightenings", "tool,session,sequence,startedAt,receivedAt,program,torque,result", results)

    scans = [x["data"] for x in read_lines(recording / "sindri/occupancy.jsonl")]
    here = [d for d in scans if d["readPoint"] == STATION]
    step = lambda d: "arrive" if d["bizStep"].endswith("arriving") else "depart"
    table("occupancy", "eventId,unit,station,step,scannedAt,receivedAt,replaces,scanNumber",
          [(d["eventId"], d["unitId"], STATION, step(d), iso(d["eventTime"]), iso(max(d["recordTime"], d["eventTime"])), "", 2 * d["visitSeq"] - (step(d) == "arrive")) for d in here])
    table("scan-totals", "station,last", [(STATION, 2 * max(d["visitSeq"] for d in here))])

    with open(out / "commands.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for p in sorted((recording / "ledger/commands").rglob("*.jsonl")):
            for e in (x["event"] for x in read_lines(p)):
                at = iso(unix(e["at"]))
                f.write(json.dumps({"commandId": e["cmdId"], "changeId": e["cmdId"], "tool": TOOL, "program": e["value"], "event": EVENT[e["outcome"]], "at": at, "receivedAt": at}) + "\n")

    checks = [x for x in topic("quality.incidents", TOOL)]
    incidents = [(c["incidentId"], c["revision"], "tool-check", TOOL, iso(c["suspectFrom"]), iso(c["suspectTo"]), "", "", "", c["status"], iso(max(c["revisionEventTime"], c["suspectTo"]) + 1000)) for c in checks]
    table("incidents", "incidentId,revision,kind,tool,suspectFrom,suspectTo,changeId,program,noticedAt,status,receivedAt", incidents + asked)
    units = sorted({d["unitId"] for d in here})
    table("scope", "incidentId,unit", [(i, u) for i in sorted({r[0] for r in incidents + asked}) for u in units])
