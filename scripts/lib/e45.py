"""E45: does scripts/past_incident.py answer for a plant that warrants less than ours, and say what it lacks?

  python scripts/lib/e45.py <work folder> <report file> [--jobs 4]

Shifts of the test plant of blind2/, whose truth is known, go through it as the export of a Korean and a German plant. A plant of a few cars,
written here, then loses one guarantee, record or word after another; what must come out is in scenarios/e45.json, written by hand. Plants made up
at random (anyplant.py), whose guarantees are true but end somewhere, are asked as well."""

import argparse
import collections
import concurrent.futures
import copy
import csv
import hashlib
import itertools
import json
import os
import pathlib
import random
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lib"))
import anyplant
import lostwork
import otherplant
import plantfiles
import warranted
from blindfeed import ms

WANT = json.loads((ROOT / "scenarios/e45.json").read_text(encoding="utf-8"))
DAY = ms("2026-03-02T06:00:00.000Z")


def tool(*args):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/past_incident.py"), *map(str, args)], capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return r.returncode, r.stdout + r.stderr


def digests(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------------------------------- shifts whose truth is known

def original(keep, out):
    """The exported tables under the old names and times, read without the code that wrote them."""
    names, kept = {r["name"]: r["original"] for r in read(keep / "names.csv")}, json.loads((keep / "export.json").read_text(encoding="utf-8"))
    return {p.stem: [{k: otherplant.stamp(ms(v) - kept["shiftMs"]) if k in otherplant.TIMES and v else names.get(v, v) for k, v in r.items() if k != "row"} for r in read(p)] for p in out.glob("*.csv")}


def shift(folder, truth, language, work):
    of = otherplant.shift(folder)
    claims = otherplant.claims(folder, of)
    otherplant.write(of, claims, language, work / "plant", work / "profile")
    (work / "conclusion.csv").write_text("incident,car,decision\nI002,all,released\n", encoding="utf-8")
    mixed = {t: random.Random(t).sample(lines, len(lines)) for t, lines in of.items()}
    otherplant.write(mixed, claims, language, work / "mixed", work / "mixed-profile")
    before, found, answers = digests(work / "plant"), {}, []
    for n, files, profile in (("1", "plant", "profile"), ("2", "mixed", "mixed-profile")):  # a second export, of rows in another order
        code, said = tool("export", work / files, "--profile", work / profile, "--out", work / n / "out", "--keep", work / n / "keep", "--conclusion", work / "conclusion.csv")
        if code:
            raise SystemExit(said)
        code, said = tool("answer", work / n / "out", "--out", work / n / "answers", "--manifest", json.loads((work / n / "keep/export.json").read_text(encoding="utf-8"))["manifest"])
        if code:
            raise SystemExit(said)
        names = {r["name"]: r["original"] for r in read(work / n / "keep/names.csv")} | {"*": "*"}
        answers.append({(names[r["incidentId"]], names[r["unit"]]): r["answer"] for r in read(work / n / "answers/answers.csv")})
    found["plant-untouched"] = before == digests(work / "plant")
    found["same-answers-under-other-names-from-rows-in-another-order"] = answers[0] == answers[1]
    one, two = (read(work / n / "keep/names.csv") for n in ("1", "2"))
    found["names-are-one-to-one"] = len({(r["kind"], r["original"]) for r in one}) == len(one) == len({r["name"] for r in one})
    found["no-name-comes-twice"] = not {r["name"] for r in one} & {r["name"] for r in two}
    withdrawn = set(json.loads((work / "1/keep/export.json").read_text(encoding="utf-8"))["withdrawn"])
    last = {}
    for r in of["incidents"]:
        if r["incidentId"] not in last or int(r["revision"]) > int(last[r["incidentId"]]["revision"]):
            last[r["incidentId"]] = r
    expected = {t: [{k: otherplant.stamp(ms(v)) if k in otherplant.TIMES and v else v for k, v in r.items() if k != "status"} for r in lines] for t, lines in of.items()}
    expected["incidents"] = [{k: v for k, v in r.items() if k != "status"} for r in expected["incidents"] if int(r["revision"]) == int(last[r["incidentId"]]["revision"]) and last[r["incidentId"]]["status"] != "withdrawn"]
    expected["scope"] = [r for r in expected["scope"] if r["incidentId"] not in withdrawn]
    back = original(work / "1/keep", work / "1/out")
    found["nothing-lost-on-the-way"] = expected.keys() == back.keys() and all(
        sorted(map(sorted, (r.items() for r in expected[t]))) == sorted(map(sorted, (r.items() for r in back[t]))) for t in expected)
    kept, by_name = json.loads((work / "1/keep/export.json").read_text(encoding="utf-8")), {r["name"]: r["original"] for r in one}
    told = [{**c, **{k: ms(c[k]) - kept["shiftMs"] for k in ("from", "to") if k in c}, **({"equipment": [by_name[e] for e in c["equipment"]]} if "equipment" in c else {})}
            for c in json.loads((work / "1/out/claims.json").read_text(encoding="utf-8"))]
    found["the-claims-arrive-as-made"] = told == [
        {"number": n, **{k: ms(v) if k in ("from", "to") else v for k, v in c.items() if k not in ("saidBy", "basis")}} for n, c in enumerate(claims, 1)]
    at_home, away = (json.loads((work / f"1/{f}/checklist.json").read_text(encoding="utf-8")) for f in ("keep", "answers"))
    found["one-checklist-at-the-plant-and-away"] = sorted((i["item"], i["state"], i["where"], i["detail"], i["rows"]) for i in at_home) == sorted(
        (i["item"], i["state"], by_name.get(i["where"], i["where"]), i["detail"], i["rows"]) for i in away)
    lines = {(r["table"], r["row"]): (r["file"], int(r["line"])) for r in read(work / "1/keep/rows.csv")}
    file, titles, _, _ = otherplant.FILES[language]["visits"]
    text = (work / "plant" / file).read_bytes().decode(otherplant.LOOK[language]["encoding"]).splitlines()
    # a row that ends in a remark of two lines is found by its last line
    found["every-row-can-be-found-in-the-files-of-the-plant"] = all(
        lines["visits", r["row"]][0] == file and by_name[r["eventId"]] in "".join(text[lines["visits", r["row"]][1] - 2:lines["visits", r["row"]][1]]) for r in read(work / "1/out/visits.csv"))
    seal = json.loads((work / "1/keep/seal.json").read_text(encoding="utf-8"))
    sealed = json.loads((work / "1/out/manifest.json").read_text(encoding="utf-8"))["sealedConclusion"]

    def sealing(data):
        return hashlib.sha256(bytes.fromhex(seal["salt"]) + data).hexdigest()

    found["a-changed-conclusion-breaks-the-seal"] = sealing((work / "conclusion.csv").read_bytes()) == sealed != sealing(b"incident,car,decision\nI002,all,held\n")
    # what may not leave: ids and people anywhere, short ids as a whole cell, the days, the key
    left = b"\n".join(p.read_bytes() for p in (work / "1/out").iterdir()).decode()
    cells = {v for p in (work / "1/out").glob("*.csv") for r in read(p) for k, v in r.items() if k not in otherplant.NUMBERS | {"row", "running"}}
    ids = {r["original"] for r in one}
    people = {*otherplant.PEOPLE[language], *otherplant.REMARKS[language].split("\n"), "line engineering", "specification of the test plant"}
    days = {otherplant.stamp(ms(r["scannedAt"]))[:10] for r in of["visits"]}
    names_of_files = {x for file, titles, _, extra in otherplant.FILES[language].values() for x in (file, *titles.values(), extra)}
    key = json.loads((work / "1/keep/export.json").read_text(encoding="utf-8"))["key"]
    found["nothing-of-the-plant-leaves"] = not any(x in left for x in {i for i in ids if len(i) > 4} | people | days | names_of_files | {key, seal["salt"]}) and not ids & cells
    # the truth, and the tool of E40 on the files as they were
    of_e40, counts = lostwork.Shift(folder), collections.Counter()
    records = plantfiles.handed_out(work / "1/out")
    found["every-incident-has-an-answer-for-the-rest"] = {i for i, u in answers[0] if u == "*"} == last.keys() - withdrawn
    for (shift_, incident, unit), t in truth.items():
        if shift_ != folder.name or incident in withdrawn:
            continue
        answer = answers[0].get((incident, unit), "no answer")
        if last[incident]["kind"] != "tool-check":
            counts["another kind, " + answer] += 1
        else:
            counts["asked"] += 1
            counts[t["truth"] + ", said " + answer] += 1
            counts["groundless"] += answer != "unknown" and t["possible_base"] == "either"
            counts["let go by E40"] += of_e40.answers(incident)[unit][0] == "not-affected"
            counts["let go here, not by E40"] += answer == "not-affected" and of_e40.answers(incident)[unit][0] != "not-affected"
    # without one of the guarantees an answer stays or becomes unknown
    full, moved = judged(records)[0], collections.Counter()
    mixed = {t: random.Random(t).sample(of, len(of)) for t, of in records["tables"].items()}
    found["the-order-of-the-rows-does-not-matter"] = judged({**records, "tables": mixed})[0] == full
    for name in WANT["withoutClaim"]:
        less = judged({**records, "claims": [c for c in records["claims"] if called(c) != name]})[0]
        moved[name] += sum(less.get(k, less[k[0], "*"]) != v for k, v in full.items())
        counts["worse without a guarantee"] += sum(v != "unknown" and full.get(k, full[k[0], "*"]) != v for k, v in less.items())
    return found, counts, moved


def called(claim):
    return claim["id"] + ("/" + claim["of"] if "of" in claim else "")


def judged(records):
    inquiry = warranted.Inquiry(copy.deepcopy(records))
    return {(i, u): a for i, u, a, _ in inquiry.judge()}, inquiry.checklist()


# ---------------------------------------------------------------------------------------------------- a plant of a few cars

def at(seconds):
    return DAY + round(seconds * 1000)


def small():
    """Two stations, a tool at each, one failed check. T1 ran once, on B. In tables like those of plantfiles.Plant.records()."""
    visits = [("S1", "A", 100, 200), ("S1", "B", 300, 400), ("S1", "C", 500, 600), ("S1", "D", 700, 800), ("S2", "A", 250, 340), ("S2", "E", 420, 600), ("S2", "X", 650, 700)]
    t = {"equipment": [{"station": "S1", "tool": "T1"}, {"station": "S2", "tool": "T2"}], "visits": [], "scope": [{"incidentId": "I", "unit": u} for u in "ABCDEXN"],
         "scanTotals": [{"station": "S1", "last": 8}, {"station": "S2", "last": 6}], "tightenings": [{"tool": "T1", "startedAt": at(350)}, {"tool": "T2", "startedAt": at(450)}],
         "incidents": [{"incidentId": "I", "kind": "tool-check", "tool": "T1", "suspectFrom": at(250), "suspectTo": at(650), "revision": 1}],
         "signals": readings("T1", [(340, 360)]) + readings("T2", [(445, 460)])}
    for station, unit, a, b in visits:
        for step, when in (("arrive", a), ("depart", b)):
            n = 1 + sum(r["station"] == station for r in t["visits"])
            t["visits"].append({"eventId": f"{station}-{n}", "unit": unit, "station": station, "step": step, "scannedAt": at(when), "replaces": None, "scanNumber": n})
    claims = [{"id": "visits-numbered", "from": at(0), "to": at(1200)}, *({"id": i} for i in ("visits-corrected", "one-car", "tool-stays", "incident-final", "results-real")),
              {"id": "running-read", "periodSeconds": 1, "minRunSeconds": 2}, *({"id": "clock-error", "of": c, "seconds": s} for c, s in (("visits", 1), ("tightenings", 1), ("signals", 1), ("incidents", 30)))]
    return {"tables": t, "claims": claims}


def readings(name, runs, period=1, ahead=0):
    return [{"tool": name, "running": "1" if any(a <= s <= b for a, b in runs) else "0", "readAt": at(s + ahead), "readNumber": n, "session": f"{name}-1", "quality": "good"}
            for n, s in enumerate(range(0, 1200, period), 1)]


def whole(records):
    for of in records["tables"].values():
        for n, r in enumerate(of, 2):
            r["row"] = n
    full = {t: set(plantfiles.TABLES[t]) - plantfiles.STAYS for t in plantfiles.TABLES}
    gone = records.pop("gone", set())
    for name in gone:  # a table, or one column of it
        table, _, column = name.partition(".")
        if column:
            full[table].discard(column)
            for r in records["tables"][table]:
                r.pop(column, None)
        else:
            records["tables"].pop(table, None)
    return {**records, "columns": {t: full[t] for t in records["tables"]}, "resolution": {**{t: 1 for t in records["tables"]}, **records.get("resolution", {})}}


def scans(t, station, unit=None):
    return [r for r in t["visits"] if r["station"] == station and unit in (None, r["unit"])]


def breach(name):
    """The plant as it was, with the records that it would have left had the guarantee not held."""
    p = small()
    t = p["tables"]
    if name == "scanner clock a minute ahead":  # D came at 640, and the tool ran on it at 645
        t["signals"] = readings("T1", [(340, 360), (642, 650)]) + readings("T2", [(445, 460)])
    elif name == "check time written a minute late":  # the good check was at 190, and A was worked on at 195
        t["signals"] = readings("T1", [(192, 198), (340, 360)]) + readings("T2", [(445, 460)])
    elif name == "controller clock 150 seconds ahead":
        t["signals"] = readings("T1", [(340, 360), (545, 555)], ahead=150) + readings("T2", [(445, 460)])
    elif name == "a visit without a scan and without a number":  # X stood at S1 from 420 to 470
        t["signals"] = readings("T1", [(340, 360), (440, 450)]) + readings("T2", [(445, 460)])
    elif name == "a correction left out of the export":  # it was X that stood there, not C
        t["signals"] = readings("T1", [(340, 360), (545, 555)]) + readings("T2", [(445, 460)])
    elif name == "two cars at the station":
        for r in scans(t, "S1")[5:]:
            r["scanNumber"] += 2
        t["visits"] += [{"eventId": f"two-{n}", "unit": "X", "station": "S1", "step": s, "scannedAt": at(w), "replaces": None, "scanNumber": n} for n, s, w in ((6, "arrive", 540), (7, "depart", 560))]
        t["scanTotals"][0]["last"] = 10
        t["signals"] = readings("T1", [(340, 360), (545, 555)]) + readings("T2", [(445, 460)])
    elif name == "the tool lent to the next station":
        t["signals"] = readings("T1", [(340, 360), (450, 460)]) + readings("T2", [(445, 460)])
    elif name == "read every five seconds, not every second":  # a run from 551 to 554
        t["signals"] = readings("T1", [(340, 360)], period=5) + readings("T2", [(445, 460)])
    elif name == "a run shorter than warranted":  # from 550.1 to 550.9, between two readings
        pass
    elif name == "the last number made up from the rows":  # X came at 820 as number 9, and the scan is lost
        t["incidents"][0]["suspectTo"] = at(850)
        t["signals"] = readings("T1", [(340, 360), (830, 840)]) + readings("T2", [(445, 460)])
    elif name == "a result of a tightening that never was":
        t["tightenings"].append({"tool": "T1", "startedAt": at(550)})
        p["claims"] = [c for c in p["claims"] if c["id"] != "running-read"]
    elif name == "the last revision left out":  # it put the good check at 150, and A was worked on at 180
        t["signals"] = readings("T1", [(178, 185), (340, 360)]) + readings("T2", [(445, 460)])
    else:
        raise KeyError(name)
    return p


def flaw(name):
    """The plant with a record missing or records that cannot all be true."""
    p = small()
    t = p["tables"]
    if name.startswith("without "):
        p["gone"] = {name.removeprefix("without ")}
    elif name == "two scans lost":
        t["visits"] = [r for r in t["visits"] if (r["station"], r["unit"]) != ("S1", "D")]
    elif name == "ten minutes of readings lost":
        t["signals"] = [r for r in t["signals"] if r["tool"] != "T1" or not at(500) <= r["readAt"] < at(1100)]
    elif name == "no reading of one tool":
        t["signals"] = [r for r in t["signals"] if r["tool"] == "T1"]
    elif name == "no result of one tool":
        t["tightenings"].pop()
    elif name == "a result without a time":
        t["tightenings"].append({"tool": "T1", "startedAt": None})
    elif name == "the total of one station lost":
        t["scanTotals"].pop(0)
    elif name == "an incident without its first check":
        t["incidents"][0]["suspectFrom"] = None
    elif name == "an incident without cars":
        t["incidents"].append({**t["incidents"][0], "incidentId": "J"})
    elif name == "an incident of a wrong program":
        t["incidents"].append({**t["incidents"][0], "incidentId": "J", "kind": "wrong-program"})
        t["scope"].append({"incidentId": "J", "unit": "A"})
    elif name == "one scan number twice":
        t["visits"][1]["scanNumber"] = 1
    elif name == "one scan id twice":
        t["visits"][1]["eventId"] = "S1-1"
    elif name == "a number above the last one":
        t["scanTotals"][0]["last"] = 7
    elif name == "a later scan with an earlier time":
        t["visits"][5]["scannedAt"] = at(450)
    elif name == "a correction with another number":
        t["visits"].append({**t["visits"][0], "eventId": "again", "replaces": "S1-1", "scanNumber": 9})
    elif name == "a lost scan and then an earlier time":
        t["visits"].pop(3)
        t["visits"][3]["scannedAt"] = at(220)
    elif name == "corrections in a circle":
        t["visits"][0]["replaces"], t["visits"][1]["replaces"] = "S1-2", "S1-1"
    elif name == "two corrections of one scan":
        t["visits"] += [{**t["visits"][0], "eventId": f"again-{u}", "unit": u, "replaces": "S1-1"} for u in "XN"]
    elif name == "one reading twice":
        t["signals"].append({**t["signals"][0], "running": "1"})
    elif name == "a restart without a session":
        for r in t["signals"]:
            r["readNumber"] = (r["readNumber"] - 1) % 600 + 1
    elif name == "a tightening in an empty station":
        t["tightenings"].append({"tool": "T1", "startedAt": at(450)})
    elif name == "cars that came without a number":
        t["visits"] += [{**t["visits"][0], "eventId": f"X{s}", "unit": "X", "step": s, "scannedAt": at(w), "scanNumber": None} for s, w in (("arrive", 420), ("depart", 470))]
    elif name == "one car at two stations":
        for r in scans(t, "S2", "A"):
            r["unit"] = "B"
    elif name == "checks the wrong way round":
        t["incidents"][0].update(suspectFrom=at(650), suspectTo=at(250))
    elif name == "a tool at two stations":
        t["equipment"].append({"station": "S2", "tool": "T1"})
    else:
        raise KeyError(name)
    return whole(p)


def edge(name):
    """The plant with something that is no flaw, or that the guarantees just do not cover any more."""
    p = small()
    t = p["tables"]
    v, claims = t["visits"], {called(c): c for c in p["claims"]}
    if name == "nobody was ever scanned at the station":  # X came before the file begins
        t["visits"], t["scanTotals"][0]["last"] = v[8:], 0
    elif name == "only a cancelled scan at the station":
        t["visits"], t["scanTotals"][0]["last"] = [v[0], {**v[0], "eventId": "no", "step": "cancel", "replaces": "S1-1"}, *v[8:]], 1
    elif name == "a cancelled scan while the tool worked on B":
        for r in v[3:8]:
            r["scanNumber"] += 1
        v += [{**v[0], "eventId": "oh", "unit": "X", "scannedAt": at(345), "scanNumber": 4}, {**v[0], "eventId": "no", "unit": "X", "step": "cancel", "scannedAt": at(348), "replaces": "oh", "scanNumber": 4}]
        t["scanTotals"][0]["last"] = 9
    elif name == "the reader counts on from another day":
        for r in v[:8]:
            r["scanNumber"] += 4710
        t["scanTotals"][0].update(first=4711, last=4718)
    elif name == "readings warranted only until before C":
        claims["running-read"].update({"from": at(0), "to": at(480)})
    elif name == "a clock that is worse from 650 on":  # C left at 655, and the clock said 605
        claims["clock-error/visits"].update({"from": at(0), "to": at(650)})
        p["claims"].append({"id": "clock-error", "of": "visits", "seconds": 60})
        v[5]["scannedAt"] = at(605)
        t["incidents"][0]["suspectTo"] = at(690)
        t["signals"] = readings("T1", [(340, 360), (640, 650)]) + readings("T2", [(445, 460)])
    elif name == "results from before and after the scans":
        t["tightenings"] += [{"tool": "T1", "startedAt": at(s)} for s in (-500, 2000)]
    elif name == "scans warranted only between two scans":  # from 410 to 490 X may have been there all the time
        claims["visits-numbered"].update({"from": at(410), "to": at(490)})
        claims["clock-error/incidents"]["seconds"] = 1
        t["incidents"][0].update(suspectFrom=at(440), suspectTo=at(460))
        p["gone"] = {"signals"}
    elif name == "a reading lost while C was there":
        t["signals"] = [r for r in t["signals"] if (r["tool"], r["readAt"]) != ("T1", at(551))]
    elif name == "a bad reading while C was there":
        next(r for r in t["signals"] if (r["tool"], r["readAt"]) == ("T1", at(551)))["quality"] = "bad"
    elif name == "a tightening as B leaves":
        t["tightenings"][0]["startedAt"] = at(399.5)
        t["signals"] = readings("T1", [(398, 401)]) + readings("T2", [(445, 460)])
    elif name == "checks the wrong way round within their error":
        t["incidents"][0].update(suspectFrom=at(360), suspectTo=at(340))
    elif name == "a car that was asked about without its number":
        t["scope"].append({"incidentId": "I", "unit": None})
    elif name == "a scan moved to the other station":  # it was not at S1 that C came
        v.append({**v[4], "eventId": "moved", "station": "S2", "replaces": "S1-5", "scanNumber": 7})
        t["scanTotals"][1]["last"] = 7
        v[-1]["scannedAt"] = at(900)
        p["gone"] = {"signals"}
    else:
        raise KeyError(name)
    return whole(p)


def made_up(first, last):
    """Plants made up at random: (answers, what went wrong)"""
    counts, wrong = collections.Counter(), []
    for seed in range(first, last):
        records, touched, hit, known = anyplant.world(random.Random(seed))
        answers, items = judged(whole(records))
        answers = of_incident(answers)
        for u in known - {None}:
            answer = answers.get(u, answers["*"])
            counts[answer] += 1
            if answer == "not-affected" and u in touched or answer == "affected" and u not in hit:
                wrong.append((seed, u, answer))
        wrong += [(seed, i["detail"]) for i in items if i["state"] == "contradictory"]  # nothing in them contradicts
    return counts, wrong


def of_incident(answers, incident="I"):
    return {u: a for (i, u), a in answers.items() if i == incident}


def small_plant(found):
    records, want = whole(small()), {**WANT["whole"], "X": "not-affected"}
    answers, items = judged(records)
    found["the-small-plant-as-written-by-hand"] = of_incident(answers) == want
    found["nothing-to-record-when-nothing-is-missing"] = items == []
    names = list(WANT["withoutClaim"])
    found["every-guarantee-is-asked-for"] = {called(c) for c in records["claims"]} == set(names)
    alone = {}
    for name in names:
        got, said = judged({**records, "claims": [c for c in records["claims"] if called(c) != name]})
        changed = {u: a for u, a in of_incident(got).items() if a != want[u]}
        alone[name] = {k: v for k, v in changed.items() if k != "X"} == WANT["withoutClaim"][name] and name in {i["item"] for i in said if i["state"] == "missing"}
    found["each-guarantee-alone"] = alone
    wrong = 0
    for keep in itertools.product((True, False), repeat=len(names)):
        kept = {n for n, k in zip(names, keep) if k}
        got = of_incident(judged({**records, "claims": [c for c in records["claims"] if called(c) in kept]})[0])
        wrong += any(a not in (want[u], "unknown") for u, a in got.items()) or got.keys() != want.keys()
    found["all-2048-sets-of-guarantees"] = wrong == 0
    honest, trusted = {}, {}
    for name, w in WANT["brokenGuarantees"].items():
        p = breach(name)
        less = {**copy.deepcopy(p), "claims": [c for c in p["claims"] if called(c) not in w["withdraw"]], "gone": {x for x in w["withdraw"] if x in p["tables"]}}
        answer = of_incident(judged(whole(less))[0])[w["car"]]
        honest[name] = answer in (w["truth"], "unknown")
        answers, items = judged(whole(p))
        answer, seen = of_incident(answers)[w["car"]], {i["detail"] for i in items if i["state"] == "contradictory"}
        # what the records cannot show is let through; the scenario says so and the report counts it
        trusted[name] = not seen and answer not in (w["truth"], "unknown") if w["ifWarranted"] == "not seen" else w["ifWarranted"] in seen and answer == "unknown"
    found["a-guarantee-that-does-not-hold-and-is-not-given"], found["a-guarantee-that-does-not-hold-and-is-given"] = honest, trusted
    named, careful = {}, {}
    for name, w in WANT["checklist"].items():
        got, items = judged(flaw(name))
        named[name] = [f"{i['state']} {i['item']}" for i in items] == w
        careful[name] = all(a in (want.get(u), "unknown") for u, a in of_incident(got).items())
    found["the-checklist-names-what-is-gone"], found["no-answer-gets-bolder-without-a-record"] = named, careful
    edges = {}
    for name, w in WANT["edges"].items():
        got, items = judged(edge(name))
        got = of_incident(got)
        edges[name] = {u: a for u, a in got.items() if a != want[u]} == w and not [i for i in items if i["state"] == "contradictory"]
    found["at-the-edge"] = edges
    told = {}
    for name, what in WANT["contradictions"].items():
        answers, items = judged(flaw(name))
        told[name] = what in {i["detail"] for i in items if i["state"] == "contradictory"} and set(of_incident(answers).values()) == {"unknown"}
    found["contradictions-hold-every-car"] = told
    bare = small()
    bare["gone"] = {"signals", "tightenings"}
    got = of_incident(judged(whole(bare))[0])
    found["a-tool-that-left-nothing-is-not-a-tool-that-did-nothing"] = {got[u] for u in "BC"} == {"unknown"}


# ---------------------------------------------------------------------------------------------------- what is refused

def refusals(work):
    of = {"equipment": [{"station": "S1", "tool": "T1"}], "visits": [{"eventId": "1", "unit": "CAR-A", "station": "S1", "step": "arrive", "scannedAt": "2026-10-24T23:10:00.000Z", "replaces": "", "scanNumber": "1"}],
          "incidents": [{"incidentId": "I", "kind": "tool-check", "tool": "T1", "suspectFrom": "2026-10-24T22:00:00.000Z", "suspectTo": "2026-10-24T23:30:00.000Z", "revision": "1", "status": "closed"}]}
    claim, out = {"id": "one-car", "saidBy": "x", "basis": "y"}, {}
    for n, (name, what) in enumerate(WANT["refused"].items()):
        here, records, claims = work / str(n), copy.deepcopy(of), [dict(claim)]
        if name == "one car in two spellings":
            records["visits"].append({**records["visits"][0], "eventId": "2", "unit": "car-a ", "scanNumber": "2"})
        elif name == "an hour that came twice":  # 02:30 in Berlin on the day the clocks go back
            records["visits"][0]["scannedAt"] = "2026-10-25T00:30:00.000Z"
        elif name == "two rows of one revision":
            records["incidents"].append({**records["incidents"][0], "suspectTo": "2026-10-24T23:40:00.000Z"})
        elif name == "true and false for 1 and 0":
            records["signals"] = [{"tool": "T1", "running": "true", "readAt": "2026-10-24T23:10:00.000Z"}]
        elif name == "a claim nobody stands behind":
            claims = [{"id": "one-car"}]
        elif name == "a claim of an unknown kind":
            claims = [{**claim, "id": "trust-me"}]
        elif name == "numbers without from and to":
            claims = [{**claim, "id": "visits-numbered"}]
        elif name == "a claim that ends before it begins":
            claims = [{**claim, "from": "2026-10-25T00:00:00Z", "to": "2026-10-24T00:00:00Z"}]
        elif name == "two rows of an old revision":
            one = records["incidents"][0]
            records["incidents"] = [{**one, "revision": "2"}, one, {**one, "suspectTo": "2026-10-24T23:40:00.000Z"}]
        elif name == "a station called like a tool":
            records["equipment"][0]["tool"] = records["incidents"][0]["tool"] = "S1"
        otherplant.write(records, claims, "de", here / "plant", here / "profile")
        tables, site = (json.loads((here / f"profile/{x}.json").read_text(encoding="utf-8")) for x in ("tables", "site"))
        of_visits = next(t for t in tables["tables"] if t["url"] == site["tables"]["visits"]["files"][0])
        if name == "a word nobody explained":
            del site["tables"]["visits"]["words"]["step"]["Eingang"]
        elif name == "true and false for 1 and 0":
            site["tables"]["signals"].pop("words")
        elif name == "a time in another format":
            next(c for c in of_visits["tableSchema"]["columns"] if c.get("name") == "scannedAt")["datatype"]["format"] = "yyyy-MM-dd HH:mm"
        elif name == "no time zone":
            del site["timezone"]
        elif name == "a column nobody described":
            of_visits["tableSchema"]["columns"].pop()
        elif name == "a file described twice":
            tables["tables"].append(of_visits)
        elif name == "false in quotes":
            of_visits["tableSchema"]["columns"][-1]["suppressOutput"] = "false"
        elif name == "minutes left out of the format":
            next(c for c in of_visits["tableSchema"]["columns"] if c.get("name") == "scannedAt")["datatype"]["format"] = "dd.MM.yyyy HH:ss"
        elif name == "one text where a list belongs":
            site["tables"]["visits"]["where"] = {"Werker": "Jürgen"}
        elif name == "other numbers for cars":
            site["tables"]["visits"]["words"]["unit"] = {"CAR-A": "CAR-B"}
        elif name == "the wrong encoding":
            of_visits["dialect"]["encoding"] = "ascii"
        elif name == "a part of CSVW that is not read":
            of_visits["tableSchema"]["aboutUrl"] = "http://example.test/{unit}"
        elif name == "a file outside the folder":
            (here / "other.csv").write_bytes((here / "plant" / of_visits["url"]).read_bytes())
            of_visits["url"], site["tables"]["visits"]["files"] = "../other.csv", ["../other.csv"]
        for x, v in (("tables", tables), ("site", site)):
            (here / f"profile/{x}.json").write_text(json.dumps(v), encoding="utf-8")
        code, said = tool("export", here / "plant", "--profile", here / "profile", "--out", here / "out", "--keep", here / "keep")
        if name == "an exported file that was changed" and code == 0:
            (here / "out/visits.csv").write_text((here / "out/visits.csv").read_text(encoding="utf-8").replace("arrive", "depart"), encoding="utf-8", newline="\n")
            code, said = tool("answer", here / "out", "--out", here / "answers")
        if name == "another manifest" and code == 0:
            code, said = tool("answer", here / "out", "--out", here / "answers", "--manifest", "0" * 64)
        out[name] = code == 1 and said.startswith("refused: ") and what in said
        if not out[name]:
            print(f"{name}: exit {code}: {said.strip()[:400]}")
    return out


def revisions(work):
    """The last revision of an incident is the one that leaves, and none that the plant withdrew."""
    row = {"incidentId": "I", "kind": "tool-check", "tool": "T1", "suspectFrom": "2026-10-20T08:00:00.000Z", "suspectTo": "2026-10-20T09:00:00.000Z", "revision": "1", "status": "closed"}
    of = {"equipment": [{"station": "S1", "tool": "T1"}], "visits": [{"eventId": "1", "unit": "A", "station": "S1", "step": "arrive", "scannedAt": "2026-10-20T08:10:00.000Z"}],
          "incidents": [{**row, "revision": "3", "suspectTo": "2026-10-20T11:00:00.000Z"}, row, {**row, "revision": "2"}, {**row, "incidentId": "J"}, {**row, "incidentId": "J", "revision": "2", "status": "withdrawn"}]}
    otherplant.write(of, [], "ko", work / "plant", work / "profile")
    code, said = tool("export", work / "plant", "--profile", work / "profile", "--out", work / "out", "--keep", work / "keep")
    left = read(work / "out/incidents.csv") if code == 0 else []
    return len(left) == 1 and left[0]["revision"] == "3" and ms(left[0]["suspectTo"]) - ms(left[0]["suspectFrom"]) == 3 * 3_600_000


def example(work):
    """examples/past-incident/ gives what the README says."""
    folder = ROOT / "examples/past-incident"
    code, said = tool("export", folder / "files", "--profile", folder / "profile", "--out", work / "out", "--keep", work / "keep")
    code = code or tool("answer", work / "out", "--out", work / "answers")[0]
    if code:
        print(said)
        return False
    names = {r["name"]: r["original"] for r in read(work / "keep/names.csv")} | {"*": "*"}
    got = {names[r["unit"]]: r["answer"] for r in read(work / "answers/answers.csv")}
    lacks = [f"{i['state']} {i['item']}" for i in json.loads((work / "answers/checklist.json").read_text(encoding="utf-8"))]
    return got == WANT["example"]["answers"] and lacks == WANT["example"]["checklist"] and json.loads((work / "out/manifest.json").read_text(encoding="utf-8"))["resolutionMs"]["visits"] == 1000


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=pathlib.Path)
    parser.add_argument("report", type=pathlib.Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    found, counts, moved = {}, collections.Counter(), collections.Counter()
    frozen = json.loads((ROOT / "blind2/frozen.json").read_text(encoding="utf-8"))["files"]
    found["the-tools-of-E40-are-as-published"] = all(hashlib.sha256((ROOT / f).read_bytes()).hexdigest() == h for f, h in frozen.items())
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        rest = [pool.submit(f, args.work / n) for f, n in ((refusals, "refused"), (revisions, "revisions"), (example, "example"))]
        plants = [pool.submit(made_up, n, n + 1000) for n in range(0, WANT["plantsMadeUp"], 1000)]
        made = [(seed, subprocess.Popen([sys.executable, "plant.py", "--seed", seed, "--incidents", str(WANT["incidentsPerSeed"]), "--out", str((args.work / seed).resolve())],
                                        cwd=ROOT / "blind2/plant", stdout=subprocess.DEVNULL)) for seed in WANT["seeds"]]
        small_plant(found)
        jobs = []
        for seed, process in made:
            if process.wait():
                raise SystemExit("the test plant failed")
            truth = {(r["shift"], r["incidentId"], r["unit"]): r for r in read(args.work / seed / "sealed/truth.csv")}
            for n, folder in enumerate(sorted((args.work / seed / "public/base").iterdir())):
                jobs.append(pool.submit(shift, folder, truth, ("ko", "de")[n % 2], args.work / "as-others" / seed / folder.name))
        each = [j.result() for j in jobs]
        found["refused"], found["the-last-revision-leaves"], found["the-example-of-the-readme"] = (r.result() for r in rest)
        plants = [p.result() for p in plants]
    made = sum((c for c, _ in plants), collections.Counter())
    found["plants-made-up-at-random"] = not any(w for _, w in plants) and all(made[a] > 0 for a in ("affected", "not-affected", "unknown"))
    print(*[w for _, wrong in plants for w in wrong][:20], sep="\n", end="")
    for name in each[0][0]:
        found[name] = all(of[name] for of, _, _ in each)
    for _, c, m in each:
        counts += c
        moved += m
    innocent = sum(counts[f"not-affected, said {a}"] for a in ("affected", "unknown", "not-affected"))
    found["every-car-has-an-answer"] = not any("no answer" in k for k in counts)
    found["no-affected-car-let-go"] = counts["affected, said not-affected"] == 0
    found["no-car-accused"] = counts["not-affected, said affected"] == 0
    found["no-answer-without-ground"] = counts["groundless"] == 0
    found["some-cars-are-confirmed"] = counts["affected, said affected"] > 0
    found["half-of-the-untouched-cars-let-go"] = counts["not-affected, said not-affected"] * 2 >= innocent > 0
    found["no-answer-gets-bolder-without-a-guarantee"] = counts["worse without a guarantee"] == 0
    found["every-guarantee-matters-in-the-shifts"] = {n: moved[n] > 0 for n in WANT["withoutClaim"]}
    passed = all(all(v.values()) if isinstance(v, dict) else v for v in found.values())
    unseen = sorted(n for n, w in WANT["brokenGuarantees"].items() if w["ifWarranted"] == "not seen")
    report = {"passed": passed, "checks": found, "cars": dict(sorted(counts.items())), "carsOfPlantsMadeUp": dict(made), "answersThatChangeWithout": dict(moved), "wrongIfWronglyWarranted": unseen}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    for name, v in found.items():
        bad = [k for k, x in v.items() if not x] if isinstance(v, dict) else []
        print(f"{'ok  ' if (all(v.values()) if isinstance(v, dict) else v) else 'FAIL'} {name}{f' ({len(v)})' if isinstance(v, dict) else ''}{': ' + '; '.join(bad) if bad else ''}")
    print(json.dumps(report["cars"], indent=1))
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
