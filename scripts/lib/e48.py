"""E48: which cars did a tool work on while it had the wrong program? Does scripts/past_incident.py say so from files, and no more than they show?

  python scripts/lib/e48.py <work folder> <report file> [--jobs 4]

Shifts of the test plant of blind2/ go through it as the export of a Korean and a German plant; what really happened is taken from the sealed history
of the plant, not from its answers. A plant of a few cars (that of e45.py with a program) then loses one guarantee, record or word after another;
what must come out is in scenarios/e48.json, written by hand. Plants made up at random (anyprogram.py), and every history that fits a few readings
(everyhistory.py), are asked as well."""

import argparse
import collections
import concurrent.futures
import copy
import functools
import itertools
import json
import pathlib
import random
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lib"))
import anyprogram
import e45
import everyhistory
import otherplant
from e45 import at, called, judged, of_incident, read, readings, tool, whole

WANT = json.loads((ROOT / "scenarios/e48.json").read_text(encoding="utf-8"))
WRONG, RIGHT = "TP-90", "TP-10"


# ---------------------------------------------------------------------------------------------------- shifts whose history is known

def stretches(choices, program):
    """[since, until, [changes that selected it]] of every time without a break with the program, in ms of the history."""
    out, before = [], None
    for t, p, change in choices:
        if p == program:
            if before != program:
                out.append([t, 1 << 60, []])
            out[-1][2].append((t, change))
        elif before == program:
            out[-1][1] = t
        before = p
    return out


def what_happened(history):
    """{incident: (cars worked on in the stretch that was meant, those since the last selection of it only, those of any other stretch)}"""
    out = {}
    for i in history["incidents"]:
        if i["kind"] != "wrong-program" or i["status"] == "withdrawn":
            continue
        every = stretches(history["choices"][i["tool"]], i["program"])
        meant = [s for s in every if (any(c == i["change"] for _, c in s[2]) if i["change"] else s[0] <= i["notice"] < s[1])]
        a, b, picked = meant[0]
        anchor = next(t for t, c in picked if c == i["change"]) if i["change"] else max(t for t, _ in picked if t <= i["notice"])
        end = min([t for t, _ in picked if t > anchor] + [b])

        def worked(since, until, i=i):
            return {u for start, _, u, *_ in history["bolts"][i["tool"]] if since <= start < until}
        out[i["id"]] = len(meant) == 1, worked(a, b), worked(anchor, end), set().union(*(worked(s[0], s[1]) for s in every if s is not meant[0]))
    return out


def shift(folder, history, language, work):
    of = otherplant.shift(folder)
    of, claims = otherplant.with_programs(folder, of, otherplant.claims(folder, of))
    otherplant.write(of, claims, language, work / "plant", work / "profile")
    for args in (("export", work / "plant", "--profile", work / "profile", "--out", work / "out", "--keep", work / "keep"), ("answer", work / "out", "--out", work / "answers")):
        code, said = tool(*args)
        if code:
            raise SystemExit(said)
    names = {r["name"]: r["original"] for r in read(work / "keep/names.csv")} | {"*": "*"}
    answers = {(names[r["incidentId"]], names[r["unit"]]): (r["answer"], r["reason"]) for r in read(work / "answers/answers.csv")}
    left = b"\n".join(p.read_bytes() for p in (work / "out").iterdir()).decode()
    found = {"no-program-or-change-leaves-under-its-name": not any(r["original"] in left for r in names_of(work, "PROGRAM", "CHANGE")) and {WRONG, RIGHT} <= {r["original"] for r in names_of(work, "PROGRAM")},
             "the-records-do-not-contradict-each-other": not [i for i in json.loads((work / "answers/checklist.json").read_text(encoding="utf-8")) if i["state"] == "contradictory"]}
    counts, scope = collections.Counter(), {(r["incidentId"], r["unit"]) for r in of["scope"]}
    for incident, (alone, hit, narrow, elsewhere) in what_happened(history).items():
        counts["incidents"] += 1
        found["one-stretch-is-meant"] = found.get("one-stretch-is-meant", True) and alone
        for i, unit in scope:
            if i != incident:
                continue
            answer, why = answers.get((i, unit), ("no answer", ""))
            counts["asked"] += 1
            counts[("affected" if unit in hit else "not-affected") + ", said " + answer] += 1
            counts["affected, and not since the last selection only"] += unit in hit - narrow
            if answer == "not-affected" and unit in elsewhere:
                counts["let go, worked on with the program at another time"] += 1
                counts["and nothing said of that"] += "at another time" not in why
        for unit in hit - {u for i, u in scope if i == incident}:  # nobody asked about these
            counts["not asked about and let go"] += answers.get((incident, unit), answers[incident, "*"])[0] == "not-affected"
    return found, counts


