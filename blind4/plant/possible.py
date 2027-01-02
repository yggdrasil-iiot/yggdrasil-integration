"""Public deductions plus constructive ambiguity certificates."""
from collections import defaultdict
from bisect import bisect_right
from copy import copy, deepcopy
from records import SETS, Run, rows, station, sec, render, bundle
from audit import physical, affected, require, window


class Evidence:
    def __init__(self,files,common=None):
        self.checks={r["checkId"]:r for r in rows(files,"checks") if not r["withdrawnAt"]}
        self.events={}
        for r in rows(files,"incidents"):
            k=r["incidentId"]
            if k not in self.events or int(r["revision"])>int(self.events[k]["revision"]):
                self.events[k]=r
        self.breaks=list(rows(files,"breaks")) if "breaks" in files else []
        if common:
            self.__dict__.update(common)
            return
        # Only an isolated latest transition can establish sync. A row
        # within 60 seconds of the query can still lie on either side.
        self.clocks=defaultdict(list)
        for r in rows(files,"clock"):
            self.clocks[r["clock"]].append((sec(r["at"]),r["status"]))
        for events in self.clocks.values():
            events.sort()
        self.visits={}
        scans=defaultdict(dict)
        records={r["eventId"]:r for r in rows(files,"occupancy")}
        replaced={r["replaces"] for r in records.values()}
        for k,r in records.items():
            if k not in replaced:
                scans[r["station"]][int(r["scanNumber"])]=r

        for total in rows(files,"scan-totals"):
            s=total["station"]
            track=scans[s]
            current=None
            # Only use tracks whose surviving rows force a unique
            # occupancy sequence. Other valid tracks can include returns
            # and multiple holes, so leave that station unconstrained.
            seen=set()
            for n in range(1,int(total["last"])+1):
                r=track.get(n)
                if not r:
                    # A single hole between arrivals must be the first departure.
                    if not current or track.get(n+1,{}).get("step")!="arrive":
                        break
                    self.visits[s,current]=(start,self.interval("mes",track[n+1]["scannedAt"]),False)
                    current=None
                elif r["step"]=="arrive":
                    if current or r["unit"] in seen:
                        break
                    seen.add(r["unit"])
                    current=r["unit"]
                    start=self.interval("mes",r["scannedAt"])
                elif r["step"]=="depart":
                    if current!=r["unit"]:
                        break
                    self.visits[s,current]=(start,self.interval("mes",r["scannedAt"]),True)
                    current=None
            else:
                if current is None:
                    continue
            for u in seen:
                self.visits.pop((s,u),None)
        self.results=defaultdict(list)
        for r in rows(files,"tightenings"):
            t=r["tool"]
            self.results[t].append(self.interval("tool-"+station(t).lower(),r["startedAt"]))
        self.zeros=defaultdict(list)
        self.rises=defaultdict(list)
        self.stops=defaultdict(list)
        self.ones=defaultdict(list)
        # Within a session each sequence increment is one second, even
        # across missing rows. Intersect receipt constraints on the origin.
        sessions=defaultdict(list)
        for line in files["signals"].decode().splitlines()[1:]:
            t,value,source,received,quality,sid,n=line.split(",")
            if quality=="good":
                sessions[t,sid].append((int(n),sec(received)-int(n),value))
        points=defaultdict(list)
        for (t,sid),samples in sessions.items():
            low=max(x for _,x,_ in samples)-5
            high=min(x for _,x,_ in samples)
            require(low<=high,"sample timing")
            points[t].extend((low+n,high+n,v) for n,_,v in samples)
        for t,samples in points.items():
            # Discard overlapping witnesses for transitions. Session
            # identifiers and file order carry no chronological meaning.
            last=None
            spans=self.stops[t]
            for l,h,value in sorted(samples):
                if value=="0":
                    self.zeros[t].append((l,h))
                    if spans and h-spans[-1][2]<2 and l>spans[-1][1]:
                        spans[-1]=(spans[-1][0],l,l)
                    else:
                        spans.append((h,l,l))
                    last=(l,h)
                else:
                    self.ones[t].append((l,h,None))
                    if (last and last[1]<l and
                            (not self.rises[t] or self.rises[t][-1][1]<last[0])):
                        self.rises[t].append((last[0],h))
                        last=None
        for t,results in self.results.items():
            for x,y in results:
                unit=next((u for (st,u),(a,b,ok) in self.visits.items()
                           if st==station(t) and ok and a[1]<x and y<b[0]),None)
                self.ones[t].append((x,y,unit))
        for points in self.ones.values():
            points.sort(key=lambda point:point[1])
        self.common={k:v for k,v in vars(self).items() if k not in ("checks","events","breaks")}

    def bounds(self,t,value):
        return self.interval("plc-"+station(t).lower(),value)

    def interval(self,clock,value):
        x=sec(value)
        events=self.clocks[clock]
        j=bisect_right(events,(x+60,"~"))-1
        tight=(j>=0 and events[j][1]=="synced" and events[j][0]<x-60
               and (not j or events[j-1][0]<events[j][0]-60))
        d=1 if tight else 30
        return x-d,x+d

    def pair(self,key):
        f=self.checks[self.events[key]["failedCheck"]]
        for p in sorted(self.checks.values(),key=lambda c:-int(c["checkNumber"])):
            if int(p["checkNumber"])>=int(f["checkNumber"]):
                continue
            same_t=p["tool"]==f["tool"]
            same_a=p["asset"]==f["asset"]
            if same_t!=same_a:
                break
            if same_t and p["outcome"]=="passed":
                return p,f
        return None,f

    def budget(self,p,f):
        if not p or any(c["quality"]!="good" or not c["observedAt"]
                        or not c["cyclesAt"] or not c["cycles"] for c in (p,f)):
            return None
        t=f["tool"]
        uri=p["productInstanceUri"]
        if not uri or uri!=f["productInstanceUri"]:
            return None
        a=self.bounds(t,p["cyclesAt"])[0]
        b=self.bounds(t,f["observedAt"])[1]
        if not any(c["tool"]==t and c["observedAt"] and c["productInstanceUri"]==uri and
                   self.bounds(t,c["observedAt"])[1]<a for c in self.checks.values()):
            return None
        if any(r["tool"]==t and sec(r["happenedTo"])>=a and sec(r["happenedFrom"])<=b
               for r in self.breaks):
            return None
        # The last jig starts at least two seconds before check end.
        # Bound that end independently of the count stamp.
        latest_end=min(b,sec(f["endedAt"])+30,sec(f["startedAt"])+90)
        if self.bounds(t,f["cyclesAt"])[0]<latest_end-2:
            return None
        return int(f["cycles"])-int(p["cycles"])

    def interior(self,p,f,t):
        left=sec(p["endedAt"])+30
        right=sec(f["startedAt"])-30
        return sum(left<x and y<right for x,y in self.rises[t])

    def forced(self,t,first,last,l,h,u):
        # Ordered witnesses for distinct runs. A zero before the first
        # point bounds its start. Every selected point must exclude u.
        zeros=self.zeros[t]
        def stopped(a,b):
            j=bisect_right(zeros,(a,float("inf")))
            return j<len(zeros) and zeros[j][1]<b
        end=first
        prior=None
        count=0
        for a,b,unit in self.ones[t]:
            if a<=end or b>=last:
                continue
            if not (unit and unit!=u or b<l and stopped(b,l) or a>h and stopped(h,a)):
                continue
            if stopped(end,a) or (prior and unit and prior!=unit):
                count+=1
                end,prior=b,unit
            elif unit and count and stopped(first,a):
                # Replace the last witness by a later result only if its
                # separation from the previous one is still guaranteed.
                if prior is None:
                    end,prior=b,unit
        return count

    def prove(self,key,u):
        if self.events[key]["status"]=="withdrawn":
            return "not-affected"
        p,f=self.pair(key)
        t=f["tool"]
        if (station(t),u) not in self.visits:
            return "unproven"
        a,b,complete=self.visits[station(t),u]
        lo=sec(p["startedAt"])-30 if p else -float("inf")
        hi=sec(f["endedAt"])+30
        if p and p["observedAt"]:
            lo=max(lo,self.bounds(t,p["observedAt"])[0])
        if f["observedAt"]:
            hi=min(hi,self.bounds(t,f["observedAt"])[1])
        l,h=max(a[0],lo),min(b[1],hi)
        if l>h or any(x<=l and h<=y for x,y,_ in self.stops[t]):
            return "not-affected"
        if complete and any(a[1]<x and y<b[0] and
                (not p or min(sec(p["startedAt"])+30,sec(p["endedAt"])+20)<=x) and y<=max(sec(f["endedAt"])-30,sec(f["startedAt"])-20)
                for x,y in self.results[t]):
            return "affected"
        limit=self.budget(p,f)
        if limit==2:
            return "not-affected"
        if limit is not None:
            first=self.bounds(t,p["cyclesAt"])[1]
            last=self.bounds(t,f["cyclesAt"])[0]
            # Charge a mandatory jig only when the witnesses
            # exclude its entire check.
            left=sec(p["endedAt"])+30
            right=sec(f["startedAt"])-30
            # Count rises independently. A later result can replace a
            # running sample in forced() and obscure the next stop.
            # Take the best bound, never add overlapping witnesses.
            fence=max((a for a,b in self.zeros[t] if b<l),default=-float("inf"))
            for start,end,jigs in ((first,last,0),(first,right,1),
                                   (left,last,1),(left,right,2)):
                if jigs+self.forced(t,start,end,l,h,u)>=limit:
                    return "not-affected"
                if jigs+sum(start<x and y<end and (x>h or y<fence)
                            for x,y in self.rises[t])>=limit:
                    return "not-affected"
        return "unproven"


