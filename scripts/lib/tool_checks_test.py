"""scripts/tool_checks.py on small records: the cases it shares with Sindri, and what only this tool looks at.

    python scripts/lib/tool_checks_test.py

scenarios/counter-cases.json is the file Sindri tests itself with. scripts/run-e41.sh compares the two copies.
"""

import contextlib
import copy
import hashlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import tool_checks  # noqa: E402

CASES = {c["name"]: c for c in json.loads((ROOT / "scenarios/counter-cases.json").read_bytes())["cases"]}
TOOL, NODE, PLACE = "site:line2:station1:nutrunner", "Line2/Station1/Nutrunner1", "site:line2:station1"
T0 = tool_checks.unix("2026-11-09T00:00:00Z")
WHY = {1: "the count was not read", 2: "a break of the count is reported", 3: "more than one component counted", 4: "the counts are out of order"}


def at(seconds):
    return tool_checks.datetime.datetime.fromtimestamp(T0 / 1000 + seconds, tool_checks.datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def line(s, **names):
    """What ToolCounter prints for this step."""
    def value(v, good=True, source=None, status="0x00000000"):
        return {"value": v, "good": good, "status": status if good or status != "0x00000000" else "0x80000000", "sourceTime": source, "serverTime": None}

    gone = value(None, False, status=tool_checks.NO_SUCH_NODE)
    texts = {"productInstanceUri": s["uri"], "serialNumber": s["serial"], "manufacturer": {"text": "ACME", "locale": "en"}, "model": None} | names
    nodes = {k: gone if v is None else value(v) for k, v in texts.items()}
    for name, why in s.get("unread", {}).items():
        nodes[name] = value(None, False) if why == "bad-quality" else value("S\u30001")
    node = NODE[:-1] + str(s.get("equipment", 1))
    values = {
        node + tool_checks.CYCLES: value(s["count"], s["count"] is not None and s.get("quality", "good") == "good", s["count"] is not None and at(s["read"]) or None), node + ".Running": value(False, source=at(0)),
        **{f"{node}/Identification.{tool_checks.NAMES[k]}": v for k, v in nodes.items()},
        tool_checks.NOW: gone if s["observed"] is None else value(at(s["observed"])), tool_checks.STARTED: value(at(1))}
    if not s.get("reading", True):  # as it was before the component was read: the count and the signal, without a status
        values = {k: {n: x for n, x in v.items() if n != "status"} for k, v in values.items() if k.startswith(node) and "/Identification." not in k}
    return json.dumps({"endpoint": "opc.tcp://localhost", "values": values}).encode()


class Records:
    """A folder as Sindri and the recording of E41 leave it, from the steps of a case. signal: (second, Running) as Muninn sent it."""

    def __init__(self, folder, steps, signal=(), results=()):
        self.folder, self.checks, self.breaks, self.lines = folder, [], [], []
        for s in steps:
            getattr(self, "_" + s["op"].replace("-", "_"))(s)
        valid = [e for e in self.checks if "errorDeclaration" not in e]
        failed = [e for e in valid if e["sindri:startTime"] == at(500) and e["disposition"] != "conformant"][-1]
        self.incidents = [{"source": "q", "incidentId": "i", "revision": 1, "status": "open", "equipmentRef": TOOL + "1"}]
        self.links = [{"source": "q", "incidentId": "i", "revision": 1, "failedCheck": failed["eventID"], "passedCheck": [e for e in valid if e["sindri:startTime"] == at(100) and e["disposition"] == "conformant"][0]["eventID"]}]
        self.messages = [{"device": TOOL + "1", "members": [{"metric": "Running", "quality": 192, "sourceTs": T0 + round(t * 1000), "value": v}]} for t, v in signal]
        self.messages += [{"device": TOOL + "1-joining", "recordKind": "joining-result", "members": [{"metric": "ResultId", "value": f"r{t}", "sourceTs": T0 + t * 1000}]} for t in results]

    def _check(self, s):
        raw = s.get("raw") or line(s)
        counter, reading = tool_checks.taken(raw)
        self.lines.append(raw)
        self.checks.append({"eventID": f"urn:e:{len(self.checks) + 1:08d}", "eventTime": at(s["end"]), "recordTime": at(s["recorded"]), "epcList": ["urn:sindri:asset:" + s.get("asset", "NR-0117")],
                            "disposition": "conformant" if s["passed"] else "non_conformant", "readPoint": {"id": "urn:sindri:loc:" + PLACE}, "sindri:startTime": at(s["start"]),
                            "sindri:check": {"equipment": f"{TOOL}{s.get('equipment', 1)}"}, **({"sindri:counter": counter} if counter else {}), **({"sindri:reading": reading} if s.get("reading", True) else {})})

    def _withdraw_check(self, s):
        self.checks.append({**self.checks[s["check"] - 1], "errorDeclaration": {}})

    def _break(self, s):
        self.breaks.append({"breakId": f"b{len(self.breaks) + 1}", "status": "reported", "equipment": f"{TOOL}{s.get('equipment', 1)}", "asset": "urn:sindri:asset:" + s.get("asset", "NR-0117"),
                            "happenedFrom": at(s["from"]), "happenedTo": at(s["to"])})

    def _withdraw_break(self, s):
        self.breaks.append({"breakId": f"b{s['break']}", "status": "withdrawn"})

    def write(self):
        (self.folder / "samples").mkdir(exist_ok=True)
        for name, data in (("genealogy", self.checks), ("incidents", self.incidents), ("incident-checks", self.links), ("counter-breaks", self.breaks), ("occupancy", [])):
            (self.folder / f"{name}.jsonl").write_text("".join(json.dumps({"data": d}) + "\n" for d in data), encoding="utf-8")
        (self.folder / "samples/tools.json").write_text(json.dumps({TOOL + "1": NODE, TOOL + "2": NODE[:-1] + "2"}), encoding="utf-8")
        (self.folder / "samples/counter.jsonl").write_bytes(b"".join(x + b"\n" for x in self.lines))
        (self.folder / "samples/ot.messages.jsonl").write_text("".join(json.dumps(m) + "\n" for m in self.messages), encoding="utf-8")
        return self

    def answer(self):
        self.write()
        return tool_checks.answer(self.folder, self.folder, "q", "i")


class ToolChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)

    def records(self, name="one component at both", change=None, **more):
        steps = copy.deepcopy(CASES[name]["steps"])
        if change:
            change(steps)
        return Records(self.folder, steps, **more)

    def test_the_cases_shared_with_sindri(self):
        for name, case in CASES.items():
            with self.subTest(name):
                a = self.records(name).answer()
                self.assertEqual((a["cycles"], a["unverified"] and a["unverified"]["cycles"]), (case["operationCycles"], case["unverifiedCycles"]), a)
                self.assertEqual(a.get("why"), WHY.get(case["row"]))
                self.assertEqual(bool(a["contradictions"]), case["row"] in (3, 4))

    def test_the_four_exit_codes(self):
        """0 and 3 also when the number is 0."""
        def main():
            return subprocess.run([sys.executable, ROOT / "scripts/tool_checks.py", self.folder, self.folder, "--incident", "i", "--source", "q"], capture_output=True, text=True, timeout=60)

        for name, code in (("one component at both", 0), ("no cycle at all", 0), ("the count went back between the two", 1), ("no URI at either, the rest the same", 3), ("no cycle, unverified", 3)):
            self.records(name).write()
            self.assertEqual(main().returncode, code, name)
        for file in ("counter-breaks.jsonl", "genealogy.jsonl", "samples/counter.jsonl", "samples/tools.json", "samples/ot.messages.jsonl"):
            self.records().write()
            (self.folder / file).unlink()
            done = main()
            self.assertEqual((done.returncode, done.stdout), (2, ""), file)
            self.assertIn("FileNotFoundError", done.stderr)
        for file, text in (("samples/ot.messages.jsonl", "[1]"), ("genealogy.jsonl", "{"), ("samples/counter.jsonl", "7")):
            self.records().write()
            (self.folder / file).write_text(text + "\n", encoding="utf-8")
            self.assertEqual(main().returncode, 1 if file == "samples/counter.jsonl" else 2, file)  # a line that no check names is not read

    def test_a_missing_file_of_breaks_is_an_error_without_a_link_too(self):
        r = self.records().write()
        r.links = []
        r.write()
        (self.folder / "counter-breaks.jsonl").unlink()
        with self.assertRaises(FileNotFoundError):
            tool_checks.answer(self.folder, self.folder, "q", "i")

    def test_every_check_is_held_against_its_reading(self):
        changes = {"another count": lambda e: e["sindri:counter"].update(operationCycles=25), "another time": lambda e: e["sindri:counter"].update(readAt=at(307)), "no count": lambda e: e.pop("sindri:counter"),
                   "another component": lambda e: e["sindri:reading"]["identity"].update(model={"text": "N-51", "locale": None}), "another moment": lambda e: e["sindri:reading"].update(observedAt=at(307)),
                   "something unread": lambda e: e["sindri:reading"]["unread"].update(model="bad-quality"), "another start": lambda e: e["sindri:reading"].update(serverStartedAt=at(2)), "no component": lambda e: e.pop("sindri:reading")}
        for n, where in ((0, ""), (1, ": urn:e:00000002"), (2, "")):
            for name, change in changes.items():
                with self.subTest(name, check=n):
                    r = self.records("a check in between that fits")
                    change(r.checks[n])
                    self.assertEqual(r.answer()["why"], "the reading says something else than the check" + where)
            r = self.records("a check in between that fits")
            del r.lines[n]
            self.assertEqual(r.answer()["why"], "the reading that the check names is not there" + where)

    def test_a_check_cannot_hide_when_it_was_read(self):
        """It ended after the failed one, and its line says it was read between the two, of another component."""
        r = self.records("another component read between the two, in a check after a failed one that nobody knows the time of", change=lambda steps: steps[1].update(observed=506))
        self.assertEqual(r.answer()["why"], WHY[3])
        r.checks[2]["sindri:reading"]["observedAt"] = at(606)
        self.assertEqual(r.answer()["why"], "the reading says something else than the check: urn:e:00000003")
        r = self.records("another component read between the two, in a check after a failed one that nobody knows the time of", change=lambda steps: (steps[1].update(observed=506), steps[2].update(observed=606, uri="urn:tool:A")))
        self.assertEqual(r.answer()["cycles"], 7)
        r.checks[2]["sindri:reading"]["observedAt"] = at(306)
        self.assertEqual(r.answer()["why"], "the reading says something else than the check: urn:e:00000003")

    def test_a_line_of_another_tool_says_nothing_of_this_one(self):
        for n, where in ((0, ""), (1, ": urn:e:00000002"), (2, "")):
            r = self.records("a check in between that fits", change=lambda steps: steps[n].update(equipment=2))
            r.checks[n]["sindri:check"]["equipment"] = TOOL + "1"
            self.assertEqual(r.answer()["why"], "the reading is of another tool" + where)
        r = self.records().write()
        (self.folder / "samples/tools.json").write_text("{}", encoding="utf-8")
        self.assertEqual(tool_checks.answer(self.folder, self.folder, "q", "i")["why"], "nobody says which node this tool has")

    def test_a_status_that_is_not_good_is_believed(self):
        for status, good in (("0x00000000", True), ("0x00000400", True), ("0x40000000", False), ("0x80000000", False)):
            raw = json.loads(line(CASES["one component at both"]["steps"][0]))
            for value in raw["values"].values():
                value["status"] = status if value["good"] else value["status"]
            counter, r = tool_checks.taken(json.dumps(raw).encode())
            self.assertEqual((counter["quality"] == "good", r["observedAt"] is not None, r["identity"]["serialNumber"] is not None), (good,) * 3, status)
        raw = json.loads(line(CASES["one component at both"]["steps"][0]))
        raw["values"][NODE + tool_checks.CYCLES]["good"] = False
        self.assertEqual(tool_checks.taken(json.dumps(raw).encode())[0]["quality"], "bad")

    def test_an_older_check_in_between_has_nothing_to_hold_against(self):
        r = self.records("a check in between that fits")
        del r.checks[1]["sindri:counter"], r.checks[1]["sindri:reading"], r.lines[1]
        a = r.answer()
        self.assertEqual(a["cycles"], 7)
        self.assertEqual(a["notes"], ["urn:e:00000002 in between has no identity on record", "urn:e:00000002 in between has no good count"])

    def test_which_runs_lie_between_the_two_counts(self):
        """One that began with the first count is in it, one that began with the last is not missing."""
        signal = [(50, False), (99, True), (120, False), (200, True), (210, False), (506, True)]
        a = self.records(signal=signal, results=(205, 207, 130)).answer()
        self.assertEqual([(r["from"] - T0, r["to"] and r["to"] - T0, len(r["results"])) for r in a["runs"]], [(200_000, 210_000, 2), (506_000, None, 0)])
        self.assertEqual((a["cycles"], a["unexplained"], a["runsNotSeen"]), (7, 6, 5))

    def test_a_run_nobody_saw_begin_is_shown_and_not_counted(self):
        a = self.records("no cycle at all", signal=[(200, True), (210, False)], results=(205,)).answer()
        self.assertEqual((a["cycles"], a["unexplained"], a["runsNotSeen"]), (0, 0, 0))
        self.assertEqual([(r["from"] - T0, r["beganBefore"], len(r["results"])) for r in a["runs"]], [(200_000, True, 1)])

    def test_the_tool_ran_more_often_than_it_counted(self):
        twice = [(50, False), (200, True), (210, False), (220, True), (230, False)]
        few = self.records(change=lambda steps: steps[1].update(count=21), signal=twice).answer()
        self.assertEqual((few["cycles"], few["unverified"], few["why"]), (None, None, "the tool ran more often than it counted"))
        self.assertEqual(self.records(change=lambda steps: steps[1].update(count=22), signal=twice).answer()["cycles"], 2)

    def test_what_happened_in_one_millisecond_keeps_its_order(self):
        """Put by value, the run that ended would begin again, and the next one would not be seen to begin. A message may come twice."""
        for signal, count, cycles in (([(50, True), (200, True), (200, False)], 20, 0), ([(50, False), (200, True), (200, False), (240, True)], 21, None), ([(50, False), (200, True), (200, False), (240, True)], 22, 2),
                                      ([(50, False), (200, True), (200, False)] * 2, 21, 1)):
            a = self.records(change=lambda steps: steps[1].update(count=count), signal=signal).answer()
            self.assertEqual((a["cycles"], a["unverified"]), (cycles, None), (signal, a))

    def test_counts_whose_times_are_in_another_order(self):
        """The clock of the tool went back. The signal has the same clock."""
        a = self.records(change=lambda steps: steps[1].update(read=98)).answer()
        self.assertEqual((a["cycles"], a["unverified"], a["why"]), (None, None, "the times of the counts are in another order than the counts, and the signal cannot be held against them"))

    def test_a_result_is_not_given_to_a_run_nobody_saw_end(self):
        a = self.records(change=lambda steps: steps[1].update(count=21), signal=[(50, False), (400, True)], results=(700,)).answer()
        self.assertEqual((a["cycles"], a["unexplained"], a["runs"][0]["to"], a["runs"][0]["results"]), (1, 1, None, []))

    def test_one_result_is_of_one_run(self):
        """One run ends and the next begins in the millisecond of the result."""
        signal = [(50, False), (150, True), (200, False), (200, True), (250, False)]
        for results, unexplained in (((200,), 1), ((200, 240), 0)):
            a = self.records(change=lambda steps: steps[1].update(count=22), signal=signal, results=results).answer()
            self.assertEqual((a["cycles"], a["unexplained"], [len(r["results"]) for r in a["runs"]]), (2, unexplained, [1, 1 - unexplained]))

    def test_records_that_do_not_hold_together_are_an_error(self):
        broken = {"a status nobody knows": lambda r: r.breaks[0].update(status="reportd"), "withdrawn before it is reported": lambda r: r.breaks.insert(0, {**r.breaks[0], "status": "withdrawn"}),
                  "withdrawn, and never reported": lambda r: r.breaks.append({"breakId": "b9", "status": "withdrawn"}), "reported twice": lambda r: r.breaks.append(r.breaks[0]),
                  "over before it began": lambda r: r.breaks[0].update(happenedTo=at(90)), "withdrawn twice": lambda r: r.breaks.extend([{"breakId": "b1", "status": "withdrawn"}] * 2)}
        for name, change in broken.items():
            with self.subTest(name), self.assertRaises(ValueError):
                r = self.records("a break in between")
                change(r)
                r.answer()
        for member in ({"value": "false"}, {"value": 0}, {"sourceTs": "1"}):
            with self.subTest(member), self.assertRaises(ValueError):
                r = self.records(signal=[(50, False), (200, True)])
                r.messages[0]["members"][0].update(member)
                r.answer()
        for member in ({"value": None}, {"value": ""}, {"value": 7}, {"sourceTs": None}):
            with self.subTest(member), self.assertRaises(ValueError):
                r = self.records(results=(180,))
                r.messages[0]["members"][0].update(member)
                r.answer()
        for status in (None, "", "bad", "0x8000000"):
            raw = json.loads(line(CASES["one component at both"]["steps"][0]))
            raw["values"][NODE + tool_checks.CYCLES]["status"] = status
            with self.subTest(status), self.assertRaises(ValueError):
                tool_checks.taken(json.dumps(raw).encode())

    def test_a_linked_check_that_did_not_fail(self):
        r = self.records()
        r.checks[1]["disposition"] = "conformant"
        r.links[0]["passedCheck"] = "urn:e:00000001"
        self.assertEqual(r.answer()["why"], "the linked check is not a failed one")
        r = self.records()
        r.incidents[0]["equipmentRef"] = TOOL + "2"
        self.assertEqual(r.answer()["why"], "the linked check is of another tool than the incident")

    def test_a_check_that_names_two_lines(self):
        r = self.records("another component read between the two, in a check after a failed one that nobody knows the time of", change=lambda steps: steps[1].update(observed=506))
        r.checks[2]["sindri:reading"]["observedAt"] = at(606)
        r.checks[2]["sindri:counter"]["source"] = "urn:sha256:" + "0" * 64
        self.assertEqual(r.answer()["why"], "the check names two readings: urn:e:00000003")

    def test_a_line_with_the_start_of_the_server_alone_is_not_an_older_one(self):
        r = self.records("a check in between that fits")
        raw = json.loads(r.lines[1])
        raw["values"] = {k: v for k, v in raw["values"].items() if "/Identification." not in k and k != tool_checks.NOW}
        r.lines[1] = json.dumps(raw).encode()
        r.checks[1]["sindri:counter"] = tool_checks.taken(r.lines[1])[0]
        del r.checks[1]["sindri:reading"]
        self.assertEqual(r.answer()["why"], "the reading says something else than the check: urn:e:00000002")

    def test_a_broken_line_of_another_tool_is_not_read(self):
        r = self.records("another component of another tool in another place")
        r.checks[1]["sindri:counter"]["source"] = r.checks[1]["sindri:reading"]["source"] = "urn:sha256:" + hashlib.sha256(b"{}").hexdigest()
        r.lines[1] = b"{}"
        self.assertEqual(r.answer()["cycles"], 7)

    def test_it_did_so_in_one_part_only(self):
        """Seven in all, and one of them before the check in between, where two were seen."""
        a = self.records("a check in between that fits", change=lambda steps: steps[1].update(count=21), signal=[(50, False), (200, True), (210, False), (220, True), (230, False)]).answer()
        self.assertEqual((a["cycles"], a["contradictions"]), (None, ["from urn:e:00000001 to urn:e:00000002 the tool counted 1 and was seen to begin 2 times"]))

    def test_a_run_that_began_with_the_count_in_between_is_in_it(self):
        signal = [(50, False), (306, True), (310, False)]
        for count, cycles in ((20, None), (27, 7)):
            self.assertEqual(self.records("a check in between that fits", change=lambda steps: steps[1].update(count=count), signal=signal).answer()["cycles"], cycles, count)

    def test_an_unverified_answer_has_its_numbers_apart(self):
        a = self.records("no URI at either, the rest the same", signal=[(50, False), (200, True), (210, False)], results=(205,)).answer()
        self.assertEqual([a[k] for k in ("cycles", "unexplained", "runsNotSeen")], [None] * 3)
        self.assertEqual({k: a["unverified"][k] for k in ("cycles", "unexplained", "runsNotSeen")}, {"cycles": 7, "unexplained": 6, "runsNotSeen": 6})
        self.assertEqual((a["unverified"]["why"][-1], len(a["unverified"]["why"]), len(a["runs"])), ("the same at both: serialNumber, manufacturer", 3, 1))

    def test_a_time_is_cut_as_muninn_cuts_it(self):
        self.assertEqual([tool_checks.unix(f"2026-11-09T00:00:00{x}Z") - T0 for x in ("", ".0009999", ".1239", ".123999999", ".9999")], [0, 0, 123, 123, 999])
        self.assertEqual(tool_checks.stamp("2026-11-09T00:00:00.1239999Z"), "2026-11-09T00:00:00.123Z")
        self.assertTrue(all(tool_checks.unix(at(ms / 1000)) == T0 + ms for ms in range(1000)))

    def test_what_a_line_says_of_the_component(self):
        s = CASES["one component at both"]["steps"][0]
        for given, kept in (('a"b\\c', 'a"b\\c'), ("너트러너 1", "너트러너 1"), ("S\u30001", "not-printable"), ("S\u200b1", "not-printable"), ("S\n1", "not-printable"), ("S\ud8001", "not-printable"),
                            ("", None), (7, "bad-quality"), ({"type": "Double"}, "bad-quality")):
            with self.subTest(given):
                _, r = tool_checks.taken(line(s, serialNumber=given))
                self.assertEqual(r["identity"]["serialNumber"] or r["unread"].get("serialNumber"), kept)
        for given, kept, why in (({"text": "N-50", "locale": ""}, {"text": "N-50", "locale": ""}, None), ({"text": "N-50", "locale": "e\u3000n"}, None, "not-printable"),
                                 ({"text": None, "locale": "en"}, None, None), ({"type": "Double"}, None, "bad-quality"), ({"text": "", "locale": "en"}, None, None)):
            with self.subTest(given):
                _, r = tool_checks.taken(line(s, model=given))
                self.assertEqual((r["identity"]["model"], r["unread"].get("model")), (kept, why))

    def test_a_line_without_a_count(self):
        counter, r = tool_checks.taken(line({**CASES["one component at both"]["steps"][0], "count": None}))
        self.assertEqual((counter, r["identity"]["serialNumber"], r["serverStartedAt"]), (None, "S-1", at(1)))
        self.assertRegex(r["source"], "^urn:sha256:[0-9a-f]{64}$")

    def test_reading_changes_nothing(self):
        self.records().write()
        before = {p: hashlib.sha256(p.read_bytes()).digest() for p in self.folder.rglob("*") if p.is_file()}
        with contextlib.redirect_stdout(io.StringIO()):
            tool_checks.answer(self.folder, self.folder, "q", "i")
        self.assertEqual(before, {p: hashlib.sha256(p.read_bytes()).digest() for p in self.folder.rglob("*") if p.is_file()})


if __name__ == "__main__":
    unittest.main()
