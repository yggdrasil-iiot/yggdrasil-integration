import random
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from audit import affected, audit, certify_breach, physical, window, distribution, inspect
from plant import generate, history, jobs, schedule
from possible import alternatives, labels, Evidence
from records import SETS, bundle, render, station, encode, ts, sec, rows
from score import score


def projected(w):
    files=render(w)
    return {s:bundle(files,s) for s in SETS}


class PublicEvidence(unittest.TestCase):
    def example(self,changes=(),signals=(),prior=True):
        def check(n,a,b,obs,count):
            return ("C"+str(n),n,"T11","A","failed" if n==3 else "passed",
                    ts(a),ts(b),ts(300),"",ts(obs),count,ts(obs),"good","urn:X","N")
        data={
            "clock":[("plc-s1","synced",ts(0)),("mes","synced",ts(0)),
                     ("tool-s1","synced",ts(0)),*changes],
            "checks":[check(1,40,52,30,1000),check(2,100,112,80,1001),
                      check(3,220,232,250,1003)][0 if prior else 1:],
            "incidents":[("I",1,"T11","C3","closed",ts(310))],
            "occupancy":[("A","U","S1","arrive",ts(140),ts(200),"",1),
                         ("B","U","S1","depart",ts(160),ts(201),"",2)],
            "scan-totals":[("S1",2)],"signals":signals,"tightenings":[]}
        return Evidence({k:encode(k,v) for k,v in data.items()})

    def test_equal_stamp_requires_both_fences(self):
        # The first count can be from 79, before a swap at 80 and
        # identity read at 81. Without the earlier URI there is no bound.
        e=self.example(prior=False)
        self.assertIsNone(e.budget(*e.pair("I")))
        self.assertEqual(e.prove("I","U"),"unproven")
        e=self.example()
        self.assertEqual(e.budget(*e.pair("I")),2)
        # A count at 220 and a read at 240 can both stamp 250.
        e=self.example([("plc-s1","unsynced",ts(200)),("plc-s1","synced",ts(245))])
        self.assertIsNone(e.budget(*e.pair("I")))
        self.assertEqual(e.prove("I","U"),"unproven")

    def test_change_windows_and_reversed_rows(self):
        e=self.example([("plc-s1","unsynced",ts(200)),("plc-s1","synced",ts(300))])
        for x in (-60,0,60,140,360):
            self.assertEqual(e.bounds("T11",ts(x)),(x-30,x+30))
        self.assertEqual(e.bounds("T11",ts(361)),(360,362))
        for clock in ("mes","tool-s1","plc-s1"):
            changes=[(clock,"unsynced",ts(80)),(clock,"synced",ts(100))]
            for order in (changes,changes[::-1]):
                e=self.example(order)
                self.assertEqual(e.interval(clock,ts(170)),(140,200))

    def test_session_order_and_overlapping_witnesses(self):
        def sample(s,n,x,v,d):
            return ("T11",v,ts(x),ts(x+d),"good",s,n)
        signals=[sample("Z",1,100,0,5),sample("Z",2,101,1,0),
                 sample("A",1,110,0,5),sample("A",2,111,1,0)]
        for order in (signals,signals[::-1]):
            self.assertEqual(self.example(signals=order).rises["T11"],[(100,101),(110,111)])
        # A wide running witness may fall after the next stop. Never
        # charge two rises when the two ones can share one long run.
        signals=[sample("X",1,90,0,5),sample("Y",1,101,1,5),
                 sample("B",1,100,0,5),sample("B",2,101,0,0),sample("Q",1,115,1,5)]
        self.assertLessEqual(len(self.example(signals=signals).rises["T11"]),1)