def alternatives(w,i,u):
    """Candidate edits. No conclusion follows from failure to find an edit."""
    t=i.tool
    lo,hi=window(w,i)
    a,b=next((a,b) for s,a,b,v in w.visits if s==station(t) and v==u)
    runs=[r for r in w.runs if r.tool==t]
    hidden=[r for r in runs if r.bolts and all(v==u and not rec for _,v,rec,_ in r.bolts)]
    if hidden:
        yield hidden,[Run(t,r.a,r.b) for r in hidden],None
    for r in runs:
        x=max(a,r.a)
        if not r.bolts and not r.jig and x<min(b,r.b):
            yield [r],[Run(t,r.a,r.b,((x,u,False,2),))],None
    # A missing departure can be later, up to the next arrival.
    st=station(t)
    if (st,b) in w.missing:
        until=min(x for s,x,_,_ in w.visits if s==st and x>b)
        for r in runs:
            if not r.bolts and not r.jig and b<=r.a<until-1:
                yield [r],[Run(t,r.a,r.b,((r.a,u,False,2),))],((st,a,b,u),(st,a,r.a+1,u))
    # Trade a nearby idle interval for the pass jig. The real pass may
    # have been earlier than the handwritten times suggest.
    c=next(c for c in w.checks if c.id==i.good)
    if b<c.a:
        jig=next(r for r in runs if r.jig==c.id)
        for r in runs:
            if r.bolts or r.jig or not a<=r.a<b:
                continue
            new=copy(c)
            new.a,new.b=r.a-3,r.a+7
            if new.read>=new.a:
                new.sample=new.read=new.a-1
            yield [jig,r],[Run(t,jig.a,jig.b),Run(t,r.a,r.b,jig=c.id)],(c,new)
    for tool,l,h in w.gaps:
        if tool!=t or h<=a or b<=l:
            continue
        donors=[r for r in runs if l<=r.a<r.b<=h and not r.jig
                and not any(rec for _,_,rec,_ in r.bolts)]
        for donor in [None]+donors:
            for x in range(max(l,a,lo),min(h-1,b,hi+1)):
                if any(r is not donor and x<r.b+2 and r.a<x+4 for r in runs):
                    continue
                if any(c.tool==t and c.a<=x<=c.b for c in w.checks):
                    continue
                yield [donor] if donor else [],[Run(t,x,x+2,((x,u,False,2),))],None
                break


