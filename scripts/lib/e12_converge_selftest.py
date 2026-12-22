"""Self-test of e12_converge.py on synthetic inputs, with no stack, Hermod checkout or network.

    python e12_converge_selftest.py

One execution instance of stream line-1 per case. Each case states the "ok" the judge must give; the negative cases
are the ways a broken judge passes a broken run (a missing or unreadable compOutcome, an H3 read that returned
nothing, a terminal type that does not follow Hermod's emit rule), and the positive ones the ways a strict judge fails
a sound run (a FAILED run that was not compensated, an event of another stream that H3 for line-1 does not serve).
consistency.json is given as Hermod's emit_recovery_check.py consistency would print it. Exit 1 on any wrong verdict.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JUDGE = os.path.join(HERE, "e12_converge.py")
CLEAN = {"ledgerEvents": 1, "partial": 0, "mixing": 0, "unprocessed": 0, "keyMismatch": 0, "details": []}

# name, run status, terminal type, comp_outcome, variant, expected ok
CASES = [
    ("completed, not compensated", "COMPLETED", "CONFIRMED", "NONE", None, True),
    ("completed, compensated", "COMPLETED", "RECON_FAILED", "COMPENSATED", None, True),
    ("failed, not compensated", "FAILED", "RECON_FAILED", "NONE", None, True),
    ("failed run with a CONFIRMED event", "FAILED", "CONFIRMED", "NONE", None, False),
    ("event compOutcome differs from run_index", "COMPLETED", "CONFIRMED", "NONE", "wrong-comp", False),
    ("event without compOutcome", "COMPLETED", "CONFIRMED", "NONE", "no-comp", False),
    ("event body is not JSON", "COMPLETED", "CONFIRMED", "NONE", "broken-body", False),
    ("event body is a JSON array", "COMPLETED", "CONFIRMED", "NONE", "array-body", False),
    ("H3 and the twin returned nothing", "COMPLETED", "CONFIRMED", "NONE", "empty-h3", False),
    ("event of the stream, scope given", "COMPLETED", "CONFIRMED", "NONE", "scoped", True),
    ("event of another stream, not in H3", "COMPLETED", "CONFIRMED", "NONE", "other-stream", True),
    ("twin key state differs", "COMPLETED", "CONFIRMED", "NONE", "key-mismatch", False),
]


def inputs(status, kind, comp, variant):
    body = {"eventId": "e", "position": 1, "executionInstanceId": "a", "runId": "e12-run", "stream": "line-1",
            "runGeneration": 1, "type": kind, "status": status, "compOutcome": comp,
            "nodes": [{"logicalKey": "rpm", "value": 1500}]}
    if variant == "wrong-comp":
        body["compOutcome"] = "COMPENSATED"
    if variant == "no-comp":
        del body["compOutcome"]
    text = {"broken-body": "{", "array-body": "[]"}.get(variant, json.dumps(body))
    event = {"event_id": "e", "execution_instance_id": "a", "run_id": "e12-run", "run_generation": 1,
             "event_type": kind, "terminal": True, "published_at": 100, "event_json": text}
    if variant in ("scoped", "other-stream"):
        event["scope"] = "line-1"
    events = [event]
    if variant == "other-stream":
        events.append(dict(event, event_id="x", scope="line-2", execution_instance_id="z", run_id="other"))
    ledger = {"stream": "line-1", "events": [] if variant == "empty-h3" else [body], "problems": []}
    cons = dict(CLEAN)
    if variant == "empty-h3":
        cons["ledgerEvents"] = 0
    if variant == "key-mismatch":
        cons.update(keyMismatch=1, details=["rpm: twin RECONCILING, ledger newest CLEARED"])
    return {
        "run_index": [{"run_id": "e12-run", "final_status": status, "comp_outcome": comp, "execution_instance_id": "a"}],
        "governance_event": events, "event_pending": [], "command_audit": [{"run_id": "e12-run", "outcome": "WRITTEN"}],
        "command_attempt": [{"cmd_id": "c", "execution_instance_id": "a", "business_request_id": "b", "step_id": "s",
                             "op": "write"}],
        "temporal": [{"workflowId": "e12-run", "status": status}], "ledger": ledger, "consistency": cons,
        "crosscheck": {"tracked": 1, "sent": 1, "problems": []},
    }


def main():
    wrong = 0
    for name, status, kind, comp, variant, want in CASES:
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "edge"))
            with open(os.path.join(d, "edge", "commands.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"phase": "outcome", "outcome": "applied", "cmdId": "c"}) + "\n")
            for k, v in inputs(status, kind, comp, variant).items():
                with open(os.path.join(d, k + ".json"), "w", encoding="utf-8") as f:
                    json.dump(v, f)
            run = subprocess.run([sys.executable, JUDGE, d, os.path.join(d, "edge")], capture_output=True, text=True)
            try:
                got = json.loads(run.stdout)["ok"]
            except (ValueError, KeyError):
                got = "no verdict (exit %d): %s" % (run.returncode, run.stderr.strip()[-200:])
        ok = got is want
        wrong += not ok
        print("%s %s: ok=%s, want %s" % ("pass" if ok else "FAIL", name, got, want))
    print("%d of %d cases wrong" % (wrong, len(CASES)))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
