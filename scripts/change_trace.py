"""Follows one change through a recording: why it was made, who decided, what reached the machine, and which cars it worked on.

    python scripts/change_trace.py <recording> --change <id> [--out trace.json]

Reads files only, and asks nobody. Needs the `cryptography` package. Exit 0 if every step was found, 1 if one is missing or
contradicts another, 2 if the files cannot be read. `missing` names each step that is, and why.

A decided change leads through the product definition revised for it to the orders, the work permits, the signed commands, the
ledger of Heimdall and the change that was observed at the tool. A change that was found at the machine leads from the values
that were noted straight to the observed change, and is never said to be approved. An observed change is taken only for the
same tag, values and interval; one that is merely near in time is not.

What the cars got is not judged again: Forseti says which visit a tightening belongs to and whether the tool ran, and each
verdict on an incident is Forseti's. Per visit the answer here is about the state of the tool alone:
  worked        a tightening of this visit ran the program of this change while it was in force
  other-state   the visit has tightenings of this tool, and all of them ran under another state
  no-work       the tool did not run, and nothing is missing from what was read of it
  candidate     the tool ran while the change was in force, and no tightening says with which program
  insufficient  readings, results or the end of the change are missing
"""

import argparse
import base64
import datetime
import hashlib
import json
import pathlib
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import load_der_public_key

PROCESS = ".SelectedJoiningProcessId"  # OPC 40450-1: the tag that says which program the tool runs next
ARRIVING, DEPARTING = "urn:epcglobal:cbv:bizstep:arriving", "urn:epcglobal:cbv:bizstep:departing"
RESULTS = "-joining"  # the device that sends the results of a tool is called like the tool, with this after it
KEY = ("tag", "from", "to", "after", "until")


def instant(text):
    whole, _, rest = text.rstrip("Z").partition(".")
    return datetime.datetime.fromisoformat(f"{whole}.{rest[:6]:0<6}+00:00").timestamp() * 1000


class Recording:
    def __init__(self, folder):
        self.folder = folder

    def rows(self, name):
        """Each line with where it stands and its digest, so that an answer can be checked by hand."""
        path = self.folder / name
        if not path.is_file():
            return []
        return [(json.loads(raw), {"file": name, "line": n, "sha256": hashlib.sha256(raw).hexdigest()})
                for n, raw in enumerate(path.read_bytes().splitlines(), 1) if raw.strip()]

    def sindri(self, name):
        return [(e["data"], at | {"event": e["id"]}) for e, at in self.rows(f"sindri/{name}.jsonl")]

    def journal(self, name):
        """The last row of every key in one of Forseti's journals, and all of them in order."""
        files = sorted((self.folder / "judged/journals" / name).glob("*.jsonl"))
        rows = [(x["key"], x["value"]["body"], at) for p in files for x, at in self.rows(p.relative_to(self.folder).as_posix())
                if x["key"] is not None and "body" in x["value"]]
        return {json.dumps(k, sort_keys=True): (k, b, at) for k, b, at in rows}, rows


