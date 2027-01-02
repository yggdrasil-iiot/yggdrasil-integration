"""Independent replay of the complete shift. Reject even with python -O."""
from collections import defaultdict
from copy import deepcopy
from records import HEAD, SETS, TOOLS, rows, ts, sec, station, render, bundle


def require(ok, *why):
    if not ok:
        raise ValueError(why)


def window(w,i):
    f=next(c for c in w.checks if c.id==i.fail)
    for c in reversed(w.checks[:w.checks.index(f)]):
        if c.withdrawn or (c.tool!=f.tool and c.asset!=f.asset):
            continue
        if (c.tool,c.asset)!=(f.tool,f.asset):
            break
        if c.outcome=="passed":
            return c.a,f.b
    return w.start,f.b


def affected(w,i,u):
    a,b=window(w,i)
    return not i.withdrawn and any(r.tool==i.tool and a<=x<=b and v==u
        for r in w.runs for x,v,_,_ in r.bolts)


def physical(w):
    require((w.final or (w.end-w.start>=7200 and len(w.cases)>=6))
            and 0<w.end-w.start<=21600 and 1<=len(w.cases)<=20,"shift")
    for t in TOOLS:
        require(w.start<w.first[t]<w.last[t]<w.end,"session boundaries")
    for x,t,*_ in w.changes:
        require(w.first[t]<=x<w.last[t],"component time")
    visits={}
    last={}
    route=defaultdict(list)
    for s,a,b,u in sorted(w.visits):
        require(last.get(s,w.start)<=a<b<=w.end,"occupancy",s,a,b)
        last[s]=b
        visits[s,u]=(a,b)
        route[u].append((a,s,b))
    for trip in route.values():
        require(len(trip)==2 and trip[0][1]=="S1" and trip[1][1]=="S2"
                and trip[0][2]<=trip[1][0],"route",trip)
    last={}
    checks={}
    for c in w.checks:
        require(c.id not in checks and w.start<=c.a<c.b<w.end and 10<=c.b-c.a<=60,"check",c)
        for key in (c.tool,c.asset):
            require(last.get(key,-1)<c.a,"check overlap")
            last[key]=c.b
        checks[c.id]=c
        require(abs(c.start-c.a)<=30 and abs(c.end-c.b)<=30 and
                w.first[c.tool]<=c.sample<=c.read<w.last[c.tool] and max(c.b,c.read)<=w.delays[c.id]<=w.end,"clock",c)
        wrong=c.read>=c.a if c.outcome=="passed" else c.read<=c.b
        require(wrong==(w.breach=="order" and any(
            (i.side=="pass" and i.good==c.id) or (i.side=="fail" and i.fail==c.id)
            for i in w.cases)),"read order",c)
    ends={}
    bolts={}
    tested=defaultdict(int)
    intervals={t:[(c.a,c.b) for c in w.checks if c.tool==t] for t in TOOLS}
    for r in sorted(w.runs,key=lambda r:r.a):
        t=r.tool
        require(ends.get(t,w.first[t])+2<=r.a<=r.b-2 and r.b<=w.last[t]-2,"run",r)
        ends[t]=r.b
        if r.jig:
            c=checks[r.jig]
            require(not r.bolts and c.tool==t and c.a<=r.a<r.b<=c.b,"jig")
            tested[r.jig]+=1
        require(len({v for _,v,_,_ in r.bolts})<=1,"mixed run")
        for x,v,_,delay in r.bolts:
            a,b=visits[station(t),v]
            require(max(a,r.a)<=x<x+.25<=min(b,r.b) and x-bolts.get(t,-2)>=1.5
                    and delay>=.25 and x+delay<=w.end,"tightening",r)
            bolts[t]=x
            require(all(x+.25<start or x>end for start,end in intervals[t]),"on jig",r)
    require(tested.keys()==checks.keys() and max(tested.values())<=3,"jig count")
    for i in w.cases:
        f=checks[i.fail]
        require(f.tool==i.tool and f.outcome=="failed" and not f.withdrawn,"incident")
        stop=min((c.a for c in w.checks if c.tool==i.tool and not c.withdrawn
                  and c.outcome=="passed" and c.a>f.b),default=w.end)
        require(len(i.scope)==len(set(i.scope)) and all((station(i.tool),u) in visits for u in i.scope),"scope")
        require(not any(f.b<x<stop and u in i.scope for r in w.runs if r.tool==i.tool
                        for x,u,_,_ in r.bolts),"post-failure scope",i.id)