def twins(w,i,u,public,needed):
    for old,new,change in alternatives(w,i,u):
        v=copy(w)
        v.runs=[r for r in w.runs if r not in old]+new
        if change and isinstance(change[0],tuple):
            v.visits=[change[1] if visit==change[0] else visit for visit in w.visits]
            v.missing=w.missing-{(change[0][0],change[0][2])}|{(change[1][0],change[1][2])}
        elif change:
            v.checks=[change[1] if c==change[0] else c for c in w.checks]
        if affected(v,i,u)==affected(w,i,u):
            continue
        # Signal and cycle bytes depend only on visible running states and
        # cumulative starts. A moved run stays inside one omitted interval.
        same=sorted((r.a,r.b) for r in old)==sorted((r.a,r.b) for r in new)
        if not same:
            if not any(t==i.tool and all(l<=r.a<r.b<=h for r in old+new)
                       and not any(tool==t and l<=x<=h for x,tool,*_ in w.changes)
                       for t,l,h in w.gaps):
                continue
        try:
            physical(v)
        except ValueError:
            continue
        # Re-render every non-stream file. The two large streams are
        # identical by the interval test above, provided cumulative starts
        # also agree at the end of the hole for collected.
        small=render(v,small=True)
        for name in list(needed):
            if name=="collected" and len(old)!=len(new):
                continue
            if all(public[name][k]==buf for k,buf in bundle(small,name).items()
                   if k not in ("cycles","signals")):
                needed.remove(name)
        if not needed:
            break


def labels(w,public,witness):
    # An inconsistent bundle has no reference history. In the weaker
    # projections the prohibited changes can simply be removed.
    valid=set(SETS)
    if witness is None:
        witness=deepcopy(w)
        witness.breach=""
        witness.changes.clear()
        valid={"hand","stamped"}
        if w.breach=="order":
            valid={"hand"}
            for c in witness.checks:
                if c.outcome=="passed" and c.read>=c.a:
                    c.sample=c.read=c.a-1
                if c.outcome=="failed" and c.read<=c.b:
                    c.sample=c.read=c.b+1
        physical(witness)
        repaired=render(witness)
        for name in valid:
            require(bundle(repaired,name)==public[name],"weak projection")
    common=Evidence(public["hand"])
    engines={name:Evidence(public[name],common.common) for name in SETS if name in valid}
    result={}
    for i in witness.cases:
        for u in i.scope:
            values={n:e.prove(i.id,u) for n,e in engines.items()}
            actual="affected" if affected(witness,i,u) else "not-affected"
            require(all(x in (actual,"unproven") for x in values.values()),"proof conflict",i,u,values)
            unknown={n for n,x in values.items() if x=="unproven"}
            needed=unknown.copy()
            if needed:
                twins(witness,i,u,public,needed)
            for n in unknown-needed:
                values[n]="either"
            result[i.id,u]=[values.get(n,"unproven") for n in SETS]
    return result
