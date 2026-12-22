"""One measurement of E12 step 5 (convergence after the DB and broker outage), read-only.

    python e12_converge.py <dir> <heimdall-ledger-dir>

<dir> holds what scripts/run-e12.sh read just before: run_index.json, governance_event.json, event_pending.json,
command_audit.json, command_attempt.json (Hermod's Postgres, as JSON arrays), temporal.json (`temporal workflow list
-o json`), ledger.json / twin.json / consistency.json (Hermod's scripts/lib/emit_recovery_check.py), crosscheck.json
(Hermod's scripts/lib/e05.py crosscheck) and controls.txt (command ids E12 itself published outside Hermod: the
unsigned command and its signed control; they are not Hermod sends).

Prints one JSON object. Every count below must be 0 and every input present for "ok": true.
  engineLedgerMismatch   Temporal's closed E12 workflows against Hermod's run ledger (run_index.final_status, same
                         normalized status) and its governance ledger (exactly one terminal event per execution
                         instance); a run Temporal still runs, or one the ledger closed that Temporal did not.
  compensationMismatch   per execution instance (one generation of the stream): run_index final_status and
                         comp_outcome against the terminal event (Hermod's emit rule: COMPLETED with NONE ->
                         CONFIRMED, anything else -> RECON_FAILED), the event's compOutcome (required, and the
                         event body must parse), and Hermod's command audit (no RESTORED write in a run that was
                         not compensated).
  pendingTotal           event_pending rows (terminal event not created) + governance events not handed to the broker
                         (published_at null) + terminal governance events of the stream that the H3 read did not
                         return + ledger events the twin has not processed (consistency "unprocessed"). A
                         consistency result that compared no ledger event at all counts here too.
  duplicateApplies       business requests (execution instance, business_request_id, step, op) Heimdall applied more
                         than once, plus
                         e05 crosscheck problems (a cmdId sent twice or applied twice, Hermod state against ledger,
                         an apply without a Hermod send other than E12's own controls).
  keyMismatch            consistency keyMismatch + mixing + partial (twin against Hermod's ledger, per key).
"""
import json
import os
import sys


def load(d, name):
    p = os.path.join(d, name)
    if not os.path.isfile(p) or os.path.getsize(p) == 0:
        raise FileNotFoundError(name)
    with open(p, encoding="utf-8") as f:
        text = f.read()
    try:
        return json.loads(text)
    except ValueError:
        # line-delimited or concatenated JSON objects
        out, i, dec = [], 0, json.JSONDecoder()
        while i < len(text):
            while i < len(text) and text[i] in " \r\n\t,[]":
                i += 1
            if i >= len(text):
                break
            obj, i = dec.raw_decode(text, i)
            out.append(obj)
        return out


def norm_status(s):
    if s is None:
        return None
    s = str(s).upper()
    for k in ("COMPLETED", "FAILED", "TERMINATED", "CANCELED", "CANCELLED", "TIMED_OUT", "CONTINUED_AS_NEW", "RUNNING"):
        if s.endswith(k):
            return "CANCELED" if k == "CANCELLED" else k
    numeric = {"1": "RUNNING", "2": "COMPLETED", "3": "FAILED", "4": "CANCELED", "5": "TERMINATED",
               "6": "CONTINUED_AS_NEW", "7": "TIMED_OUT"}
    return numeric.get(s, s)