def audit(w,public,*,repaired=False):
    physical(w)
    full=public["collected"]
    for name in SETS:
        files=public[name]
        expected=set(HEAD)-{"truth"}
        if name!="collected":
            expected.remove("cycles")
        if name=="hand":
            expected.remove("breaks")
        require(set(files)==expected,"files")
        for k,buf in files.items():
            require(buf.startswith((HEAD[k]+"\n").encode()) and b"\r" not in buf,"format")
            if k!="checks":
                require(buf==full[k],"shared files")
        for a,b in zip(rows(files,"checks"),rows(full,"checks"),strict=True):
            for j,key in enumerate(b):
                hide=(name=="hand" and j>=9) or (name=="stamped" and 10<=j<=12)
                require(a[key]==("" if hide else b[key]),"mask")
    def table(k):
        return [tuple(r.values()) for r in rows(full,k)]
    require(table("equipment")==[(station(t),t,"1000","plc-"+station(t).lower(),
                                  "tool-"+station(t).lower()) for t in TOOLS],"equipment")
    states=defaultdict(list)
    for clock,status,x in table("clock"):
        states[clock].append((sec(x),status))
    require(set(states)=={"mes","plc-s1","plc-s2","tool-s1","tool-s2"},"clocks")
    for clock,events in states.items():
        initial=w.initial[clock]
        require(w.start<initial<min(w.first.values()),"initial state")
        expected=[(sec(w.stamp(clock,initial)),"synced")]
        end=initial
        for c,a,b in w.drift:
            if clock==c:
                require(end<a<b<w.end,"clock transition")
                end=b
                expected.extend([(sec(w.stamp(c,a)),"unsynced"),(sec(w.stamp(c,b)),"synced")])
        require(sorted(events)==sorted(expected),"clock state")
        for x,error in enumerate(w.errors[clock],w.start):
            if abs(error)>1:
                require(abs(error)<=30 and any(c==clock and a<=x<b for c,a,b in w.drift),"error")
    for (clock,x),error in w.overrides.items():
        require(abs(error)<= (30 if any(c==clock and a<=x<b for c,a,b in w.drift) else 1),"jump")
    for k,fields in [("occupancy",[5]),("checks",[7,8]),("incidents",[5]),("breaks",[6]),
                     ("sessions",[4]),("tightenings",[4]),("clock",[2])]:
        require(all(w.start<sec(r[j])<=w.end for r in table(k) for j in fields if r[j]),"boundary",k)
    scans=[]
    totals=[]
    for s in ("S1","S2"):
        n=0
        for st,a,b,u in sorted(w.visits):
            if st==s:
                for x,step in [(a,"arrive"),(b,"depart")]:
                    n+=1
                    if (s,x) not in w.missing:
                        eid=w.events[s,x,0]
                        prev=""
                        delay=w.delays[s][x-w.start]
                        require(delay>=0,"scan arrival")
                        for j in range(w.corrections.get((s,x),0),0,-1):
                            wrong,unit,lag=w.events[s,x,j]
                            scans.append((wrong,unit,s,step,w.stamp("mes",x),ts(x+delay+lag),prev,str(n)))
                            prev=wrong
                        scans.append((eid,u,s,step,w.stamp("mes",x),ts(x+delay),prev,str(n)))
        totals.append((s,str(n)))
    occupancy=table("occupancy")
    by_id={r[0]:r for r in occupancy}
    require(len(by_id)==len(occupancy),"duplicate event")
    for r in occupancy:
        if r[6]:
            parent=by_id.get(r[6])
            require(parent and parent[2]==r[2] and parent[7]==r[7],"correction station or number")
    require(occupancy==sorted(scans,key=lambda r:(r[5],r)) and table("scan-totals")==totals,"scans")
    sessions=[]
    results=[]
    # Replay in physical order, indexing the published session blocks by name.
    def streams(k):
        from itertools import groupby
        lines=full[k].decode().splitlines()[1:]
        blocks={}
        for sid,group in groupby(lines,key=lambda line:line.rsplit(",",2)[1]):
            require(sid not in blocks,"duplicate session block")
            blocks[sid]=iter(list(group))
        require(list(blocks)==[sid for t in TOOLS for sid in sorted(w.names[t])],"session order")
        return blocks
    signals,cycles=streams("signals"),streams("cycles")
    readings={}
    violations=[]
    reports=[]
    for t in TOOLS:
        part=t+"-0"
        values={part:1000}
        delta=0
        runs={r.a:r for r in w.runs if r.tool==t}
        changes={x:(p,d,report) for x,tool,p,d,report in w.changes if tool==t}
        need={int(x) for c in w.checks if c.tool==t for x in (c.read,c.sample)}
        hidden={x for tool,a,b in w.gaps if t==tool for x in range(a,b)}
        end=w.start
        plc="plc-"+station(t).lower()
        edges=w.edges(t)
        require(len(set(w.names[t]))==len(edges)-1,"session ids")
        for j,(a,b) in enumerate(zip(edges,edges[1:])):
            sid=w.names[t][j]
            sig,cyc=signals[sid],cycles[sid]
            require(a<b,"session")
            for x,e in [(a,"start"),(b,"end")]:
                delay=w.delays["end",t,x] if e=="end" else w.delays["session"+t][x-w.start]
                require(0<=delay<=5,"session delay")
                sessions.append((t,sid,e,w.stamp(plc,x),ts(x+delay)))
            bolts=sorted((y,d) for r in runs.values() for y,_,rec,d in r.bolts if rec and a<=y<b)
            for n,(y,d) in enumerate(bolts,1):
                results.append((t,sid,str(n),w.stamp("tool-"+station(t).lower(),y),ts(y+d),"P1","42","OK"))
            for x in range(a,b):
                if x in changes:
                    p,d,report=changes[x]
                    if p:
                        if p in values:
                            violations.append(("swap-back",t,x))
                        values.setdefault(p,values[part]+d)
                        part=p
                    else:
                        values[part]+=d
                        if report:
                            bid,lo,hi,received=w.reports[t,x]
                            require(lo<=x<=hi and received>=x,"break bounds")
                            reports.append((bid,t,w.assets[t],ts(lo),ts(hi),"reported",ts(received)))
                        else:
                            violations.append(("reset",t,x))
                if x in runs:
                    r=runs[x]
                    values[part]+=1
                    end=r.b
                    if r.vanished:
                        violations.append(("vanish",t,x))
                        delta+=1
                        end=x
                count=values[part]-delta
                if x in need:
                    readings[t,x]=part,count
                if x not in hidden:
                    require(0<=w.delays[t][x-w.start]<=5 and x+5<=w.end,"signal delay")
                    tail=[w.stamp(plc,x),w.receipt(t,x),"good",sid,str(x-a+1)]
                    require(next(sig).split(",")==[t,str(int(x<end))]+tail,"signal",t,x)
                    require(next(cyc).split(",")==[t,str(count)]+tail,"cycles",t,x)
            require(next(sig,None) is next(cyc,None) is None,"surplus samples")
    require(table("sessions")==sorted(sessions,key=lambda r:r[:2]) and table("breaks")==sorted(reports),"reports")
    require(sorted(table("tightenings"))==sorted(results),"results")
    checks={r[0]:r for r in table("checks")}
    require(len(checks)==len(table("checks"))==len(w.checks),"check ids")
    last={}
    for c in w.checks:
        r=checks[c.id]
        n=w.numbers[c.id]
        for key in (c.tool,c.asset):
            require(n>last.get(key,0),"check order")
            last[key]=n
        plc="plc-"+station(c.tool).lower()
        part,serial=w.parts[readings[c.tool,int(c.read)][0]]
        count=readings[c.tool,int(c.sample)][1]
        require(r[:7]==(c.id,str(n),c.tool,c.asset,c.outcome,ts(c.start),ts(c.end))
                and r[7]==ts(w.delays[c.id]) and
                r[8]==(ts(w.delays["withdraw",c.id]) if c.withdrawn else "") and
                r[9:]==(w.stamp(plc,c.read),str(count) if c.quality else "",
                        w.stamp(plc,c.sample) if c.quality else "",c.quality,
                        "urn:part:"+part if c.identity else "",serial),"check row",c)
    require(table("scope")==sorted((i.id,u) for i in w.cases for u in i.scope),"scope rows")
    inc=table("incidents")
    require({r[0] for r in inc}=={i.id for i in w.cases},"incident ids")
    matched_gaps=0
    for i in w.cases:
        rev=[r for r in inc if r[0]==i.id]
        f=next(c for c in w.checks if c.id==i.fail)
        require([int(r[1]) for r in rev]==list(range(1,len(rev)+1)) and
                all(f.b<=sec(r[5])<=w.end for r in rev) and
                rev[-1][2:5]==(i.tool,i.fail,"withdrawn" if i.withdrawn else "closed"),"revision")
        if not w.breach and not repaired:
            require(set(i.tags.split("|"))==profile(w,i,len(rev)>1),"difficulty",i)
            matched_gaps+=len(inspect(w,i)[1])
    if not w.breach and not repaired:
        require(all(0<(c.a-c.read if c.outcome=="passed" else c.read-c.b)<=60
                    for c in w.checks),"check delays")
        require(matched_gaps==len(w.gaps),"unassigned gap")
    expected=[]
    for i in w.cases:
        if w.breach in ("reset","swap-back","vanish"):
            x,=[x for r in w.runs if r.tool==i.tool for x,u,_,_ in r.bolts if u==i.target]
            expected.append((w.breach,i.tool,x+(-1 if w.breach=="vanish" else 4)))
    require(sorted(violations)==sorted(expected),"unexpected violations")


