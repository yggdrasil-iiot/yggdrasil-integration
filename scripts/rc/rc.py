"""Release-candidate run of E01-E11 against stack-lock.json: plan, per-job evidence and the aggregate.

    python scripts/rc/rc.py check        # the lock and scenarios/e12-rc.json agree (no network)
    python scripts/rc/rc.py matrix       # the GitHub Actions matrix, one entry per sub-run
    python scripts/rc/rc.py collect --subrun <id> --out <dir> [--stop <reason>]
    python scripts/rc/rc.py aggregate --results <dir> --out reports/<run-id> --run-id <run-id>
    python scripts/rc/rc.py selftest     # synthetic job outputs, positive and negative controls

A sub-run is one CI job: scripts/rc/run-item.sh checks out the repositories it names at their locked commits and runs
the owning repository's gate scripts there. It records what ran in <dir> as tab-separated files; `collect` turns them
into <dir>/result.json and classifies it. `aggregate` reads every result.json under --results and writes
summary.json (one entry per E item), junit.xml and versions.json.

Classification, never more lenient than the product gate:
  - a sub-run with no result.json, a checkout that is not at its locked commit, a setup step that failed or a gate
    that was not reached is BLOCKED;
  - a gate with a case report is PASS only with exit 0, at least one case, every case PASS (after the item's case
    filter) and no known-blocked case; any BLOCKED case makes it BLOCKED, any FAIL case FAIL; a report that does not
    meet the gate's report.require (for example the profile it must have run in) is FAIL;
  - a case report that lacks a case named in the gate's report.requiredCases, names one more than once, or whose
    knownBlocked list differs from its BLOCKED cases flagged known-blocked is FAIL, whatever its other cases say;
  - a marker gate is PASS only with exit 0 and its marker lines in the log; exit 0 without them is BLOCKED;
  - a negative control is PASS only when it exits with its intended code and names its intended failure;
  - an item is the worst of its gates and of its blocked-by-design cases (FAIL > BLOCKED > PASS); the run is PASS only
    when every item is PASS.
Exit codes of collect and aggregate: 0 PASS, 1 FAIL, 3 BLOCKED, 2 usage or a refused lock.
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape, quoteattr

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCENARIO = os.path.join(ROOT, "scenarios", "e12-rc.json")
LOCK = os.path.join(ROOT, os.environ.get("STACK_LOCK", "stack-lock.json"))
RANK = {"PASS": 0, "BLOCKED": 1, "FAIL": 2}
REQUIRE_OPS = {"==": lambda got, want: got == want,
               "startswith": lambda got, want: isinstance(got, str) and got.startswith(want)}
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 3}
# E02's cross-link case (Tyr P4-F D0): the Mimir files Tyr received, found byte-equal in the published release.
XLINK = "E02-XLINK-SNAPSHOT-TO-SUBMISSION"
# The other cases of E02's cross-link chain, in Tyr's order: adoption, submission and five negative controls.
XLINK_OTHERS = ("E02-XLINK-ADOPTION", "E02-XLINK-SUBMISSION", "E02-XLINK-NEG-SNAPSHOT-DIGEST",
                "E02-XLINK-NEG-COUNTER-TO-MODE", "E02-XLINK-NEG-UNRELATED-WORKSPACE", "E02-XLINK-NEG-PASTED-ID",
                "E02-XLINK-NEG-MANIFEST-LESS-EXPORT")


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump(obj, path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")


def worst(results):
    return max(results, key=lambda r: RANK[r]) if results else "BLOCKED"


def read_tsv(path, width):
    rows = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if line:
                    parts = line.split("\t")
                    rows.append((parts + [""] * width)[:width])
    return rows


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- check and matrix ---------------------------------------------------------------------------------------------

def check(scenario, lock):
    """Problems that make the run meaningless before anything is fetched (empty list when none)."""
    bad = []
    for name, r in sorted(lock.get("repos", {}).items()):
        if not re.fullmatch(r"[0-9a-f]{40}", r.get("commit") or ""):
            bad.append("lock: %s commit %r is not a full 40-character SHA" % (name, r.get("commit")))
    for name, ref in sorted(lock.get("images", {}).items()):
        if not re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", ref or ""):
            bad.append("lock: image %s %r is not pinned by digest" % (name, ref))
    subs = scenario["subRuns"]
    used = set()
    ids = [i["id"] for i in scenario["items"]]
    want = ["E%02d" % n for n in range(1, 12)]
    if ids != want:
        bad.append("scenario: items are %s, expected %s in order" % (ids, want))
    for item in scenario["items"]:
        if not item.get("subRuns"):
            bad.append("scenario: %s has no sub-run" % item["id"])
        for s in item.get("subRuns", []):
            used.add(s)
            if s not in subs:
                bad.append("scenario: %s names an undefined sub-run %s" % (item["id"], s))
        fa = (item.get("fixedArm") or {}).get("subRun")
        if fa and fa not in item.get("subRuns", []):
            bad.append("scenario: %s names fixed arm %s, which is not one of its sub-runs" % (item["id"], fa))
        for sid, rx in (item.get("caseFilter") or {}).items():
            gates = [g["id"] for s in item["subRuns"] for g in subs.get(s, {}).get("gates", [])]
            if sid not in gates:
                bad.append("scenario: %s filters gate %s, which none of its sub-runs runs" % (item["id"], sid))
            re.compile(rx)
    gate_ids = set()
    for sid, s in subs.items():
        if sid not in used:
            bad.append("scenario: sub-run %s belongs to no item" % sid)
        for r in s.get("repos", []):
            if r not in lock.get("repos", {}):
                bad.append("scenario: %s needs %s, which the lock does not name" % (sid, r))
        for k in s.get("images", []):
            if k not in lock.get("images", {}):
                bad.append("scenario: %s needs image %s, which the lock does not name" % (sid, k))
        if not s.get("gates"):
            bad.append("scenario: %s runs no gate" % sid)
        for g in s.get("gates", []):
            if g["id"] in gate_ids:
                bad.append("scenario: gate id %s used twice" % g["id"])
            gate_ids.add(g["id"])
            if g["report"]["kind"] not in ("cases", "marker", "negative-control", "json"):
                bad.append("scenario: gate %s has an unknown report kind" % g["id"])
            for k in ("pass", "also"):
                if g["report"].get(k):
                    re.compile(g["report"][k])
            for req in g["report"].get("require") or []:
                if len(req) != 3 or req[1] not in REQUIRE_OPS:
                    bad.append("scenario: gate %s has a bad report.require entry %r" % (g["id"], req))
            rc_ids = g["report"].get("requiredCases")
            if rc_ids is not None and (g["report"]["kind"] != "cases" or not rc_ids or len(set(rc_ids)) != len(rc_ids)
                                       or not all(isinstance(x, str) and x for x in rc_ids)):
                bad.append("scenario: gate %s has a bad report.requiredCases (a cases report, unique non-empty ids)"
                           % g["id"])
    for a in scenario.get("imageAliases", []):
        if a["lockImage"] not in lock.get("images", {}):
            bad.append("scenario: alias %s names image %s, which the lock does not name" % (a["tag"], a["lockImage"]))
    return bad


def matrix(scenario):
    inc = []
    for sid, s in scenario["subRuns"].items():
        inc.append({"subrun": sid, "java": s["java"], "python": s.get("python", "3.13"), "maven": s.get("maven", ""),
                    "timeout": int(s["timeoutMinutes"])})
    return {"include": inc}


# ---- classification -----------------------------------------------------------------------------------------------

def norm_cases(summary):
    out = []
    for c in summary.get("cases") or []:
        cid = c.get("caseId") or c.get("id")
        res = c.get("result") or c.get("status")
        out.append({"caseId": cid, "result": res if res in RANK else "BLOCKED",
                    "reason": c.get("skipReason") or c.get("failReason") or c.get("actual"),
                    "knownBlocked": bool(c.get("knownBlocked"))})
    return out


def broken_contract(rep, summary):
    """How a case report breaks its contract: a required case missing or repeated, or a knownBlocked list that is not
    the set of BLOCKED cases flagged known-blocked (empty list when it keeps it). Checked before any case filter."""
    cases = norm_cases(summary)
    ids = [c["caseId"] for c in cases]
    out = []
    for cid in rep.get("requiredCases") or []:
        n = ids.count(cid)
        if n != 1:
            out.append("required case %s %s" % (cid, "missing" if n == 0 else "reported %d times" % n))
    listed = summary.get("knownBlocked")
    if listed is not None:
        flagged = sorted(c["caseId"] for c in cases if c["result"] == "BLOCKED" and c["knownBlocked"])
        if not isinstance(listed, list) or sorted(listed) != flagged:
            out.append("knownBlocked %r is not the BLOCKED cases flagged known-blocked %r" % (listed, flagged))
    return out


def unmet(rep, summary):
    """report.require entries [path, op, value] the gate's own report does not meet."""
    out = []
    for path, op, want in rep.get("require") or []:
        got = json_path(summary, path)
        if not REQUIRE_OPS[op](got, want):
            out.append("%s %s %r (got %r)" % (path, op, want, got))
    return out