def ledger_events(directory):
    out = []
    for root, _, files in os.walk(directory):
        for name in sorted(files):
            if name.endswith(".jsonl"):
                with open(os.path.join(root, name), encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            obj = json.loads(line)
                            out.append(obj.get("event", obj))
    return out


def main():
    d, ledger_dir = sys.argv[1:3]
    res = {"ok": False, "failures": []}
    try:
        runs = load(d, "run_index.json")
        gevents = load(d, "governance_event.json")
        pending = load(d, "event_pending.json")
        audit = load(d, "command_audit.json")
        attempts = load(d, "command_attempt.json")
        temporal = load(d, "temporal.json")
        h3 = load(d, "ledger.json")
        cons = load(d, "consistency.json")
        cross = load(d, "crosscheck.json")
    except (FileNotFoundError, ValueError) as e:
        res["failures"].append("input missing or unreadable: %s" % e)
        print(json.dumps(res))
        return
    controls = set()
    cp = os.path.join(d, "controls.txt")
    if os.path.isfile(cp):
        controls = {l.strip() for l in open(cp, encoding="utf-8") if l.strip()}

    # ---- engine against ledger
    engine = {}
    for w in temporal if isinstance(temporal, list) else [temporal]:
        ex = w.get("execution") or {}
        wid = ex.get("workflowId") or w.get("workflowId")
        st = norm_status(w.get("status"))
        if not wid:
            continue
        if engine.get(wid) == "RUNNING":
            continue
        engine[wid] = st
    by_run = {r["run_id"]: r for r in runs}
    ev_by_exec = {}
    for e in gevents:
        if e.get("terminal"):
            ev_by_exec.setdefault(e["execution_instance_id"], []).append(e)
    eng_detail = []
    for rid, r in sorted(by_run.items()):
        st = engine.get(rid)
        fs = norm_status(r.get("final_status"))
        if st is None:
            eng_detail.append("%s in the ledger, not in Temporal" % rid)
        elif st == "RUNNING":
            eng_detail.append("%s still RUNNING in Temporal" % rid)
        elif fs is None:
            eng_detail.append("%s %s in Temporal, not archived in run_index" % (rid, st))
        elif fs != st:
            eng_detail.append("%s Temporal %s, run_index %s" % (rid, st, fs))
        if st not in (None, "RUNNING"):
            n = len(ev_by_exec.get(r.get("execution_instance_id"), []))
            if n != 1:
                eng_detail.append("%s closed with %d terminal governance events" % (rid, n))
    for wid, st in sorted(engine.items()):
        if wid not in by_run and wid.startswith("e12-"):
            eng_detail.append("%s %s in Temporal, not in Hermod's run ledger" % (wid, st))
    engine_closed = sorted(w for w, s in engine.items() if w in by_run and s != "RUNNING")
    ledger_closed = sorted(r for r, v in by_run.items() if v.get("final_status"))

    # ---- compensation per execution instance (generation)
    restored = {}
    for a in audit:
        if a.get("outcome") == "RESTORED":
            restored[a["run_id"]] = restored.get(a["run_id"], 0) + 1
    comp_detail, generations = [], 0
    for rid, r in sorted(by_run.items()):
        if not r.get("final_status"):
            continue
        generations += 1
        co = r.get("comp_outcome") or "NONE"
        fs = norm_status(r.get("final_status"))
        evs = ev_by_exec.get(r.get("execution_instance_id"), [])
        types = sorted({e["event_type"] for e in evs})
        # Hermod's GovernanceEventEmitter: CONFIRMED only for a completed run that was not compensated
        want = "CONFIRMED" if fs == "COMPLETED" and co == "NONE" else "RECON_FAILED"
        if types != [want]:
            comp_detail.append("%s %s, comp_outcome %s, terminal events %s (want %s)" % (rid, fs, co, types or "none", want))
        for e in evs:
            try:
                ej = json.loads(e.get("event_json") or "")
            except ValueError:
                ej = None
            if not isinstance(ej, dict):
                comp_detail.append("%s event %s: event_json is not a JSON object" % (rid, e.get("event_id")))
            elif "compOutcome" not in ej:
                comp_detail.append("%s event %s carries no compOutcome, run_index %s" % (rid, e.get("event_id"), co))
            elif ej["compOutcome"] != co:
                comp_detail.append("%s event compOutcome %s, run_index %s" % (rid, ej["compOutcome"], co))
        n = restored.get(rid, 0)
        if co == "NONE" and n:
            comp_detail.append("%s not compensated but %d RESTORED writes" % (rid, n))

    # ---- pending
    unpublished = [e["event_id"] for e in gevents if e.get("published_at") is None]
    unprocessed = int(cons.get("unprocessed", 0) or 0) if isinstance(cons, dict) else 1
    pend_detail = ["event_pending %s (%s)" % (p["execution_instance_id"], p.get("last_error")) for p in pending]
    pend_detail += ["governance event %s not published" % x for x in unpublished]
    if unprocessed:
        pend_detail.append("twin unprocessed %d" % unprocessed)
    # The H3 read must hold every terminal event of the stream the DB read saw before it (the DB is read first, so
    # H3 may hold more, never fewer). Without this an empty H3 read and an empty twin compare as equal.
    stream = h3.get("stream") if isinstance(h3, dict) else None
    h3_ids = {e.get("eventId") for e in (h3.get("events") or [])} if isinstance(h3, dict) else set()
    missing = sorted(e["event_id"] for e in gevents
                     if e.get("terminal") and e.get("scope", stream) == stream and e["event_id"] not in h3_ids)
    pend_detail += ["governance event %s of stream %s not returned by H3" % (x, stream) for x in missing]
    if not isinstance(cons, dict) or int(cons.get("ledgerEvents", 0) or 0) == 0:
        pend_detail.append("consistency compared no ledger event")
    if h3.get("problems"):
        pend_detail += ["H3: " + p for p in h3["problems"]]

    # ---- duplicate business applies
    led = ledger_events(ledger_dir)
    applied = {}
    for e in led:
        if e.get("phase") == "outcome" and e.get("outcome") == "applied":
            applied[e.get("cmdId")] = applied.get(e.get("cmdId"), 0) + 1
    per_req = {}
    for a in attempts:
        k = (a.get("execution_instance_id"), a.get("business_request_id"), a.get("step_id"), a.get("op"))
        per_req[k] = per_req.get(k, 0) + applied.get(a["cmd_id"], 0)
    dup_detail = ["execution %s business request %s step %s %s applied %d times" % (k[0], k[1], k[2], k[3], n)
                  for k, n in sorted(per_req.items(), key=str) if n > 1]
    for p in cross.get("problems") or []:
        if p.startswith("applied without a Hermod send: "):
            extra = [c for c in p.split(": ", 1)[1].split(", ") if c not in controls]
            if extra:
                dup_detail.append("applied without a Hermod send: " + ", ".join(extra))
        else:
            dup_detail.append(p)
    if not cross.get("tracked"):
        dup_detail.append("crosscheck tracked no Hermod send")

    # ---- per key
    key_n = sum(int(cons.get(k, 0) or 0) for k in ("keyMismatch", "mixing", "partial")) if isinstance(cons, dict) else 1
    key_detail = [x for x in (cons.get("details") or []) if "not recorded" not in x and "cursor" not in x] if isinstance(cons, dict) else []

    res.update({
        "engineLedgerMismatch": len(eng_detail), "engineLedgerMismatchDetail":
            "; ".join(eng_detail) or "Temporal closed %d E12 runs = run_index archived %d, one terminal event each"
            % (len(engine_closed), len(ledger_closed)),
        "compensationMismatch": len(comp_detail), "compensationMismatchDetail":
            "; ".join(comp_detail) or "%d generations: comp_outcome, terminal event and RESTORED writes agree" % generations,
        "pendingTotal": len(pend_detail), "pendingTotalDetail":
            "; ".join(pend_detail) or "event_pending 0, unpublished 0, twin unprocessed 0 over %d ledger events"
            % int(cons.get("ledgerEvents", 0) or 0),
        "duplicateApplies": len(dup_detail), "duplicateAppliesDetail":
            "; ".join(dup_detail) or "%d business requests, %d Hermod sends, each applied at most once; %d E12 control commands excluded"
            % (len(per_req), int(cross.get("sent", 0) or 0), len(controls)),
        "keyMismatch": key_n, "keyMismatchDetail":
            "; ".join(key_detail) or "per key: twin = ledger's newest generation (%s)" % ", ".join(
                sorted({k for e in h3.get("events", []) for k in [n.get("logicalKey") for n in e.get("nodes") or []] if k})),
        "counts": {"engineClosed": len(engine_closed), "ledgerClosed": len(ledger_closed), "generations": generations,
                   "governanceEvents": len(gevents), "attempts": len(attempts), "ledgerApplied": sum(applied.values())},
    })
    failures = [k for k in ("engineLedgerMismatch", "compensationMismatch", "pendingTotal", "duplicateApplies", "keyMismatch")
                if res[k]]
    if not by_run or not engine_closed:
        failures.append("no closed run to compare")
    res["failures"] = failures
    res["ok"] = not failures
    print(json.dumps(res, sort_keys=True))


if __name__ == "__main__":
    main()