class Trace:
    def __init__(self, recording, change):
        self.r, self.change, self.missing = recording, change, []
        records = [(d, at) for d, at in recording.sindri("changes") if d["changeId"] == change]
        self.records = {name: [(d, at) for d, at in records if d["event"] == name] for name in ("opened", "option-proposed", "decided", "reported", "incident-linked")}
        self.answer = {"change": change}
        history = recording.rows("history/history.jsonl")
        self.observed = [(e["data"], at | {"event": e["id"]}) for e, at in history if e["type"] == "bifrost.tag-history.change"]
        self.readings = [e["data"] for e, _ in history if e["type"] == "bifrost.tag-history.reading"]

    def lacks(self, step, why):
        self.missing.append({"step": step, "why": why})

    def run(self):
        self.inputs()
        if self.records["opened"]:
            self.tool = self.records["opened"][0][0]["equipment"]
            found = self.planned()
        elif self.records["reported"]:
            self.tool = self.records["reported"][0][0]["equipment"]
            found = self.reported()
        else:
            self.lacks("change", f"no record of {self.change}")
            return self.answer | {"missing": self.missing}
        self.cars(found)
        worked = {c["unitId"] for c in self.answer["cars"] if c["state"] == "worked"}
        if "orders" in self.answer:  # asked for the new program and, as far as this recording goes, not worked on with it
            self.answer["orderedWithoutIt"] = sorted(set(self.answer["orders"].values()) - worked)
        self.verdicts()
        return self.answer | {"missing": self.missing}

    def inputs(self):
        """The history names the ledger and the readings it was made from; another file is not what was judged."""
        if not self.r.rows("history/manifest.json"):
            return self.lacks("history", "no manifest")
        named = self.r.rows("history/manifest.json")[0][0]
        sums = {hashlib.sha256(p.read_bytes()).hexdigest() for d in ("ledger", "samples") for p in (self.r.folder / d).rglob("*.jsonl")}
        history = self.r.folder / "history/history.jsonl"
        if not history.is_file() or hashlib.sha256(history.read_bytes()).hexdigest() != named["historySha256"]:
            self.lacks("history", "the history is not the one the manifest names")
        for kind in ("ledger", "samples"):
            if not {f["sha256"] for f in named[kind]} <= sums:
                self.lacks("history", f"the {kind} it was made from is not here")
        self.answer["ledgerEnds"] = [e["end"] for e in named["ledgerEnds"]]

    # -- a change that was decided -------------------------------------------------------------------

    def planned(self):
        opened, where = self.records["opened"][0]
        self.answer |= {"origin": "planned", "question": opened["question"], "equipment": self.tool, "openedBy": opened["openedBy"], "at": where,
                        "options": [{k: d[k] for k in ("option", "proposedBy", "summary", "why", "expected", "target")} | {"at": at}
                                    for d, at in self.records["option-proposed"]]}
        if not self.records["decided"]:
            self.lacks("decision", "nothing was decided")
            return []
        decided, where = self.records["decided"][0]
        self.answer["decision"] = {k: decided[k] for k in ("adopted", "decidedBy", "why", "notAdopted", "noOtherOption", "check")} | {"at": where}
        chosen = [o for o in self.answer["options"] if o["option"] == decided["adopted"]]
        if {o["option"] for o in self.answer["options"]} != {*decided["notAdopted"], *([decided["adopted"]] if decided["adopted"] else [])}:
            self.lacks("options", "the decision speaks of other options than those recorded")
        if not chosen or not chosen[0]["target"]:
            self.answer["applied"] = "nothing at the machine was to be changed"
            return []
        self.target = chosen[0]["target"]
        products = [(d, at) for d, at in self.r.sindri("products") if d.get("changeId") == self.change]
        if not products:
            self.lacks("definition", "no product definition was revised for it")
            return []
        product, where = products[0]
        self.answer["definition"] = {"model": product["model"], "revision": product["revision"], "at": where}
        orders = {d["orderId"]: d["unitId"] for d, _ in self.r.sindri("orders") if (d.get("model"), d.get("productRevision")) == (product["model"], product["revision"])}
        self.answer["orders"] = dict(sorted(orders.items()))
        if not orders:
            self.lacks("orders", "no order was made for that revision")
        permits = [(d, at) for d, at in self.r.sindri("permits") if d["orderId"] in orders and d["equipment"] == self.tool]
        if not permits:
            self.lacks("permits", "no work permit was issued for those orders at the tool")
        self.answer["commands"], found = [], []
        for permit, where in permits:
            found += self.command(permit, where, decided)
        return found

    def command(self, permit, where, decided):
        """The one command that was co-signed for a permit, what Heimdall did with it, and what was observed of it."""
        label = f"{permit['unitId']} at {permit['equipment']}"
        signed = [d["payloadSha256"] for d, _ in self.r.sindri("attestations") if (d["arrivalEventId"], d["equipment"]) == (permit["arrivalEventId"], permit["equipment"])]
        if not signed:
            self.lacks("co-signature", f"the permit for {label} was never used")
            return []
        for path in sorted((self.r.folder / "commands").glob("*.json")):
            envelope = json.loads(path.read_text(encoding="utf-8"))
            body = base64.b64decode(envelope["payload"])
            if hashlib.sha256(body).hexdigest() == signed[0]:
                break
        else:
            self.lacks("command", f"the command co-signed for {label} is not here")
            return []
        predicate = json.loads(body)["predicate"]
        cmd, names = predicate["cmdId"], [predicate["proposedBy"], predicate["approvedBy"]]
        if not all(self.signed(name, envelope, body) for name in names):
            self.lacks("command", f"{cmd} is not signed by {' and '.join(names)}")
        ledger = [(x["event"], at) for p in sorted((self.r.folder / "ledger").rglob("*.jsonl")) for x, at in self.r.rows(p.relative_to(self.r.folder).as_posix())
                  if x["event"]["cmdId"] == cmd]
        outcomes = [e["outcome"] for e, _ in ledger]
        self.answer["commands"].append({"cmdId": cmd, "unitId": permit["unitId"], "permit": where, "signedBy": names, "file": f"commands/{path.name}",
                                        "ledger": [{"outcome": e["outcome"], "time": e["at"], "at": at} for e, at in ledger]})
        if outcomes != ["reserved", "applied"]:
            self.lacks("ledger", f"{cmd} is {' then '.join(outcomes) or 'not in the ledger'}, not reserved then applied")
            return []
        if decided["at"] >= instant(ledger[0][0]["at"]):
            self.lacks("decision", f"it was decided after {cmd} was sent")
        seen = [(c, at) for c, at in self.observed if c.get("cmdId") == cmd and c["verdict"] == "explained"]
        if not any(c["tag"].endswith(PROCESS) and c["to"] == self.target["joiningProcessId"] for c, _ in seen):
            self.lacks("observation", f"{cmd} was applied, and no reading shows {self.target['joiningProcessId']} at the tool")
        return seen

    def signed(self, name, envelope, body):
        message = f"DSSEv1 {len(envelope['payloadType'])} {envelope['payloadType']} {len(body)} ".encode() + body
        for key, _ in self.r.rows("sindri/trusted-keys.jsonl"):
            for s in envelope["signatures"] if key["principal"] == name else ():
                try:
                    load_der_public_key(base64.b64decode(key["publicKey"])).verify(base64.b64decode(s["sig"]), message)
                    return True
                except InvalidSignature:
                    pass
        return False

    # -- a change that was found ---------------------------------------------------------------------

    def reported(self):
        noted, where = self.records["reported"][0]
        self.answer |= {"origin": "found at the machine", "approved": False, "equipment": self.tool, "why": noted["why"], "reportedBy": noted["reportedBy"], "at": where}
        found = []
        for o in noted["observed"]:
            same = [(c, at) for c, at in self.observed if all(c[k] == o[k] for k in KEY)]
            if not same:
                self.lacks("observation", f"the history has no change of {o['tag'].rpartition('.')[2]} from {o['from']} to {o['to']} in that interval")
            elif same[0][0]["verdict"] == "explained":
                self.lacks("observation", f"that change is explained by command {same[0][0]['cmdId']}: it was not found at the machine")
            elif same[0][0]["verdict"] != "not-in-ledger":
                self.lacks("observation", f"the history cannot say who made it: {same[0][0].get('reason')}")
            else:
                found += same
        return found

    # -- the cars ------------------------------------------------------------------------------------

    def cars(self, found):
        self.answer["observed"] = [{k: c[k] for k in (*KEY, "verdict")} | {"at": at} for c, at in found]
        spans = [self.span(c) for c, _ in found if c["tag"].endswith(PROCESS)]
        self.answer["inForce"] = [{k: s[k] for k in ("program", "from", "until", "ended")} for s in spans]
        self.answer["cars"] = []
        if not spans:
            return
        ours, theirs = [d for d, _ in self.r.sindri("occupancy")], [d for p in sorted((self.r.folder / "capture/mfg.occupancy").glob("*.jsonl"))
                                                                     for d in (x["value"] for x, _ in self.r.rows(p.relative_to(self.r.folder).as_posix()))]
        same = lambda a, b: all(a[k] == b[k] for k in ("unitId", "readPoint", "eventTime", "bizStep"))
        work = {k["arrivalEventId"]: b for k, b, _ in self.r.journal("forseti.work-records")[0].values()}
        results, gaps = self.results()
        for arrival in ours:
            if arrival["bizStep"] != ARRIVING or arrival["readPoint"] != self.tool.rpartition(":")[0]:
                continue
            left = next((d["eventTime"] for d in ours if d["bizStep"] == DEPARTING and d["arrivalEventId"] == arrival["eventId"]), None)
            if not any(arrival["eventTime"] < s["latest"] and (left is None or left > s["earliest"]) for s in spans):
                continue
            car = {"unitId": arrival["unitId"], "visit": arrival["eventId"]}
            twins = [t for t in theirs if same(arrival, t)]
            if len(twins) != 1:
                self.lacks("visit", f"{arrival['unitId']}: {len(twins)} visits of Forseti's match the one of Sindri")
                self.answer["cars"].append(car | {"state": "insufficient", "tightenings": 0})
                continue
            of = [r for r in results if r["visit"] == twins[0]["eventId"]]
            under = [r for r in of if self.under(r, spans)]
            self.answer["cars"].append(car | {"state": self.state(of, under, work.get(twins[0]["eventId"]), spans, gaps), "tightenings": len(under)})
        self.answer["cars"].sort(key=lambda c: c["visit"])

    def span(self, change):
        """When the tool surely had the new value, and the readings between which it came and went."""
        later = min((c for c, _ in self.observed if c["tag"] == change["tag"] and instant(c["after"]) >= instant(change["until"])), key=lambda c: instant(c["after"]), default=None)
        last = max((r["last"] for r in self.readings if r["tag"] == change["tag"]), key=instant, default=change["until"])
        until = later["after"] if later else last
        return {"program": change["to"], "before": change["from"], "from": change["until"], "until": until, "ended": later is not None,
                "earliest": instant(change["after"]), "surely": (instant(change["until"]), instant(until)), "latest": instant(later["until"] if later else last)}

    def results(self):
        """The results of this tool alone: each tool counts its own, and another one's say nothing of it."""
        found, gaps, numbers = [], False, []
        for key, body, at in self.r.journal("forseti.joining-results")[0].values():
            if key["device"] != self.tool + RESULTS:
                continue
            if key["kind"] == "coverage":
                gaps = gaps or bool(body["sequenceGaps"]) or any(s[k] for s in body["streams"] for k in ("missing", "conflicts", "notUnderstood", "late"))
            elif key["kind"] == "result":
                for c in body["contents"]:
                    if c["used"]:
                        values = {m["name"]: m["value"] for m in c["members"]}
                        numbers.append(int(values["SequenceNumber"]))
                        found.append({"visit": (body["attributedTo"] or {}).get("arrivalEventId"), "time": c["eventTimes"][0], "program": values["ProgramId"], "at": at})
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            gaps = True
        if gaps or not numbers:
            self.lacks("results", "tightening results are missing")
        return found, gaps or not numbers

    def under(self, result, spans):
        """A tightening counts for the change if it ran its program while that was, or may have been, in force."""
        for s in spans:
            start, end = s["surely"]
            if start <= result["time"] <= end and result["program"] != s["program"]:
                self.lacks("results", f"a tightening ran {result['program']} while the history has {s['program']}")
            if s["earliest"] < result["time"] < s["latest"] and result["program"] == s["program"]:
                return True
        return False

    def state(self, of, under, work, spans, gaps):
        if under:
            return "worked"
        tool = next((e for e in (work or {}).get("equipmentEvidence", []) if e["equipmentPath"] == self.tool), None)
        if gaps or tool is None or tool["coverage"]["status"] != "complete":
            return "insufficient"
        if any(a < s["latest"] and b > s["earliest"] for a, b in tool["activityIntervals"] for s in spans):
            return "other-state" if of else "candidate"
        return "other-state" if of else "no-work"

    # -- what was judged of them ----------------------------------------------------------------------

    def verdicts(self):
        self.answer["incidents"] = []
        rows = self.r.journal("forseti.affected")[1]
        for link, where in self.records["incident-linked"]:
            of = [(k, b) for k, b, _ in rows if (k["source"], k["incidentId"]) == (link["source"], link["incidentId"])]
            if not of:
                self.lacks("verdict", f"nothing was judged of incident {link['incidentId']}")
            told = {}
            for k, b in of:
                said = [b["incident"]["revision"], b["status"], b["reason"]]
                if told.setdefault(k["unitId"], [None])[-1] != said:
                    told[k["unitId"]].append(said)
            self.answer["incidents"].append({"source": link["source"], "incidentId": link["incidentId"], "why": link["why"], "at": where,
                                             "cars": {u: [f"revision {n}: {status}, {why}" for n, status, why in said[1:]] for u, said in sorted(told.items())}})


def trace(folder, change):
    return Trace(Recording(pathlib.Path(folder)), change).run()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("recording", type=pathlib.Path)
    p.add_argument("--change", required=True)
    p.add_argument("--out", type=pathlib.Path)
    a = p.parse_args()
    if not a.recording.is_dir():
        print(f"no folder {a.recording}", file=sys.stderr)
        return 2
    try:
        found = trace(a.recording, a.change)
    except (ValueError, KeyError, TypeError, OSError) as e:
        print(f"cannot read the recording: {e!r}", file=sys.stderr)
        return 2
    text = json.dumps(found, indent=2, ensure_ascii=False) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 1 if found["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