def json_path(d, path):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def classify_gate(gate, rec, base, case_filter=None):
    """One gate of a sub-run -> {result, reason, counts, cases?}. rec is the gate's entry in result.json."""
    rep = gate["report"]
    out = {"gate": gate["id"], "owner": gate.get("owner"), "script": gate.get("script"), "exitCode": None,
           "productReport": None, "counts": None}
    if rec is None:
        return dict(out, result="BLOCKED", reason="not reached")
    out["exitCode"] = rec.get("exitCode")
    if rec.get("status") == "BLOCKED":
        return dict(out, result="BLOCKED", reason=rec.get("reason") or "blocked before the gate ran")
    code = rec.get("exitCode")
    log_lines = []
    if rec.get("log") and os.path.isfile(os.path.join(base, rec["log"])):
        with open(os.path.join(base, rec["log"]), encoding="utf-8", errors="replace") as f:
            log_lines = [l.rstrip("\r\n") for l in f]

    def has(rx):
        r = re.compile(rx)
        return next((l for l in log_lines if r.search(l)), None)

    kind = rep["kind"]
    if kind == "marker":
        if code != 0:
            return dict(out, result="FAIL" if code == 1 else "BLOCKED", reason="exit %s" % code)
        for k in ("pass", "also"):
            if rep.get(k) and not has(rep[k]):
                return dict(out, result="BLOCKED", reason="exit 0 without the line /%s/ in the log" % rep[k])
        return dict(out, result="PASS", reason=has(rep["pass"]))
    if kind == "negative-control":
        hit = has(rep["pass"])
        if code == rep["exit"] and hit:
            return dict(out, result="PASS", reason="failed as intended: " + hit)
        if code == 0:
            return dict(out, result="FAIL", reason="the control passed (exit 0): the defect was not detected")
        return dict(out, result="FAIL", reason="exit %s, expected %s with /%s/" % (code, rep["exit"], rep["pass"]))
    # kinds with a report file
    rel = (rec.get("reports") or {}).get(rep["summary"])
    out["productReport"] = rel
    if not rel or not os.path.isfile(os.path.join(base, rel)):
        why = "no %s from the gate (exit %s)" % (rep["summary"], code)
        return dict(out, result="FAIL" if code == 1 else "BLOCKED", reason=why)
    try:
        summary = load(os.path.join(base, rel))
    except ValueError as e:
        return dict(out, result="BLOCKED", reason="unreadable %s: %s" % (rep["summary"], e))
    if kind == "json":
        probs = []
        for path, op, want in rep["expect"]:
            got = json_path(summary, path)
            ok = (got == want) if op == "==" else (isinstance(got, (int, float)) and got > want) if op == ">" else \
                (got == json_path(summary, want)) if op == "==field" else False
            if not ok:
                probs.append("%s %s %s (got %r)" % (path, op, want, got))
        out["counts"] = {k: summary.get(k) for k in ("cases", "passed", "failed", "outcome") if k in summary}
        if code != 0:
            return dict(out, result="FAIL" if code == 1 or probs else "BLOCKED",
                        reason="exit %s%s" % (code, "; " + "; ".join(probs) if probs else ""))
        if probs:
            return dict(out, result="FAIL", reason="; ".join(probs))
        return dict(out, result="PASS", reason="exit 0; " + ", ".join("%s=%s" % kv for kv in out["counts"].items()))
    # kind == "cases"
    broken = broken_contract(rep, summary)
    if broken:
        return dict(out, result="FAIL", reason="the report breaks its case contract: " + "; ".join(broken))
    cases = norm_cases(summary)
    if case_filter:
        rx = re.compile(case_filter)
        cases = [c for c in cases if rx.search(c["caseId"] or "")]
    counts = {r: sum(1 for c in cases if c["result"] == r) for r in ("PASS", "FAIL", "BLOCKED")}
    out["counts"] = dict(counts, total=len(cases))
    out["cases"] = cases
    blocked = [c for c in cases if c["result"] == "BLOCKED"]
    known = [c["caseId"] for c in blocked if c["knownBlocked"]] or list(summary.get("knownBlocked") or [])
    out["knownBlocked"] = known
    if counts["FAIL"]:
        return dict(out, result="FAIL", reason="FAIL: " + ", ".join(c["caseId"] for c in cases if c["result"] == "FAIL"))
    if not cases:
        return dict(out, result="BLOCKED", reason="no case%s in the report (exit %s)" % (
            " matches /%s/" % case_filter if case_filter else "", code))
    if blocked:
        return dict(out, result="BLOCKED", reason="BLOCKED: " + ", ".join(
            "%s%s" % (c["caseId"], " (known-blocked)" if c["caseId"] in known else "") for c in blocked))
    if code != 0:
        return dict(out, result="FAIL" if code == 1 else "BLOCKED",
                    reason="exit %s although every %scase is PASS" % (code, "selected " if case_filter else ""))
    probs = unmet(rep, summary)
    if probs:
        return dict(out, result="FAIL", reason="the report does not meet report.require: " + "; ".join(probs))
    if summary.get("result") not in (None, "PASS"):
        return dict(out, result="BLOCKED", reason="the report says %s" % summary.get("result"))
    return dict(out, result="PASS", reason="%d/%d cases PASS" % (counts["PASS"], len(cases)))


