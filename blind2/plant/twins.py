"""Physical checks, record checks and counterfactual worlds."""
from collections import Counter, defaultdict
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
        return {u for t,_,u,*_ in w["bolts"][tool] if i["left"] < t <= i["right"]}
    if i["change"]:
        x = next(c for c in w["choices"][tool] if c[2] == i["change"])
    else:
        x = selected(w, tool, i["notice"])
    require(x[1] == i["program"], "wrong incident program")
    return {u for t,_,u,*_ in w["bolts"][tool] if selected(w,tool,t) == x}


def physical(w):
    require(w["start"]<w["split"]<w["end"]<=w["cutoff"],"shift bounds")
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
        previous = -10**18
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
            require(t-previous>=1500,"start spacing")
            previous = t
            last = end
            counts[sid] += int(n is not None)
            require(sid == session(w,t) and (n is None or n == counts[sid]), "sequence")
            require(p == selected(w,tool,t)[1], "latched program")

        choices = w["choices"][tool]
        require(all(w["start"] <= c[0] < w["end"] for c in choices)
                and all(x[0]<y[0] for x,y in zip(choices,choices[1:])), "choice order")
    for i in w["incidents"]:
        require(len(set(i["scope"]))==len(i["scope"]) and
                set(i["scope"]) <= by_unit.keys(), "scope")
        if i["kind"]=="tool-check":
            require(w["start"]<=i["left"]<=i["right"]<=w["end"],"check order")
        else:
            require(w["start"]<=i["notice"]<=w["end"],"discovery time")
        exposed(w,i)


def check_breach(w,alt):
    """Check the concealed run or the time span of the substituted counter."""
    for i,h in zip(w["incidents"],alt["incidents"],strict=True):
        tool = i["tool"]
        hidden = (exposed(w,i)-exposed(alt,h)).intersection(i["scope"])
        require(hidden,"no scoped false release")
        if w["breach"]=="vanish":
            runs = [(a,b) for a,b in w["runs"][tool] if a<=i["anchor"]<b]
            require(len(runs)==1 and list(runs[0]) not in alt["runs"][tool],"vanished run")
            a,b = runs[0]
            starts = [r for r in w["bolts"][tool] if a<=r[0]<b]
            require(len(starts)==1 and starts[0][2] in hidden and starts[0][5] is None
                    and starts[0] not in alt["bolts"][tool],"vanished work")
            continue
        check = i["kind"]=="tool-check"
        field = "left" if check else "notice"
        reported = w["plan"]["reports"][i["id"]][-1][1 if check else 3]
        ticks = ([b[0] for b in w["bolts"][tool] if b[5] is not None] if check
                 else [c[0] for c in w["choices"][tool]])
        changes = [t for t in ticks if i[field]<t<=h[field]]
        require(changes and session(w,i[field])==session(w,h[field]),"unchanged pointer")
        if "far" in i["difficulty"]:
            require(changes[-1]>reported+30000,"far counter fits clock")
        else:
            require(len(changes)==1 and abs(h[field]-reported)<=30000,"near counter")
            if check:
                pulls = [b[0] for b in w["bolts"][tool] if i[field]<b[0]<=h[field]]
                require(pulls==changes,"near pull mismatch")


def check_signals(w, path):
    index = {}
    for tool in TOOLS:
        runs = w["runs"][tool]
        changes = w["choices"][tool]
        index[tool] = ([x[0] for x in runs], [x[0] for x in changes])
    starts = {t:[b[0] for b in w["bolts"][t]] for t in TOOLS}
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
                k = bisect_right(starts[tool],t)
                active = k and w["bolts"][tool][k-1][1]>t
                values = dict(zip(NAMES, [str(int(on)), "42" if active else "0", p, str(count)]))
                expected = stamp(t+offsets[tool])
            require(src==expected and 0 <= ms(recv)-t <= 5000 and ms(recv)<=w["cutoff"], "signal time")
            require(q=="bad" or (q=="good" and values[name]==value), "good signal")


    if (path/"pulls.csv").exists():
        for row in read(path,"pulls"):
            tool,sid = row["tool"],row["session"]
            start = w["start"] if sid=="A" else w["split"]
            t = start+(int(row["sequence"])-1)*1000
            require(start<=t<w["end"] and session(w,t)==sid and
                    row["sourceTime"]==stamp(t+offsets[tool]) and
                    0<=ms(row["receivedAt"])-t<=5000 and ms(row["receivedAt"])<=w["cutoff"],"pull time")
            count = bisect_right(starts[tool],t)-bisect_right(starts[tool],start-1)
            require(row["quality"]=="bad" or (row["quality"]=="good" and
                    int(row["count"])==count),"pull count")


def check_pointers(w,path):
    if not (path/"pointers.csv").exists():
        return
    full = (path/"pulls.csv").exists()
    wanted = {}
    for i in w["incidents"]:
        tool = i["tool"]
        if i["kind"]=="tool-check":
            values = []
            for t in (i["left"],i["right"]):
                sid = session(w,t)
                before = [b for b in w["bolts"][tool] if b[0]<=t and b[4]==sid]
                values.extend([sid,str(max((b[5] or 0 for b in before),default=0)),
                               str(len(before)) if full else ""])
            values.extend(["",""])
        else:
            choices = w["choices"][tool]
            choice = (next(c for c in choices if c[2]==i["change"]) if i["change"]
                      else selected(w,tool,i["notice"]))
            sid = session(w,choice[0])
            start = w["start"] if sid=="A" else w["split"]
            values = [""]*6+[sid,str(1+sum(start<=c[0]<choice[0] for c in choices))]
        wanted[i["id"]] = values
    rows = list(read(path,"pointers"))
    require(len(rows)==len(wanted) and {r["incidentId"]:list(r.values())[1:] for r in rows}==wanted,"pointer")


def validate(w, path, replay=True, pointer_world=None):
    from records import bundle
    physical(w)
    if replay:
        for name,data in bundle(render(w),path.parent.name).items():
            require((path/name).read_bytes()==data, "replay "+name)
    check_pointers(pointer_world or w,path)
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
    check_signals(w,path)
    bolts = {(tool,sid,str(n)):(t,end,p) for tool in TOOLS
             for t,end,_,p,sid,n in w["bolts"][tool] if n is not None}
    copies = Counter()
    for r in read(path,"tightenings"):
        tool = r["tool"]
        copies[tool,r["session"],r["sequence"]] += 1
        require(copies[tool,r["session"],r["sequence"]]<=2,"too many results")
        t,end,p = bolts[tool,r["session"],r["sequence"]]
        clock = "tool-"+station(tool).lower()
        status = next(state for a,state,_ in reversed(w["clocks"][clock]) if a<=t)
        require(abs(ms(r["startedAt"])-t)<=(1000 if status=="synced" else 30000),
                "result clock bound")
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
            require(abs(ms(r[field])-t)<=30000 if t is not None else not r[field], "report time")
            if t is not None:
                receipt(r,t)
    require(Counter(tuple(r.values()) for r in read(path,"scope")) ==
            Counter((i["id"],u) for i in w["incidents"] for u in i["scope"]), "scope rows")
