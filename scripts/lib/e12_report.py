"""Writes the evidence of one E12 acceptance run under reports/<run-id>/.

    python e12_report.py <work-dir> <report-dir> <scenario.json> <run-id> <stop-reason>

<work-dir> holds what the run recorded as tab-separated lines:
  cases.tsv     caseId, result, expected, actual, inputs (name=sha256;...), skip reason, duration ms
  steps.tsv     UTC time, caseId, request id, version, verdict, reason (one line per step of the procedure)
  ids.tsv       kind (command, workflow, observation, execution, request, event), id, caseId, detail
  policy.tsv    caseId, setting, expected, observed, verdict, source
  events.tsv    caseId, consumer, counter, before, after, expected delta
  versions.json written by the run itself (copied as is)

Files written on every run: summary.json, junit.xml, versions.json, policy-check.json, event-diff.json, and
steps.json and ids.json beside them. A file with nothing to report still gets written, with "applicable": false and
the reason, never left out. A case of the scenario that has no result line is BLOCKED with the stop reason.
"""
import json
import os
import sys
from xml.sax.saxutils import escape, quoteattr


def read_tsv(path, width):
    rows = []
    if not os.path.isfile(path):
        return rows
    # Product log text in a case line may carry bytes in the host code page; keep them readable as U+FFFD.
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line:
                continue
            parts = line.split("\t")
            parts += [""] * (width - len(parts))
            rows.append(parts[:width])
    return rows


def dump(obj, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")


def main():
    work, out, scenario_path, run_id, why = sys.argv[1:6]
    os.makedirs(out, exist_ok=True)
    scenario = json.load(open(scenario_path, encoding="utf-8"))
    order = [c["id"] for c in scenario["cases"]]
    meta = {c["id"]: c for c in scenario["cases"]}

    seen = {}
    for cid, res, exp, act, inputs, skip, dur in read_tsv(os.path.join(work, "cases.tsv"), 7):
        seen[cid] = {
            "caseId": cid, "step": meta.get(cid, {}).get("step"), "result": res,
            "expected": exp or meta.get(cid, {}).get("expected"), "actual": act or None,
            "inputSha256": dict(i.split("=", 1) for i in inputs.split(";") if "=" in i),
            "skipReason": skip or None, "durationMs": int(dur or 0),
            "negativeControl": bool(meta.get(cid, {}).get("negativeControl", False)),
        }
    cases = []
    for cid in order + [c for c in seen if c not in order]:
        cases.append(seen.get(cid) or {
            "caseId": cid, "step": meta.get(cid, {}).get("step"), "result": "BLOCKED",
            "expected": meta.get(cid, {}).get("expected"), "actual": None, "inputSha256": {},
            "skipReason": "not reached: " + (why or "unknown"), "durationMs": 0,
            "negativeControl": bool(meta.get(cid, {}).get("negativeControl", False))})
    counts = {r: sum(1 for c in cases if c["result"] == r) for r in ("PASS", "FAIL", "BLOCKED")}
    result = "PASS" if counts["PASS"] == len(cases) else ("FAIL" if counts["FAIL"] else "BLOCKED")
    by_step = {}
    for c in cases:
        s = str(c["step"])
        by_step.setdefault(s, {"PASS": 0, "FAIL": 0, "BLOCKED": 0})[c["result"]] += 1
    dump({"scenario": scenario["id"], "script": scenario.get("script"), "runId": run_id, "result": result,
          "counts": counts, "total": len(cases), "countsByStep": by_step, "stopReason": why or None,
          "note": "a skipped, empty, zero-count or not-set-up case is never PASS; results that need an unsigned "
                  "exception are not part of E12", "cases": cases}, os.path.join(out, "summary.json"))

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

    policy = [{"caseId": r[0], "setting": r[1], "expected": r[2], "observed": r[3], "verdict": r[4], "source": r[5]}
              for r in read_tsv(os.path.join(work, "policy.tsv"), 6)]
    dump({"scenario": scenario["id"], "runId": run_id, "applicable": bool(policy),
          "reason": None if policy else "the run stopped before any trust or profile setting was checked: " + (why or "unknown"),
          "complete": result == "PASS",
          "note": "one entry per trust or profile setting of the E12 environment: what the plan requires, what the "
                  "process was given or reported, and the verdict (ok, or the violation)",
          "violations": sum(1 for p in policy if p["verdict"] != "ok"), "entries": policy},
         os.path.join(out, "policy-check.json"))

    events = []
    for cid, consumer, counter, before, after, exp in read_tsv(os.path.join(work, "events.tsv"), 6):
        try:
            b, a = int(before), int(after)
        except ValueError:
            events.append({"caseId": cid, "consumer": consumer, "counter": counter, "before": before, "after": after,
                           "delta": None, "expectedDelta": exp, "match": False})
            continue
        events.append({"caseId": cid, "consumer": consumer, "counter": counter, "before": b, "after": a,
                       "delta": a - b, "expectedDelta": exp, "match": (str(a - b) == exp) if exp != ">0" else a > b})
    dump({"scenario": scenario["id"], "runId": run_id, "applicable": bool(events),
          "reason": None if events else "the run stopped before any side effect was counted: " + (why or "unknown"),
          "complete": result == "PASS",
          "note": "side effects counted around each case: Heimdall command-ledger intents and applies, Hermod runs and "
                  "attempts, Temporal executions, governance events, twin proposals. A refusal expects delta 0.",
          "mismatches": sum(1 for e in events if not e["match"]), "entries": events},
         os.path.join(out, "event-diff.json"))

    steps = [{"time": r[0], "caseId": r[1], "requestId": r[2] or None, "version": r[3] or None, "verdict": r[4],
              "reason": r[5] or None} for r in read_tsv(os.path.join(work, "steps.tsv"), 6)]
    dump({"scenario": scenario["id"], "runId": run_id, "applicable": bool(steps),
          "reason": None if steps else "no step was recorded: " + (why or "unknown"), "steps": steps},
         os.path.join(out, "steps.json"))
    ids = [{"kind": r[0], "id": r[1], "caseId": r[2], "detail": r[3] or None}
           for r in read_tsv(os.path.join(work, "ids.tsv"), 4)]
    kinds = {}
    for i in ids:
        kinds.setdefault(i["kind"], []).append(i)
    dump({"scenario": scenario["id"], "runId": run_id, "applicable": bool(ids),
          "reason": None if ids else "no identifier was recorded: " + (why or "unknown"),
          "note": "command (cmdId), workflow (engine run id), execution (Hermod execution instance), request (business "
                  "request or reconciliation id), observation (Sparkplug or twin observation), event (governance "
                  "event id) are kept apart",
          "byKind": kinds}, os.path.join(out, "ids.json"))

    vsrc = os.path.join(work, "versions.json")
    versions = json.load(open(vsrc, encoding="utf-8")) if os.path.isfile(vsrc) else {
        "runId": run_id, "applicable": True, "complete": False,
        "reason": "the run stopped before it recorded versions: " + (why or "unknown")}
    dump(versions, os.path.join(out, "versions.json"))

    print("[E12] report %s: %d PASS, %d FAIL, %d BLOCKED of %d"
          % (out, counts["PASS"], counts["FAIL"], counts["BLOCKED"], len(cases)))


if __name__ == "__main__":
    main()