def classify_subrun(scenario, lock, sid, result, base, case_filters=None):
    """-> (result, reason, [gate classifications]) for one sub-run's result.json (None when the job left none)."""
    s = scenario["subRuns"][sid]
    if result is None:
        return "BLOCKED", "no result.json: the job did not run, was cancelled or uploaded nothing", [
            classify_gate(g, None, base) for g in s["gates"]]
    mixed = []
    for name in s["repos"]:
        r = (result.get("versions") or {}).get("repos", {}).get(name)
        want = lock["repos"][name]["commit"]
        if not r or r.get("checkedOut") != want:
            mixed.append("%s at %s, locked %s" % (name, (r or {}).get("checkedOut"), want))
    gates = []
    recs = {g["id"]: g for g in result.get("gates", [])}
    for g in s["gates"]:
        if mixed:
            gates.append(dict(classify_gate(g, None, base), result="BLOCKED",
                              reason="not at the locked commits: " + "; ".join(mixed)))
            continue
        rec = recs.get(g["id"])
        if rec is None and result.get("stopReason"):
            rec = {"status": "BLOCKED", "reason": "not reached: " + result["stopReason"]}
        gates.append(classify_gate(g, rec, base, (case_filters or {}).get(g["id"])))
    res = worst([g["result"] for g in gates])
    reason = "; ".join("%s %s: %s" % (g["result"], g["gate"], g["reason"]) for g in gates if g["result"] != "PASS")
    return res, reason or "every gate PASS", gates


# ---- collect (inside a job) ---------------------------------------------------------------------------------------

