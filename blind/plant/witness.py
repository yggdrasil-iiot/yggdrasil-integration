"""Search for complete feasible histories. Guesses never imply necessity."""
from collections import defaultdict
from copy import deepcopy

from records import TOOLS, commands, ms, read, station
from twins import validate, exposed


def reconstruct(path, evidence):
    tracks = evidence.tracks
    # Try piecewise constant offsets with transitions on minute boundaries.
    clocks = {}
    for r in read(path,"clock"):
        t = ms(r["at"])
        a = (t+30000)//60000*60000
        clocks.setdefault(r["clock"],[]).append([a,r["status"],t-a])

    def real(c, value):
        if value:
            t = ms(value)
            return next(t-d for a,_,d in reversed(clocks[c]) if t-d>=a)

    sessions = list(read(path,"sessions"))
    start,split,end = sorted({real("plc-"+station(r["tool"]).lower(),r["sourceTime"])
                              for r in sessions})
    plan = dict(scans=[],events=[],reports={},results={},samples={},latency={},
                lost=[r["tool"] for r in sessions if r["event"]=="lost"],
                totals={r["station"]:int(r["last"]) for r in read(path,"scan-totals")})
    w = dict(start=start,split=split,end=end,cutoff=end+300000,clocks=clocks,
             plan=plan,visits=[],orders=[],incidents=[],choices={t:[] for t in TOOLS},
             runs={t:[] for t in TOOLS},bolts={t:[] for t in TOOLS})
    scope = defaultdict(list)
    for r in read(path,"scope"):
        scope[r["incidentId"]].append(r["unit"])
    info = {}
    for r in read(path,"incidents"):
        key = r["incidentId"]
        info[key] = r
        plan["reports"].setdefault(key,[]).append([int(r["revision"]),
            real("qms",r["suspectFrom"]),real("qms",r["suspectTo"]),
            real("qms",r["noticedAt"]),r["status"],ms(r["receivedAt"])])
    for key,r in info.items():
        _,a,b,n,status,_ = max(plan["reports"][key])
        w["incidents"].append(dict(id=key,tool=r["tool"],scope=scope[key],kind=r["kind"],
            program=r["program"],change=r["changeId"],left=a,right=b,notice=n,status=status))

    for r in read(path,"occupancy"):
        t = real("mes",r["scannedAt"])
        plan["scans"].append([r["eventId"],r["unit"],r["station"],r["step"],t,
                              ms(r["receivedAt"])-t,r["replaces"],int(r["scanNumber"])])
    orders = defaultdict(dict)
    for r in commands(path):
        t = real("gateway",r["at"])
        key = r["commandId"],r["changeId"],r["tool"],r["program"]
        plan["events"].append([*key,r["event"],t,ms(r["receivedAt"])-t])
        orders[key][r["event"]] = t

    # Read count increments as candidate panel selections, then match confirmations.
    polls = {tool:{} for tool in TOOLS}
    for tool,rows in evidence.samples.items():
        for _,_,sid,num,poll in rows:
            t = (start if sid=="A" else split)+(num-1)*1000
            polls[tool][t] = poll
            recv,q = evidence.polls[tool][sid,num]
            lag = recv-t
            if lag==4900:
                plan["samples"][tool+str(t)] = "lag"
            else:
                plan["latency"][tool] = lag
            if q=="bad":
                plan["samples"][tool+str(t)] = "bad"
    for tool in TOOLS:
        for t in range(start,end,1000):
            if t in (start,split):
                count = 0
            poll = polls[tool].get(t)
            if not poll:
                plan["samples"][tool+str(t)] = "gap"
            elif "SelectionCount" not in poll:
                plan["samples"][tool+str(t)] = "partial"
            else:
                new = int(poll["SelectionCount"])
                for k in range(new-count):
                    w["choices"][tool].append([t-700+k*100,poll["Program"],""])
                count = new
    for (cid,x,tool,p),events in orders.items():
        ack = events.get("applied")
        actual = None
        if ack:
            c = next(c for c in w["choices"][tool] if ack-3000<=c[0]<=ack and c[1]==p and not c[2])
            c[2] = x
            actual = c[0]
        w["orders"].append([cid,x,tool,p,events["requested"],events.get("approved"),actual,ack])

    results = defaultdict(dict)
    for r in read(path,"tightenings"):
        tool = r["tool"]
        t = real("tool-"+station(tool).lower(),r["startedAt"])
        results[tool,r["session"]][int(r["sequence"])] = (t,r["program"])
        plan["results"].setdefault(tool+str(t),[]).append(ms(r["receivedAt"])-t)
    groups = defaultdict(list)
    for tool in TOOLS:
        for sid in ("A","B"):
            rows = results[tool,sid]
            for n in range(1,max(rows)+1):
                if n in rows:
                    t,p = rows[n]
                else:
                    a,p = rows[n-1]
                    t = (a+rows[n+1][0])//2
                    plan["results"][tool+str(t)] = []
                bolt = [t,t+250,None,p,sid,n]
                w["bolts"][tool].append(bolt)
                if not groups[tool] or t-groups[tool][-1][-1][0]>10000:
                    groups[tool].append([])
                groups[tool][-1].append(bolt)
        w["runs"][tool] = [[g[0][0]-1200,g[-1][0]+1400] for g in groups[tool]]

        for choice in w["choices"][tool]:
            t,p,x = choice
            if not x:
                # Move a panel change later within the poll gap if a start
                # still latched the previous program.
                for bolt in w["bolts"][tool]:
                    if t<=bolt[0]<(t//1000+1)*1000 and bolt[3]!=p:
                        choice[0] = bolt[0]+1

    # Try one run per tool per visit and a common order at the two stations.
    visible = {r[3] for track in tracks.values() for r in track if r}
    unseen = [u for units in scope.values() for u in sorted(set(units)-visible)]
    for s,track in tracks.items():
        names = iter(unseen)
        left,right = [groups[t] for t in TOOLS if station(t)==s]
        for arr,dep,g,h in zip(track[::2],track[1::2],left,right,strict=True):
            bolts = g+h
            unit = (arr or dep)[3] if arr or dep else next(names)
            a = arr[0]+1000-clocks["mes"][0][2] if arr else min(b[0] for b in bolts)-100
            b = dep[0]+1000-clocks["mes"][0][2] if dep else max(b[1] for b in bolts)+100
            w["visits"].append([s,a,b,unit])
            for bolt in bolts:
                bolt[2] = unit
    return w


def vary(base, tracks, offset):
    w = deepcopy(base)
    clock = w["clocks"]["qms"][0]
    delta = clock[2]-offset
    clock[0] += delta
    clock[2] = offset
    for i in w["incidents"]:
        for field in ("left","right","notice"):
            if i[field] is not None:
                i[field] += delta
        for report in w["plan"]["reports"][i["id"]]:
            for k in (1,2,3):
                if report[k] is not None:
                    report[k] += delta
    for choices in w["choices"].values():
        for first,second in zip(choices,choices[1:]):
            if first[2] and second[0]==first[0]+100 and first[1]==second[1]:
                second[0] += 50 if offset>0 else -50
    if offset>0:
        visible = {r[3] for track in tracks.values() for r in track if r}
        swap = {}
        for i in w["incidents"]:
            hidden = sorted(set(i["scope"])-visible)
            swap.update(zip(hidden,reversed(hidden)))
        for v in w["visits"]:
            v[3] = swap.get(v[3],v[3])
        for bolts in w["bolts"].values():
            for bolt in bolts:
                bolt[2] = swap.get(bolt[2],bolt[2])
    return w


def certificates(path, evidence):
    try:
        base = reconstruct(path,evidence)
    except (ValueError,KeyError,StopIteration,IndexError):
        return
    cache = {}
    for offset in (-1000,1000):
        w = vary(base,evidence.tracks,offset)
        try:
            validate(w,path,cache=cache)
        except (ValueError,KeyError,StopIteration,IndexError):
            continue
        yield offset,{(i["id"],u):u in hits for i in w["incidents"]
                      for hits in [exposed(w,i)] for u in i["scope"]}