def profile(w,i,revision):
    checks_by_id={c.id:c for c in w.checks}
    p,f=checks_by_id[i.good],checks_by_id[i.fail]
    t=i.tool
    work=[r for r in w.runs if r.tool==t and p.a-75<r.a<f.b+61]
    bolts=[b for r in work for b in r.bolts]
    inner=[c for c in w.checks if p.b<c.a<f.a and (c.tool==t or c.asset==p.asset)]
    plc="plc-"+station(t).lower()
    facts={
        "same-stamp":any(c.quality and c.sample<c.read and w.stamp(plc,c.sample)==w.stamp(plc,c.read)
                         and (any(tool==t and part and c.sample<x<=c.read for x,tool,part,_,_ in w.changes)
                              or any(r.jig==c.id and c.sample<r.a<=c.read for r in work)) for c in (p,f)),
        "clock-flip":any(clock==plc and p.a-75<a<f.b+61 and
                         abs(sec(w.stamp(clock,a))-sec(w.stamp(clock,b)))<60 for clock,a,b in w.drift),
        "split-run":any(r.a<x<r.b for r in work for x in w.splits[t]),
        "late-original":any(s==station(t) and p.b<x<f.a for s,x in w.corrections),

        "gap":any(tool==t and p.b<a<b<=f.a and 20<=b-a<=120 for tool,a,b in w.gaps),
        "gap-work":any(tool==t and a<=x<b and not rec for x,_,rec,_ in bolts
                       for tool,a,b in w.gaps),
        "lost-whole":any(r.bolts and not any(b[2] for b in r.bolts) for r in work),
        "lost-part":any({b[2] for b in r.bolts}=={True,False} for r in work),
        "idle-run":any(not r.bolts and not r.jig and p.b<r.a<f.a for r in work),
        "between":any((p.read<x<p.a or f.b<x<f.read) for x,u,_,_ in bolts),
        "edge":any(min(abs(x-y) for y in (p.a,p.b,f.a,f.b))<=3 for x,u,_,_ in bolts),
        "part-swap":any(tool==t and p.sample<x<=f.read and part for x,tool,part,d,_ in w.changes),
        "break":any(tool==t and p.b<x<f.a and reported for x,tool,_,_,reported in w.changes),
        "no-identity":not p.identity,
        "no-count":not p.quality,
        "stale-count":any(f.sample<x<f.read for x,_,_,_ in bolts),
        "asset-swap":any((c.asset!=p.asset or c.tool!=t) and not c.withdrawn for c in inner) and window(w,i)[0]==w.start,
        "withdrawn-check":any(c.withdrawn and c.outcome=="passed" for c in inner),
        "failed-between":any(c.outcome=="failed" and not c.withdrawn for c in inner),
        "unsynced":any(c=="plc-"+station(t).lower() and (a<=p.read<b or a<=f.read<b) for c,a,b in w.drift),
        "restart":any(p.a<x<f.a for x in w.splits[t]),
        "lost-scan":any(s==station(t) and p.b<x<f.a for s,x in w.missing),
        "revision":revision,
        "withdrawn":i.withdrawn,
        "late-result":any(rec and x+d>f.b for x,_,rec,d in bolts if x<f.a)
    }
    return {k for k,v in facts.items() if v} or {"plain"}