def git(d, *args):
    try:
        return subprocess.run(["git", "-C", d] + list(args), capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return None


def images_file(path):
    out = []
    for repo, tag, digest, iid in read_tsv(path, 4):
        out.append({"repository": repo, "tag": tag, "digest": digest, "id": iid})
    return out


def collect(scenario, lock, sid, out, src, stop):
    s = scenario["subRuns"][sid]
    repos = {}
    for name in s["repos"]:
        d = os.path.join(src, name)
        head = git(d, "rev-parse", "HEAD")
        st = git(d, "status", "--porcelain", "--untracked-files=no")
        repos[name] = {"locked": lock["repos"][name]["commit"], "checkedOut": head,
                       "matchesLock": head == lock["repos"][name]["commit"],
                       "dirtyTrackedFiles": None if st is None else [l[3:] for l in st.splitlines() if l.strip()]}
    gates = []
    reports = {}
    for gid, rel in read_tsv(os.path.join(out, "reports.tsv"), 2):
        reports.setdefault(gid, {})[os.path.basename(rel)] = rel
    for gid, status, code, log, reason in read_tsv(os.path.join(out, "gates.tsv"), 5):
        gates.append({"id": gid, "status": status, "exitCode": int(code) if code.lstrip("-").isdigit() else None,
                      "log": log or None, "reason": reason or None, "reports": reports.get(gid, {})})
    steps = [{"step": n, "exitCode": int(c) if c.lstrip("-").isdigit() else None, "log": l}
             for n, c, l in read_tsv(os.path.join(out, "steps.tsv"), 3)]
    extra = {k: v for k, v in read_tsv(os.path.join(out, "extra.tsv"), 2)}
    before = images_file(os.path.join(out, "images-before.tsv"))
    after = images_file(os.path.join(out, "images-after.tsv"))
    seen = {(i["repository"], i["tag"], i["id"]) for i in before}
    result = {
        "subRun": sid, "items": [i["id"] for i in scenario["items"] if sid in i["subRuns"]],
        "runId": os.environ.get("RC_RUN_ID"), "attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1),
        "job": os.environ.get("GITHUB_JOB"), "startedAt": extra.pop("startedAt", None),
        "finishedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stopReason": stop or None, "steps": steps, "gates": gates, "extra": extra,
        "versions": {"repos": repos, "lockSha256": sha256_file(LOCK), "imagesAddedByRun": [
            i for i in after if (i["repository"], i["tag"], i["id"]) not in seen], "imagesAfterRun": after,
            "java": extra.get("java"), "python": extra.get("python"), "maven": extra.get("maven")},
    }
    dump(result, os.path.join(out, "result.json"))
    res, reason, gl = classify_subrun(scenario, lock, sid, result, out)
    for g in gl:
        print("[RC] %s %s/%s: %s" % (g["result"], sid, g["gate"], g["reason"]))
    print("[RC] %s %s" % (res, sid))
    return EXIT[res]


# ---- aggregate ----------------------------------------------------------------------------------------------------

def find_results(root):
    found = {}
    for p in sorted(glob.glob(os.path.join(root, "**", "result.json"), recursive=True)):
        try:
            r = load(p)
        except ValueError:
            continue
        sid = r.get("subRun")
        if sid:
            found.setdefault(sid, []).append((r, os.path.dirname(p)))
    for sid in found:
        found[sid].sort(key=lambda x: x[0].get("attempt") or 1)
    return found


def aggregate(scenario, lock, results_dir, out, run_id, integration_commit=None):
    found = find_results(results_dir)
    unknown = sorted(set(found) - set(scenario["subRuns"]))
    sub = {}
    for sid in scenario["subRuns"]:
        attempts = found.get(sid, [])
        eff, base = attempts[-1] if attempts else (None, None)
        res, reason, _ = classify_subrun(scenario, lock, sid, eff, base or results_dir)
        sub[sid] = {"result": res, "reason": reason, "record": eff, "base": base,
                    "attempts": [{"attempt": r.get("attempt") or 1,
                                  "result": classify_subrun(scenario, lock, sid, r, b)[0]} for r, b in attempts]}
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    items = []
    for item in scenario["items"]:
        filters = item.get("caseFilter") or {}
        subruns, results, blocked_cases = [], [], []
        for sid in item["subRuns"]:
            s = sub[sid]
            res, reason, gates = classify_subrun(scenario, lock, sid, s["record"], s["base"] or results_dir, filters)
            if s["base"]:
                dest = os.path.join(out, "items", sid)
                if not os.path.isdir(dest):
                    shutil.copytree(s["base"], dest)
            for g in gates:
                if g.get("productReport"):
                    g["productReport"] = "items/%s/%s" % (sid, g["productReport"])
                for c in g.get("cases") or []:
                    if c["result"] == "BLOCKED":
                        blocked_cases.append({"caseId": c["caseId"], "subRun": sid, "gate": g["gate"],
                                              "knownBlocked": c["caseId"] in (g.get("knownBlocked") or []),
                                              "reason": c["reason"]})
                g.pop("cases", None)
            results.append(res)
            subruns.append({"subRun": sid, "result": res, "reason": reason, "attempts": s["attempts"],
                            "gates": gates})
        checks = []
        se = item.get("sameExtra")
        if se:
            vals = {sid: ((sub[sid]["record"] or {}).get("extra") or {}).get(se["key"]) for sid in se["subRuns"]}
            if any(v is None for v in vals.values()):
                checks.append({"check": "same " + se["key"], "result": "BLOCKED", "values": vals,
                               "reason": "a sub-run recorded no " + se["key"]})
            elif len(set(vals.values())) != 1:
                checks.append({"check": "same " + se["key"], "result": "FAIL", "values": vals,
                               "reason": "the sub-runs recorded different values: " + se["why"]})
            else:
                checks.append({"check": "same " + se["key"], "result": "PASS", "values": vals, "reason": se["why"]})
            results.append(checks[-1]["result"])
        for b in item.get("blockedByDesign") or []:
            blocked_cases.append({"caseId": b["case"], "subRun": None, "gate": None, "knownBlocked": False,
                                  "blockedByDesign": True, "reason": b["reason"]})
            results.append("BLOCKED")
        res = worst(results)
        reasons = [s["subRun"] + ": " + s["reason"] for s in subruns if s["result"] != "PASS"] + \
            [c["check"] + ": " + c["reason"] for c in checks if c["result"] != "PASS"] + \
            ["%s blocked by design: %s" % (b["case"], b["reason"]) for b in item.get("blockedByDesign") or []]
        items.append({"item": item["id"], "projects": item.get("projects"), "judgement": item["judgement"],
                      "result": res, "reason": "; ".join(reasons) or "every sub-run PASS",
                      "blockedCases": blocked_cases, "checks": checks, "subRuns": subruns})
    counts = {r: sum(1 for i in items if i["result"] == r) for r in ("PASS", "FAIL", "BLOCKED")}
    result = "PASS" if counts["PASS"] == len(items) else ("FAIL" if counts["FAIL"] else "BLOCKED")
    retried = [sid for sid, s in sub.items() if len(s["attempts"]) > 1]
    summary = {"scenario": scenario["id"], "title": scenario["title"], "runId": run_id, "result": result,
               "counts": counts, "total": len(items),
               "rule": "PASS only when every E item is PASS; a missing, skipped or blocked item is never PASS",
               "knownBlocked": [dict(c, item=i["item"]) for i in items for c in i["blockedCases"] if c["knownBlocked"]],
               "blockedByDesign": [dict(c, item=i["item"]) for i in items for c in i["blockedCases"]
                                   if c.get("blockedByDesign")],
               "subRunsWithMoreThanOneAttempt": retried, "unknownSubRuns": unknown, "items": items}
    dump(summary, os.path.join(out, "summary.json"))

    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<testsuite name=%s tests="%d" failures="%d" errors="%d" skipped="0">'
             % (quoteattr(scenario["id"]), len(items), counts["FAIL"], counts["BLOCKED"])]
    for i in items:
        lines.append('  <testcase classname=%s name=%s>' % (quoteattr(scenario["id"]), quoteattr(i["item"])))
        if i["result"] == "FAIL":
            lines.append('    <failure message=%s>%s</failure>' % (quoteattr(i["reason"][:400]), escape(i["judgement"])))
        elif i["result"] == "BLOCKED":
            lines.append('    <error type="BLOCKED" message=%s/>' % quoteattr(i["reason"][:400]))
        lines.append('    <system-out>%s</system-out>' % escape(
            "\n".join("%s %s: %s" % (s["result"], s["subRun"], s["reason"]) for s in i["subRuns"])))
        lines.append('  </testcase>')
    lines.append('</testsuite>')
    with open(os.path.join(out, "junit.xml"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    lock_digests = {ref.split("@", 1)[1]: (k, ref) for k, ref in lock.get("images", {}).items()}
    per_sub, images, mismatches = {}, {}, []
    for sid, s in sub.items():
        rec = s["record"]
        if rec is None:
            per_sub[sid] = None
            continue
        v = rec.get("versions") or {}
        per_sub[sid] = {"attempt": rec.get("attempt"), "repos": v.get("repos"), "java": v.get("java"),
                        "python": v.get("python"), "maven": v.get("maven"), "extra": rec.get("extra")}
        for name, r in (v.get("repos") or {}).items():
            if not r.get("matchesLock"):
                mismatches.append({"subRun": sid, "repo": name, "locked": r.get("locked"), "checkedOut": r.get("checkedOut")})
        for im in v.get("imagesAddedByRun") or []:
            key = "%s:%s@%s" % (im["repository"], im["tag"], im["digest"])
            hit = lock_digests.get(im["digest"])
            e = images.setdefault(key, {"repository": im["repository"], "tag": im["tag"], "digest": im["digest"],
                                        "imageId": im["id"], "lockImage": hit[0] if hit else None,
                                        "inLock": bool(hit), "subRuns": []})
            e["subRuns"].append(sid)
    fixed = {}
    for item in scenario["items"]:
        fa = item.get("fixedArm")
        if not fa:
            continue
        rec = sub[fa["subRun"]]["record"]
        ex = (rec or {}).get("extra") or {}
        fixed["%sFixedArm" % item["id"].lower()] = {
            "item": item["id"], "subRun": fa["subRun"], "why": fa["why"], "recorded": rec is not None,
            "baselineLock": ex.get("e09FixedArm:baselineLock"), "baselineLockSha256": ex.get("e09FixedArm:baselineLockSha256"),
            "commits": {k.split(":", 1)[1]: v for k, v in ex.items()
                        if k.startswith("e09FixedArm:") and k.split(":", 1)[1] in ("bifrost", "muninn")}}
    dump(dict({"runId": run_id, "integration": {"commit": integration_commit},
          "lock": lock, "lockSha256": sha256_file(LOCK),
          "mixedVersions": mismatches,
          "images": sorted(images.values(), key=lambda e: (not e["inLock"], e["repository"], e["tag"])),
          "imagesOutsideLock": sorted({"%s:%s@%s" % (e["repository"], e["tag"], e["digest"])
                                       for e in images.values() if not e["inLock"]}),
          "note": "images: those each job pulled or built during its run (before/after snapshots of docker images); "
                  "inLock compares the digest with stack-lock.json. A product compose file that names a tag gets the "
                  "lock's digest under that tag (scenarios/e12-rc.json imageAliases) before its gate starts.",
          "subRuns": per_sub}, **fixed),
         os.path.join(out, "versions.json"))
    print("[RC] %s %s: %d PASS, %d FAIL, %d BLOCKED of %d items; report %s" % (
        result, run_id, counts["PASS"], counts["FAIL"], counts["BLOCKED"], len(items), out))
    for i in items:
        print("[RC] %-7s %s: %s" % (i["result"], i["item"], i["reason"]))
    return EXIT[result]


# ---- selftest -----------------------------------------------------------------------------------------------------

def synth(scenario, lock, root, sid, mutate=None):
    """A result.json for sub-run sid whose gates all pass, written under root/rc-<sid>-1/."""
    s = scenario["subRuns"][sid]
    d = os.path.join(root, "rc-%s-1" % sid)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    gates = []
    for g in s["gates"]:
        rep = g["report"]
        log = "logs/gate-%s.log" % g["id"]
        lines = ["synthetic"]
        rec = {"id": g["id"], "status": "ran", "exitCode": 0, "log": log, "reason": None, "reports": {}}
        if rep["kind"] == "marker":
            lines += [{"^\\[GATE\\] PASS run-p2-regression-gate\\.sh": "[GATE] PASS run-p2-regression-gate.sh",
                       "^\\[GATE\\] PASS run-mimir-gate\\.sh": "[GATE] PASS run-mimir-gate.sh"}.get(rep["pass"], "")]
            lines += ["[GATE] tests=12 skipped=0 failures=0 errors=0", "[HST] RESULT status=PASS cases=14",
                      "[RC] PASS candidate lock names the locked Bifrost and Muninn commits",
                      "[RC] PASS fixed-arm jars match the baseline lock (live/stack-lock.json)",
                      "[RC] PASS BridgeCoreTest tests=9 failures=0 errors=0 skipped=0 noDevice=passed",
                      "[RC] check-control-report exit 0"]
        elif rep["kind"] == "negative-control":
            rec["exitCode"] = rep["exit"]
            m = re.match(r"^\^(.*)$", rep["pass"])
            lines.append(re.sub(r"\\(.)", r"\1", m.group(1)) + "x")
        else:
            rel = "product/%s/%s" % (g["id"], rep["summary"])
            os.makedirs(os.path.join(d, os.path.dirname(rel)), exist_ok=True)
            if rep["kind"] == "json":
                body = {"cases": 9, "passed": 9, "failed": 0} if rep["summary"] == "summary.json" else \
                    {"outcome": "passed", "mode": "candidate"}
            else:
                ids = ["E07-a", "gate-H3", "E08-b", "gate-T1"] if g["id"] == "e07-e08-outbound" else \
                    rep.get("requiredCases") or ["PRE-1", "CASE-1"]
                body = {"result": "PASS", "cases": [{"caseId": c, "result": "PASS"} for c in ids]}
                for path, op, want in rep.get("require") or []:
                    body[path] = want if op == "==" else want + " (synthetic)"
                if g["id"] == "e02":
                    # Tyr's E02 gate now that it checks the cross-link (P4-F D0): every required case, the cross-link
                    # chain included, reported once and PASS, and an empty knownBlocked list.
                    body["knownBlocked"] = []
            dump(body, os.path.join(d, rel))
            rec["reports"] = {rep["summary"]: rel}
        with open(os.path.join(d, log), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        gates.append(rec)
    extra = {"referenceSha256": "ab" * 32} if "f106" in sid else {}
    if sid == "e09-forseti-f101-pinned":
        extra = {"e09FixedArm:baselineLock": "live/stack-lock.json", "e09FixedArm:baselineLockSha256": "ef" * 32,
                 "e09FixedArm:bifrost": "a405cb60ff032f5d870b35106fe2dbbca78c1552",
                 "e09FixedArm:muninn": "ef2e6865396b5ab12fa150c75fd75594406be2e2"}
    r = {"subRun": sid, "attempt": 1, "stopReason": None, "steps": [], "gates": gates, "extra": extra,
         "versions": {"repos": {n: {"locked": lock["repos"][n]["commit"], "checkedOut": lock["repos"][n]["commit"],
                                    "matchesLock": True, "dirtyTrackedFiles": []} for n in s["repos"]},
                      "imagesAddedByRun": [{"repository": "hivemq/hivemq-ce", "tag": "latest",
                                            "digest": lock["images"]["hivemq-ce"].split("@")[1], "id": "sha256:x"}]}}
    if mutate:
        mutate(r, d)
    dump(r, os.path.join(d, "result.json"))
    return d


def selftest():
    scenario, lock = load(SCENARIO), load(LOCK)
    failures = []

    def run_case(name, scen, build, want_result, want_items):
        tmp = tempfile.mkdtemp(prefix="rc-selftest-")
        try:
            res_dir, out = os.path.join(tmp, "collected"), os.path.join(tmp, "report")
            build(scen, res_dir)
            with open(os.devnull, "w") as dn:
                saved = sys.stdout
                sys.stdout = dn
                try:
                    code = aggregate(scen, lock, res_dir, out, "selftest-" + name)
                finally:
                    sys.stdout = saved
            summ = load(os.path.join(out, "summary.json"))
            summ["_versions"] = load(os.path.join(out, "versions.json"))
            got = {i["item"]: i["result"] for i in summ["items"]}
            ok = summ["result"] == want_result and code == EXIT[want_result] and \
                all(got[k] == v for k, v in want_items.items())
            for f in ("summary.json", "junit.xml", "versions.json"):
                ok = ok and os.path.isfile(os.path.join(out, f))
            print("[RC-SELFTEST] %s %s: result %s (exit %d); %s" % (
                "ok  " if ok else "FAIL", name, summ["result"], code,
                ", ".join("%s=%s" % (k, got[k]) for k in sorted(want_items))))
            if not ok:
                failures.append(name)
            return summ
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def all_pass(scen, root, skip=(), **mut):
        for sid in scen["subRuns"]:
            if sid not in skip:
                synth(scen, lock, root, sid, mut.get(sid))

    # Positive control of the aggregator itself: with no blocked-by-design case, every synthetic job passing (E02's
    # cross-link chain included, nothing known-blocked) gives PASS. An aggregator that never says PASS fails here.
    clean = json.loads(json.dumps(scenario))
    for i in clean["items"]:
        i.pop("blockedByDesign", None)
    run_case("positive", clean, all_pass, "PASS", {"E%02d" % n: "PASS" for n in range(1, 12)})

    def e02_summary(edit):
        def mutate(r, d):
            p = os.path.join(d, r["gates"][0]["reports"]["summary.json"])
            b = load(p)
            edit(b)
            dump(b, p)
        return mutate

    # The real scenario with every job passing: PASS, with no known-blocked case. E02's cross-link is checked for real
    # (Tyr P4-F D0), so nothing keeps the run from PASS.
    summ = run_case("as-planned", scenario, all_pass, "PASS", {"E%02d" % n: "PASS" for n in range(1, 12)})
    if summ["knownBlocked"]:
        failures.append("as-planned: known-blocked cases listed")
        print("[RC-SELFTEST] FAIL as-planned: knownBlocked is %s" % summ["knownBlocked"])
    v = summ["_versions"]
    fa = v.get("e09FixedArm") or {}
    if v["mixedVersions"] or v["imagesOutsideLock"] or sorted(fa.get("commits", {})) != ["bifrost", "muninn"] \
            or not fa.get("baselineLockSha256") or summ["blockedByDesign"]:
        failures.append("as-planned: versions.json")
        print("[RC-SELFTEST] FAIL as-planned: versions.json mixed=%s outside=%s e09FixedArm=%s blockedByDesign=%s"
              % (v["mixedVersions"], v["imagesOutsideLock"], fa, summ["blockedByDesign"]))
    else:
        print("[RC-SELFTEST] ok   as-planned versions.json: e09FixedArm %s, no mixed versions, no image outside the lock"
              % ", ".join("%s %s" % (k, c[:7]) for k, c in sorted(fa["commits"].items())))

    # Negative: one item FAILs (a case of E05), one item has no job output at all (E10).
    def e05_fail(r, d):
        p = os.path.join(d, r["gates"][0]["reports"]["summary.json"])
        b = load(p)
        b["cases"][1]["result"] = "FAIL"
        dump(b, p)
        r["gates"][0]["exitCode"] = 1
    run_case("fail-and-missing", scenario, lambda s, d: all_pass(s, d, skip=("e10-huginn-seam",), **{"e05-hermod-r2-ncmd": e05_fail}),
             "FAIL", {"E05": "FAIL", "E10": "BLOCKED", "E01": "PASS"})

    # Negative: only a missing item (no FAIL anywhere) is BLOCKED, never PASS.
    run_case("missing-only", clean, lambda s, d: all_pass(s, d, skip=("e11",)), "BLOCKED",
             {"E11": "BLOCKED", "E10": "PASS"})

    # Negative: a checkout that is not the locked commit blocks its item even though its gate passed.
    def mixed(r, d):
        r["versions"]["repos"]["bifrost"]["checkedOut"] = "0" * 40
        r["versions"]["repos"]["bifrost"]["matchesLock"] = False
    run_case("mixed-version", clean, lambda s, d: all_pass(s, d, **{"e10-huginn-seam": mixed}),
             "BLOCKED", {"E10": "BLOCKED"})

    # Negative: exit 0 without the pass marker (a gate that skipped) is BLOCKED, not PASS.
    def no_marker(r, d):
        with open(os.path.join(d, r["gates"][0]["log"]), "w", encoding="utf-8") as f:
            f.write("[HS] SKIP: no capture\n[HST] RESULT status=BLOCKED\n")
    run_case("exit0-no-marker", clean, lambda s, d: all_pass(s, d, **{"e10-huginn-seam": no_marker}),
             "BLOCKED", {"E10": "BLOCKED"})

    # Negative: a negative control that passes (exit 0) is a FAIL of its item.
    def control_passed(r, d):
        r["gates"][0]["exitCode"] = 0
    run_case("control-passed", clean, lambda s, d: all_pass(s, d, **{"e06-vor-nc-overlap": control_passed}),
             "FAIL", {"E06": "FAIL"})

    # Negative: the F1-06 controls registered different references.
    def other_ref(r, d):
        r["extra"]["referenceSha256"] = "cd" * 32
    run_case("reference-differs", clean, lambda s, d: all_pass(s, d, **{"e09-forseti-f106-drop-cut-both": other_ref}),
             "FAIL", {"E09": "FAIL"})

    # Negative: E07's cases pass but an E08 case fails in the same gate run: E08 FAIL, E07 FAIL (gate exit 1).
    def e08_fail(r, d):
        p = os.path.join(d, r["gates"][0]["reports"]["summary.json"])
        b = load(p)
        b["cases"][2]["result"] = "FAIL"
        dump(b, p)
        r["gates"][0]["exitCode"] = 1
    run_case("shared-gate", clean, lambda s, d: all_pass(s, d, **{"e07-e08-hermod-outbound": e08_fail}),
             "FAIL", {"E07": "FAIL", "E08": "FAIL"})

    # Negative: E07/E08's gate passed every case but ran in the unsigned-direct profile (or as a control, or its
    # profile check did not pass): the report does not meet report.require, so E07 and E08 are FAIL.
    def summary_set(**kv):
        def mutate(r, d):
            p = os.path.join(d, r["gates"][0]["reports"]["summary.json"])
            b = load(p)
            b.update(kv)
            dump(b, p)
        return mutate
    for name, kv in (("e07-unsigned-profile", {"profile": "unsigned-direct", "profileCheck": "not applicable (unsigned-direct)"}),
                     ("e07-control-run", {"control": "attestation-off"}),
                     ("e07-profile-check-refused", {"profileCheck": "FAIL: HERMOD_REQUIRE_ATTESTATION is 0"})):
        run_case(name, clean, lambda s, d, kv=kv: all_pass(s, d, **{"e07-e08-hermod-outbound": summary_set(**kv)}),
                 "FAIL", {"E07": "FAIL", "E08": "FAIL"})

    # Negative: E02's report breaks its case contract while every case it does name passes or is known-blocked: the
    # cross-link case is missing, one of the other cross-link cases (adoption, submission, a negative control) is
    # missing, a case is reported twice, or the knownBlocked list differs from the BLOCKED cases flagged known-blocked
    # (the blocked cross-link left out, or the passing cross-link listed). Each makes E02 FAIL, so a gate that silently
    # drops a cross-link case can never let the run PASS.
    def drop(cid):
        def edit(b):
            b["cases"] = [c for c in b["cases"] if c.get("caseId") != cid]
        return edit

    def repeat_case(b):
        b["cases"].append(dict(b["cases"][0]))

    def block_link(listed):
        def edit(b):
            for c in b["cases"]:
                if c.get("caseId") == XLINK:
                    c.update(result="BLOCKED", skipReason="Tyr P4-F D not implemented", knownBlocked=True)
            b["knownBlocked"] = listed
        return edit

    def list_passing_link(b):
        b["knownBlocked"] = [XLINK]
    for name, edit in [("e02-link-missing", drop(XLINK))] + \
            [("e02-missing-" + cid, drop(cid)) for cid in XLINK_OTHERS] + \
            [("e02-case-repeated", repeat_case), ("e02-known-list-differs", block_link([])),
             ("e02-known-list-names-passing-link", list_passing_link)]:
        run_case(name, scenario, lambda s, d, edit=edit: all_pass(s, d, **{"e02-tyr": e02_summary(edit)}),
                 "FAIL", {"E02": "FAIL"})

    # Negative: the known-blocked cross-link returns. Tyr's gate reports it BLOCKED, flagged and listed known-blocked
    # (a consistent list), and itself says PASS with exit 0, as it does for a listed known-blocked case: E02 and the run
    # are BLOCKED, never PASS, and the case is listed as known-blocked.
    summ = run_case("e02-known-blocked-returns", scenario,
                    lambda s, d: all_pass(s, d, **{"e02-tyr": e02_summary(block_link([XLINK]))}),
                    "BLOCKED", dict({"E%02d" % n: "PASS" for n in range(1, 12)}, E02="BLOCKED"))
    if [c["caseId"] for c in summ["knownBlocked"]] != [XLINK]:
        failures.append("e02-known-blocked-returns: %s not listed as known-blocked" % XLINK)
        print("[RC-SELFTEST] FAIL e02-known-blocked-returns: knownBlocked is %s" % summ["knownBlocked"])

    # Negative: a gate that stopped before writing its report (exit 3) is BLOCKED.
    def no_report(r, d):
        os.remove(os.path.join(d, r["gates"][0]["reports"]["summary.json"]))
        r["gates"][0]["exitCode"] = 3
    run_case("no-report", clean, lambda s, d: all_pass(s, d, **{"e03-muninn": no_report}),
             "BLOCKED", {"E03": "BLOCKED"})

    print("[RC-SELFTEST] %s: %d failure(s)" % ("PASS" if not failures else "FAIL", len(failures)))
    return 0 if not failures else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("check")
    sp.add_parser("matrix")
    sp.add_parser("selftest")
    c = sp.add_parser("collect")
    c.add_argument("--subrun", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--src", default=os.path.join(ROOT, os.environ.get("WORK_DIR", "work"), "src"))
    c.add_argument("--stop", default="")
    a = sp.add_parser("aggregate")
    a.add_argument("--results", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--run-id", required=True)
    a.add_argument("--integration-commit")
    args = ap.parse_args()
    scenario, lock = load(SCENARIO), load(LOCK)
    if args.cmd == "check":
        bad = check(scenario, lock)
        for b in bad:
            print("[RC] refused: " + b)
        print("[RC] %s: %d items, %d sub-runs, %d repositories, %d images" % (
            "lock and scenario agree" if not bad else "refused", len(scenario["items"]), len(scenario["subRuns"]),
            len(lock["repos"]), len(lock["images"])))
        return 2 if bad else 0
    if args.cmd == "matrix":
        print(json.dumps(matrix(scenario), separators=(",", ":")))
        return 0
    if args.cmd == "selftest":
        return selftest()
    if args.cmd == "collect":
        if args.subrun not in scenario["subRuns"]:
            print("[RC] unknown sub-run %s" % args.subrun)
            return 2
        return collect(scenario, lock, args.subrun, args.out, args.src, args.stop)
    return aggregate(scenario, lock, args.results, args.out, args.run_id, args.integration_commit)


if __name__ == "__main__":
    sys.exit(main())
