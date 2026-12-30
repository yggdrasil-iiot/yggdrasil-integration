"""Physical checks, record checks and counterfactual worlds."""
from collections import Counter, defaultdict
from copy import deepcopy
from bisect import bisect_right
import csv
import re
from records import TOOLS, NAMES, NORMAL, station, session, ms, stamp, read, commands, source, render


def require(condition, message):
    if not condition:
        raise ValueError(message)


def selected(w, tool, t):
    return next((x for x in reversed(w["choices"][tool]) if x[0] <= t), [None,NORMAL,""])


def exposed(w, i):
    if i["status"] == "withdrawn":
        return set()
    tool = i["tool"]
    if i["kind"] == "tool-check":
        return {u for t,_,u,*_ in w["bolts"][tool] if i["left"] <= t <= i["right"]}
    if i["change"]:
        x = next(c for c in w["choices"][tool] if c[2] == i["change"])
    else:
        x = selected(w, tool, i["notice"])
    require(x[1] == i["program"], "wrong incident program")
    return {u for t,_,u,*_ in w["bolts"][tool] if selected(w,tool,t) == x}


def physical(w):
    visits = defaultdict(list)
    by_unit = defaultdict(list)
    for s,a,b,u in sorted(w["visits"]):
        require(re.fullmatch("[A-Z0-9]{17}",u) and w["start"] <= a < b <= w["end"], "visit")
        require(not visits[s] or visits[s][-1][1] <= a, "station collision")
        visits[s].append((a,b,u))
        by_unit[u].append((a,b,s))
    for route in by_unit.values():
        route.sort()
        require([x[2] for x in route[:2]] == ["S1","S2"], "route")
        require(all(x[1] <= y[0] for x,y in zip(route,route[1:])), "unit collision")
    for tool in TOOLS:
        runs = w["runs"][tool]
        v = visits[station(tool)]
        starts = [x[0] for x in v]
        times = [x[0] for x in runs]
        used = set()
        stop = w["start"]
        for a,b in runs:
            require(a-stop >= 2000 and b-a >= 2000 and b <= w["end"], "dwell")
            stop = b
        counts = Counter()
        last = w["start"]
        for t,end,u,p,sid,n in w["bolts"][tool]:
            r = bisect_right(times,t)-1
            j = bisect_right(starts,t)-1
            require(r >= 0 and last <= t < end <= runs[r][1], "running")
            require(j >= 0 and end <= v[j][1] and v[j][2] == u, "operator")
            used.add(r)
            last = end
            counts[sid] += 1
            require(sid == session(w,t) and n == counts[sid], "sequence")
            require(p == selected(w,tool,t)[1], "latched program")
        require(len(used) == len(runs), "empty run")
        choices = w["choices"][tool]
        require(all(w["start"] <= c[0] < w["end"] for c in choices)
                and all(x[0]<y[0] for x,y in zip(choices,choices[1:])), "choice order")
    for i in w["incidents"]:
        require(set(i["scope"]) <= by_unit.keys(), "scope")
        exposed(w,i)


def check_signals(w, path):
    index = {}
    for tool in TOOLS:
        runs = w["runs"][tool]
        changes = w["choices"][tool]
        index[tool] = ([x[0] for x in runs], [x[0] for x in changes])
    offsets = {t: w["clocks"]["plc-"+station(t).lower()][0][2] for t in TOOLS}
    with (path/"signals.csv").open(encoding="utf8", newline="") as f:
        reader = csv.reader(f)
        next(reader)
        previous = None
        for tool,name,value,src,recv,q,sid,num in reader:
            key = tool,sid,num
            if previous != key:
                previous = key
                start = w["start"] if sid=="A" else w["split"]
                t = start+(int(num)-1)*1000
                require(start <= t < w["end"] and session(w,t)==sid, "sample session")
                times,changes = index[tool]
                j = bisect_right(times,t)-1
                on = j >= 0 and w["runs"][tool][j][1] > t
                c = bisect_right(changes,t)
                p = w["choices"][tool][c-1][1] if c else NORMAL
                count = c-bisect_right(changes,start-1)
                values = dict(zip(NAMES, [str(int(on)), "42" if on else "0", p, str(count)]))
                expected = stamp(t+offsets[tool])
            require(src==expected and 0 <= ms(recv)-t <= 5000 and ms(recv)<=w["cutoff"], "signal time")
            require(q=="bad" or (q=="good" and values[name]==value), "good signal")