def compliant(w):
    """Simultaneously repair all near incidents, preserving even collected."""
    v=deepcopy(w)
    v.breach=""
    v.changes.clear()
    for i in v.cases:
        r,=[r for r in v.runs if any(u==i.target for _,u,_,_ in r.bolts) and r.tool==i.tool]
        if i.side:
            r.bolts=()
        else:
            v.runs.remove(r)
        if i.side:
            cid=i.good if i.side=="pass" else i.fail
            c=next(c for c in v.checks if c.id==cid)
            for r in v.runs:
                if r.jig==cid:
                    r.jig=""
            c.a=int(c.read)+1 if i.side=="pass" else int(c.read)-11
            c.b=c.a+10
            next(r for r in v.runs if r.tool==i.tool and r.a==c.a+(5 if i.side=="pass" else 4)).jig=cid
    return v


def certify_breach(w,public):
    # Independent certificate for these shifts. All clocks remain synced,
    # counts are fresh and there are no reported discontinuities.
    files=public["counted"]
    require(all(r["status"]=="synced" for r in rows(files,"clock"))
            and not list(rows(files,"breaks")),"breach clock or report")
    checks={r["checkId"]:r for r in rows(files,"checks") if not r["withdrawnAt"]}
    from possible import Evidence
    engine=Evidence(files)
    near=w.cases[0].tags=="near"
    for i in w.cases:
        require((i.tags=="near")==near and affected(w,i,i.target) and i.target in i.scope,"breach target")
        p,f=checks[i.good],checks[i.fail]
        require(p["outcome"]=="passed" and p["asset"]==f["asset"] and
                not any(int(p["checkNumber"])<int(c["checkNumber"])<int(f["checkNumber"])
                        and (c["tool"]==i.tool or c["asset"]==p["asset"]) for c in checks.values()),
                "prior pass")
        uri=p["productInstanceUri"]
        require(uri and uri==f["productInstanceUri"] and
                all(c["quality"]=="good" and c["cyclesAt"]==c["observedAt"] for c in (p,f))
                and any(c["tool"]==i.tool and c["productInstanceUri"]==uri and
                        sec(c["observedAt"])+2<sec(p["cyclesAt"]) for c in checks.values())
                ,"jig budget")
        budget=engine.budget(p,f)
        require(budget is not None,"missing count")
        first=engine.bounds(i.tool,p["cyclesAt"])[1]
        last=engine.bounds(i.tool,f["cyclesAt"])[0]
        extra=sum(first<x and y<last for x,y in engine.rises[i.tool])>budget
        impossible=(sec(p["observedAt"])-1+10>=sec(p["endedAt"])+30 or
                    sec(f["observedAt"])+1<=sec(f["endedAt"])-30)
        require(engine.prove(i.id,i.target)=="not-affected","target count",i)
        if i.side:
            c=next(c for c in w.checks if c.id==(i.good if i.side=="pass" else i.fail))
            x=next(x for r in w.runs if r.tool==i.tool for x,u,_,_ in r.bolts if u==i.target)
            require(c.b<x<c.read if i.side=="pass" else c.read<x<c.a,"order work")
        require((extra or impossible)==(not near),"far certificate")
        if w.breach=="swap-back":
            x=next(x for r in w.runs if r.tool==i.tool for x,u,_,_ in r.bolts if u==i.target)
            changes=[(a,part) for a,t,part,_,_ in w.changes if t==i.tool and i.base<a<sec(f["startedAt"])-30]
            require(len(changes)==2 and changes[0][0]<x<changes[1][0]
                    and changes[0][1]!=changes[1][1] and "urn:part:"+w.parts[changes[1][1]][0]==uri,"swap interval")
    if near:
        v=compliant(w)
        audit(v,public,repaired=True)
        require(render(v)==public["collected"],"near byte witness")
        require(all(not affected(v,i,i.target) for i in v.cases),"near truth")
        return v


