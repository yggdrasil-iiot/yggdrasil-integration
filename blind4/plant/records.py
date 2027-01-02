"""Physical times are UTC seconds relative to BASE. Runs are half open."""
import csv
import io
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from bisect import bisect_right

SETS = ("hand", "stamped", "counted", "collected")
TOOLS = ("T11", "T12", "T21", "T22")
HEAD = dict(
    equipment="station,tool,periodMs,signalClock,resultClock",
    signals="tool,value,sourceTime,receivedAt,quality,session,sequence",
    sessions="tool,session,event,sourceTime,receivedAt",
    tightenings="tool,session,sequence,startedAt,receivedAt,program,torque,result",
    occupancy="eventId,unit,station,step,scannedAt,receivedAt,replaces,scanNumber",
    **{"scan-totals":"station,last"},
    checks="checkId,checkNumber,tool,asset,outcome,startedAt,endedAt,recordedAt,withdrawnAt,observedAt,cycles,cyclesAt,quality,productInstanceUri,serialNumber",
    breaks="breakId,tool,asset,happenedFrom,happenedTo,status,reportedAt",
    cycles="tool,cycles,sourceTime,receivedAt,quality,session,sequence",
    incidents="incidentId,revision,tool,failedCheck,status,receivedAt",
    clock="clock,status,at", scope="incidentId,unit",
    truth="shift,incidentId,unit,truth,possible_hand,possible_stamped,possible_counted,possible_collected,difficulty")
BASE = datetime(2026,3,2,6,tzinfo=timezone.utc)


@lru_cache(150000)
def ts(t):
    return (BASE+timedelta(seconds=t)).isoformat(timespec="milliseconds")[:-6]+"Z"


@lru_cache(150000)
def sec(s):
    return (datetime.fromisoformat(s)-BASE).total_seconds()


def station(t):
    return "S"+t[1]


def encode(k, rows):
    stream = io.StringIO(newline="")
    stream.write(HEAD[k]+"\n")
    csv.writer(stream,lineterminator="\n").writerows(rows)
    return stream.getvalue().encode()


def rows(files,k):
    return csv.DictReader(io.StringIO(files[k].decode()))


@dataclass
class Run:
    tool: str
    a: int
    b: int
    # (time, unit, recorded, delay). A bolt takes 0.25 s.
    bolts: tuple = ()
    jig: str = ""
    vanished: bool = False


@dataclass
class Check:
    id: str
    tool: str
    asset: str
    outcome: str
    a: int
    b: int
    start: int
    end: int
    read: int
    sample: int
    withdrawn: bool = False
    identity: bool = True
    quality: str = "good"


@dataclass
class Case:
    id: str
    tool: str
    base: int
    good: str
    fail: str
    scope: list
    tags: str
    withdrawn: bool
    target: str = ""
    side: str = ""


@dataclass
class World:
    start: int
    end: int
    breach: str
    visits: list = field(default_factory=list)
    runs: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    changes: list = field(default_factory=list)  # time, tool, component or '', adjustment, report
    cases: list = field(default_factory=list)
    gaps: list = field(default_factory=list)
    missing: set = field(default_factory=set)
    splits: dict = field(default_factory=lambda:{t:[] for t in TOOLS})
    drift: list = field(default_factory=list)
    initial: dict = field(default_factory=dict)
    first: dict = field(default_factory=dict)
    last: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)
    assets: dict = field(default_factory=dict)
    parts: dict = field(default_factory=dict)
    reports: dict = field(default_factory=dict)
    events: dict = field(default_factory=dict)
    numbers: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    overrides: dict = field(default_factory=dict)
    delays: dict = field(default_factory=dict)
    corrections: dict = field(default_factory=dict)
    final: bool = False
    shift: str = ""

    def stamp(self,clock,x):
        return ts(x+self.overrides.get((clock,x),self.errors[clock][int(x)-self.start]))

    def receipt(self,key,x):
        return ts(x+self.delays[key][int(x)-self.start])

    def edges(self,t):
        return [self.first[t],*self.splits[t],self.last[t]]