def signal_signature(w):
    # For a fixed sampling grid, every edge is first visible at its ceiling.
    # Preserve all counter increments and the final program at each poll.
    def tick(t):
        return (t-w["start"]+999)//1000

    signature = [w[k] for k in ("start","split","end","cutoff")]
    for tool in TOOLS:
        signature.append(tuple(map(tuple,w["clocks"]["plc-"+station(tool).lower()])))
        signature.append(tuple((tick(a),tick(b)) for a,b in w["runs"][tool]))
        changes = {}
        for n,(t,p,_) in enumerate(w["choices"][tool]):
            changes[tick(t),t<w["split"]] = (n,p)
        signature.append(tuple(changes.items()))
    signature.extend(tuple(sorted(w["plan"][k].items())) for k in ("samples","latency"))
    return tuple(signature)


def validate(w, path, replay=True, cache=None):
    physical(w)
    reuse = False
    if replay:
        if cache is not None and (w["split"]-w["start"])%1000==0:
            key = signal_signature(w)
            reuse = cache.get("key")==key and cache["bytes"]==(path/"signals.csv").read_bytes()
        for name,data in render(w,include_signals=not reuse).items():
            require((path/name).read_bytes()==data, "replay "+name)
    expected = []
    for clock, states in w["clocks"].items():
        for a,status,d in states:
            require(abs(d) <= (1000 if status=="synced" else 30000), "clock bound")
            expected.append((clock,status,stamp(a+d)))
    require([tuple(r.values()) for r in read(path,"clock")] == expected, "clock transitions")

    def receipt(r,t):
        require(t <= ms(r["receivedAt"]) <= w["cutoff"], "receipt")

    require([tuple(r.values()) for r in read(path,"equipment")] ==
            [(station(t),t,"1000","plc-"+station(t).lower(),"tool-"+station(t).lower())
             for t in TOOLS], "equipment")
    sessions = set()
    for r in read(path,"sessions"):
        tool,sid,event = r["tool"],r["session"],r["event"]
        bounds = (w["start"],w["split"]) if sid=="A" else (w["split"],w["end"])
        t = bounds[event!="start"]
        require(event in ("start","end","lost") and
                r["sourceTime"]==source(w,"plc-"+station(tool).lower(),t), "session")
        sessions.add((tool,sid,event=="start"))
        receipt(r,t)
    require(len(sessions)==16, "session coverage")
    if not replay or not reuse:
        check_signals(w,path)
        if replay and cache is not None and (w["split"]-w["start"])%1000==0:
            cache.update(key=key,bytes=(path/"signals.csv").read_bytes())
    bolts = {(tool,sid,str(n)):(t,end,p) for tool in TOOLS
             for t,end,_,p,sid,n in w["bolts"][tool]}
    for r in read(path,"tightenings"):
        tool = r["tool"]
        t,end,p = bolts[tool,r["session"],r["sequence"]]
        require(r["startedAt"]==source(w,"tool-"+station(tool).lower(),t)
                and (r["program"],r["torque"],r["result"])==(p,"42","OK"), "result")
        receipt(r,end)
    totals = {r["station"]:int(r["last"]) for r in read(path,"scan-totals")}
    require(set(totals)=={"S1","S2"}, "station totals")
    events = {}
    active = {}
    for r in read(path,"occupancy"):
        eid,prev = r["eventId"],r["replaces"]
        s,n = r["station"],int(r["scanNumber"])
        require(1<=n<=totals[s] and ms(r["receivedAt"])<=w["cutoff"],"scan bounds")
        if eid in events:
            require(events[eid]==r,"duplicate")
            continue
        require(active.get((s,n),"")==prev,"scan replacement")
        if prev:
            require(events[prev]["step"]!="cancel" and
                    events[prev]["receivedAt"]<=r["receivedAt"],"correction")
        else:
            require(r["step"]!="cancel","unmatched cancel")
        events[eid] = r
        active[s,n] = eid
    for s,last in totals.items():
        edges = [(u,step,t) for st,a,b,u in sorted(w["visits"]) if st==s
                 for step,t in (("arrive",a),("depart",b))]
        pos = 0
        for n in range(1,last+1):
            row = events.get(active.get((s,n)))
            if row and row["step"]=="cancel":
                continue
            require(pos<len(edges),"extra scan number")
            u,step,t = edges[pos]
            pos += 1
            if row:
                require((row["unit"],row["step"],row["scannedAt"])==
                        (u,step,source(w,"mes",t)),"final scan")
                receipt(row,t)
        require(pos==len(edges),"unaccounted visit")
    orders = {c:(x,tool,p,req,ok,actual,ack) for c,x,tool,p,req,ok,actual,ack in w["orders"]}
    applications = Counter()
    for x,tool,p,req,ok,actual,ack in orders.values():
        if actual is not None:
            require(ok is not None and req <= ok <= actual, "approval")
            applications[tool,actual,p,x] += 1
        if ack is not None:
            require(actual is not None and 0 <= ack-actual <= 3000, "confirmation")
    require(applications == Counter((tool,t,p,x) for tool in TOOLS
                                    for t,p,x in w["choices"][tool] if x), "applications")
    for r in commands(path):
        x,tool,p,req,ok,actual,ack = orders[r["commandId"]]
        require((x,tool,p)==(r["changeId"],r["tool"],r["program"]), "command")
        event = r["event"]
        if event=="refused":
            require(actual is None and ok is None,"refusal")
        t = dict(requested=req,approved=ok,applied=ack,refused=req+500)[event]
        require(t is not None and r["at"]==source(w,"gateway",t),"command time")
        receipt(r,t)
    reports = {}
    for r in read(path,"incidents"):
        key = r["incidentId"]
        require(ms(r["receivedAt"]) <= w["cutoff"], "report cutoff")
        if key not in reports or int(reports[key]["revision"]) < int(r["revision"]):
            reports[key] = r
    for i in w["incidents"]:
        r = reports[i["id"]]
        for field,k in (("kind","kind"),("tool","tool"),("changeId","change"),
                        ("program","program"),("status","status")):
            require(r[field]==i[k], "report identity")
        for field,k in (("suspectFrom","left"),("suspectTo","right"),("noticedAt","notice")):
            t = i[k]
            require(r[field]==(source(w,"qms",t) if t is not None else ""), "report time")
            if t is not None:
                receipt(r,t)
    require(Counter(tuple(r.values()) for r in read(path,"scope")) ==
            Counter((i["id"],u) for i in w["incidents"] for u in i["scope"]), "scope rows")