def names_of(work, *kinds):
    return [r for r in read(work / "keep/names.csv") if r["kind"] in kinds]


# ---------------------------------------------------------------------------------------------------- a plant of a few cars

def selected(*chosen, every=10, lost=(), session="p1", first=1, ahead=0, since=0, until=1200):
    """Readings of T1. chosen: (since, program, count). lost: [(from, to)] in which there is none."""
    out = []
    for n, s in enumerate(range(since, until, every), first):
        _, program, count = max((c for c in chosen if c[0] <= s), key=lambda c: c[0])
        if not any(a <= s <= b for a, b in lost):
            out.append({"tool": "T1", "program": program, "readAt": at(s + ahead), "readNumber": n, "session": session, "quality": "good", "selectionCount": count})
    return out


def worked(*runs):
    return readings("T1", runs) + readings("T2", [(445, 460)])


def small():
    """The plant of e45.small(). T1 had TP-90 from 285 to 565 and ran once in that time, on B."""
    p = e45.small()
    t = p["tables"]
    t["incidents"] = [{"incidentId": "I", "kind": "wrong-program", "tool": "T1", "program": WRONG, "noticedAt": at(450), "revision": 1}]
    t["tightenings"] = [{"tool": "T1", "startedAt": at(350), "program": WRONG}, {"tool": "T2", "startedAt": at(450), "program": RIGHT}]
    t["programs"], t["applications"] = selected((0, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3)), [{"changeId": "X", "tool": "T1", "appliedAt": at(286), "program": WRONG}]
    p["claims"] += [*({"id": i} for i in ("program-names", "program-read", "selections-counted", "results-program")), {"id": "applied-within", "seconds": 3},
                    {"id": "clock-error", "of": "programs", "seconds": 1}, {"id": "clock-error", "of": "applications", "seconds": 1}]
    return p


def by_change(p):
    p["tables"]["incidents"][0].update(changeId="X", noticedAt=None)
    return p


