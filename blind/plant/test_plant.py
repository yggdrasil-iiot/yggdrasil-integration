import csv
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from copy import deepcopy

from plant import generate
from possible import solve, latest, idle, plateau
from records import read, station
from score import score
from twins import exposed, validate, exchange, perturb


class PlantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=".")
        cls.root = Path(cls.temp.name)
        cls.out = cls.root/"first"
        cls.counts = generate("practice-2", 20, cls.out)
        cls.path = cls.out/"public"/"shift-0001"
        cls.truth = cls.out/"sealed"/"truth.csv"
        cls.w = json.loads((cls.truth.parent/"shift-0001"/"world.json").read_bytes())
        cls.labels = solve(cls.path)
        cls.rows = list(read(cls.truth.parent,"truth"))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_reproducible(self):
        self.assertTrue(all(self.counts[k]>0 for k in ("affected","not-affected","either")))
        other = self.root/"second"
        generate("practice-2",20,other)
        for file in self.out.rglob("*"):
            if file.is_file():
                data = file.read_bytes()
                self.assertNotIn(b"\r",data)
                self.assertEqual(data,(other/file.relative_to(self.out)).read_bytes())
        self.assertEqual(len(self.labels),100)
        self.assertEqual(len(latest(self.path)),20)

    def test_twins(self):
        covered = set()
        for i in self.w["incidents"]:
            if i["difficulty"]!="blackout":
                continue
            original, = exposed(self.w,i)
            visible = {r["unit"] for r in read(self.path,"occupancy")}
            other, = set(i["scope"])-visible-{original}
            self.assertEqual(exposed(self.w,i),{original})
            alt = exchange(self.w,original,other)
            validate(alt,self.path,replay=True)
            self.assertEqual(exposed(alt,i),{other})
            for u in (original,other):
                self.assertEqual(self.labels[i["id"],u][0],"either")
            covered.add(i["kind"])
        self.assertEqual(covered,{"tool-check","wrong-program"})

    def test_scans(self):
        from possible import scan_tracks, occupants
        tracks = scan_tracks(self.path,1000)
        for s,track in tracks.items():
            self.assertEqual(len(track),2*sum(v[0]==s for v in self.w["visits"]))
            self.assertIn(None,track)
        for edit in ("tail","number","cancel","extra"):
            w = deepcopy(self.w)
            if edit=="tail":
                w["plan"]["totals"]["S2"]+=1
            elif edit=="number":
                w["plan"]["scans"][0][-1]+=1
            elif edit=="cancel":
                next(r for r in w["plan"]["scans"] if r[3]=="cancel")[-1]+=1
            else:
                w["visits"].pop()
            with self.subTest(edit=edit),self.assertRaises(ValueError):
                validate(w,self.path)
        a,b = (0,1,"arrive","A",1),(10,11,"depart","A",4)
        self.assertEqual(occupants([a,b],3,7),{"A"})
        self.assertIsNone(occupants([a,None,None,b],3,7))

    def test_production(self):
        from plant import history, observe
        from records import TOOLS
        worlds = []
        for seed in ("timing-one","timing-two"):
            rng = random.Random(seed)
            w = history(rng,0,[("tool-check","ordinary")]*20,False)
            observe(w,rng)
            previous = {}
            counts = set()
            for s,a,b,u in w["visits"]:
                if s in previous:
                    self.assertTrue(4000<=a-previous[s]<=20000)
                previous[s] = b
                for tool in TOOLS:
                    if station(tool)!=s:
                        continue
                    work = [x for x in w["bolts"][tool] if a<=x[0]<b]
                    self.assertTrue(4000<=work[0][0]-a<=12000)
                    self.assertGreaterEqual(b-work[-1][1],4000)
                    counts.add(len(work))
            self.assertEqual(counts,{1,2,3,4})
            worlds.append(w)
        self.assertNotEqual([v[1:3] for v in worlds[0]["visits"]],
                            [v[1:3] for v in worlds[1]["visits"]])

    def test_public_witnesses(self):
        from possible import Evidence
        from witness import certificates
        worlds = list(certificates(self.path,Evidence(self.path)))
        self.assertEqual(len(worlds),2)
        for key,(label,_) in self.labels.items():
            hits = {answers[key] for _,answers in worlds}
            if label=="either":
                self.assertEqual(hits,{True,False})
            elif label!="unproven":
                self.assertEqual(hits,{label=="affected"})

    def test_start_only(self):
        i = dict(self.w["incidents"][0],kind="tool-check",status="closed")
        t,end,u,*_ = self.w["bolts"][i["tool"]][0]
        i.update(left=t+1,right=end)
        self.assertFalse(exposed(self.w,i))
        i.update(left=t-1,right=t)
        self.assertEqual(exposed(self.w,i),{u})

    def test_definite(self):
        rng = random.Random("shake")
        definite = [(i,u,label) for i in self.w["incidents"] for u in i["scope"]
                    for label,_ in [self.labels[i["id"],u]] if label in ("affected","not-affected")]
        self.assertGreaterEqual(len(definite),10)
        cache = {}
        for trial in range(24):
            alt = perturb(self.w,rng)
            validate(alt,self.path,replay=True,cache=cache)
            for i,u,label in definite:
                changed = next(x for x in alt["incidents"] if x["id"]==i["id"])
                self.assertEqual(u in exposed(alt,changed),label=="affected")

    def test_checker(self):
        for edit in ("clock","sequence","report","scan","program","choice","dwell","cutoff"):
            w = deepcopy(self.w)
            if edit=="clock":
                w["clocks"]["mes"][0][2]=1001
            if edit=="sequence":
                w["bolts"]["T11"][0][-1]=2
            if edit=="report":
                w["incidents"][0]["left"]+=1
            if edit=="scan":
                w["visits"][0][1]+=1
            if edit=="program":
                w["bolts"]["T21"][0][3]="TP-99"
            if edit=="choice":
                order = next(o for o in w["orders"] if o[-1])
                order[-1]=order[-2]+3001
            if edit=="dwell":
                w["runs"]["T11"][0][1]=w["runs"]["T11"][0][0]+1000
            if edit=="cutoff":
                w["cutoff"]=w["start"]
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                validate(w,self.path)

    def test_violations(self):
        out = self.root/"violations"
        generate("separate",7,out,True)
        w = json.loads((out/"sealed"/"shift-0001"/"world.json").read_bytes())
        with self.assertRaisesRegex(ValueError,"report time"):
            validate(w,out/"public"/"shift-0001")
        rows = list(read(out/"sealed","truth"))
        self.assertEqual(sum(r["truth"]=="affected" for r in rows),7)
        self.assertEqual({r["possible"] for r in rows},{"not-affected"})
        # Reinterpret the reports as honest. The same public shift is feasible.
        for i in w["incidents"]:
            for k in ("left","right","notice"):
                if i[k] is not None:
                    i[k]+=20000
        validate(w,out/"public"/"shift-0001",replay=True)

    def test_score(self):
        answers = self.root/"answers.csv"
        def write(rows):
            with answers.open("w",newline="",encoding="utf8") as f:
                out = csv.writer(f,lineterminator="\n")
                out.writerow("shift incidentId unit answer reason".split())
                out.writerows(rows)
        reply = [[r["shift"],r["incidentId"],r["unit"],"unknown","evidence"] for r in self.rows]
        write(reply)
        values = score(self.truth,self.out/"public",answers)
        self.assertEqual(values["overall"]["unknown_rate"],1)
        self.assertEqual(values["overall"]["avoidable_holds"],self.counts["not-affected"])
        self.assertEqual(values["overall"]["unnecessary_holds"],
                         sum(r["truth"]=="not-affected" for r in self.rows))
        cmd = [sys.executable,"score.py","--truth",self.truth,"--public",self.out/"public",
               "--answers",answers]
        for row in reply:
            row[3:] = ["not-affected",""]
        write(reply)
        result = json.loads(subprocess.check_output(cmd))
        self.assertEqual(result["overall"]["false_releases"],sum(r["truth"]=="affected" for r in self.rows))
        self.assertEqual(result["overall"]["unsupported_certainties"],self.counts["either"])
        both = [sys.executable,"score.py","--main",self.out,"--violations",self.out,
                "--answers",answers,"--violations-answers",answers]
        self.assertEqual(json.loads(subprocess.check_output(both)),dict(main=result,violations=result))
        for bad in (reply[:-1],reply+[reply[0]],reply+[["extra","I","U","unknown","why"]]):
            write(bad)
            self.assertEqual(subprocess.run(cmd,capture_output=True).returncode,2)

    def test_evidence_limits(self):
        rows = [(n*1000,n*1000,"A",n,{"Running":"0","SelectionCount":"1"}) for n in range(6)]
        self.assertTrue(idle(rows,500,4500))
        self.assertFalse(idle(rows[:2]+rows[3:],500,4500))
        self.assertTrue(plateau(rows,(1200,1500),2500,2600,False))
        self.assertFalse(plateau(rows,(1200,1500),2500,2600,True))
        self.assertFalse(plateau(rows[:2]+[(5000,5000,"B",1,rows[-1][-1])],
                                 (1200,1500),2500,2600,False))


if __name__=="__main__":
    unittest.main()
