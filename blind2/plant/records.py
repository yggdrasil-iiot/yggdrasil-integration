"""Wire format and rendering of a frozen observation plan."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache

HEAD = dict(
    equipment="station,tool,periodMs,signalClock,resultClock",
    signals="tool,signal,value,sourceTime,receivedAt,quality,session,sequence",
    sessions="tool,session,event,sourceTime,receivedAt",
    tightenings="tool,session,sequence,startedAt,receivedAt,program,torque,result",
    occupancy="eventId,unit,station,step,scannedAt,receivedAt,replaces,scanNumber",
    **{"scan-totals":"station,last"},
    incidents="incidentId,revision,kind,tool,suspectFrom,suspectTo,changeId,program,noticedAt,status,receivedAt",
    clock="clock,status,at", scope="incidentId,unit",
    pulls="tool,count,sourceTime,receivedAt,quality,session,sequence",
    pointers="incidentId,fromSession,fromSequence,fromPulls,toSession,toSequence,toPulls,session,selectionCount",
    truth="shift,incidentId,unit,truth,possible_base,possible_pulls,possible_pointers,possible_full,difficulty")
TOOLS = ("T11", "T12", "T21", "T22")
NAMES = ("Running", "Torque", "Program", "SelectionCount")
BASE = datetime(2026, 3, 2, 6, tzinfo=timezone.utc)
NORMAL = "TP-10"
WRONG = "TP-90"


def station(tool):
    return "S" + tool[1]


@lru_cache(100000)
def stamp(t):
    return (BASE + timedelta(milliseconds=t)).isoformat(timespec="milliseconds")[:-6] + "Z"


@lru_cache(100000)
def ms(s):
    d = datetime.fromisoformat(s) - BASE
    return (d.days * 86400 + d.seconds) * 1000 + d.microseconds // 1000


def read(path, name):
    with (path / (name + ".csv")).open(encoding="utf8", newline="") as f:
        yield from csv.DictReader(f)


def commands(path):
    with (path / "commands.jsonl").open(encoding="utf8") as f:
        yield from map(json.loads, f)


def csv_bytes(name, rows):
    out = io.StringIO(newline="")
    out.write(HEAD[name] + "\n")
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue().encode()


def source(w, clock, t):
    offset = next(d for a, state, d in reversed(w["clocks"][clock]) if a <= t)
    if clock.startswith("tool-"):
        offset = w.get("result_offsets",{}).get(clock+str(t),offset)
    return stamp(t + offset)


def session(w, t):
    return "B" if t >= w["split"] else "A"


def samples(w, tool):
    runs = w["runs"][tool]
    changes = w["choices"][tool]
    r = c = j = 0
    bolts = w["bolts"][tool]
    p = NORMAL
    for sid, start, end in spans(w):
        base = c
        first = sum(b[0]<start for b in bolts)
        for n, t in enumerate(range(start, end, 1000), 1):
            while r < len(runs) and runs[r][1] <= t:
                r += 1
            while c < len(changes) and changes[c][0] <= t:
                p = changes[c][1]
                c += 1
            on = r < len(runs) and runs[r][0] <= t
            while j<len(bolts) and bolts[j][0]<=t:
                j += 1
            torque = 42 if j and bolts[j-1][1]>t else 0
            yield sid, n, t, (int(on), torque, p, c - base, j-first)


def spans(w):
    return [("A", w["start"], w["split"]), ("B", w["split"], w["end"])]


def signals(w, pulls):
    plan = w["plan"]
    for tool in TOOLS:
        plc = "plc-" + station(tool).lower()
        for sid, n, t, values in samples(w, tool):
            edit = plan["samples"].get(tool + str(t), "")
            if edit == "gap":
                continue
            src = source(w, plc, t)
            recv = stamp(t + (4900 if edit == "lag" else plan["latency"][tool]))
            pulls.append((tool,values[-1],src,recv,"good",sid,n))
            for name, v in zip(NAMES, values):
                if edit == "partial" and name == "SelectionCount":
                    continue
                bad = edit == "bad" and name == "Running"
                yield tool, name, 1-v if bad else v, src, recv, "bad" if bad else "good", sid, n


def render(w, include_signals=True):
    plan = w["plan"]
    data = {k: [] for k in HEAD if k not in ("truth", "signals")}
    for clock, states in w["clocks"].items():
        for t, status, d in states:
            data["clock"].append([clock, status, stamp(t+d)])
    for tool in TOOLS:
        s = station(tool)
        plc, result = "plc-"+s.lower(), "tool-"+s.lower()
        data["equipment"].append([s, tool, 1000, plc, result])
        for sid, a, b in spans(w):
            for event, t in (("start", a), ("lost" if sid == "A" and tool in plan["lost"] else "end", b)):
                data["sessions"].append([tool, sid, event, source(w, plc, t), stamp(t+400)])
        for t, end, unit, p, sid, seq in w["bolts"][tool]:
            if seq is None:
                continue
            for delay in plan["results"].get(tool+str(t), [900]):
                data["tightenings"].append([tool, sid, seq, source(w, result, t),
                                            stamp(t+delay), p, 42, "OK"])
    data["scan-totals"] = sorted(plan["totals"].items())
    for eid, u, s, step, t, delay, prev, number in plan["scans"]:
        data["occupancy"].append([eid, u, s, step, source(w, "mes", t), stamp(t+delay), prev, number])
    events = []
    for cid, change, tool, p, event, t, delay in plan["events"]:
        events.append(dict(commandId=cid, changeId=change, tool=tool, program=p,
                           event=event, at=source(w, "gateway", t), receivedAt=stamp(t+delay)))
    for i in w["incidents"]:
        key = i["id"]
        data["pointers"].append(pointer(w,i))
        data["scope"].extend([key, u] for u in i["scope"])
        for rev, a, b, notice, status, recv in plan["reports"][key]:
            def q(t):
                return stamp(t) if t is not None else ""
            data["incidents"].append([key, rev, i["kind"], i["tool"], q(a), q(b),
                                      i["change"], i["program"], q(notice), status, stamp(recv)])
    for k, col in (("occupancy", 5), ("tightenings", 4), ("incidents", 10)):
        data[k].sort(key=lambda row: row[col])
    files = {k+".csv": csv_bytes(k, rows) for k, rows in data.items()}
    if include_signals:
        # Signal fields in this format are simple identifiers, numbers and UTC times.
        body = "".join(f"{t},{name},{v},{src},{recv},{q},{sid},{n}\n"
                       for t,name,v,src,recv,q,sid,n in signals(w,data["pulls"]))
        files["pulls.csv"] = csv_bytes("pulls",data["pulls"])
        files["signals.csv"] = (HEAD["signals"]+"\n"+body).encode()
    events.sort(key=lambda e: e["receivedAt"])
    files["commands.jsonl"] = "".join(json.dumps(e)+"\n" for e in events).encode()
    return files


BUNDLES = ("base", "pulls", "pointers", "full")


def pointer(w, i):
    tool = i["tool"]
    def at(t):
        sid = session(w,t)
        bolts = [b for b in w["bolts"][tool] if b[4]==sid and b[0]<=t]
        return [sid, sum(b[5] is not None for b in bolts), len(bolts)]
    if i["kind"]=="tool-check":
        return [i["id"], *at(i["left"]), *at(i["right"]), "", ""]
    choices = w["choices"][tool]
    t = (next(c[0] for c in choices if c[2]==i["change"]) if i["change"]
         else max(c[0] for c in choices if c[0]<=i["notice"]))
    sid = session(w,t)
    return [i["id"], *[""]*6, sid, sum(session(w,c[0])==sid and c[0]<=t for c in choices)]


def bundle(files, name):
    result = files.copy()
    if name in ("base","pointers"):
        result.pop("pulls.csv")
    if name in ("base","pulls"):
        result.pop("pointers.csv")
    elif name=="pointers":
        rows = csv.reader(io.StringIO(result["pointers.csv"].decode()))
        next(rows)
        result["pointers.csv"] = csv_bytes("pointers", [r[:3]+[""]+r[4:6]+[""]+r[7:] for r in rows])
    return result
