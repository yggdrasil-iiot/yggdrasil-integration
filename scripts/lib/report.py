"""Writes the per-run evidence of a scenario under reports/<run-id>/.

    python report.py <work-dir> <report-dir> <scenario.json> <run-id> <stop-reason>

<work-dir> holds what the run recorded as tab-separated lines:
  cases.tsv     caseId, result, expected, actual, inputs (name=sha256;...), skip reason, duration ms
  policy.tsv    caseId, policy state, policy sha256, trust anchor sha256, publication, verifier, verdict, reason
  events.tsv    caseId, consumer, counter, before, after, expected delta
  versions.json written by the run itself (copied as is)

Files written, all of them on every run: summary.json, junit.xml, versions.json, policy-check.json,
event-diff.json. A file the scenario does not use still gets written with "applicable": false and the
reason, never left out. A case of the scenario that has no result line is reported BLOCKED with the stop
reason: a case the run did not reach is never counted as passed.
"""
import json
import os
import sys
from xml.sax.saxutils import escape, quoteattr


def read_tsv(path, width):
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line:
                continue
            parts = line.split("\t")
            parts += [""] * (width - len(parts))
            rows.append(parts[:width])
    return rows


def main():
    work, out, scenario_path, run_id, why = sys.argv[1:6]
    os.makedirs(out, exist_ok=True)
    scenario = json.load(open(scenario_path, encoding="utf-8"))
    order = [c["id"] for c in scenario["cases"]]
    expected_of = {c["id"]: c["expected"] for c in scenario["cases"]}

    seen = {}
    for cid, res, exp, act, inputs, skip, dur in read_tsv(os.path.join(work, "cases.tsv"), 7):
        seen[cid] = {
            "caseId": cid, "result": res, "expected": exp or expected_of.get(cid), "actual": act or None,
            "inputSha256": dict(i.split("=", 1) for i in inputs.split(";") if "=" in i),
            "skipReason": skip or None, "durationMs": int(dur or 0),
        }
    cases = []
    for cid in order + [c for c in seen if c not in order]:
        cases.append(seen.get(cid) or {
            "caseId": cid, "result": "BLOCKED", "expected": expected_of.get(cid), "actual": None,
            "inputSha256": {}, "skipReason": "not reached: " + (why or "unknown"), "durationMs": 0})
    counts = {r: sum(1 for c in cases if c["result"] == r) for r in ("PASS", "FAIL", "BLOCKED")}
    result = "PASS" if counts["PASS"] == len(cases) else ("FAIL" if counts["FAIL"] else "BLOCKED")
    json.dump({"scenario": scenario["id"], "script": scenario.get("script"), "runId": run_id,
               "result": result, "counts": counts, "total": len(cases), "stopReason": why or None,
               "cases": cases},
              open(os.path.join(out, "summary.json"), "w", encoding="utf-8", newline="\n"), indent=2)

    # junit: FAIL is a failure, BLOCKED is an error (never a skip: a skipped case is not a passed one).
    total_ms = sum(c["durationMs"] for c in cases)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<testsuite name=%s tests="%d" failures="%d" errors="%d" skipped="0" time="%.3f">'
             % (quoteattr(scenario["id"]), len(cases), counts["FAIL"], counts["BLOCKED"], total_ms / 1000.0)]
    for c in cases:
        lines.append('  <testcase classname=%s name=%s time="%.3f">'
                     % (quoteattr(scenario["id"]), quoteattr(c["caseId"]), c["durationMs"] / 1000.0))
        if c["result"] == "FAIL":
            lines.append('    <failure message=%s>expected: %s</failure>'
                         % (quoteattr(c["actual"] or ""), escape(c["expected"] or "")))
        elif c["result"] == "BLOCKED":
            lines.append('    <error type="BLOCKED" message=%s/>' % quoteattr(c["skipReason"] or ""))
        elif c["actual"]:
            lines.append('    <system-out>%s</system-out>' % escape(c["actual"]))
        lines.append('  </testcase>')
    lines.append('</testsuite>')
    with open(os.path.join(out, "junit.xml"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    policy = [{"caseId": r[0], "policyState": r[1], "policySha256": r[2], "trustAnchorSha256": r[3],
               "publication": r[4], "verifier": r[5], "verdict": r[6], "reason": r[7] or None}
              for r in read_tsv(os.path.join(work, "policy.tsv"), 8)]
    json.dump({"scenario": scenario["id"], "runId": run_id, "applicable": True,
               "complete": result == "PASS",
               "note": "one entry per trust verdict: which policy state was on disk (by hash), which publication, "
                       "which verifier (Bifrost's CLI or a consumer) and what it decided",
               "entries": policy},
              open(os.path.join(out, "policy-check.json"), "w", encoding="utf-8", newline="\n"), indent=2)

    events = []
    for cid, consumer, counter, before, after, exp in read_tsv(os.path.join(work, "events.tsv"), 6):
        b, a = int(before), int(after)
        events.append({"caseId": cid, "consumer": consumer, "counter": counter, "before": b, "after": a,
                       "delta": a - b, "expectedDelta": exp, "match": (str(a - b) == exp) if exp != ">0" else a > b})
    unused = scenario.get("notApplicable", {}).get("event-diff.json")
    json.dump({"scenario": scenario["id"], "runId": run_id, "applicable": False, "reason": unused} if unused else
              {"scenario": scenario["id"], "runId": run_id, "applicable": True,
               "complete": result == "PASS",
               "note": "side effects counted around each case: MQTT messages of the run's Sparkplug group "
                       "(Muninn), runs in Hermod's run index and workflow executions in Temporal (Hermod), "
                       "reconciliation proposals in GET /api/drift (twin). A refusal expects delta 0.",
               "mismatches": sum(1 for e in events if not e["match"]),
               "entries": events},
              open(os.path.join(out, "event-diff.json"), "w", encoding="utf-8", newline="\n"), indent=2)

    vsrc = os.path.join(work, "versions.json")
    versions = json.load(open(vsrc, encoding="utf-8")) if os.path.isfile(vsrc) else {
        "runId": run_id, "applicable": True, "complete": False,
        "reason": "the run stopped before it recorded versions: " + (why or "unknown")}
    json.dump(versions, open(os.path.join(out, "versions.json"), "w", encoding="utf-8", newline="\n"), indent=2)

    print("[%s] report %s: %d PASS, %d FAIL, %d BLOCKED of %d"
          % (scenario["id"], out, counts["PASS"], counts["FAIL"], counts["BLOCKED"], len(cases)))


if __name__ == "__main__":
    main()
