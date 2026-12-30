import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from random import Random
from plant import generate, history, observe, schedule, observed_world
from twins import check_breach, validate, physical, exposed, check_pointers, check_signals
from records import read, render, BUNDLES, pointer


class Factory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory(dir=".")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        generate("practice-3",20,cls.root)
        cls.w = json.loads((cls.root/"sealed/history.jsonl").read_bytes())
        cls.folder = cls.root/"public/full/shift-0001"

    def test_replay_every_either(self):
        seen = self.check_shift(self.root,self.w)
        self.assertEqual({g for _,_,g in seen},set(BUNDLES))

    def check_shift(self,root,w):
        from witnesses import candidate, MODES
        from records import bundle
        expected = {(r["incidentId"],r["unit"],g)
                    for r in read(root/"sealed","truth") for g in BUNDLES
                    if r["shift"]==w["shift"] and r["possible_"+g]=="either"}
        seen = set()
        public = root/"public"
        validate(w,public/"full"/w["shift"])
        original = render(w)
        for mode,claims in w["proofs"].items():
            alt = candidate(w,mode)
            validate(alt,public/MODES[mode]/w["shift"])
            files = render(alt)
            for g in sorted({r[0] for r in claims}):
                self.assertEqual(bundle(original,g),bundle(files,g))
                folder = public/g/w["shift"]
                for name,data in bundle(files,g).items():
                    self.assertEqual((folder/name).read_bytes(),data)
            for g,key,u in claims:
                i = next(i for i in w["incidents"] if i["id"]==key)
                j = next(i for i in alt["incidents"] if i["id"]==key)
                self.assertNotEqual(u in exposed(w,i),u in exposed(alt,j))
                self.assertNotIn((key,u,g),seen)
                seen.add((key,u,g))
        self.assertEqual(seen,expected)
        return seen

    def test_invalid_twins(self):
        from witnesses import candidate
        def corrupt(number,w):
            rows = w["bolts"]["T11"]
            if number==1:
                w["clocks"]["mes"][0][2] = 1001
            elif number==2:
                run = w["runs"]["T11"][0]
                run[1] = run[0]+1999
            elif number==3:
                rows[0][3] = "TP-99"
            elif number==4:
                next(b for b in rows if b[5])[-1] += 1
            elif number==5:
                w["visits"][0][1] += 1
            elif number==6:
                next(o for o in w["orders"] if o[-1])[-1] += 4000
            elif number==7:
                w["choices"]["T11"].insert(0,[500,"TP-10",""])
            elif number==8:
                w["incidents"][0]["scope"].pop()
            elif number==9:
                b = next(b for b in rows if b[5] is None and 0<b[0]%1000<=750)
                rows.remove(b)
            elif number==10:
                i = w["incidents"][0]
                i["left"] = i["anchor"]-1
                if pointer(w,i)==pointer(self.w,self.w["incidents"][0]):
                    i["left"] += 1
            else:
                w["cutoff"] = w["end"]

        messages = ("clock bound","dwell","latched program","sequence","final scan",
                    "confirmation","good signal","scope rows","pull count","pointer","receipt")
        for n,message in enumerate(messages,1):
            with self.subTest(guarantee=n):
                alt = candidate(self.w,"routes")
                corrupt(n,alt)
                group = {9:"pulls",10:"full"}.get(n,"base")
                with self.assertRaisesRegex(ValueError,message):
                    validate(alt,self.root/"public"/group/self.w["shift"],replay=False)


    def test_check_endpoints(self):
        for numbered in (True,False):
            t,_,u,*_ = next(b for b in self.w["bolts"]["T11"]
                             if (b[5] is not None)==numbered)
            i = dict(id="probe",kind="tool-check",tool="T11",status="closed",
                     left=t-1,right=t)
            snap = pointer(self.w,i)
            self.assertEqual((snap[5]-snap[2],snap[6]-snap[3]),(int(numbered),1))
            self.assertEqual(exposed(self.w,i),{u})
            for end in (t,t+1):
                i.update(left=t,right=end)
                snap = pointer(self.w,i)
                self.assertEqual(snap[1:4],snap[4:7])
                self.assertEqual(exposed(self.w,i),set())

    def test_full_empty_checks(self):
        from possible import Evidence, latest
        evidence = Evidence(self.folder)
        reports = latest(self.folder)
        # Place the passing check exactly at the first start of a visit.
        i = next(i for i in self.w["incidents"]
                 if i["kind"]=="tool-check" and i["status"]=="closed")
        key = i["id"]
        snap = pointer(self.w,dict(i,left=i["anchor"],right=i["anchor"]+1))
        ptr = evidence.ptr[key]
        for j,side in ((1,"from"),(4,"to")):
            for k,name in enumerate(("Session","Sequence","Pulls")):
                ptr[side+name] = str(snap[j+k])
        for u in i["scope"]:
            self.assertEqual(evidence.classify(reports[key],u),
                             ("not-affected","no starts between check snapshots"))
        empty = {r["incidentId"] for r in read(self.folder,"pointers")
                 if r["fromPulls"] and all(r["from"+k]==r["to"+k]
                                           for k in ("Session","Sequence","Pulls"))}
        self.assertTrue(empty)
        for row in read(self.root/"sealed","truth"):
            if row["incidentId"] in empty:
                self.assertEqual(row["possible_full"],"not-affected")

    def test_edge_truth(self):
        i = next(i for i in self.w["incidents"] if i["left"] is not None
                 and "edge" in i["difficulty"])
        self.assertEqual(i["right"],i["anchor"])
        u = next(b[2] for b in self.w["bolts"][i["tool"]] if b[0]==i["anchor"])
        hits = [r["unit"] for r in read(self.root/"sealed","truth")
                if r["incidentId"]==i["id"] and r["truth"]=="affected"]
        self.assertEqual(hits,[u])
        self.assertEqual(exposed(self.w,dict(i,right=i["anchor"]-1)),set())

    def test_truth(self):
        facts = list(read(self.root/"sealed","truth"))
        self.assertEqual(len(facts),100)
        for row in facts:
            i = self.w["incidents"][int(row["incidentId"][1:])-1]
            self.assertEqual(row["truth"]=="affected",row["unit"] in exposed(self.w,i))
            for group in BUNDLES:
                self.assertIn(row["possible_"+group],(row["truth"],"unproven","either"))

    def test_shared(self):
        files = render(self.w)
        for group in BUNDLES:
            folder = self.root/"public"/group/"shift-0001"
            for name,data in files.items():
                if name not in ("pulls.csv","pointers.csv"):
                    self.assertEqual((folder/name).read_bytes(),data)
                self.assertNotIn(b"\r",data)
        for r in read(self.root/"public/pointers/shift-0001","pointers"):
            self.assertFalse(r["fromPulls"] or r["toPulls"])

    def test_bad_qms_and_sequence(self):
        w = deepcopy(self.w)
        i = w["incidents"][0]
        field = "left" if i["left"] else "notice"
        i[field] -= 61000
        with self.assertRaisesRegex(ValueError,"report time"):
            validate(w,self.root/"public/base/shift-0001",replay=False)
        w = deepcopy(self.w)
        b = next(b for b in w["bolts"]["T11"] if b[5])
        b[5] += 1
        with self.assertRaisesRegex(ValueError,"sequence"):
            physical(w)

    def test_breach_files(self):
        for breach in ("vanish","pointer"):
            with TemporaryDirectory(dir=".") as d:
                root = Path(d)
                generate("probe",4,root,breach)
                w = json.loads((root/"sealed/history.jsonl").read_bytes())
                full = root/"public/full/shift-0001"
                with self.assertRaises(ValueError):
                    validate(w,full,replay=False)
                if breach=="pointer":
                    validate(w,root/"public/base/shift-0001")
                else:
                    validate(observed_world(w,breach),full)

    def test_repeat(self):
        with TemporaryDirectory(dir=".") as d:
            second = Path(d)
            generate("practice-3",20,second)
            for f in self.root.rglob("*"):
                if f.is_file():
                    self.assertEqual(f.read_bytes(),(second/f.relative_to(self.root)).read_bytes())

    def test_spacing(self):
        w = deepcopy(self.w)
        b = w["bolts"]["T11"]
        b.insert(1,[b[0][0]+500,b[0][1]+500,*b[0][2:5],None])
        with self.assertRaisesRegex(ValueError,"spacing"):
            physical(w)

    def test_corruption(self):
        for file,old,new,check in [
            ("pointers",b"I001",b"I999",check_pointers),
            ("signals",b",Running,0,",b",Running,1,",check_signals),
            ("pulls",b"T11,0,",b"T11,9,",check_signals),
            ("occupancy",b",arrive,",b",depart,",lambda w,p:validate(w,p,replay=False))]:
            with self.subTest(file=file):
                path = self.folder/(file+".csv")
                raw = path.read_bytes()
                try:
                    path.write_bytes(raw.replace(old,new,1))
                    with self.assertRaises(ValueError):
                        check(self.w,self.folder)
                finally:
                    path.write_bytes(raw)

    def test_breaches(self):
        for breach in ("pointer","vanish"):
            rng = Random("breach")
            jobs = list(schedule(rng,100))
            far = 0
            for j in range(5):
                w = history(rng,j,jobs[j*20:j*20+20],breach)
                observe(w,rng)
                alt = observed_world(w,breach)
                w["breach"] = breach
                check_breach(w,alt)
                physical(w)
                physical(alt)
                for i,h in zip(w["incidents"],alt["incidents"]):
                    self.assertTrue(exposed(w,i)-exposed(alt,h))
                    if breach=="pointer":
                        x,y = pointer(w,i),pointer(alt,h)
                        if "far" in i["difficulty"]:
                            far += 1
                            self.assertGreater(y[2]-x[2] if i["left"] else y[-1]-x[-1],1)
                        else:
                            self.assertEqual(y[2]-x[2] if i["left"] else y[-1]-x[-1],1)
                            if i["left"]:
                                self.assertEqual(y[3]-x[3],1)
                    else:
                        x,y = pointer(w,i),pointer(alt,h)
                        self.assertEqual(x[:3]+x[4:6]+x[7:],y[:3]+y[4:6]+y[7:])
                        if i["left"]:
                            self.assertEqual(x[6]-x[3],1)
                            self.assertEqual(y[6]-y[3],0)
            self.assertEqual(far,50 if breach=="pointer" else 0)


if __name__=="__main__":
    unittest.main()
