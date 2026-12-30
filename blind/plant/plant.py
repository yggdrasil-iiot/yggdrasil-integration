"""Make the physical history, freeze observation decisions, then publish."""
import argparse
import json
import random
from collections import Counter
from pathlib import Path

from records import TOOLS, NORMAL, WRONG, station, session, csv_bytes, render
from possible import solve
from twins import validate, exposed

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


def history(rng, index, jobs, violations):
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
        if violations:
            profile = "silent"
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
                    work[device].append((starts,u))
                    if k==2 and device==tool:
                        a = first
        if j < len(jobs):
            key = f"I{j+1:03d}"
            idle = profile == "idle"
            center = a + (20000 if idle else 0)
            i = dict(id=key, kind=kind, difficulty=profile, tool=tool, scope=cars[:5],
                     status="withdrawn" if profile == "withdrawal" else "closed",
                     change="", program="", notice=None, left=None, right=None)
            rng.shuffle(i["scope"])
            w["incidents"].append(i)
            if kind == "tool-check":
                i["left"], i["right"] = center-7000, center+8000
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
                if violations:
                    changes.extend([[a+14000, WRONG, ""], [a+27500, NORMAL, ""]])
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
        for starts,u in work[tool]:
            w["runs"][tool].append([starts[0]-1200, starts[-1]+1400])
            for b in starts:
                while c < len(choices) and choices[c][0] <= b:
                    p = choices[c][1]
                    c += 1
                sid = session(w, b)
                counts[sid] += 1
                w["bolts"][tool].append([b, b+250, u, p, sid, counts[sid]])
    return w


def observe(w, rng):
    plan = dict(scans=[], events=[], reports={}, results={}, samples={},
                latency={t: rng.randrange(80, 401) for t in TOOLS}, lost=[rng.choice(TOOLS)])
    w["plan"] = plan
    profiles = {}
    for i in w["incidents"]:
        key, d = i["id"], i["difficulty"]
        profiles[(int(key[1:])-1)] = d
        a, b, n = i["left"], i["right"], i["notice"]
        if d == "silent":
            if n is None:
                a, b = a+20000, b+20000
            else:
                n += 20000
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
            if (d == "blackout" and idx and idx+1<len(bolts) and seq%2==0
                    and bolts[idx+1][4]==bolts[idx-1][4]
                    and bolts[idx+1][0]-bolts[idx-1][0]<7000
                    and bolts[idx+1][3]==bolts[idx-1][3]==bolts[idx][3]):
                plan["results"][key] = []
            if d == "burst" and seq%2:
                plan["results"][key] = [55000, 79000]
            if d in ("blackout", "burst", "edge", "handoff"):
                sample = t//1000*1000
                edit = {"blackout": "gap", "burst": "partial", "edge": "bad", "handoff": "lag"}[d]
                if edit=="gap":
                    sample = (next(a for a,b in w["runs"][tool] if a<=t<b)//1000-2)*1000
                if edit!="partial" or not any(abs(c[0]-sample)<2000 for c in w["choices"][tool]):
                    plan["samples"][tool+str(sample)] = edit


def generate(seed, n, out, violations=False):
    rng = random.Random(seed)
    jobs = list(schedule(rng, n))
    rows = []
    for k in range(0, n, 20):
        name = f"shift-{k//20+1:04d}"
        pub, private = out/"public"/name, out/"sealed"/name
        pub.mkdir(parents=True, exist_ok=True)
        private.mkdir(parents=True, exist_ok=True)
        w = history(rng, k//20, jobs[k:k+20], violations)
        observe(w, rng)
        for file, raw in render(w).items():
            (pub/file).write_bytes(raw)
        (private/"world.json").write_bytes((json.dumps(w, separators=(",", ":"))+"\n").encode())
        if violations:
            from copy import deepcopy
            honest = deepcopy(w)
            for i in honest["incidents"]:
                for field in ("left","right","notice"):
                    if i[field] is not None:
                        i[field] += 20000
            validate(honest,pub)
        else:
            validate(w, pub, replay=False)
        answers = solve(pub)
        for i in w["incidents"]:
            hit = exposed(w, i)
            for u in i["scope"]:
                actual = "affected" if u in hit else "not-affected"
                label, proof = answers[i["id"], u]
                if not violations and label not in (actual, "either", "unproven"):
                    raise ValueError((i, u, actual, label))
                rows.append([name, i["id"], u, actual, label, i["difficulty"], proof])
    (out/"sealed"/"truth.csv").write_bytes(csv_bytes("truth", rows))
    return Counter(r[4] for r in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", required=True)
    parser.add_argument("--incidents", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--violations", action="store_true")
    args = parser.parse_args()
    if args.incidents < 1:
        parser.error("positive incident count required")
    print(generate(args.seed, args.incidents, args.out, args.violations))