class Exam(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rng=random.Random(11)
        cls.w=history(rng,0,next(jobs(rng,20,"")),"")
        cls.public=projected(cls.w)
        cls.answers=labels(cls.w,cls.public,cls.w)

    def test_profiles_and_bounds(self):
        audit(self.w,self.public)
        worlds=schedule("20260302",200)
        stats=distribution(worlds)
        self.assertEqual(len(stats["tags"]),26)
        self.assertEqual(stats["tags"]["gap"],60)
        self.assertGreater(len({b-a for w in worlds for _,a,b in w.gaps}),30)
        self.assertEqual({len(i.scope) for w in worlds for i in w.cases},set(range(6,17)))
        for w in worlds:
            physical(w)
            for i in w.cases:
                if "asset-swap" in i.tags:
                    self.assertEqual(window(w,i)[0],w.start)
        for j in range(4):
            self.assertLess(sum(v[j]=="unproven" for v in self.answers.values()),len(self.answers)*.2)

    def test_traps_and_instrumentation(self):
        worlds=schedule("20260302",200)
        flips=[]
        depths=set()
        stale=set()
        for w in worlds:
            for clock,a,b in w.drift:
                delta=sec(w.stamp(clock,b))-sec(w.stamp(clock,a))
                if abs(delta)<60:
                    flips.append(delta<0)
            depths.update(w.corrections.values())
            self.assertEqual(set(w.delays["T11"]),set(range(6)))
            self.assertTrue(all(w.start<x<w.end for x in [*w.first.values(),*w.last.values()]))
            self.assertTrue(any(a==1 and b==-1 for a,b in zip(w.errors["mes"],w.errors["mes"][1:])))
            for i in w.cases:
                if "same-stamp" in i.tags:
                    clock="plc-"+station(i.tool).lower()
                    c,=[c for c in w.checks if c.id in (i.good,i.fail) and c.sample<c.read]
                    self.assertEqual(w.stamp(clock,c.sample),w.stamp(clock,c.read))
                    stale.add(c.outcome)
                    if c.outcome=="passed":
                        self.assertIn("part-swap",i.tags.split("|"))
                        self.assertTrue(any(t==i.tool and part and c.sample<x<c.read
                                            for x,t,part,_,_ in w.changes))
                    else:
                        self.assertLess(c.sample,max(r.a for r in w.runs if r.jig==c.id))
                if "split-run" in i.tags:
                    x=next(r.a for r in w.runs if r.jig==i.good)
                    clock="plc-"+station(i.tool).lower()
                    self.assertIn(x+1,w.splits[i.tool])
                    self.assertLess(abs(sec(w.stamp(clock,x-1))-sec(w.stamp(clock,x+1))),60)
        self.assertEqual(stale,{"passed","failed"})
        self.assertEqual(depths,{1,2})
        self.assertEqual(sum(flips)*2,len(flips))
        self.assertGreaterEqual(len(flips),4)

    def test_public_identifiers(self):
        rng=random.Random(21)
        w=history(rng,0,[("part-swap",""),("break",""),("asset-swap",""),
                         ("late-original|reverse",""),("split-run","")],"")
        files=render(w)
        audit(w,{name:bundle(files,name) for name in SETS})
        fields={"unit","eventId","replaces","checkId","asset","serialNumber",
                "failedCheck","incidentId","breakId","session"}
        identities={}
        for k in ("occupancy","checks","incidents","scope","breaks","sessions","tightenings"):
            for row in rows(files,k):
                for key in fields & row.keys():
                    if row[key]:
                        self.assertRegex(row[key],r"^[0-9a-f]{24}$")
                if k=="checks":
                    uri=row["productInstanceUri"]
                    self.assertRegex(uri,r"^urn:part:[0-9a-f]{24}$")
                    self.assertEqual(identities.setdefault(uri,row["serialNumber"]),row["serialNumber"])
        self.assertEqual(len(identities),len(set(identities.values())))
        self.assertGreater(len(identities),len({c.tool for c in w.checks}))
        for k in ("checks","scope","incidents","breaks"):
            keys=[r[next(iter(r))] for r in rows(files,k)]
            self.assertEqual(keys,sorted(keys))

    def test_correction_keeps_station(self):
        w=history(random.Random(22),0,[("late-original|reverse","")],"")
        files=render(w)
        scans=list(rows(files,"occupancy"))
        correction=next(r for r in scans if r["replaces"])
        correction["station"]="S2" if correction["station"]=="S1" else "S1"
        files["occupancy"]=encode("occupancy",(r.values() for r in scans))
        with self.assertRaisesRegex(ValueError,"correction station"):
            audit(w,{name:bundle(files,name) for name in SETS})

    def test_swap_population(self):
        worlds=schedule("20260302",200)
        swaps=up=0
        for w in worlds:
            counts={r["checkId"]:r["cycles"] for r in rows(render(w,small=True),"checks")}
            for i in w.cases:
                if "part-swap" in i.tags.split("|"):
                    swaps+=1
                    a,b=counts[i.good],counts[i.fail]
                    up+=bool(a and b and int(b)>int(a))
        stats=distribution(worlds)
        self.assertEqual((stats["swaps"],stats["increasing"]),(swaps,up))
        self.assertGreaterEqual(2*up,swaps)

    def test_check_variation_and_conflicts(self):
        counts=set()
        durations=set()
        slots={"withdrawn-check":set(),"failed-between":set()}
        away=recent=0
        for w in schedule("20260302",200):
            jigs=Counter(r.jig for r in w.runs if r.jig)
            for c in w.checks:
                counts.add(jigs[c.id])
                durations.add(c.b-c.a)
            for i in w.cases:
                p,f=(next(c for c in w.checks if c.id==k) for k in (i.good,i.fail))
                if "stale-count" in i.tags:
                    recent+=p.b<f.sample<f.a
                    self.assertTrue(any(r.tool==i.tool and any(f.sample<x<f.read for x,*_ in r.bolts)
                                        for r in w.runs))
                for c in w.checks:
                    if not p.b<c.a<f.a:
                        continue
                    if c.asset==p.asset and c.tool!=p.tool:
                        away+=1
                        self.assertIn("asset-swap",i.tags)
                        self.assertLess(w.numbers[p.id],w.numbers[c.id])
                        self.assertLess(w.numbers[c.id],w.numbers[f.id])
                        self.assertEqual(window(w,i)[0],w.start)
                    for tag in slots:
                        if tag in i.tags and c.tool==i.tool:
                            k=sum(st==station(i.tool) and p.b<a<b<c.a for st,a,b,u in w.visits)
                            self.assertGreater(k,0)
                            slots[tag].add(k)
                            self.assertTrue(any(r.tool==i.tool and r.bolts and p.b<r.a<c.a for r in w.runs))
        self.assertEqual((away,recent),(4,4))
        self.assertEqual(counts,{1,2,3})
        self.assertEqual(durations,set(range(10,61)))
        self.assertTrue(all(len(s)>1 for s in slots.values()))

    def test_counter_mix_from_csv(self):
        worlds=schedule("20260302",200)
        residuals={"part-swap":[],"break":[]}
        for w in worlds:
            counts={r["checkId"]:r["cycles"] for r in rows(render(w,small=True),"checks")}
            for i in w.cases:
                for tag in residuals:
                    if tag in i.tags.split("|"):
                        p,f=(next(c for c in w.checks if c.id==k) for k in (i.good,i.fail))
                        starts=sum(r.tool==i.tool and p.sample<r.a<=f.sample for r in w.runs)
                        residuals[tag].append(int(counts[f.id])-int(counts[p.id])-starts)
        for values in residuals.values():
            self.assertEqual(sum(abs(x)<=3 for x in values),round(len(values)/3))
            self.assertLess(min(values),-3)
            self.assertGreater(max(values),3)
        for w in worlds:
            w.changes=[(x,t,part,100,report) for x,t,part,d,report in w.changes]
        with self.assertRaisesRegex(ValueError,"counter mix"):
            distribution(worlds)

    def test_five_second_receipt_limit(self):
        from copy import deepcopy
        w=deepcopy(self.w)
        t="T11"
        w.delays[t][w.first[t]-w.start]=6
        with self.assertRaisesRegex(ValueError,"signal delay"):
            audit(w,projected(w))

    def test_boundaries_and_breach_positions(self):
        from copy import copy
        w=copy(self.w)
        w.final=False
        w.end=w.start+7199
        with self.assertRaisesRegex(ValueError,"shift"):
            physical(w)
        w=copy(self.w)
        w.first={**w.first,"T11":w.start}
        with self.assertRaisesRegex(ValueError,"session"):
            audit(w,self.public)
        for kind in ("reset","order","swap-back"):
            tags=[deck[0][0] for deck in jobs(random.Random(12),40,kind)]
            self.assertGreater(sum(a!=b for a,b in zip(tags,tags[1:])),1)
        worlds=schedule("20260302",100,"reset")
        tags=[w.cases[0].tags for w in worlds]
        self.assertGreater(sum(a!=b for a,b in zip(tags,tags[1:])),1)
        slots=set()
        for w in worlds:
            for i in w.cases:
                units=[u for s,a,b,u in sorted(w.visits) if s==station(i.tool) and u in i.scope]
                slots.add(units.index(i.target)-2)
        self.assertGreater(len(slots),5)

    def test_plain_quota(self):
        self.assertGreaterEqual(distribution(schedule("6",100))["tags"]["plain"],3)

    def test_distribution_rejects_bias(self):
        worlds=schedule("20260302",200)
        for w in worlds:
            w.gaps=[(t,a,a+20) for t,a,b in w.gaps]
        with self.assertRaisesRegex(ValueError,"uniform"):
            distribution(worlds)
        from copy import deepcopy
        w=deepcopy(self.w)
        i=w.cases[0]
        i.scope.pop()
        with self.assertRaisesRegex(ValueError,"scope"):
            inspect(w,i)

    def test_result_witnesses(self):
        # No stopped signal inside the hole. Different cars force two
        # runs, repeated bolts on the same car do not.
        e=Evidence.__new__(Evidence)
        e.zeros={"T11":[(1,1.25)]}
        e.ones={"T11":[(4,6,"A"),(9,11,"A"),(15,17,"B")]}
        self.assertEqual(e.forced("T11",0,30,12,14,"C"),2)
        self.assertEqual(e.forced("T11",0,30,12,14,"B"),1)
        self.assertEqual(e.forced("T11",2,30,12,14,"C"),0)

    def test_twins_full_render(self):
        from copy import copy
        seen=set()
        for i in self.w.cases:
            for u in i.scope:
                for old,new,change in alternatives(self.w,i,u):
                    if change:
                        continue
                    kind="move" if old and new and old[0].a!=new[0].a else "toggle" if old else "insert"
                    if kind in seen:
                        continue
                    other=copy(self.w)
                    other.runs=[r for r in self.w.runs if r not in old]+new
                    if affected(other,i,u)==affected(self.w,i,u):
                        continue
                    physical(other)
                    files=projected(other)
                    for j,s in enumerate(SETS):
                        if files[s]==self.public[s]:
                            self.assertEqual(self.answers[i.id,u][j],"either")
                    seen.add(kind)
        self.assertTrue({"toggle","insert"}<=seen)

    def test_reject_corruption(self):
        for k,old,new in [("signals",b",good,",b",bad,"),("cycles",b",1000,",b",2000,"),
                          ("occupancy",b"arrive",b"depart"),("checks",b"passed",b"failed")]:
            broken={s:{**f,k:f[k].replace(old,new,1)} if k in f else f for s,f in self.public.items()}
            with self.assertRaises(ValueError):
                audit(self.w,broken)

    def test_swap_back_full_interval_rises(self):
        # A result can obscure the stop before another visible run.
        # All rises together still exhaust the count in these near shifts.
        for seed,index,limit in (("4-swap-back",5,11),("review-",2,15)):
            with self.subTest(seed=seed):
                w=schedule(seed,100,"swap-back")[index]
                public=projected(w)
                engine=Evidence(public["counted"])
                targets=[i for i in w.cases if engine.budget(*engine.pair(i.id))==limit]
                self.assertTrue(targets)
                for i in targets:
                    self.assertEqual(engine.prove(i.id,i.target),"not-affected")
                self.assertIsNotNone(certify_breach(w,public))

    def test_breach_count_after_prior_jigs(self):
        for seed,index,tag in (("5-reset",8,"near"),("38-reset",6,"far")):
            with self.subTest(seed=seed):
                w=schedule(seed,100,"reset")[index]
                self.assertEqual(w.cases[0].tags,tag)
                for i in w.cases:
                    p=next(c for c in w.checks if c.id==i.good)
                    self.assertTrue(all(c.b<=p.sample for c in w.checks
                                        if c.tool==p.tool and c.a<p.a))
                certify_breach(w,projected(w))

    def test_breaches(self):
        for b in ("vanish","reset","order","swap-back"):
            rng=random.Random(25)
            for n,deck in enumerate(jobs(rng,4,b)):
                w=history(rng,n,deck,b)
                public=projected(w)
                audit(w,public)
                witness=certify_breach(w,public)
                proof=labels(w,public,witness)
                for i in w.cases:
                    self.assertTrue(affected(w,i,i.target))
                    self.assertEqual(proof[i.id,i.target][2],
                                     "unproven" if i.tags=="far" else "not-affected")
                    if i.tags=="near" and b!="vanish":
                        self.assertEqual(proof[i.id,i.target][1],"either")

    def test_determinism(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)
            def run():
                generate("test",2,out)
                return {p:p.read_bytes() for p in out.rglob("*.csv")}
            first=run()
            self.assertEqual(first,run())
            self.assertTrue(all(b"\r" not in v for v in first.values()))

    def test_score(self):
        facts=[]
        replies=[]
        for n,(truth,p,a) in enumerate([("affected","either","not-affected"),
                ("not-affected","not-affected","affected"),("not-affected","unproven","unknown")]):
            key=dict(shift="X",incidentId=str(n),unit="U")
            facts.append(dict(key,truth=truth,possible_hand=p,difficulty="gap|edge" if n else "plain"))
            replies.append(dict(key,answer=a,reason="test"))
        result=score(facts,replies,"hand")
        self.assertEqual(result["overall"],dict(total=3,false_releases=1,false_confirmations=1,
            unsupported_certainties=1,unnecessary_holds=2,avoidable_holds=1,unproven=1,unknown=1))
        self.assertEqual(result["by_gap"]["gap"]["total"],2)
        self.assertEqual(result["unproven_answers"][0]["answer"],"unknown")
        for bad in [replies[:-1],replies+replies,[dict(replies[0],reason="")]+replies[1:]]:
            with self.assertRaises(ValueError):
                score(facts,bad,"hand")


if __name__=="__main__":
    unittest.main()