def breach(name):
    """The plant as it was, with the records that it would have left had the guarantee not held."""
    p = small()
    t = p["tables"]
    i = t["incidents"][0]
    if name == "an old value read again and again":  # TP-90 stayed until 720, and the tool ran on D at 710
        t["signals"] = worked((340, 360), (705, 715))
    elif name == "a program changed past the count":  # TP-90 from 500 to 600 without a count, and once more at 625
        t["programs"] = selected((0, RIGHT, 1), (625, WRONG, 2), (635, RIGHT, 3), lost=[(500, 600)])
        t["signals"], t["tightenings"], i["noticedAt"] = worked((545, 555)), t["tightenings"][1:], at(610)
    elif name == "a result with the program that should have been":  # TP-90 from 140 on, and the tool ran on A at 150; nobody reads the program
        t["tightenings"] = [{"tool": "T1", "startedAt": at(s), "program": RIGHT} for s in (110, 350, 750)] + [{"tool": "T1", "startedAt": at(352), "program": WRONG}]
        t["signals"] = worked((105, 115), (145, 155), (340, 360), (745, 755))
        p["gone"] = {"programs"}
    elif name == "the controller calls it by another name":  # TP-90 from 140 to 560, and the tool ran on A at 150
        t["programs"] = selected((0, RIGHT, 1), (140, "90", 2), (560, RIGHT, 3), lost=[(335, 365)])
        t["signals"], i["noticedAt"] = worked((145, 155), (340, 360)), at(350)
        p["claims"] = [{**c, "seconds": 5} if called(c) == "clock-error/incidents" else c for c in p["claims"]]
        p["gone"] = {"programs.selectionCount"}
    elif name == "the controller calls it by another name everywhere":
        t["programs"] = selected((0, RIGHT, 1), (140, "90", 2), (560, RIGHT, 3))
        t["signals"] = worked((145, 155), (340, 360))
        p["gone"] = {"tightenings.program"}
    elif name == "an application written down much later":  # the change took effect at 140; TP-90 came once more at 285, at the panel
        by_change(p)
        t["programs"] = selected((0, RIGHT, 1), (140, WRONG, 2), (170, RIGHT, 3), (285, WRONG, 4), (565, RIGHT, 5))
        t["signals"] = worked((145, 155), (340, 360))
    elif name == "the gateway clock 150 seconds ahead":
        by_change(p)
        t["programs"] = selected((0, RIGHT, 1), (135, WRONG, 2), (170, RIGHT, 3), (285, WRONG, 4), (565, RIGHT, 5))
        t["signals"] = worked((145, 155), (340, 360))
    elif name == "the clock of the programs 150 seconds ahead":  # TP-90 from 135 to 415
        t["programs"], i["noticedAt"] = selected((0, RIGHT, 1), (135, WRONG, 2), (415, RIGHT, 3), ahead=150), at(380)
        t["signals"] = worked((145, 155), (340, 360))
    elif name == "a session id that came back":  # a start in between had TP-90
        t["programs"] = selected((0, RIGHT, 1), until=300) + selected((300, WRONG, 0), since=300, until=600, session="p2") + selected((600, RIGHT, 1), since=600, first=61)
    elif name == "a session id that came back and the start in between left nothing":  # TP-90 from 300 to 600 and, in the last start, from 625 to 635
        t["programs"] = selected((0, RIGHT, 1), until=500) + selected((600, RIGHT, 1), (625, WRONG, 2), (635, RIGHT, 3), since=610, first=61)
        t["signals"], t["tightenings"], i["noticedAt"] = worked((545, 555)), t["tightenings"][1:], at(610)
    elif name == "the time of the finding written for another day":  # it was seen at 150, while A was there
        t["programs"] = selected((0, RIGHT, 1), (140, WRONG, 2), (170, RIGHT, 3), (285, WRONG, 4), (565, RIGHT, 5))
        t["signals"] = worked((145, 155), (340, 360))
    else:
        raise KeyError(name)
    return p


def flaw(name):
    """The plant with a record missing, or with records that cannot all be true."""
    p = small()
    t = p["tables"]
    i = t["incidents"][0]
    if name.startswith("without "):
        p["gone"] = {name.removeprefix("without ")}
    elif name.startswith("by its change, without "):
        by_change(p)
        p["gone"] = {name.removeprefix("by its change, without ")}
    elif name == "by a change that was never applied":
        by_change(p)
        i["changeId"] = "Y"
    elif name == "no program and no time of the finding":
        i["noticedAt"] = None
    elif name == "the wrong program is not said":
        i["program"] = None
    elif name == "no reading of this tool":
        for r in t["programs"]:
            r["tool"] = "T2"
    elif name == "nothing is read after the incident":
        t["programs"] = [r for r in t["programs"] if r["readAt"] < at(560)]
    elif name == "nothing is read after the incident, and the program was there before":
        t["programs"] = [r for r in selected((0, RIGHT, 1), (105, WRONG, 2), (175, RIGHT, 3), (285, WRONG, 4)) if r["readAt"] < at(560)]
    elif name == "the names are warranted piece by piece":
        p["claims"] = [c for c in p["claims"] if c["id"] != "program-names"] + [{"id": "program-names", "from": at(a), "to": at(b)} for a, b in ((0, 384), (396, 1200))]
    elif name == "the selections are counted for a while":
        next(c for c in p["claims"] if c["id"] == "selections-counted").update({"from": at(300), "to": at(500)})
    elif name == "the cells of the count are empty":
        for r in t["programs"]:
            r["selectionCount"] = None
    elif name == "bad readings":
        for r in t["programs"][30:33]:
            r["quality"] = "bad"
    elif name == "the program was there before":
        t["programs"] = selected((0, RIGHT, 1), (105, WRONG, 2), (175, RIGHT, 3), (285, WRONG, 4), (565, RIGHT, 5))
        t["signals"] = worked((145, 155), (340, 360))
    elif name == "another program and no selection":
        t["programs"][35]["program"] = RIGHT
    elif name == "the count goes back":
        t["programs"][35]["selectionCount"] = 1
    elif name == "a reading of another start in between, without its count":
        t["programs"][40].update(session="p2", readNumber=1, selectionCount=None)
    elif name == "one reading twice":
        t["programs"].append({**t["programs"][35], "program": RIGHT})
    elif name == "a later reading with an earlier time":
        t["programs"][35]["readAt"] = at(300)
    elif name == "a result with another program":
        t["tightenings"][0]["program"] = RIGHT
    elif name == "another program at the time of the finding":
        i["noticedAt"] = at(700)
    elif name == "another incident, of a program that is never read":
        t["incidents"].append({**i, "incidentId": "J", "program": "TP-30", "noticedAt": at(150)})
    elif name == "the change brought another program":
        by_change(p)
        t["applications"][0]["program"] = "TP-20"
    else:
        raise KeyError(name)
    return whole(p)