def render(w, small=False):
    data = {k:[] for k in HEAD if k!="truth"}
    for clock in ("mes","plc-s1","plc-s2","tool-s1","tool-s2"):
        data["clock"].append((clock,"synced",w.stamp(clock,w.initial[clock])))
        for c,a,b in w.drift:
            if clock==c:
                data["clock"].extend([(c,"unsynced",w.stamp(c,a)),(c,"synced",w.stamp(c,b))])
    data["clock"].sort(key=lambda row:(row[2],row))
    for s in ("S1","S2"):
        n=0
        for st,a,b,u in sorted(w.visits):
            if st!=s:
                continue
            for step,x in (("arrive",a),("depart",b)):
                n+=1
                if (s,x) not in w.missing:
                    eid=w.events[s,x,0]
                    prev=""
                    delay=w.delays[s][x-w.start]
                    for j in range(w.corrections.get((s,x),0),0,-1):
                        wrong,unit,lag=w.events[s,x,j]
                        data["occupancy"].append((wrong,unit,s,step,w.stamp("mes",x),
                                                  ts(x+delay+lag),prev,n))
                        prev=wrong
                    data["occupancy"].append((eid,u,s,step,w.stamp("mes",x),ts(x+delay),prev,n))
        data["scan-totals"].append((s,n))
    for t in TOOLS:
        s=station(t)
        plc="plc-"+s.lower()
        data["equipment"].append((s,t,1000,plc,"tool-"+s.lower()))
        starts=w.edges(t)
        runs=sorted((r for r in w.runs if r.tool==t and not r.vanished),key=lambda r:r.a)
        events=[(r.a,"",1) for r in runs]
        for x,tool,part,d,report in w.changes:
            if tool!=t:
                continue
            events.append((x,part,d))
            if report:
                bid,lo,hi,received=w.reports[t,x]
                data["breaks"].append((bid,t,w.assets[t],ts(lo),ts(hi),"reported",ts(received)))
        ticks=[w.start-1]
        parts=[t+"-0"]
        counts=[1000]
        saved={}
        for x,part,d in sorted(events):
            ticks.append(x)
            if part:
                saved[parts[-1]]=counts[-1]
                counts.append(saved.get(part,counts[-1]+d))
            else:
                counts.append(counts[-1]+d)
            parts.append(part or parts[-1])
        def at(x):
            return bisect_right(ticks,x)-1
        for sid,a,b in sorted(zip(w.names[t],starts,starts[1:])):
            for event,x in (("start",a),("end",b)):
                data["sessions"].append((t,sid,event,w.stamp(plc,x),ts(x+w.delays["end",t,x]) if event=="end" else w.receipt("session"+t,x)))
            seq=0
            for r in runs:
                for x,u,recorded,delay in r.bolts:
                    if recorded and a<=x<b:
                        seq+=1
                        data["tightenings"].append((t,sid,seq,w.stamp("tool-"+s.lower(),x),ts(x+delay),"P1",42,"OK"))
            if small:
                continue
            on={x for r in runs for x in range(r.a,r.b)}
            skip={x for tool,l,h in w.gaps if tool==t for x in range(l,h)}
            for x in range(a,b):
                if x in skip:
                    continue
                tail=f",{w.stamp(plc,x)},{w.receipt(t,x)},good,{sid},{x-a+1}\n"
                data["signals"].append(f"{t},{int(x in on)}"+tail)
                data["cycles"].append(f"{t},{counts[at(x)]}"+tail)
        for c in w.checks:
            if c.tool!=t:
                continue
            part,serial=w.parts[parts[at(c.read)]]
            data["checks"].append((c.id,w.numbers[c.id],t,c.asset,c.outcome,ts(c.start),ts(c.end),
                ts(w.delays[c.id]),ts(w.delays["withdraw",c.id]) if c.withdrawn else "",w.stamp(plc,c.read),
                counts[at(c.sample)] if c.quality else "",w.stamp(plc,c.sample) if c.quality else "",
                c.quality,"urn:part:"+part if c.identity else "",serial))
    for i in w.cases:
        f=next(c for c in w.checks if c.id==i.fail)
        rev=1
        if "revision" in i.tags or i.withdrawn:
            old=next((c.id for c in w.checks if c.tool==i.tool and c.outcome=="failed"
                      and i.base<c.a<f.a),i.fail)
            data["incidents"].append((i.id,1,i.tool,old,"closed",ts(w.delays[i.id][0])))
            rev=2
        data["incidents"].append((i.id,rev,i.tool,i.fail,"withdrawn" if i.withdrawn else "closed",ts(w.delays[i.id][rev-1])))
        data["scope"].extend((i.id,u) for u in i.scope)
    data["occupancy"].sort(key=lambda r:(r[5],r))
    data["tightenings"].sort(key=lambda r:(r[4],r))
    for k in ("checks","breaks","incidents","scope"):
        data[k].sort()
    return {k:((HEAD[k]+"\n"+"".join(v)).encode() if k in ("signals","cycles") else encode(k,v))
            for k,v in data.items()}


def bundle(files,name):
    out=files.copy()
    if name!="collected":
        del out["cycles"]
    if name=="hand":
        del out["breaks"]
    if name in ("hand","stamped"):
        hide=range(9,15) if name=="hand" else range(10,13)
        out["checks"]=encode("checks",([v if j not in hide else "" for j,v in enumerate(r.values())]
                                     for r in rows(files,"checks")))
    return out