def inspect(w,i):
    p,f=(next(c for c in w.checks if c.id==cid) for cid in (i.good,i.fail))
    visits=sorted((a,b,u) for st,a,b,u in w.visits if st==station(i.tool))
    cars=[v for v in visits if p.b<v[0] and v[1]<f.a]
    require(2<=len(cars)<=12,"traffic")
    require(all(20<=b-a<=70 for a,b,_ in visits),"visit duration")
    j=visits.index(cars[0])
    block=visits[j-2:j+len(cars)+2]
    require(j>=2 and len(block)==len(cars)+4 and set(i.scope)=={v[2] for v in block},"scope neighbors")
    require(block[1][1]<p.a and block[-2][0]>f.b,"boundary visits")
    gaps=[(a,b) for t,a,b in w.gaps if t==i.tool and a<f.a and b>p.b]
    require(len(gaps)==int("gap" in i.tags.split("|")) and
            all(p.b<a<b<=f.a and 20<=b-a<=120 for a,b in gaps),"gap")
    for c in w.checks:
        if c.tool==i.tool and p.b<c.a<f.a and (c.withdrawn or c.outcome=="failed"):
            require(cars[0][1]<c.a and (c.withdrawn==(c.outcome=="passed")),"inner placement")
            require(not any(r.tool==i.tool and r.bolts and p.b<r.a<f.a for r in w.runs)
                    or any(r.tool==i.tool and r.bolts and p.b<r.a<c.a for r in w.runs),
                    "inner precedes work")
    stats=[]
    for k,(a,b,u) in enumerate(cars):
        require(20<=b-a<=70 and (not k or 1<=a-cars[k-1][1]<=15),"stay")
        runs=[r for r in w.runs if r.tool==i.tool and not r.jig and a<r.b and r.a<b]
        work=[r for r in runs if r.bolts]
        require(len(work)<=2 and len(runs)-len(work)<=1 and
                all(a<=r.a and r.b<=b and not r.jig for r in runs) and
                all(1<=len(r.bolts)<=4 for r in work),"visit runs")
        stats.append((bool(work),len(runs)>len(work),any(not bolt[2] for r in work for bolt in r.bolts)))

    return stats,gaps,p,f


