"""Search for counterexamples. Only twins.validate can certify a candidate."""
from copy import deepcopy
from records import BUNDLES, station, session
from twins import validate, exposed, selected


def swap_routes(w):
    # Exchange complete routes only when neither unit has a visible scan.
    visible = {row[1] for row in w["plan"]["scans"]}
    rename = {}
    for i in w["incidents"]:
        missing = sorted(set(i["scope"])-visible)
        if len(missing)==2:
            a,b = missing
            rename.update({a:b,b:a})
    for v in w["visits"]:
        v[3] = rename.get(v[3],v[3])
    for bolts in w["bolts"].values():
        for b in bolts:
            b[2] = rename.get(b[2],b[2])


def move_checks(w, mode):
    for i in w["incidents"]:
        _,a,b,n,_,recv = w["plan"]["reports"][i["id"]][-1]
        if a is None:
            if not i["change"] and mode=="wide":
                for t,p,_ in w["choices"][i["tool"]]:
                    if p==i["program"] and abs(t-n)<=30000 and t<=recv and (
                            selected(w,i["tool"],t)!=selected(w,i["tool"],i["notice"])):
                        i["notice"] = t
                        break
            continue
        if mode=="wide":
            i["left"],i["right"] = a-30000,min(b+30000,recv)
        elif mode=="narrow":
            # A point in the overlap suffices for a zero-width check.
            end = max(a+30000,b-30000)
            i["left"],i["right"] = a+30000,end


def hidden_work(w):
    for i in w["incidents"]:
        tool = i["tool"]
        bolts = w["bolts"][tool]
        hit = exposed(w,i)
        if i["left"] is not None:
            lo,hi = i["left"]+1,i["right"]
        else:
            choices = w["choices"][tool]
            c = (next(x for x in choices if x[2]==i["change"]) if i["change"]
                 else selected(w,tool,i["notice"]))
            lo = c[0]
            hi = next((x[0]-1 for x in choices if x[0]>lo),w["end"]-1)
        # A pulse wholly between polls leaves no Torque cell.
        bolts[:] = [b for b in bolts if not (lo<=b[0]<=hi and b[5] is None
                    and (b[0]+999)//1000*1000>=b[1])]
        for a,b in w["runs"][tool]:
            if b<=lo or a>hi:
                continue
            for s,x,y,u in w["visits"]:
                if s!=station(tool) or u in hit or u not in i["scope"]:
                    continue
                start,end = max(lo,a,x),min(hi,b-250,y-250)
                if start>end:
                    continue
                candidates = [start]+[r[0]+1500 for r in bolts if start-1500<=r[0]<=end]
                for t in candidates:
                    if t%1000==0 or t%1000>750:
                        t = (t+999)//1000*1000+1
                    if t<=end and all(abs(r[0]-t)>=1500 for r in bolts):
                        bolts.append([t,t+250,u,selected(w,tool,t)[1],session(w,t),None])
                        bolts.sort()
                        hit.add(u)
                        break


def move_starts(w):
    """Cross a reselection or retime a missing result within one poll gap."""
    results = w["plan"]["results"]
    occupied = {(station(tool),r[0]) for tool,rows in w["bolts"].items() for r in rows}
    for tool,rows in w["bolts"].items():
        clock = "tool-"+station(tool).lower()
        boundaries = {t for i in w["incidents"] if i["tool"]==tool
                      for t in (i["left"],i["right"]) if t is not None}
        for j,row in enumerate(rows):
            t,end,u,p,sid,n = row
            delays = results.get(tool+str(t),[900])
            if n is None or not 100<=t%1000<=650:
                continue
            # Keep the pull increment and the entire pulse between polls.
            times = [a-1 if a<=t else a for a,q,_ in w["choices"][tool]
                     if q==p and abs(a-t)<=60]
            if not delays:
                times.append(t+1)
            for new in times:
                if (station(tool),new) in occupied or selected(w,tool,new)[1]!=p:
                    continue
                if any(min(t,new)<=a<max(t,new) for a in boundaries):
                    continue
                if j and new-rows[j-1][0]<1500 or j+1<len(rows) and rows[j+1][0]-new<1500:
                    continue
                if not any(a<=new and new+250<=b for a,b in w["runs"][tool]):
                    continue
                if not any(s==station(tool) and v==u and a<=new and new+250<=b
                           for s,a,b,v in w["visits"]):
                    continue
                row[:2] = [new,new+250]
                occupied.add((station(tool),new))
                results.pop(tool+str(t),None)
                results[tool+str(new)] = [d+t-new for d in delays]
                if delays:
                    offset = w["clocks"][clock][0][2]+t-new
                    w.setdefault("result_offsets",{})[clock+str(new)] = offset
                break



def candidate(w, mode):
    alt = deepcopy(w)
    if mode=="routes":
        swap_routes(alt)
        move_starts(alt)
    elif mode=="hidden":
        hidden_work(alt)
    else:
        move_checks(alt,mode)
    return alt


MODES = {"routes":"full","wide":"pulls","narrow":"pulls","hidden":"pointers"}


def certify(w, public, answers):
    """The caller has validated w and checked all four file projections."""
    proofs = {}
    for mode,strongest in MODES.items():
        alt = candidate(w,mode)
        flips = {(i["id"],u) for i,j in zip(w["incidents"],alt["incidents"],strict=True)
                 for u in i["scope"] if u in exposed(w,i)^exposed(alt,j)}
        groups = BUNDLES if strongest=="full" else ("base",strongest)
        if not flips:
            continue
        validate(alt,public/strongest/w["shift"])
        for g in groups:
            for key in sorted(flips):
                old = answers[g][key][0]
                if old=="unproven":
                    answers[g][key] = "either",mode
                    proofs.setdefault(mode,[]).append([g,*key])
                elif old!="either":
                    raise ValueError(("contradictory proof",g,key,mode))
    return proofs