def edge(name):
    """The plant with something that is no flaw, or that the guarantees just do not cover any more."""
    p = small()
    t, claims = p["tables"], {called(c): c for c in p["claims"]}
    i = t["incidents"][0]
    if name == "named by its change":
        by_change(p)
    elif name == "named by its change and seen much later":  # at 800 it was there once more
        by_change(p)
        i["noticedAt"] = at(800)
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3), (790, WRONG, 4), (900, RIGHT, 5))
    elif name == "a change that was applied twice":  # the second time at 696, for C and D
        by_change(p)
        t["applications"].append({**t["applications"][0], "appliedAt": at(696)})
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3), (695, WRONG, 4), (900, RIGHT, 5))
        t["signals"] = worked((340, 360), (745, 755))
    elif name == "the tool keeps the program through a restart and nothing is read then":  # the tools of E38 and E40 let C go
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), until=480) + selected((650, RIGHT, 1), since=650, session="p2")
        t["signals"], t["tightenings"][0]["startedAt"] = worked((340, 360), (545, 555)), at(550)
        t["tightenings"][0]["program"] = None
    elif name == "a restart while it was seen":
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), until=450) + selected((450, WRONG, 0), (565, RIGHT, 1), since=455, session="p2")
    elif name == "the same program selected again":
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (400, WRONG, 3), (565, RIGHT, 4))
    elif name == "two selections between two readings with the program":  # another one may have been there from 375 on
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (375, WRONG, 4), (565, RIGHT, 5))
    elif name == "two selections between two readings of other programs":  # the program may have been there again from 170 to 180
        t["programs"] = selected((0, RIGHT, 1), (175, "TP-20", 3), (285, WRONG, 4), (565, RIGHT, 5))
        i["noticedAt"] = at(190)
        t["tightenings"], t["signals"] = t["tightenings"][1:], worked((170, 180), (340, 360))
    elif name == "the tightening came before the first reading with the program":  # the count shows one change only, and the result tells the program
        t["programs"] = selected((0, RIGHT, 1), (345, WRONG, 2), (565, RIGHT, 3), lost=[(300, 400)])
    elif name == "the same, and two changes":
        t["programs"] = selected((0, RIGHT, 1), (345, WRONG, 3), (565, RIGHT, 4), lost=[(300, 400)])
    elif name == "the same, and a result without a program":
        t["programs"] = selected((0, RIGHT, 1), (345, WRONG, 2), (565, RIGHT, 3), lost=[(300, 400)])
        t["tightenings"][0]["program"] = None
    elif name == "seen as the program changed":  # the time of the finding reaches from one stretch into the next
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (445, RIGHT, 3), (465, WRONG, 4), (565, RIGHT, 5))
    elif name == "another program read twice, far apart":  # the tool ran on C while it had that one
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (475, RIGHT, 3), lost=[(481, 699)])
        t["signals"] = worked((340, 360), (545, 555))
    elif name == "no count, and only other programs are read":
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3), lost=[(290, 560)])
        p["gone"] = {"programs.selectionCount"}
    elif name == "nobody reads the program, the results tell it":
        t["tightenings"] += [{"tool": "T1", "startedAt": at(s), "program": RIGHT} for s in (150, 750)]
        t["signals"] = worked((145, 155), (340, 360), (745, 755))
        p["gone"] = {"programs"}
    elif name == "a result that nobody warrants":  # its program would end the time at 360
        t["tightenings"].append({"tool": "T1", "startedAt": at(460), "program": RIGHT})
        t["signals"] = worked((340, 360), (545, 555))
        p["claims"] = [c for c in p["claims"] if c["id"] != "results-real"]
    elif name == "counted only until 400 and from 600 on":
        claims["selections-counted"].update({"from": at(0), "to": at(400)})
        p["claims"].append({"id": "selections-counted", "from": at(600), "to": at(1200)})
        t["programs"] = selected((0, RIGHT, 1), (625, WRONG, 2), (635, RIGHT, 3), lost=[(390, 600)])
        t["signals"], t["tightenings"], i["noticedAt"] = worked((545, 555)), t["tightenings"][1:], at(610)
    elif name == "an application written down late, and a better guarantee for another time":  # it took effect at 140
        p = breach("an application written down much later")
        next(c for c in p["claims"] if c["id"] == "applied-within")["seconds"] = 150
        p["claims"].append({"id": "applied-within", "seconds": 3, "from": at(700), "to": at(900)})
    elif name == "a change that was applied twice, and its name is missing once":
        p = edge("a change that was applied twice")
        p["tables"]["applications"][1]["changeId"] = None
        return p
    elif name == "another incident that nobody warrants to be final":  # it says that the tool had TP-90 at 150
        t["incidents"].append({**i, "incidentId": "J", "noticedAt": at(150)})
        claims["incident-final"]["from"] = at(250)
    elif name == "an incident that is final for a part of the time it may have been seen at":  # a draft: what was seen at 250 was TP-10
        i["noticedAt"], claims["incident-final"]["from"] = at(275), at(270)
        t["programs"] = selected((0, "TP-20", 0), (110, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3))
        t["tightenings"].append({"tool": "T1", "startedAt": at(150), "program": RIGHT})
        t["signals"] = worked((145, 155), (340, 360))
    elif name == "the same of a change that was applied twice":
        p = edge("a change that was applied twice")
        next(c for c in p["claims"] if c["id"] == "incident-final")["from"] = at(500)
        return p
    elif name in ("another name where nobody warrants the names", "another name at the time of the finding, where nobody warrants the names"):  # the first 90 is TP-90
        t["programs"] = selected((0, RIGHT, 1), (140, "90", 2), (170, RIGHT, 3), (285, WRONG, 4), (565, RIGHT, 5))
        t["signals"] = worked((145, 155), (340, 360))
        i["noticedAt"] = at(300 if name.endswith("names") and "finding" not in name else 155)
        claims["program-names"].update({"from": at(250), "to": at(800)})
        claims["clock-error/incidents"]["seconds"] = 180 if "finding" not in name else 10
    elif name == "the time of the finding where nobody warrants the names":  # what the incident calls TP-90 may be TP-10
        i["noticedAt"] = at(700)
        claims["program-names"].update({"from": at(0), "to": at(650)})
        p["claims"].append({"id": "program-names", "from": at(750), "to": at(1200)})
    elif name == "a result with another name where nobody warrants the names":  # the 90 at 390 is TP-90, and the tool ran on C after it
        i["noticedAt"], p["gone"] = at(350), {"programs.selectionCount"}
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3), lost=[(385, 395)])
        t["tightenings"].append({"tool": "T1", "startedAt": at(390), "program": "90"})
        t["signals"] = worked((340, 360), (385, 395), (545, 555))
        claims["program-names"].update({"from": at(0), "to": at(384)})
        p["claims"].append({"id": "program-names", "from": at(398), "to": at(1200)})
    elif name == "a session id and its numbers that come back where nobody warrants them":
        p["claims"] = [c for c in p["claims"] if c["id"] != "selections-counted"]
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), until=480) + selected((480, WRONG, 0), (565, RIGHT, 1), since=480)
    elif name == "a reading without its count":
        t["programs"][40]["selectionCount"] = None
    elif name == "a clock good to five seconds":
        claims["clock-error/programs"]["seconds"] = 5
        claims["clock-error/tightenings"]["seconds"] = 5
    elif name == "a tightening as the program goes":
        t["tightenings"][0]["startedAt"] = at(395)
        t["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (396, RIGHT, 3))
        t["tightenings"][0]["program"] = None
        t["signals"], i["noticedAt"] = worked((392, 398)), at(340)
    else:
        raise KeyError(name)
    return whole(p)


def made_up(first, last):
    """Plants made up at random: (answers, what went wrong)"""
    counts, wrong = collections.Counter(), []
    for seed in range(first, last):
        records, touched, hit, known = anyprogram.world(random.Random(seed))
        answers, items = judged(whole(records))
        answers = of_incident(answers)
        for u in known - {None}:
            answer = answers.get(u, answers["*"])
            counts[answer] += 1
            if answer == "not-affected" and u in touched or answer == "affected" and u not in hit:
                wrong.append((seed, u, answer))
        wrong += [(seed, i["detail"]) for i in items if i["state"] == "contradictory"]  # nothing in them contradicts
    return counts, wrong


def side_by_side(first, last):
    """A failed check of the same tool is answered as if the incident of a wrong program were not there, and the other way round."""
    wrong, held = [], 0
    for seed in range(first, last):
        records = whole(anyprogram.world(random.Random(seed))[0])
        rng, t = random.Random(seed), records["tables"]
        if seed % 2 and t["programs"]:  # something is wrong with the programs
            for r in rng.sample(t["programs"], min(5, len(t["programs"]))):
                r["selectionCount"] = 0
        since = rng.choice(t["visits"])["scannedAt"] or 0
        check = {**dict.fromkeys(t["incidents"][0]), "incidentId": "J", "kind": "tool-check", "tool": "T1", "suspectFrom": since, "suspectTo": since + rng.choice((20000, 200000)), "revision": 1, "row": 3}

        def told(*of):
            return {(i, u): (a, why) for i, u, a, why in e45.warranted.Inquiry({**records, "tables": {**t, "incidents": list(of)}}).judge()}
        t["incidents"][0].update(suspectFrom=since + 100000, suspectTo=since)  # cells that say nothing of a wrong program
        both, one, other = told(t["incidents"][0], check), told(t["incidents"][0]), told(check)
        held += any("contradict" in why for _, why in one.values()) and not any("contradict" in why for _, why in other.values())
        wrong += [(seed, k) for k, v in both.items() if v != {**one, **other}[k]]
    return collections.Counter(held=held), wrong


def weaker(name, make):
    """No answer gets bolder as guarantees go one by one, or a row or one of its cells does."""
    records, rng, bolder = make(), random.Random(name), []

    def compare(before, after, what):
        bolder.extend((name, what, u, before.get(u, before["*"]), a) for u, a in after.items() if a not in (before.get(u, before["*"]), "unknown"))
    full = of_incident(judged(records)[0])
    for _ in range(WANT["ordersOfGuarantees"]):
        claims, before = rng.sample(records["claims"], len(records["claims"])), full
        while claims:
            gone = claims.pop()
            after = of_incident(judged({**records, "claims": claims})[0])
            compare(before, after, called(gone))
            before = after
    for table, cells in (("programs", ("program", "session", "readNumber", "selectionCount", "readAt")), ("tightenings", ("program", "startedAt"))):
        rows = records["tables"].get(table, [])
        for n in range(len(rows)):
            less = [rows[:n] + rows[n + 1:], rows[:n] + [{**rows[n], rng.choice(cells): None}] + rows[n + 1:]]
            for of in less if table != "programs" or name in ("the small plant", "by its change") or n % 3 == rng.randrange(3) else ():
                compare(full, of_incident(judged({**records, "tables": {**records["tables"], table: of}})[0]), (table, n))
    rows = records["tables"].get("applications", [])
    for n, cell in itertools.product(range(len(rows)), ("changeId", "appliedAt", "program")):
        of = rows[:n] + [{**rows[n], cell: None}] + rows[n + 1:]
        compare(full, of_incident(judged({**records, "tables": {**records["tables"], "applications": of}})[0]), (cell, n))
    return bolder


def histories(first, last):
    out = [(seed, *everyhistory.wrong(random.Random(seed))) for seed in range(first, last)]
    return collections.Counter(confirmed=sum(sure for _, _, sure in out), asked=len(out)), [(seed, *w) for seed, w, _ in out if w]


def small_plant(found):
    want = WANT["whole"]
    out = {}
    for name, make in (("by the time of the finding", small), ("by its change", lambda: by_change(small()))):
        records = whole(make())
        answers, items = judged(records)
        out[name] = of_incident(answers) == want and items == []
        names = sorted({called(c) for c in records["claims"]})
        for lost in names:
            got, said = judged({**records, "claims": [c for c in records["claims"] if called(c) != lost]})
            changed = {u: a for u, a in of_incident(got).items() if a != want[u]}
            expected = WANT["withoutClaim"][name].get(lost, {})
            expected = {u: "unknown" for u in want if want[u] != "unknown"} if expected == "all" else expected
            out[f"{name}, without {lost}"] = changed == expected and (lost in {i["item"] for i in said if i["state"] == "missing"}) == (lost not in WANT["notAskedFor"][name])
    found["the-small-plant"] = out
    honest, trusted = {}, {}
    for name, w in WANT["brokenGuarantees"].items():
        p = breach(name)
        less = {**copy.deepcopy(p), "claims": [c for c in p["claims"] if called(c) not in w["withdraw"]]}
        answer = of_incident(judged(whole(less))[0])[w["car"]]
        honest[name] = answer in (w["truth"], "unknown")
        answers, items = judged(whole(p))
        answer, seen = of_incident(answers)[w["car"]], {i["detail"] for i in items if i["detail"]}
        # what the records cannot show is let through; the scenario says so and the report counts it
        trusted[name] = not any(i["state"] == "contradictory" for i in items) and answer not in (w["truth"], "unknown") if w["ifWarranted"] == "not seen" else w["ifWarranted"] in seen and answer == "unknown"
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
    why = {u: reason for _, u, _, reason in e45.warranted.Inquiry(flaw("nothing is read after the incident")).judge()}
    found["the-reason-says-that-no-end-is-seen"] = all("nothing shows when" in reason for reason in why.values())
    inquiry = e45.warranted.Inquiry(flaw("the program was there before"))
    why = {u: reason for _, u, _, reason in inquiry.judge()}
    found["a-car-let-go-that-was-there-at-another-time-is-told-apart"] = "at another time" in why["A"] and "at another time" not in why["D"]
    p = small()  # it came back at 680 and nobody reads when it went again: the tool ran on D at 750
    p["tables"]["programs"] = selected((0, RIGHT, 1), (285, WRONG, 2), (565, RIGHT, 3), (680, WRONG, 4), (780, RIGHT, 5), lost=[(691, 779)])
    p["tables"]["signals"] = worked((340, 360), (745, 755))
    next(c for c in p["claims"] if c["id"] == "tool-stays")["to"] = at(600)
    elsewhere = {u: reason for _, u, _, reason in e45.warranted.Inquiry(whole(p)).judge()}
    found["and-one-that-the-tool-may-have-gone-to"] = "at another time" in elsewhere["X"] and "at another time" in elsewhere["A"]
    next(c for c in p["claims"] if c["id"] == "tool-stays").pop("to")
    found["and-one-that-may-have-been-there"] = "at another time" in {u: reason for _, u, _, reason in e45.warranted.Inquiry(whole(p)).judge()}["D"]


def small_by_change():
    return whole(by_change(small()))


LESS = [("the small plant", functools.partial(edge, "the same program selected again")), ("by its change", small_by_change), *((name, functools.partial(edge, name)) for name in WANT["edges"])]


def example(work):
    """examples/past-program/ gives what the README says."""
    folder = ROOT / "examples/past-program"
    for args in (("export", folder / "files", "--profile", folder / "profile", "--out", work / "out", "--keep", work / "keep"), ("answer", work / "out", "--out", work / "answers")):
        code, said = tool(*args)
        if code:
            print(said)
            return False
    names = {r["name"]: r["original"] for r in read(work / "keep/names.csv")} | {"*": "*"}
    got = {names[r["unit"]]: r["answer"] for r in read(work / "answers/answers.csv")}
    lacks = [f"{i['state']} {i['item']}" for i in json.loads((work / "answers/checklist.json").read_text(encoding="utf-8"))]
    return got == WANT["example"]["answers"] and lacks == WANT["example"]["checklist"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=pathlib.Path)
    parser.add_argument("report", type=pathlib.Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    found, counts = {}, collections.Counter()
    with concurrent.futures.ProcessPoolExecutor(args.jobs) as pool:
        shown = pool.submit(example, args.work / "example")
        plants = [pool.submit(made_up, n, n + 500) for n in range(0, WANT["plantsMadeUp"], 500)]
        beside = [pool.submit(side_by_side, n, n + 100) for n in range(0, WANT["plantsWithTwoIncidents"], 100)]
        less = [pool.submit(weaker, name, make) for name, make in LESS]
        every = [pool.submit(histories, n, n + 1000) for n in range(0, WANT["histories"], 1000)]
        made = [(seed, subprocess.Popen([sys.executable, "plant.py", "--seed", seed, "--incidents", str(WANT["incidentsPerSeed"]), "--out", str((args.work / seed).resolve())],
                                        cwd=ROOT / "blind2/plant", stdout=subprocess.DEVNULL)) for seed in WANT["seeds"]]
        small_plant(found)
        jobs = []
        for seed, process in made:
            if process.wait():
                raise SystemExit("the test plant failed")
            with open(args.work / seed / "sealed/history.jsonl", encoding="utf-8") as f:
                known = {h["shift"]: h for h in map(json.loads, f)}
            for n, folder in enumerate(sorted((args.work / seed / "public/base").iterdir())):
                jobs.append(pool.submit(shift, folder, known[folder.name], ("ko", "de")[n % 2], args.work / "as-others" / seed / folder.name))
        each, plants, every, beside, less = ([j.result() for j in of] for of in (jobs, plants, every, beside, less))
        found["the-example-of-the-readme"] = shown.result()
    made, all_ = (sum((c for c, _ in of), collections.Counter()) for of in (plants, every))
    found["plants-made-up-at-random"] = not any(w for _, w in plants) and all(made[a] > 0 for a in ("affected", "not-affected", "unknown"))
    found["every-history-that-fits"] = not any(w for _, w in every) and all_["confirmed"] > 0
    found["two-incidents-of-one-tool-do-not-touch-each-other"] = not any(w for _, w in beside) and sum(c["held"] for c, _ in beside) > 0
    found["no-answer-gets-bolder-with-less"] = not any(less)
    for w in [w for _, wrong in (*plants, *every, *beside) for w in wrong][:20] + [w for of in less for w in of][:20]:
        print(w)
    for name in each[0][0]:
        found[name] = all(of[name] for of, _ in each)
    for _, c in each:
        counts += c
    innocent = sum(counts[f"not-affected, said {a}"] for a in ("affected", "unknown", "not-affected"))
    found["every-car-has-an-answer"] = not any("no answer" in k for k in counts) and counts["asked"] > 0
    found["no-affected-car-let-go"] = counts["affected, said not-affected"] == 0 and counts["not asked about and let go"] == 0
    found["no-car-accused"] = counts["not-affected, said affected"] == 0
    found["some-cars-are-confirmed"] = counts["affected, said affected"] > 0
    found["half-of-the-untouched-cars-let-go"] = counts["not-affected, said not-affected"] * 2 >= innocent > 0
    found["the-same-program-at-another-time-is-told"] = counts["and nothing said of that"] == 0
    passed = all(all(v.values()) if isinstance(v, dict) else v for v in found.values())
    unseen = sorted(n for n, w in WANT["brokenGuarantees"].items() if w["ifWarranted"] == "not seen")
    report = {"passed": passed, "checks": found, "cars": dict(sorted(counts.items())), "carsOfPlantsMadeUp": dict(made), "histories": dict(all_), "wrongIfWronglyWarranted": unseen}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    for name, v in found.items():
        bad = [k for k, x in v.items() if not x] if isinstance(v, dict) else []
        print(f"{'ok  ' if (all(v.values()) if isinstance(v, dict) else v) else 'FAIL'} {name}{f' ({len(v)})' if isinstance(v, dict) else ''}{': ' + '; '.join(bad) if bad else ''}")
    print(json.dumps(report["cars"], indent=1), dict(made), dict(all_))
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
