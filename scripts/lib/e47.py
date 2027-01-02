"""E47: does scripts/past_change.py say of a past change only what the files of a plant show, and name what is missing?

  python scripts/lib/e47.py <work folder> <folder of the test plant> <seed of it> <report file> [--jobs 4]

Shifts of the test plant of blind3/, whose truth is known, go through it as the export of a Korean and a German plant. A line of a hundred cars,
written here, then loses one guarantee, record or word after another; what must come out is in scenarios/e47.json, written by hand. Lines made up
at random (anyline.py), whose guarantees are true but end somewhere, are asked as well."""

import argparse
import collections
import concurrent.futures
import copy
import csv
import datetime
import hashlib
import json
import os
import pathlib
import random
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/lib"), str(ROOT / "scripts"), str(ROOT / "blind3/plant")]
import anyline
import changeplant
import otherplant
import past_change
import pastchange
import plant as testplant
import plantfiles
from anyplant import START
from blindfeed import ms
from plan import Plan
from records import Shift
from warranted import EVER

WANT = json.loads((ROOT / "scenarios/e47.json").read_text(encoding="utf-8"))
LINES, WEAKER, THROUGH_THE_TOOL = 4000, 600, 4


def tool(*args):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/past_change.py"), *map(str, args)], capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return r.returncode, r.stdout + r.stderr


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digests(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


def called(claim):
    return claim["id"] + ("/" + claim["of"] if "of" in claim else "")


def judged(records):
    inquiry = pastchange.PastChange(records)
    said = inquiry.judge()
    if len({a["change"] for a in said}) != len(said):
        raise SystemExit("one change is answered twice")
    return {a["change"]: a for a in said}, inquiry


def weaker(full, less):
    """What was said with a guarantee and is not said, or not left open, without it. Less may be known then, and nothing else."""
    wrong = []
    for change, f in full.items():
        l = less[change]
        if l["applied"]["answer"] not in (f["applied"]["answer"], "unknown") or "at" in l["applied"] and not covers(l["applied"]["at"], f["applied"]["at"]):
            wrong.append("applied")
        wrong += [k for k in ("why", "expected") if l[k].get("when") not in (f[k].get("when"), "unknown", None)]
        before = {c[:3]: c[3] for c in f["cars"] if c[3] != "unknown"}
        wrong += ["cars" for c in l["cars"] if c[3] != "unknown" and before.get(c[:3]) != c[3]]
        for a, b in zip(f["comparisons"], l["comparisons"], strict=True):
            wrong += [f"reason {c}" for c in b["reasons"] if c not in a["reasons"]] + [f"no longer open {c}" for c in a["open"] if c not in b["open"]]
            wrong += [f"denied {c}" for c in a["reasons"] if c not in b["reasons"] + b["open"]]
            for m, y in b["figures"].items():
                x = a["figures"][m]
                if y["difference"] and not (x["difference"] and all(covers(*pair) for pair in ((y["difference"], x["difference"]), *(([z[w]["low"], z[w]["high"]] for z in (y, x)) for w in ("before", "after"))))):
                    wrong.append(f"narrower {m}")
                wrong += [] if straight(y) and y["direction"] in (x["direction"], "open", "not measured") else [f"direction {m}"]
    return wrong


def straight(f):
    """Does the word say what the range says?"""
    low, high = f["difference"] or (None, None)
    return f["direction"] == ("not measured" if low is None else "more" if low > 0 else "less" if high < 0 else "same" if low == high == 0 else "open")


def covers(wide, narrow):
    return wide[0] <= narrow[0] + .01 and narrow[1] <= wide[1] + .01


# ---------------------------------------------------------------------------------------------------- shifts whose truth is known

def really(seed, card, index, ident, start):
    """The shift as it was: the test plant makes it again from its seed."""
    of = Shift(Plan(seed, card), seed, index, ident, start)
    w, zero = of.world, round(start.timestamp() * 1000)
    stays = {(s, of.units[n]): (zero + w.real(a), zero + w.real(d)) for k, s in enumerate(testplant.NAMES) for n, (a, d) in enumerate(zip(w.arrive[k], w.leave[k]))}
    spans = {(s, of.units[n]): (zero + w.real(a), zero + w.real(f)) for k, s in enumerate(testplant.NAMES) for n, (a, f) in enumerate(zip(w.arrive[k], w.done[k]))}
    return {"visit": stays, "work": spans, "applied": {c["id"]: zero + c["applied"] if c["applied"] else None for c in of.plan.changes},
            "registered": {c: zero + t for t, c, event, _ in of.plan.log if event == "registered"}}


def shift(job):
    n, folder, truth, made, work = job
    language, work, found, counts = ("ko", "de")[n % 2], work / folder.name, {}, collections.Counter()
    of = changeplant.shift(folder, language)
    claims = changeplant.claims(folder, of)
    look = changeplant.FILES, changeplant.TIMES, changeplant.NUMBERS
    otherplant.write(of, claims, language, work / "plant", work / "profile", *look)
    plant = plantfiles.Plant(work / "plant", load(work / "profile/tables.json"), load(work / "profile/site.json"), pastchange.CHANGE)
    plantfiles.export(plant, work / "out", work / "keep")
    records, names = plantfiles.handed_out(work / "out", pastchange.CHANGE), {r["name"]: r["original"] for r in read(work / "keep/names.csv")}
    answers, inquiry = judged(records)
    shift_ms, real = load(work / "keep/export.json")["shiftMs"], really(*made)
    wide = 0
    asked = [c["comparison"] for a in answers.values() for c in a["comparisons"]]
    cars = [(a["change"], *c[:2]) for a in answers.values() for c in a["cars"]]
    counts["answers left out or given twice"] += (sorted(names[c] for c in answers) != sorted(r["changeId"] for r in of["changes"])) + (sorted(names[c] for c in asked) != sorted(r["comparisonId"] for r in of["comparisons"]))
    counts["answers left out or given twice"] += len(cars) - len(set(cars))
    there = collections.defaultdict(set)  # the cars that the file shows at a station at all
    for what, table in (("visit", "visits"), ("work", "work")):
        for r in of[table]:
            if (r["station"], r["unit"]) in real[what]:
                there[what, r["station"]].add(r["unit"])
    for change, a in answers.items():
        id_, station = names[change], names[a["station"]]
        at, applied = real["applied"][id_], a["applied"]
        counts["changes"] += 1
        row = any(r["changeId"] == id_ and r["step"] == "applied" for r in of["applications"])
        counts["changes with a row of the application"] += row
        counts["when it was applied, said"] += applied["answer"] == "applied"
        if applied["answer"] == "applied":
            counts["wrong"] += at is None or not applied["at"][0] - shift_ms <= at <= applied["at"][1] - shift_ms
        counts["wrong"] += applied["answer"] == "not-seen" and at is not None
        line = next(r for r in of["changes"] if r["changeId"] == id_)
        for key, when in (("why", real["registered"][id_]), ("expected", ms(line["expectedAt"]))):
            said = a[key]["when"]
            counts[f"{key} written {said}"] += 1
            counts["wrong"] += said != "unknown" and (at is None or (when < at) != (said == "before"))
        for what in ("visit", "work"):
            counts[f"{what}s at a change that was applied"] += (applied["answer"] == "applied") * len(there[what, station])
        for what, _, unit, said in a["cars"]:
            if said != "unknown":
                counts[f"{what}s, said"] += said != "astride"
                x, y = real[what][station, names[unit]]
                counts["wrong"] += at is None or said != ("before" if y < at else "after" if x > at else "astride")
        for c in a["comparisons"]:
            t = truth[names[c["comparison"]]]
            holds, open_ = set(t["codes"].split()), set(t["possible_context"].split())
            counts["comparisons"] += 1
            counts["comparable, wrongly"] += c["answer"] == "comparable" and bool(holds)
            counts["reasons that do not hold"] += len(set(c["reasons"]) - holds)
            counts["reasons denied that hold"] += len(holds - set(c["reasons"]) - set(c["open"]))
            counts["comparable, as the other judge finds"] += not holds and not open_
            counts["comparable, as the other judge finds, and said"] += not holds and not open_ and c["answer"] == "comparable"
            counts["reasons that the other judge can confirm"] += len(holds - open_)
            counts["reasons that the other judge can confirm, and said"] += len((holds - open_) & set(c["reasons"]))
            counts["answers left out or given twice"] += c["answer"] == "comparable" and set(c["figures"]) != {"input", *pastchange.MEASURES}
            for m, f in c["figures"].items():
                both = []
                for w, side in ((c["before"], "before"), (c["after"], "after")):
                    last = {"input": "S1", "output": "S5"}.get(m, station)
                    here = [y - x for (s, _), (x, y) in real["work" if m == "work" else "visit"].items() if s == last and w[0] - shift_ms <= (x if m == "input" else y) < w[1] - shift_ms]
                    both.append(len(here) if m in ("input", "output") else sum(here) / len(here))
                    if "low" in f[side]:
                        counts["figures"] += 1
                        counts["figures that leave out the truth"] += not f[side]["low"] - .01 <= both[-1] <= f[side]["high"] + .01
                        wide = max(wide, 0 if m in ("input", "output") else f[side]["high"] - f[side]["low"])
                counts[f"{m}: {f['direction']}"] += 1
                counts["directions that are wrong"] += f["direction"] in ("more", "less") and (both[1] > both[0]) != (f["direction"] == "more") or f["direction"] == "same" and both[0] != both[1] or not straight(f)
                counts["figures that leave out the truth"] += f["difference"] is not None and not f["difference"][0] - .01 <= both[1] - both[0] <= f["difference"][1] + .01
    counts["contradictions"] += sum(map(len, inquiry.broken.values()))
    if n < 24:  # without one of the guarantees an answer stays or becomes unknown
        for name in WANT["withoutClaim"]:
            less, _ = judged({**records, "claims": [c for c in records["claims"] if called(c) != name]})
            counts["bolder without a guarantee"] += len(weaker(answers, less))
    if n < THROUGH_THE_TOOL:
        found = through_the_tool(folder, of, claims, language, work)
    return found, counts, wide


def through_the_tool(folder, of, claims, language, work):
    found, said = {}, []
    look = changeplant.FILES, changeplant.TIMES, changeplant.NUMBERS
    otherplant.write({t: random.Random(t).sample(lines, len(lines)) for t, lines in of.items()}, claims, language, work / "mixed", work / "mixed-profile", *look)
    (work / "conclusion.txt").write_text("it helped\n", encoding="utf-8")
    before = digests(work / "plant")
    for n, files, profile in (("1", "plant", "profile"), ("2", "mixed", "mixed-profile")):  # a second export, of rows in another order
        here = work / n
        for args in (("export", work / files, "--profile", work / profile, "--out", here / "out", "--keep", here / "keep", "--conclusion", work / "conclusion.txt"),
                     ("answer", here / "out", "--out", here / "answers"), ("report", here / "keep", here / "answers", "--out", here / "report.md")):
            code, text = tool(*args)
            if code:
                raise SystemExit(text)
        said.append((here / "report.md").read_text(encoding="utf-8"))
    found["plant-untouched"] = before == digests(work / "plant")
    parts = [sorted(t.split("\n## ")[1:]) for t in said]
    found["same-report-from-rows-in-another-order"] = [p.strip() for p in parts[0]] == [p.strip() for p in parts[1]] != []
    found["answers-of-another-export-are-refused"] = tool("report", work / "1/keep", work / "2/answers", "--out", work / "no.md")[0] == 1 and not (work / "no.md").exists()
    found["a-manifest-of-another-export-is-refused"] = tool("answer", work / "2/out", "--out", work / "no", "--manifest", load(work / "1/keep/export.json")["manifest"])[0] == 1
    (work / "1/out/deeper").mkdir()
    found["no-report-in-the-folder-that-leaves"] = tool("report", work / "1/keep", work / "1/answers", "--out", work / "1/out/deeper/report.md")[0] == 1
    (work / "1/out/deeper").rmdir()
    one, two = (read(work / n / "keep/names.csv") for n in "12")
    found["names-are-one-to-one"] = len({(r["kind"], r["original"]) for r in one}) == len(one) == len({r["name"] for r in one})
    found["no-name-comes-twice"] = not {r["name"] for r in one} & {r["name"] for r in two}
    names, kept, back = {r["name"]: r["original"] for r in one}, load(work / "1/keep/export.json"), {}
    texts = {(r["table"], r["row"], r["column"]): r["text"] for r in read(work / "1/keep/texts.csv")}
    for p in (work / "1/out").glob("*.csv"):
        back[p.stem] = [{k: otherplant.stamp(ms(v) - kept["shiftMs"]) if k in changeplant.TIMES and v else texts.get((p.stem, r["row"], k), names.get(v, v)) for k, v in r.items() if k != "row"} for r in read(p)]
    expected = {t: [{k: otherplant.stamp(ms(v)) if k in changeplant.TIMES and v else v for k, v in r.items()} for r in lines] for t, lines in of.items()}
    found["nothing-lost-on-the-way"] = expected.keys() == back.keys() and all(
        sorted(sorted((k, v) for k, v in r.items() if v != "") for r in expected[t]) == sorted(sorted((k, v) for k, v in r.items() if v != "") for r in back[t]) for t in expected)
    at_home, away = (load(work / f"1/{f}/checklist.json") for f in ("keep", "answers"))
    found["one-checklist-at-the-plant-and-away"] = at_home != [] and sorted((i["item"], i["state"], i["where"], i["detail"], i["rows"]) for i in at_home) == sorted(
        (i["item"], i["state"], names.get(i["where"], i["where"]), i["detail"], i["rows"]) for i in away)
    why, hoped = changeplant.TEXTS[language]
    found["the-report-gives-every-change-its-own-words"] = len(parts[0]) == len(of["changes"]) and all(
        any(p.startswith(f"{r['changeId']} at {r['station']}\n") and f"> {r['what']}\n" in p and all(f"> {x}\n" in p for x in (*r["why"].splitlines(), *r["expected"].splitlines())) for p in parts[0]) for r in of["changes"])
    seal = load(work / "1/keep/seal.json")
    found["a-changed-conclusion-breaks-the-seal"] = hashlib.sha256(bytes.fromhex(seal["salt"]) + (work / "conclusion.txt").read_bytes()).hexdigest() == load(work / "1/out/manifest.json")["sealedConclusion"] == seal["sealed"]
    left = b"\n".join(p.read_bytes() for f in ("out", "answers") for p in (work / "1" / f).iterdir()).decode()
    cells = {v for p in (work / "1/out").glob("*.csv") for r in read(p) for k, v in r.items() if k not in changeplant.NUMBERS | {"row"}}
    ids, days = {r["original"] for r in one}, {otherplant.stamp(ms(r["scannedAt"]))[:10] for r in of["visits"]}
    people = {*otherplant.PEOPLE[language], *otherplant.REMARKS[language].split("\n"), "line engineering", "specification of the test plant", "it helped"}
    words = {w for x in (why, hoped) for w in x.split() if len(w) > 3}
    titles = {x for file, titles, _, extra in changeplant.FILES[language].values() for x in (file, *titles.values(), extra) if x != "Code"}
    found["nothing-of-the-plant-leaves"] = not any(x in left for x in {i for i in ids if len(i) > 4} | people | words | days | titles | {kept["key"], seal["salt"]}) and not ids & cells
    return found


# ---------------------------------------------------------------------------------------------------- a line of a hundred cars

def at(seconds):
    return START + round(seconds * 1000)


def small(applied=(500,), first=0, size=400, downs=((100, 130), (600, 630)), works=None, ops=(), scan=0, models=None):
    """A car every 10 s through S1 and S2, 8 s at each. K takes 2 s off S2; L at S1 comes after the time compared."""
    t = {k: [] for k in ("visits", "totals", "orders", "applications", "settings", "states", "work")}
    numbers, real = {"visits": "scanNumber", "work": "workNumber"}, applied[-1] if applied else 1e9
    for i in range(first, 100):
        t["orders"].append({"unit": f"C{i}", "model": models(i) if models else "AB"[i % 2]})
        for s, a in (("S1", 10 * i), ("S2", 10 * i + 9)):
            d = a + (6 if s == "S2" and a >= real else 8)
            w = works(i) if works and s == "S2" else d - a - 1.2
            for table, step, when in (("visits", "arrive", a + scan), ("work", "start", a + .2), ("work", "finish", a + .2 + w), ("visits", "depart", d + scan)):
                t[table].append({"station": s, "unit": f"C{i}", "step": step, **({"at": at(when)} if table == "work" else {"scannedAt": at(when), "replaces": None})})
    log = sorted([(x, "K") for x in applied] + [(980, "L")])
    t["applications"] = [{"changeId": c, "appliedAt": at(x), "applicationNumber": n, "step": "applied"} for n, (x, c) in enumerate(log, 1)]
    for s, steps in (("S1", [980, *(x for w, x in ops if w == "S1")]), ("S2", [*applied, *(x for w, x in ops if w == "S2")])):
        t["settings"] += [{"station": s, "count": 5 + sum(y <= x for y in steps), "readAt": at(x)} for x in range(10 * first - 45, 1100, 50)]
        changes = [(10 * first - 20, "1")] + ([(x, c) for a, b in downs for x, c in ((a, "3"), (b, "1"))] if s == "S1" else [])
        t["states"] += [{"station": s, "code": c, "at": at(x), "stateNumber": n, "quality": "good"} for n, (x, c) in enumerate(changes, 1)]
        t["totals"].append({"series": "states", "station": s, "first": None, "last": len(changes)})
        for table, number in numbers.items():
            mine = [r for r in t[table] if r["station"] == s]
            for n, r in enumerate(mine, 1):
                r[number] = n
            t["totals"].append({"series": table, "station": s, "first": None, "last": len(mine)})
    for r in t["visits"]:
        r["eventId"] = f"{r['station']}-{r['scanNumber']}"
    t["totals"].append({"series": "applications", "station": None, "first": None, "last": len(log)})
    t["stations"] = [{"station": "S1", "position": 1}, {"station": "S2", "position": 2}]
    t["changes"] = [{"changeId": c, "station": s, "what": "written", "why": "written", "whyAt": at(x), "expected": "written", "expects": "stay", "direction": "less", "expectedAt": at(x + 60)} for c, s, x in (("K", "S2", -3600), ("L", "S1", -3000))]
    t["codes"] = [{"code": c, "state": s, "from": at(-9000)} for c, s in (("1", "Executing"), ("2", "NotExecuting"), ("3", "OutOfService"), ("9", "NotExecuting"))]
    t["calendar"] = [{"from": at(470), "to": at(480)}]
    t["comparisons"] = [{"comparisonId": "Q", "changeId": "K", "beforeFrom": at(460 - size), "beforeTo": at(460), "afterFrom": at(540), "afterTo": at(540 + size)}]
    dated = {"from": at(-5000), "to": at(5000)}
    claims = [{"id": i, **(dated if i in pastchange.NUMBERED else {})} for i in pastchange.CLAIMS if i != "clock-error"]
    return {"tables": t, "claims": claims + [{"id": "clock-error", "of": of, "seconds": {"applications": .5, "changes": 5}.get(of, .01 if of in ("states", "work") else .1)} for of in pastchange.CLOCKS]}


def whole(p):
    p = copy.deepcopy(p)
    columns = {t: [c for c in pastchange.TABLES[t]] for t in p["tables"]}
    for name in p.pop("gone", ()):  # a table, or one column of it
        table, _, column = name.partition(".")
        if column:
            columns[table].remove(column)
            for r in p["tables"][table]:
                r.pop(column, None)
        else:
            del p["tables"][table], columns[table]
    for of in p["tables"].values():
        for n, r in enumerate(of, 2):
            r["row"] = n
    return {**p, "columns": columns, "resolution": {**dict.fromkeys(p["tables"], 1), **p.get("resolution", {})}}


def told(records):
    """What is said about K, in the words of the scenario."""
    answers, inquiry = judged(records)
    a = answers["K"]
    out = {"applied": a["applied"]["answer"], **{k: a[k].get("when", a[k]["answer"]) for k in ("why", "expected")}}
    for what in ("visit", "work"):
        of = collections.Counter(c[3] for c in a["cars"] if c[0] == what)
        out[what] = ", ".join(f"{k} {of[k]}" for k in ("before", "after", "astride", "unknown") if of[k])
    for c in a["comparisons"][:1]:
        out["answer"] = "; ".join(filter(None, [" ".join([c["answer"], *c["reasons"]]), " ".join(["open", *c["open"]]) if c["open"] else ""]))
        for m, f in c["figures"].items():
            pairs = f", {' to '.join(map(str, dict.fromkeys(f['pairsThatDifferAsMuch'])))} of {f['pairsWithoutChange']}" if f.get("pairsWithoutChange") else ""
            out["worked" if m == "work" else m] = f["direction"] + (f", as expected {f['asExpected']}" if "asExpected" in f else "") + pairs
    return out, inquiry, a


def number(t, table, key):
    for s in ("S1", "S2"):
        for n, r in enumerate((r for r in t[table] if r["station"] == s), 1):
            r[key] = n
        next(r for r in t["totals"] if r["series"] == table and r["station"] == s)["last"] = n


AS_THEY_WERE = {"a setting changed without a count", "corrections left out", "models mixed up", "a station left out of the file", "down without saying so", "a connection lost without a row",
                "a code that means something else now", "a stop that nobody put down", "a stop put down a minute late", "a reason rewritten afterwards"}


def breach(name):
    """The line with the records that it would have left had the guarantee not held. Where nothing is said here they are as they were."""
    p = small()
    t = p["tables"]
    if name == "a count that goes back":  # changed at 300 and started again at 320
        for r in t["settings"]:
            r["count"] += r["station"] == "S2" and at(300) <= r["readAt"] < at(320)
    elif name == "a second application of the change":
        p = small(applied=(20, 500))
    elif name == "an application without a number":  # L was applied at 700 as well
        p = small(ops=(("S1", 700),))
    elif name == "an application written down late":  # it was at 30
        p = small(applied=(30,))
        next(r for r in p["tables"]["applications"] if r["changeId"] == "K")["appliedAt"] = at(500)
    elif name == "a change left out of the file":  # M at S1 at 700, and its row lost
        p = small(ops=(("S1", 700),))
        p["tables"]["applications"][1]["applicationNumber"] = p["tables"]["totals"][-1]["last"] = 3
    elif name == "cars that passed without a scan and a number":
        t["visits"] = [r for r in t["visits"] if not (r["station"] == "S2" and 20 <= int(r["unit"][1:]) < 32)]
        number(t, "visits", "scanNumber")
    elif name == "a scanner clock five minutes ahead":
        p = small(scan=300)
    elif name == "long work left out and numbered over":  # every other pair of cars takes long, before and after
        p = small(works=lambda i: 6.8 if i % 4 < 2 else 4.8)
        t = p["tables"]
        t["work"] = [r for r in t["work"] if not (r["station"] == "S2" and 56 <= int(r["unit"][1:]) < 76 and int(r["unit"][1:]) % 4 < 2)]
        number(t, "work", "workNumber")
    elif name == "a file that ends before it says":  # at 900
        t["visits"] = [r for r in t["visits"] if r["station"] != "S2" or r["scannedAt"] < at(900)]
        number(t, "visits", "scanNumber")
    elif name == "a file that begins later than it says":  # at 90
        t["visits"] = [r for r in t["visits"] if r["station"] != "S2" or r["scannedAt"] > at(90)]
        number(t, "visits", "scanNumber")
    elif name == "one change that alters two settings":
        for r in t["settings"]:
            r["count"] += r["station"] == "S2" and r["readAt"] > at(500)
    elif name not in AS_THEY_WERE:
        raise KeyError(name)
    return p


def flaw(name):
    """The line with a record missing or records that cannot all be true."""
    p = small()
    t = p["tables"]
    k = t["changes"][0]
    if name.startswith("without "):
        p["gone"] = [name.removeprefix("without ")]
    elif name == "a reason left empty":
        k["why"] = None
    elif name == "a reason without a date":
        k["whyAt"] = None
    elif name == "a scan lost":
        t["visits"].pop(41)
    elif name == "the application lost":
        t["applications"].pop(0)
    elif name == "the last number of one station lost":
        t["totals"] = [r for r in t["totals"] if (r["series"], r["station"]) != ("work", "S2")]
    elif name == "a state lost":
        t["states"].pop(1)
    elif name == "no reading before the change":
        t["settings"] = [r for r in t["settings"] if r["station"] == "S1" or r["readAt"] > at(600)]
    elif name == "two rows with one number":
        t["applications"][1]["applicationNumber"] = 1
    elif name == "a later number with an earlier time":
        t["states"][2]["at"] = at(90)
    elif name == "one car of two models":
        t["orders"].append({"unit": "C7", "model": "C"})
    elif name == "one change twice":
        t["changes"].append({**k, "direction": "more"})
    elif name == "two stations at one position":
        t["stations"][1]["position"] = 1
    elif name == "a stop that ends before it begins":
        t["calendar"][0]["to"] = at(400)
    elif name == "a number above the last one":
        next(r for r in t["totals"] if r["series"] == "work")["last"] = 190
    else:
        raise KeyError(name)
    return p


def edge(name):
    """The line with something that is no flaw, or that lies right at a limit."""
    if name == "29 cars in one window":
        return small(size=290)
    if name == "30 cars in both windows":
        return small(size=300)
    if name in ("a tenth more of one model", "a car more than a tenth of one model"):  # 20 of 40 before; of cars 53 to 92 after
        return small(models=lambda i: "AB"[i % 2] if i < 53 else "AB"[i >= (77 if name.startswith("a tenth") else 78)])
    if name.startswith("down for "):
        return small(downs=((100, 110), (600, 610 + int(name.split()[2]))))
    if name.startswith("applied "):
        return small(applied=(540 if "second" in name else 20,))
    if name == "never applied":
        return small(applied=())
    if name == "a lost application and a setting too many":
        p = small(ops=(("S2", 700),))
        p["tables"]["applications"].pop()
        return p
    if name == "a scan lost in the first window":  # of C10 as it leaves S1
        return flaw("a scan lost")
    if name == "a pair without a change before":
        return small(first=-100)
    if name == "half a second less, and as much may have been before":
        p = small(first=-100)
        for r in p["tables"]["visits"]:
            r["scannedAt"] += 1500 * (r["station"] == "S2" and r["step"] == "depart" and r["scannedAt"] > at(500))
        return p
    if name == "the end of a short work without a time":
        p = small(works=lambda i: .2 if i == 20 else 5 if i < 50 else 4.95)
        next(r for r in p["tables"]["work"] if (r["station"], r["unit"], r["step"]) == ("S2", "C20", "finish"))["at"] = None
        return p
    if name == "the row after a stop of 60 s lost":
        p = small(downs=((399.995, 459.999),))
        p["tables"]["states"][2].update(stateNumber=4, at=at(465), code="2")
        p["tables"]["totals"][0]["last"] = 4
        return p
    if name.startswith("two meanings of a code"):
        p = small(downs=((100, 200), (600, 700)))
        t = p["tables"]
        two = [{"code": "3", "state": s, "from": at(20)} for s in ("NotExecuting", "OutOfService")]
        t["codes"] += [*(two if name.endswith("first") else two[::-1]), {"code": "4", "state": "OutOfService", "from": at(-9000)}]
        next(r for r in t["states"] if r["at"] == at(600))["code"] = "4"
        return p
    p = small()
    t = p["tables"]
    if name == "another change in the time compared":
        p = small(ops=(("S1", 700),))
        p["tables"]["applications"][1]["appliedAt"] = at(700)
        for r in p["tables"]["settings"]:
            r["count"] -= r["station"] == "S1" and r["readAt"] >= at(980)
    elif name == "a lost application that the counts rule out":
        t["applications"].pop()
    elif name == "no car has a model":
        t["orders"] = []
    elif name == "a code explained again with the same meaning":
        t["codes"].append({**t["codes"][0], "from": at(500)})
    elif name == "a code that means something else between the windows":
        t["codes"].append({"code": "9", "state": "OutOfService", "from": at(500)})
    elif name == "a stop between the windows":
        t["calendar"].append({"from": at(490), "to": at(530)})
    elif name == "a cancelled scan":  # while C30 stands at S2
        mine = [r for r in t["visits"] if r["station"] == "S2"]
        n = next(r["scanNumber"] for r in mine if r["unit"] == "C30")
        for r in mine:
            r["scanNumber"] += r["scanNumber"] > n
        oh = {"station": "S2", "unit": "C31", "step": "arrive", "scannedAt": at(312), "replaces": None, "scanNumber": n + 1, "eventId": "oh"}
        t["visits"] += [oh, {**oh, "step": "cancel", "scannedAt": at(313), "replaces": "oh", "eventId": "no"}]
        next(r for r in t["totals"] if (r["series"], r["station"]) == ("visits", "S2"))["last"] += 1
    elif name == "a car that came back, and nobody read it leave or come":  # C45 in the place of C55
        for r in t["visits"]:
            if r["station"] == "S2":
                r["unit"] = {"C55": "C45"}.get(r["unit"], r["unit"])
                if (r["unit"], r["step"], r["scannedAt"] < at(500)) in (("C45", "depart", True), ("C45", "arrive", False)):
                    r["unit"] = None
    elif name == "a connection lost for 70 s under the last code":
        mine = [r for r in t["states"] if r["station"] == "S1"]
        t["states"] += [{**mine[-1], "at": at(x), "stateNumber": len(mine) + n, "quality": q} for n, (x, q) in enumerate(((650, "bad"), (720, "good")), 1)]
        next(r for r in t["totals"] if (r["series"], r["station"]) == ("states", "S1"))["last"] += 2
    elif name == "the scans numbered from 4711":
        for r in t["visits"]:
            r["scanNumber"] += 4710
        for r in t["totals"]:
            if r["series"] == "visits":
                r.update(first=4711, last=r["last"] + 4710)
    elif name == "rows without a number before the time of the numbers":
        t["work"].append({"station": "S2", "unit": "Z", "step": "start", "at": at(-6000), "workNumber": None})
        t["visits"].append({"station": "S2", "unit": "Z", "step": "arrive", "scannedAt": at(-6000), "scanNumber": None, "replaces": None, "eventId": "Z"})
        t["applications"].append({"changeId": "K", "appliedAt": at(-6000), "applicationNumber": None, "step": "registered"})
    elif name == "once, warranted for the moment of the change only":
        next(c for c in p["claims"] if c["id"] == "applied-once").update({"from": at(490), "to": at(510)})
    elif name == "a reader that began again at 1 in a time without a guarantee":
        seen = [r for r in t["visits"] if r["station"] == "S2"]
        for n, r in enumerate((r for r in seen if r["scannedAt"] > at(500)), 1):
            r["scanNumber"] = n
        for r in seen:
            r["scanNumber"] += 1000 * (r["scannedAt"] <= at(500))  # so that no number comes twice
        next(r for r in t["totals"] if (r["series"], r["station"]) == ("visits", "S2"))["last"] = 1000 + sum(r["scannedAt"] <= at(500) for r in seen)
        c = next(c for c in p["claims"] if c["id"] == "visits-numbered")
        p["claims"].append({**c, "from": at(530)})
        c["to"] = at(470)
    elif name == "the first state lost, and the line was down until the second":  # for 61 s of the first window
        p = small(downs=())
        t = p["tables"]
        t["states"][0].update(at=at(120), stateNumber=2)
        t["totals"][0]["last"] = 2
        next(c for c in p["claims"] if c.get("of") == "states")["seconds"] = 1
    elif name == "a reader that began again at 1, and nobody can read its numbers since":
        for r in t["visits"]:
            if r["station"] == "S2":
                r["scanNumber"] = r["scanNumber"] + 100 if r["scanNumber"] <= 100 else None
        c = next(c for c in p["claims"] if c["id"] == "visits-numbered")
        p["claims"].append({**c, "from": at(508)})
        c["to"] = at(507.5)
    elif name == "applications numbered from 0, and the first one lost":
        t["applications"].pop(0)
        t["applications"][0]["applicationNumber"] = 1
        t["totals"][-1].update(first=0, last=1)
    elif name == "a row without a number, too late for the number that is missing":
        t["changes"].append({**t["changes"][1], "changeId": "M"})
        for n, r in enumerate(t["applications"], 2):
            r["applicationNumber"] = n
        t["applications"].append({**t["applications"][0], "changeId": "M", "applicationNumber": None, "appliedAt": at(700)})
        t["totals"][-1]["last"] = 3
    elif name.startswith("a count that does not rise with a change after the time compared"):  # a second comparison reaches as far as that
        for r in t["settings"]:
            r["count"] = 5 if r["station"] == "S1" else r["count"]
        t["settings"] += [{"station": "S1", "count": 5, "readAt": at(x)} for x in range(941, 946)]
        t["comparisons"].append({**t["comparisons"][0], "comparisonId": "Q2", "beforeFrom": at(0), "afterTo": at(1000)})
    elif name.startswith("a car that came back after the numbers began again"):  # C5 in the place of C99; its first start and its last finish have no number
        for r in (*t["work"], *t["visits"]):
            r["unit"] = {"C99": "C5"}.get(r["unit"], r["unit"])
        rs = [r for r in t["work"] if r["station"] == "S2"]
        rs[10]["workNumber"] = rs[-1]["workNumber"] = None
        for n, r in enumerate(rs[99:-1] + rs[:10] + rs[11:99], 1):
            r["workNumber"] = n
        next(r for r in t["totals"] if (r["series"], r["station"]) == ("work", "S2"))["last"] = 198
        c = next(c for c in p["claims"] if c["id"] == "work-numbered")
        c.update({"from": at(60), "to": at(490)})
        p["claims"].append({**c, "from": at(510), "to": at(1000)})
        if name.endswith("without a time"):  # its second start
            rs[-2]["at"] = None
    elif name == "a count that fell between two readings close together":
        next(r for r in t["settings"] if (r["station"], r["readAt"]) == ("S1", at(205)))["count"] = 6
        t["settings"].append({"station": "S1", "readAt": at(205.05), "count": 5})
    elif name == "a reading after the change with the count from before it":  # so close to the next one that their order is open
        t["settings"].append({"station": "S2", "readAt": at(505.05), "count": 5})
    elif name == "a second application without a number":
        p = small(applied=(500, 700))
        p["tables"]["applications"][1]["applicationNumber"] = None
    elif name == "an application without a number, and the count did not rise":
        t["applications"][1].update(applicationNumber=None, appliedAt=at(700))
    elif name == "two applications, and none has a number":
        p = small(applied=(500, 700))
        p["gone"] = ["applications.applicationNumber"]
    elif name.startswith("numbers that follow each other over a time without a guarantee"):  # from 466 to 534: C45 left and came back, and nobody wrote it down
        t["visits"] = [r for r in t["visits"] if r["station"] != "S2" or not at(466) < r["scannedAt"] < at(545)]
        back = next(r for r in t["visits"] if (r["station"], r["unit"]) == ("S2", "C53"))
        back.update(unit="C45", **({"scannedAt": None} if name.endswith("without a time") else {}))
        number(t, "visits", "scanNumber")
        c = next(c for c in p["claims"] if c["id"] == "visits-numbered")
        p["claims"] += [{**c, "equipment": ["S2"], "to": at(466)}, {**c, "equipment": ["S2"], "from": at(534)}]
        c["equipment"] = ["S1"]
    elif name == "two rows without a number where one is missing":
        r = next(r for r in t["work"] if (r["station"], r["unit"], r["step"]) == ("S2", "C30", "finish"))
        r["workNumber"] = None
        t["work"].append({**r, "unit": "Z"})
    elif name == "a change of another line in the time compared":
        t["changes"].append({**t["changes"][1], "changeId": "M", "station": "S9"})
        t["applications"].insert(1, {**t["applications"][0], "changeId": "M", "appliedAt": at(700), "applicationNumber": 2})
        t["applications"][2]["applicationNumber"] = t["totals"][-1]["last"] = 3
    elif name == "the last end of a work without a time":  # nobody worked on C93 and after
        t["work"] = [r for r in t["work"] if int(r["unit"][1:]) < 93]
        number(t, "work", "workNumber")
        next(r for r in t["work"] if (r["station"], r["unit"], r["step"]) == ("S2", "C92", "finish"))["at"] = None
    elif name == "a stop of no length":
        t["calendar"].append({"from": at(200), "to": at(200)})
    elif name == "expected in words only":
        t["changes"][0].update(expects=None, direction=None)
    elif name == "expected without words":
        t["changes"][0]["expected"] = None
    elif name == "expected more":
        t["changes"][0]["direction"] = "more"
    elif name == "expected something else":
        t["changes"][0].update(expects="other", direction=None)
    else:
        raise KeyError(name)
    return p


def small_line():
    found, want = {}, WANT["whole"]
    records = whole(small())
    got, inquiry, full = told(records)
    found["the-line-as-written-by-hand"] = got == want or got
    found["nothing-to-record-when-nothing-is-missing"] = inquiry.checklist() == [] or inquiry.checklist()
    low, high = full["comparisons"][0]["figures"]["stay"]["difference"]
    found["two-seconds-less-are-two-seconds-less"] = low <= -2000 <= high and high - low < 1000
    found["every-guarantee-is-asked-for"] = {called(c) for c in records["claims"]} == set(WANT["withoutClaim"])
    alone = {}
    for name, w in WANT["withoutClaim"].items():
        got, inquiry, less = told({**records, "claims": [c for c in records["claims"] if called(c) != name]})
        expected = {**want, **w}
        if expected["answer"] != "comparable":
            expected = {k: v for k, v in expected.items() if k not in ("input", "output", "stay", "worked")}
        named = [i for i in inquiry.checklist() if i["item"] == name and i["state"] == "missing"]
        alone[name] = got == expected and bool(named) and not weaker({"K": full}, {"K": less}) or got
    found["each-guarantee-alone"] = alone
    rng, bolder = random.Random(47), 0
    for _ in range(500):
        names = set(rng.sample(sorted(WANT["withoutClaim"]), rng.randrange(2, 12)))
        bolder += bool(weaker({"K": full}, {"K": told({**records, "claims": [c for c in records["claims"] if called(c) not in names]})[2]}))
    found["500-sets-of-guarantees"] = bolder == 0

    def of(p, key):
        got, inquiry, a = told(whole(p))
        if key in pastchange.CODES:
            c = a["comparisons"][0]
            return (True if key in c["reasons"] else "unknown" if key in c["open"] else False), inquiry
        if key == "C30":
            return next(c[3] for c in a["cars"] if c[0] == "visit" and c[2] == key), inquiry
        return got.get(key, "unknown"), inquiry

    honest, trusted = {}, {}
    for name, w in WANT["brokenGuarantees"].items():
        p = breach(name)
        answer, _ = of({**p, "claims": [c for c in p["claims"] if called(c) not in w["withdraw"]]}, w["of"])
        honest[name] = answer in (w["truth"], "unknown", "not measured", "open") or answer
        answer, inquiry = of(p, w["of"])
        seen = {i["detail"] for i in inquiry.checklist() if i["state"] == "contradictory"}
        # what the records cannot show is let through; the scenario says so and the report counts it
        trusted[name] = (not seen and answer not in (w["truth"], "unknown") if w["ifWarranted"] == "not seen" else w["ifWarranted"] in seen and answer == "unknown") or [answer, sorted(seen)]
    found["a-guarantee-that-does-not-hold-and-is-not-given"], found["a-guarantee-that-does-not-hold-and-is-given"] = honest, trusted
    named, careful, held = {}, {}, {}
    for name, w in WANT["checklist"].items():
        got, inquiry, less = told(whole(flaw(name)))
        items = list(dict.fromkeys(f"{i['state']} {i['item']}" for i in inquiry.checklist()))
        named[name] = items == w or items
        # a lost scan is a reason of its own, and a lost row renumbers the others
        bolder = weaker({"K": {**full, "cars": [], "comparisons": full["comparisons"] if less["comparisons"] else []}}, {"K": {**less, "cars": []}})
        if name in WANT["contradictions"]:
            held[name] = all(got.get(k) == v for k, v in WANT["contradictions"][name].items()) or got
        careful[name] = set(bolder) <= ({"reason gaps"} if name == "a scan lost" else set()) or bolder
    found["the-checklist-names-what-is-gone"], found["no-answer-gets-bolder-without-a-record"] = named, careful
    found["what-contradicts-is-not-answered"] = held if held.keys() == WANT["contradictions"].keys() else False
    edges = {}
    for name, w in WANT["edges"].items():
        got, _, _ = told(whole(edge(name)))
        edges[name] = all(got.get(k) == v for k, v in w.items()) or got
    found["right-at-a-limit"] = edges
    words = object.__new__(past_change.Words)
    words.kept, words.zone = {"shiftMs": 5}, datetime.UTC
    found["a-window-is-given-as-it-was-chosen"] = words.window((START + 992, START + 60_005)) == f"from {words.time(START + 992)}.987 until just before {words.time(START + 60_005)}"
    return found


def example(work):
    """examples/past-change/ gives the report that lies beside it."""
    folder = ROOT / "examples/past-change"
    for args in (("export", folder / "files", "--profile", folder / "profile", "--out", work / "out", "--keep", work / "keep"), ("answer", work / "out", "--out", work / "answers"),
                 ("report", work / "keep", work / "answers", "--out", work / "report.md")):
        code, text = tool(*args)
        if code:
            return text
    return (work / "report.md").read_bytes() == (folder / "report.md").read_bytes()


def refused(folder, work):
    """What may not be read is refused with the reason, and nothing is written."""
    found = {}
    for n, (name, reason) in enumerate(WANT["refused"].items()):
        here = work / f"refused-{n}"
        of = changeplant.shift(folder, "de")
        claims = [{**c} for c in changeplant.claims(folder, of)]
        c = of["comparisons"][0]
        if name == "windows of two lengths":
            c["afterTo"] = otherplant.stamp(ms(c["afterTo"]) + 1)
        elif name == "the windows the wrong way round":
            c.update(beforeFrom=c["afterFrom"], beforeTo=c["afterTo"], afterFrom=c["beforeFrom"], afterTo=c["beforeTo"])
        elif name == "a comparison of a change that is not there":
            c["changeId"] = "nobody"
        elif name == "a comparison of a change that is not on the line":
            next(r for r in of["changes"] if r["changeId"] == c["changeId"])["station"] = "elsewhere"
        elif name == "numbers without from and to":
            del claims[0]["from"]
        elif name == "a claim nobody stands behind":
            del claims[0]["saidBy"]
        otherplant.write(of, claims, "de", here / "plant", here / "profile", changeplant.FILES, changeplant.TIMES, changeplant.NUMBERS)
        if name == "a word nobody explained":
            site = load(here / "profile/site.json")
            site["tables"]["work"]["words"]["step"].pop("Ende")
            (here / "profile/site.json").write_text(json.dumps(site), encoding="utf-8")
        args = ("export", here / "plant", "--profile", here / "profile", "--out", here / "out", "--keep", here / "keep")
        if name.startswith(("an exported", "the export")):
            code, text = tool(*args)
            if code:
                raise SystemExit(text)
            if name.startswith("an exported"):
                with open(here / "out/changes.csv", "a", encoding="utf-8") as f:
                    f.write("\n")
            else:
                manifest = load(here / "out/manifest.json")
                (here / "out/manifest.json").write_text(json.dumps({**manifest, "format": "past-incident/1"}), encoding="utf-8")
            args = ("answer", here / "out", "--out", here / "answers")
        code, text = tool(*args)
        found[name] = code == 1 and "refused:" in text and reason in text and not (here / "answers").exists() and ("answer" in args[0] or not (here / "out").exists()) or text[-300:]
    return found


# ---------------------------------------------------------------------------------------------------- lines made up at random

def made_up(first, last):
    """(counts, what went wrong)"""
    counts, wrong = collections.Counter(), []
    for seed in range(first, last):
        records, real = anyline.line(random.Random(seed))
        records = whole(records)
        answers, q = judged(records)
        wrong += [(seed, *w) for w in against(answers, q, real, counts)]
        if seed < WEAKER:
            rng = random.Random(seed)
            for name in rng.sample(sorted(WANT["withoutClaim"]), 4):
                less = {**records, "claims": [c for c in records["claims"] if called(c) != name]}
                wrong += [(seed, "without", name, w) for w in weaker(answers, judged(less)[0])]
            # and a part of one of them only
            n = rng.randrange(len(records["claims"]))
            c = records["claims"][n]
            a, b = c.get("from", START - 100_000), c.get("to", START + 3_000_000)
            x, y = sorted((rng.randrange(a, b), rng.randrange(a, b) + 1))
            less = {**records, "claims": [*records["claims"][:n], {**c, "from": x, "to": y + 1}, *records["claims"][n + 1:]]}
            wrong += [(seed, "a part of", called(c), w) for w in weaker(answers, judged(less)[0])]
    return counts, wrong


def against(answers, q, real, counts):
    wrong = [("contradiction", x[1]) for of in q.broken.values() for x in of]  # nothing in them contradicts
    wrong += [("asked", len(a["comparisons"])) for c, a in answers.items() if len(a["comparisons"]) != (c == "K0")]
    wrong += [] if set(answers) == {r["changeId"] for r in q.t["changes"]} else [("changes left out",)]
    pairs = collections.defaultdict(list)
    for c in answers["K0"]["comparisons"]:  # every pair that should have been found, asked for anew
        if c["answer"] == "comparable":
            size, apart = c["before"][1] - c["before"][0], c["after"][0] - c["before"][0]
            fresh, home = pastchange.PastChange({k: q.__dict__[{"tables": "t"}.get(k, k)] for k in ("tables", "columns", "resolution", "claims")}), answers["K0"]["station"]
            seen = [r.span for r in fresh.visits["S2"][0] if r.span]
            good = [((x, x + size), (x + apart, x + apart + size)) for x in range(min(a for a, _ in seen), max(b for _, b in seen) - apart - size + 1, max(size // 2, 60_000))]
            good = [w for w in good if set(fresh.compare(None, *w).values()) == {False}]
            for m, f in c["figures"].items():
                if f["difference"] and f["pairsWithoutChange"] != sum(bool(fresh.measure(m, home, *w)["difference"]) for w in good):
                    wrong.append(("pairs left out", m, f["pairsWithoutChange"], len(good)))
    for (_, m, station, *two), said in [x for x in q.cache.items() if x[0][0] == "pair" and x[1]]:
        # a pair of windows without a change: was there none, and is what was measured in the range?
        both = []
        for x, y in two:
            of = real["spans" if m == "work" else "stays"][{"input": "S1", "output": "S2"}.get(m, station)]
            here = [d - a for a, d in of if x <= (a if m == "input" else d) < y]
            both.append(len(here) if m in ("input", "output") else sum(here) / len(here))
        counts["pairs without a change"] += 1
        pairs[m, station].append(both[1] - both[0])
        if not said[0] - .01 <= both[1] - both[0] <= said[1] + .01 or any(two[0][0] <= t < two[1][1] for t in real["on the line"]):
            wrong.append(("pair", m, said, both))
    for change, a in answers.items():
        times, applied = real["applied"][change], a["applied"]
        counts["applied: " + applied["answer"]] += 1
        if applied["answer"] == "applied" and not any(applied["at"][0] <= t <= applied["at"][1] for t in times):
            wrong.append(("applied", applied, times))
        if applied["answer"] == "not-seen" and any((-EVER if x is None else x) <= t <= (EVER if y is None else y) for t in times for x, y in applied["covers"]):
            wrong.append(("not-seen", times))
        for key, column in (("why", "whyAt"), ("expected", "expectedAt")):
            said, t = a[key].get("when"), real["why"][change, column]
            counts[f"{key} written: {said}"] += 1
            if said in ("before", "after") and (not times or (t < min(times)) != (said == "before")):
                wrong.append((key, said, t, times))
        if len({x[:2] for x in a["cars"]}) != len(a["cars"]):
            wrong.append(("cars given twice", change))
        for what, table, number_, of in (("visit", "visits", "scanNumber", "event"), ("work", "work", "workNumber", "job")):
            # every visit that left a row with a number has its answer, unless another car was read under its name, or the car
            # came twice and nobody warrants the numbers: then the two may be one line that says unknown
            rows = [(real[of].get((r["station"], r[number_])), r["unit"]) for r in q.t[table] if r["station"] == a["station"] and r[number_] is not None] if a["station"] in q.line else []
            there, names = {k for k, _ in rows} - {None}, real["names"].get(a["station"], ())
            strange = {x for k, u in rows if u is not None and (k is None or u != names[k]) for x in (u, None if k is None else names[k])}
            misread = {k for k in there if names[k] in strange or list(names).count(names[k]) > 1 and any(w == what and u == names[k] and x == "unknown" for w, _, u, x in a["cars"])}
            given = {real[of][a["station"], q.t[table][row - 2][number_]] for w, row, _, _ in a["cars"] if w == what}
            if not there - misread <= given <= there:
                wrong.append(("cars left out", what, len(there), len(given)))
        for what, row, unit, said in a["cars"]:
            counts[f"{what}: {said}"] += 1
            if unit != q.t["visits" if what == "visit" else "work"][row - 2]["unit"]:
                wrong.append(("another car", what, row, unit))
            if said != "unknown":
                table, number_, of, spans = ("visits", "scanNumber", "event", "stays") if what == "visit" else ("work", "workNumber", "job", "spans")
                x, y = real[spans][a["station"]][real[of][a["station"], q.t[table][row - 2][number_]]]
                if len(times) != 1 or said != ("before" if y < times[0] else "after" if x > times[0] else "astride"):
                    wrong.append((what, said, x, y, times))
        for c in a["comparisons"]:
            counts[c["answer"]] += 1
            for code in pastchange.CODES:
                said, is_ = True if code in c["reasons"] else None if code in c["open"] else False, real["codes"][code]
                counts[f"{code}: {said}"] += 1
                if said is not None and is_ is not None and said != is_:
                    wrong.append((code, said))
            if c["answer"] == "comparable" and set(c["figures"]) != {"input", *pastchange.MEASURES}:
                wrong.append(("figures left out", list(c["figures"])))
            for m, f in c["figures"].items():
                was, is_ = real["figures"][m]
                if not all("why" in f[w] or t is not None and f[w]["low"] - .01 <= t <= f[w]["high"] + .01 for w, t in (("before", was), ("after", is_))):
                    wrong.append(("given", m, f, was, is_))
                if f["difference"]:
                    (sure, may), of = f["pairsThatDifferAsMuch"], pairs[m, a["station"]]
                    if f["pairsWithoutChange"] != len(of) or not 0 <= sure <= sum(abs(d) >= abs(is_ - was) for d in of) <= may <= len(of) or f["pairsEveryMs"] != max((c["before"][1] - c["before"][0]) // 2, 60_000):
                        wrong.append(("pairs", m, f, len(of)))
                counts[f"{m} difference: {f['direction']}"] += 1
                if f["difference"] and not f["difference"][0] - .01 <= is_ - was <= f["difference"][1] + .01 or not straight(f) or f["direction"] in ("more", "less", "same") and f["direction"] != ("more" if is_ > was else "less" if is_ < was else "same"):
                    wrong.append((m, f["difference"], is_ - was))
    first, second = real["windows"]
    for m in ("input", *pastchange.MEASURES):
        if m == "output" and not q.said("line-complete", None, (), first[0], second[1]):
            continue
        for n, w in enumerate((first, second)):
            f, t = q.figure(m, answers["K0"]["station"], w), real["figures"][m][n]
            counts[f"{m}: {'measured' if 'low' in f else 'not measured'}"] += 1
            if "low" in f and (t is None or not f["low"] - .01 <= t <= f["high"] + .01):
                wrong.append((m, f, t))
    return wrong


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=pathlib.Path)
    parser.add_argument("plant", type=pathlib.Path)
    parser.add_argument("seed")
    parser.add_argument("report", type=pathlib.Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    truth = {r["question"]: r for r in read(args.plant / "sealed/truth.csv") if r["kind"] == "comparison"}
    folders = sorted((args.plant / "public/context").iterdir())
    made = {j[3]: (j[0], j[2], j[1], j[3], j[4]) for j in testplant.schedule(args.seed, testplant.deck(args.seed, len(folders)), args.plant)}
    found, counts, lines, wrong, wide = collections.defaultdict(list), collections.Counter(), collections.Counter(), [], 0
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        by_hand, no = pool.submit(small_line), pool.submit(refused, folders[0], args.work)
        shown = pool.submit(example, args.work / "example")
        parts = [pool.submit(made_up, n, min(LINES, n + 100)) for n in range(0, LINES, 100)]
        for f, c, w in pool.map(shift, [(n, folder, truth, made[folder.name], args.work) for n, folder in enumerate(folders)]):
            counts, wide = counts + c, max(wide, w)
            for k, v in f.items():
                found[k].append(v)
        for p in parts:
            c, w = p.result()
            lines, wrong = lines + c, wrong + w
        small_, no, shown = by_hand.result(), no.result(), shown.result()

    def share(a, b):
        return counts[a] / max(1, counts[b])

    checks = {k: len(v) == THROUGH_THE_TOOL and all(v) for k, v in found.items()}
    checks["the-tool-went-through-every-step"] = len(found) == 12
    for name, v in small_.items():
        checks[name] = all(x is True for x in v.values()) if isinstance(v, dict) else v is True
    checks["the-example-gives-its-report"] = shown is True
    checks["what-may-not-be-read-is-refused"] = all(v is True for v in no.values())
    checks |= {
        "nothing-is-comparable-that-is-not": counts["comparable, wrongly"] == 0, "no-reason-that-does-not-hold": counts["reasons that do not hold"] == 0,
        "no-reason-denied-that-holds": counts["reasons denied that hold"] == 0,
        "50-pairs-to-compare-and-95-percent-of-them-found": counts["comparable, as the other judge finds"] >= 50 and share("comparable, as the other judge finds, and said", "comparable, as the other judge finds") >= .95,
        "95-percent-of-the-reasons-found": share("reasons that the other judge can confirm, and said", "reasons that the other judge can confirm") >= .95,
        "nothing-else-wrong": counts["wrong"] == 0, "every-question-answered-once": counts["answers left out or given twice"] == 0 and counts["comparisons"] == len(truth), "95-percent-of-the-applications-dated": share("when it was applied, said", "changes with a row of the application") >= .95,
        "90-percent-of-the-visits-before-or-after": share("visits, said", "visits at a change that was applied") >= .9,
        "no-figure-leaves-out-the-truth": counts["figures"] > 0 and counts["figures that leave out the truth"] == 0, "no-direction-is-wrong": counts["directions that are wrong"] == 0,
        "means-to-5-seconds": 0 < wide <= 5000, "no-contradiction-where-there-is-none": counts["contradictions"] == 0, "nothing-bolder-without-a-guarantee": counts["bolder without a guarantee"] == 0,
        "no-random-line-answered-wrongly": wrong == [],
        "random-lines-answer-everything": all(lines[k] >= 50 for k in ("comparable", "refused", "unverifiable", *(f"{c}: {v}" for c in pastchange.CODES for v in (True, False, None)), *(f"{m}: measured" for m in pastchange.MEASURES),
                                                                        *(f"{w}: {v}" for w in ("visit", "work") for v in ("before", "after", "astride", "unknown")), "applied: not-seen", "why written: after", "pairs without a change"))}
    passed = all(v is True for v in checks.values())
    report = {"scenario": "E47", "seed": args.seed, "shifts": len(folders), "passed": passed, "checks": checks, "counts": dict(sorted(counts.items())), "widestMeanMs": round(wide), "smallLine": small_, "refused": no,
              "randomLines": {"lines": LINES, "counts": dict(sorted(lines.items())), "wrong": [list(map(str, w)) for w in wrong[:40]], "wrongInAll": len(wrong)},
              "brokenGuaranteesThatNobodySees": sum(w["ifWarranted"] == "not seen" for w in WANT["brokenGuarantees"].values())}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    for k, v in checks.items():
        print("ok  " if v is True else "FAIL", k)
        if v is not True:
            of = small_.get(k) if k in small_ else no if k.startswith("what-may") else found.get(k)
            print("    ", json.dumps({a: b for a, b in of.items() if b is not True} if isinstance(of, dict) else of, ensure_ascii=False)[:3000] if of is not None else "")
    print(json.dumps(dict(sorted(counts.items())), indent=1))
    for w in wrong[:12]:
        print(str(w)[:300])
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