def exchange(w, unit, replacement):
    """Swap entire unobserved routes. Validation rejects any surviving scan."""
    alt = deepcopy(w)
    swap = {unit:replacement,replacement:unit}
    for v in alt["visits"]:
        v[3] = swap.get(v[3],v[3])
    for bolts in alt["bolts"].values():
        for b in bolts:
            b[2] = swap.get(b[2],b[2])
    return alt


def perturb(w, rng):
    """Vary QMS offset, latch times, run margins and unobserved decisions."""
    alt = deepcopy(w)
    offset = alt["clocks"]["qms"][0]
    new = rng.randint(-1000,1000)
    delta = offset[2]-new
    offset[0] += delta
    offset[2] = new
    for i in alt["incidents"]:
        for k in ("left","right","notice"):
            if i[k] is not None:
                i[k] += delta
        for row in alt["plan"]["reports"][i["id"]]:
            for k in (1,2,3):
                if row[k] is not None:
                    row[k] += delta
    for tool in TOOLS:
        for run in alt["runs"][tool]:
            # Keep the same set of one-second samples inside each run.
            run[0] += rng.randint(0,min(200,(-run[0])%1000))
            run[1] += rng.randint(0,min(200,(-run[1])%1000))
        for bolt in alt["bolts"][tool]:
            bolt[1] = bolt[0]+rng.randint(50,350)
        for choice in alt["choices"][tool]:
            if not choice[2] and choice[0]%1000 == 400:
                choice[0] += rng.randint(-40,0)
    for order in alt["orders"]:
        cid,x,tool,p,req,ok,actual,ack = order
        if actual is not None and ack is None and rng.randrange(2):
            next(c for c in alt["choices"][tool] if c[2]==x)[2] = ""
            order[6] = None
        elif ack is not None:
            c = next(c for c in alt["choices"][tool] if c[2]==x)
            c[0] = order[6] = actual+rng.randint(-40,40)
    return alt

