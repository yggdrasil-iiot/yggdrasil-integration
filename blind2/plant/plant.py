"""Make the physical history, freeze observation decisions, then publish."""
import argparse
import json
import random
from collections import Counter
from pathlib import Path

from copy import deepcopy
from records import BUNDLES, bundle, TOOLS, NORMAL, WRONG, station, session, csv_bytes, render
from possible import solve
from witnesses import certify
from twins import validate, exposed, physical, check_pointers, check_breach

PROFILES = ["ordinary"]*4 + ["handoff", "edge", "revisit", "blackout",
                            "burst", "idle", "revision", "withdrawal"]
SLOT = 360000


def schedule(rng, n):
    decks = [[], []]
    phase = rng.randrange(2)
    for k in range(n):
        kind = (k + phase) % 2
        if not decks[kind]:
            decks[kind] = PROFILES.copy()
            rng.shuffle(decks[kind])
        yield ("wrong-program" if kind else "tool-check"), decks[kind].pop()


def history(rng, index, jobs, breach):
    start = index * 10800000
    split = start + rng.randint(8,12)*SLOT
    end = start + 20*SLOT + 60000
    clocks = {}
    for c in ("plc-s1", "plc-s2", "tool-s1", "tool-s2", "gateway", "qms", "mes"):
        clocks[c] = [[start-60000, "synced", rng.randint(-350, 350)]]
    drift = start + rng.randrange(20)*SLOT
    clocks["gateway"] += [[drift+60000, "unsynced", rng.choice([-12000, 15000])],
                          [drift+240000, "synced", rng.randint(-350,350)]]
    work = {t: [] for t in TOOLS}
    w = dict(start=start, split=split, end=end, cutoff=end+300000, clocks=clocks,
             visits=[], incidents=[], orders=[], runs={t: [] for t in TOOLS},
             bolts={t: [] for t in TOOLS}, choices={t: [] for t in TOOLS})
    for j in range(20):
        base = start + j*SLOT
        cars = [f"V{rng.getrandbits(64):016X}" for _ in range(5)]
        kind, profile = jobs[j] if j < len(jobs) else (None, "ordinary")
        if breach and kind:
            profile = breach
        tool = rng.choice(TOOLS)
        cars.append(cars[2] if profile=="revisit" else cars[0] if rng.randrange(9)==0
                    else f"V{rng.getrandbits(64):016X}")
        arrivals = [base+3000+k*60000+rng.randint(-1500,1500) for k in range(6)]
        for k,u in enumerate(cars):
            for off,s in enumerate(("S1","S2")):
                t = arrivals[k]+off*54000
                if profile=="handoff" and k==1 and s=="S2":
                    t = arrivals[2]+1000
                end_visit = t+rng.randint(47000,52000)
                if profile=="handoff" and k==1:
                    end_visit = arrivals[2]+off*54000-200
                w["visits"].append([s,t,end_visit,u])
                for device in TOOLS[2*off:2*off+2]:
                    first = (t+5000)//1000*1000+rng.randrange(7)*1000+400
                    if k==2 and profile in ("handoff","edge"):
                        first = t//1000*1000+1400
                    starts = [first]
                    for _ in range(rng.randint(0,3)):
                        starts.append(starts[-1]+rng.randrange(1800,3201))
                    target = k==2 and device==tool and kind
                    tags = []
                    mode = None
                    if target and not breach and profile not in ("idle","withdrawal","revision","burst","handoff","edge"):
                        mode = rng.choice(["lost-whole","lost-part",None,None])
                        if mode=="lost-part" and len(starts)==1:
                            starts.append(first+2300)
                        if rng.randrange(2)==0:
                            tags.append("idle-run")
                            w["runs"][device].append([first-5800,first-3600])
                    if target and breach:
                        starts = [first]
                        mode = "lost-whole" if breach=="vanish" else None
                    if not target and not (breach and k==3) and rng.randrange(10)==0:
                        mode = "lost-whole" if len(starts)==1 or rng.randrange(2) else "lost-part"
                    if not target and not (breach and k==3) and rng.randrange(10)==0:
                        w["runs"][device].append([t+30000,t+33000])
                    work[device].append((starts,u,mode))
                    if k==2 and device==tool:
                        a = first
                        extra = tags + ([mode] if mode else [])
        if j < len(jobs):
            key = f"I{j+1:03d}"
            idle = profile == "idle"
            center = a + (20000 if idle else 0)
            i = dict(id=key, kind=kind, difficulty=profile, tool=tool, scope=cars[:5],
                     status="withdrawn" if profile == "withdrawal" else "closed",
                     change="", program="", notice=None, left=None, right=None)
            if breach=="pointer":
                extra.append("far" if (j//2 + j%2 + index)%2==0 else "near")
            if not breach and rng.randrange(3)==0:
                extra.append("far-time")
            i["difficulty"] = extra[0] if breach=="pointer" else "|".join([profile]+extra)
            i["anchor"] = a
            rng.shuffle(i["scope"])
            w["incidents"].append(i)
            if kind == "tool-check":
                i["left"], i["right"] = center-7000, center+8000
                if "far" in extra:
                    i["right"] = a+85000
                if profile == "edge":
                    i["right"] = a+rng.choice([-1, 0, 1])
                if profile == "handoff":
                    i["left"], i["right"] = a+rng.choice([-50, 50]), a+1400
                if profile == "revision":
                    i["right"] = a-2800
                if profile == "ordinary":
                    i["left"] -= rng.choice([0, 63000])
                    i["right"] += rng.choice([0, 63000])
            else:
                i["program"], i["notice"] = WRONG, center
                begin, finish = center-6000, center+7500
                if profile == "edge":
                    begin = a-100
                    i["notice"] = a+3000
                if profile == "burst":
                    begin, finish = a-14000, a-4100
                via = profile in ("edge", "burst", "handoff", "revision") or (
                    profile == "ordinary" and rng.randrange(2))
                changes = w["choices"][tool]
                if via:
                    i["change"] = "X"+key
                    w["orders"].append(["C"+key, i["change"], tool, WRONG, begin-4500,
                                        begin-3500, begin, begin+(400 if profile=="edge" else 2750)])
                changes.append([begin, WRONG, i["change"]])
                if profile == "edge":
                    changes.append([a+rng.choice([-50,50]), WRONG, ""])
                if profile == "burst":
                    changes.extend([[finish, WRONG, ""], [finish+100, "TP-20", ""],
                                    [finish+200, WRONG, ""]])
                    finish += 12000
                changes.append([finish, NORMAL, ""])
                if "far" in extra:
                    changes.extend([[a+50000, WRONG, ""], [a+74000, NORMAL, ""]])
                if "near" in extra:
                    changes.append([a+2000, WRONG, ""])
            if profile in ("blackout", "revisit", "burst"):
                w["orders"].append(["D"+key, "Y"+key, tool, "TP-20", a-25000,
                                    a-24000, None, None])
                if profile == "revisit":
                    w["orders"][-1][5] = None
                elif profile == "blackout":
                    w["orders"][-1][6] = a-21000
                    w["choices"][tool].extend([[a-21000, "TP-20", "Y"+key],
                                               [a-18000, NORMAL, ""]])
        # Independent activity away from the incident, including both stations.
        if rng.randrange(3)==0 or j==0:
            for device in (rng.choice(TOOLS[:2]),rng.choice(TOOLS[2:])):
                t = base+rng.randrange(265,292)*1000+300
                x = f"B{j}{device}"
                mode = rng.randrange(3)
                w["orders"].append([x,x,device,NORMAL,t-4000,None if mode==0 else t-3000,
                                    t if mode==2 else None,t+2750 if mode==2 else None])
                if mode==2:
                    w["choices"][device].extend([[t,NORMAL,x],[t+100,NORMAL,""],
                                                 [t+200,"TP-20",""],[t+300,NORMAL,""]])
    w["visits"].sort()
    for tool in TOOLS:
        choices = w["choices"][tool]
        choices.sort()
        counts = Counter()
        p = NORMAL
        c = 0
        for starts,u,mode in work[tool]:
            w["runs"][tool].append([starts[0]-1200, starts[-1]+1400])
            for b in starts:
                while c < len(choices) and choices[c][0] <= b:
                    p = choices[c][1]
                    c += 1
                sid = session(w, b)
                lost = mode=="lost-whole" or (mode=="lost-part" and b==starts[0])
                counts[sid] += int(not lost)
                w["bolts"][tool].append([b, b+250, u, p, sid, None if lost else counts[sid]])
        w["runs"][tool].sort()
    return w


def observe(w, rng):
    plan = dict(scans=[], events=[], reports={}, results={}, samples={},
                latency={t: rng.randrange(80, 401) for t in TOOLS}, lost=[rng.choice(TOOLS)])
    w["plan"] = plan
    profiles = {}
    for i in w["incidents"]:
        key, d = i["id"], i["difficulty"]
        profiles[(int(key[1:])-1)] = d.split("|")[0]
        def reported(t):
            if t is None:
                return None
            return t + (rng.choice([-1,1])*rng.randint(15000,29000)
                        if "far-time" in d else rng.randint(-950,950))
        a,b,n = map(reported,(i["left"],i["right"],i["notice"]))
        if a and b<a:
            a,b = b,a
            if "far-time" in d and max(abs(a-i["left"]),abs(b-i["right"]))<10000:
                a,b = i["left"]-15000,i["right"]+15000
        d = d.split("|")[0]
        recv = (n or b)+60000
        reports = []
        if d in ("revision", "withdrawal"):
            reports.append([1, a and a-51000, b and b+51000, n and n-51000, "closed", recv+80000])
        reports.append([len(reports)+1, a, b, n, i["status"], recv])
        plan["reports"][key] = reports
    for cid, x, tool, p, req, ok, actual, ack in w["orders"]:
        events = [("requested", req, 15000), ("approved" if ok else "refused", ok or req+500, 500)]
        if ack:
            events.append(("applied", ack, 200))
        for event, t, lag in events:
            plan["events"].append([cid, x, tool, p, event, t, lag])
    totals = plan["totals"] = {"S1":0,"S2":0}
    for s, a, b, u in w["visits"]:
        d = profiles.get((a-w["start"])//SLOT)
        phase = (a-w["start"]-(54000 if s=="S2" else 0))%SLOT
        hidden = d=="blackout" and 120000<=phase<190000
        if (a-w["start"])%SLOT < 65000 or (a-w["start"])%SLOT > 270000:
            d = rng.choice(["loss","burst","revision","handoff","revisit",None,None])
        for step, t in (("arrive", a), ("depart", b)):
            totals[s] += 1
            number = totals[s]
            if hidden or (d=="loss" and step=="depart"):
                continue
            eid = str(len(plan["scans"])+1)
            delay = rng.randrange(400, 2600)
            prev = ""
            if d == "handoff" and step == "depart":
                delay += 90000
            if d == "revision" and step == "arrive":
                plan["scans"].append([eid, "Z"+u[1:], s, step, t-500, 900, "", number])
                plan["scans"].append([eid+"b", u, s, step, t+300, 1000, eid, number])
                prev, eid, delay = eid+"b", eid+"c", 45000
            if d == "revisit" and step == "depart":
                plan["scans"].append([eid+"x", u, s, step, t-2000, 500, "", number])
                plan["scans"].append([eid+"y", u, s, "cancel", t+2000, 7000, eid+"x", number])
                totals[s] += 1
                number += 1
            row = [eid, u, s, step, t, delay, prev, number]
            plan["scans"].append(row)
            if d == "burst" and step == "arrive":
                plan["scans"].append(row.copy())
    for tool, bolts in w["bolts"].items():
        for idx,(t, _, _, _, _, seq) in enumerate(bolts):
            d = profiles.get((t-w["start"])//SLOT)
            key = tool+str(t)
            if (t-w["start"])%SLOT < 90000 or (t-w["start"])%SLOT > 260000:
                d = rng.choice(["blackout","burst","edge","handoff",None])
            if (seq and d == "blackout" and idx and idx+1<len(bolts) and seq%2==0
                    and bolts[idx+1][4]==bolts[idx-1][4]
                    and bolts[idx+1][0]-bolts[idx-1][0]<7000
                    and bolts[idx+1][3]==bolts[idx-1][3]==bolts[idx][3]):
                plan["results"][key] = []
            if seq and d == "burst" and seq%2:
                plan["results"][key] = [55000, 79000]
            if d in ("blackout", "burst", "edge", "handoff"):
                sample = t//1000*1000
                edit = {"blackout": "gap", "burst": "partial", "edge": "bad", "handoff": "lag"}[d]
                if edit=="gap":
                    sample = (next(a for a,b in w["runs"][tool] if a<=t<b)//1000-2)*1000
                if edit!="partial" or not any(abs(c[0]-sample)<2000 for c in w["choices"][tool]):
                    plan["samples"][tool+str(sample)] = edit




def observed_world(w, breach):
    if not breach:
        return w
    alt = deepcopy(w)
    for i in alt["incidents"]:
        a,tool = i["anchor"],i["tool"]
        hits = exposed(w,i)
        if not hits:
            raise ValueError("no exposure to conceal")
        if breach=="vanish":
            bolts = alt["bolts"][tool]
            bolt = next(b for b in bolts if b[0]==a)
            if bolt[-1] is not None or bolt[2] not in hits:
                raise ValueError("invalid vanished start")
            bolts.remove(bolt)
            alt["runs"][tool].remove([a-1200,a+1400])
        else:
            far = "far" in i["difficulty"]
            if i["kind"]=="tool-check":
                i["left"] = a+(81000 if far else 3000)
            else:
                i["notice"] = a+(52000 if far else 3500)
        if not hits-exposed(alt,i):
            raise ValueError("breach did not conceal exposure")
    return alt


def generate(seed, n, out, breach=None):
    if n<1 or breach not in (None,"vanish","pointer"):
        raise ValueError("invalid generation parameters")
    names = {f"shift-{k//20+1:04d}" for k in range(0,n,20)}
    for g in BUNDLES:
        if any(p.name not in names for p in (out/"public"/g).glob("*")):
            raise ValueError("output has unrelated shifts, use a fresh directory")
    rng = random.Random(seed)
    jobs = list(schedule(rng,n))
    rows = []
    sealed = out/"sealed"
    sealed.mkdir(parents=True,exist_ok=True)
    with (sealed/"history.jsonl").open("wb") as stream:
        for k in range(0,n,20):
            name = f"shift-{k//20+1:04d}"
            w = history(rng,k//20,jobs[k:k+20],breach)
            w.update(shift=name,breach=breach)
            observe(w,rng)
            alt = observed_world(w,breach)
            if breach:
                physical(w)
                check_breach(w,alt)
            files = render(alt)
            answers = {}
            for group in BUNDLES:
                path = out/"public"/group/name
                path.mkdir(parents=True,exist_ok=True)
                expected = bundle(files,group)
                for file,raw in expected.items():
                    (path/file).write_bytes(raw)
                if {p.name for p in path.iterdir()}!=expected.keys() or any(
                        (path/f).read_bytes()!=raw for f,raw in expected.items()):
                    raise ValueError("bundle mismatch")
                if group=="pointers":
                    check_pointers(alt,path)
                if group=="full":
                    validate(w if breach=="pointer" else alt,path,replay=False,pointer_world=alt)
                answers[group] = solve(path)
            if not breach:
                w["proofs"] = certify(w,out/"public",answers)
            stream.write((json.dumps(w,separators=(",",":"))+"\n").encode())
            for i in w["incidents"]:
                hit = exposed(w,i)
                for u in i["scope"]:
                    actual = "affected" if u in hit else "not-affected"
                    labels = [answers[g][i["id"],u][0] for g in BUNDLES]
                    if not breach and set(labels)-{actual,"either","unproven"}:
                        raise ValueError((i,u,actual,labels))
                    rows.append([name,i["id"],u,actual,*labels,i["difficulty"]])
    (sealed/"truth.csv").write_bytes(csv_bytes("truth",rows))
    return {g:Counter(r[j+4] for r in rows) for j,g in enumerate(BUNDLES)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", required=True)
    parser.add_argument("--incidents", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--breach",choices=("vanish","pointer"))
    args = parser.parse_args()
    if args.incidents < 1:
        parser.error("positive incident count required")
    print(generate(args.seed,args.incidents,args.out,args.breach))