def distribution(worlds):
    from collections import Counter
    from math import sqrt
    tags=Counter()
    cars=[]
    lengths=[]
    positions=[]
    errors=[]
    delays=[]
    swaps=up=recent=away=0
    durations=[]
    jig_counts=[]
    offsets={"break":[],"part-swap":[]}
    for w in worlds:
        require((w is worlds[-1] or w.end-w.start>=7200 and 6<=len(w.cases)<=20) and w.end-w.start<=21600,"shift")
        jigs=Counter(r.jig for r in w.runs if r.jig)
        for c in w.checks:
            durations.append(c.b-c.a)
            jig_counts.append(jigs[c.id])
            require(10<=durations[-1]<=60 and 1<=jig_counts[-1]<=3,"rig")
            d=c.a-c.read if c.outcome=="passed" else c.read-c.b
            require(0<d<=60,"delay")
            delays.append(round(d))
            require(abs(c.start-c.a)<=30 and abs(c.end-c.b)<=30,"human times")
            errors.extend([c.start-c.a,c.end-c.b])
        for i in w.cases:
            stats,gaps,p,f=inspect(w,i)
            cars.extend(stats)
            tags.update(i.tags.split("|"))
            for a,b in gaps:
                lengths.append(b-a)
                positions.append((a-p.b-.5)/(f.a-p.b-(b-a)))
            exchanged=any(t==i.tool and part and p.sample<x<=f.read for x,t,part,_,_ in w.changes)
            require(exchanged==("part-swap" in i.tags.split("|")),"swap population")
            if "asset-swap" in i.tags:
                conflicts=[c for c in w.checks if p.b<c.a<f.a and not c.withdrawn
                           and ((c.tool==i.tool)!=(c.asset==p.asset))]
                require(conflicts and window(w,i)[0]==w.start,"asset conflict")
                away+=any(c.asset==p.asset for c in conflicts)
            if "stale-count" in i.tags:
                require(f.quality=="good" and (f.sample<p.a or p.b<f.sample<f.a)
                        and any(r.tool==i.tool and any(f.sample<x<f.read for x,*_ in r.bolts)
                                for r in w.runs),"stale sample")
                recent+=p.b<f.sample<f.a
            if exchanged or "break" in i.tags.split("|"):
                swaps+=exchanged
                change=sum(d for x,t,_,d,_ in w.changes if t==i.tool and p.sample<x<=f.sample)
                starts=sum(r.tool==i.tool and p.sample<r.a<=f.sample for r in w.runs)
                offsets["part-swap" if exchanged else "break"].append(change)
                up+=bool(exchanged and p.quality==f.quality=="good" and change+starts>0)
    n=sum(len(w.cases) for w in worlds)
    work,idle,lost=map(sum,zip(*cars))
    for total,k,q in [(len(cars),work,.75),(len(cars),idle,.1),(work,lost,.1)]:
        require(abs(k-total*q)<=4*sqrt(total*q*(1-q))+1,"share",k,total)
    # Compare both sides of each empirical CDF jump. Test human
    # start/end separately so opposite biases cannot cancel.
    for values,a,b in [(lengths,20,120),(errors[::2],-30,30),(errors[1::2],-30,30),
                       (delays,0,60),(durations,10,60),(jig_counts,1,3),(positions,0,1)]:
        for j,x in enumerate(sorted(values)):
            lo,hi=((x-a)/(b-a+1),(x-a+1)/(b-a+1)) if values is not positions else (x,x)
            require(max(lo*len(values)-j,j+1-hi*len(values))<=2*sqrt(len(values)),"uniform",a,b)
    if n>=100:
        require(away==tags["asset-swap"]//2,"asset directions")
        require(recent==tags["stale-count"]//2,"stale balance")
        for tag,deltas in offsets.items():
            require(sum(abs(d)<=3 for d in deltas)==round(len(deltas)/3)
                    and min(deltas)<0<max(deltas),"counter mix",tag)
        for tag in ("same-stamp","clock-flip","split-run","late-original"):
            require(tags[tag]>=.02*n,"quota",tag)
        reversed_pairs=sum(w.stamp(c,a)>w.stamp(c,b) for w in worlds for c,a,b in w.drift)
        require(2*reversed_pairs==tags["clock-flip"],"flip balance")
        require(.25*n<=tags["gap"]<=.35*n and up*2>=swaps,"quotas")
        for name in "plain gap-work lost-whole lost-part idle-run between edge part-swap break no-identity no-count stale-count asset-swap withdrawn-check failed-between unsynced restart lost-scan revision withdrawn late-result".split():
            require(tags[name]>=.03*n,"quota",name,tags[name])
    return dict(incidents=n,swaps=swaps,increasing=up,cars=len(cars),worked=work,idle=idle,lost=lost,tags=dict(tags))
