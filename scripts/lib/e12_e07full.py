"""S4/e07-full verdict: hermod's own outbound-emit gate (scripts/run-outbound-emit-gate.sh) in its signed profile.

    python scripts/lib/e12_e07full.py cuts <gate script>
    python scripts/lib/e12_e07full.py judge <gate exit code> <summary.json> <versions.json> <gate script> \
        <locked hermod> <locked bifrost> <locked twin>

`cuts` lists the gate's cases that stop or start its emit broker, read from the locked gate script: the
"docker compose -f "$BROKER_COMPOSE" stop|start hivemq-ce" lines and the case_begin before each. E12 step 4 asks for
E07 repeated after a broker cut and reconnect; these are the cases of the gate that do it.

`judge` prints one line, "<PASS|FAIL|BLOCKED><TAB><detail>", and exits 0, 1 or 3. PASS needs all of:
  - the gate exited 0;
  - summary.json: profile "signed", no control, profileCheck starting with "PASS", result PASS, counts PASS=31
    FAIL=0 BLOCKED=0, 31 case entries, every one PASS, and every broker-cut case of the locked gate among them;
  - versions.json: profile "signed", no control, hermod, bifrost and twin at their locked commits, bifrostDirty false.
BLOCKED only when the gate itself reported a missing prerequisite: exit 2, result BLOCKED, no FAIL case. Everything
else is FAIL, a missing or unreadable summary.json or versions.json included: a gate that ran leaves both.
"""
import json
import os
import re
import sys

EXPECTED_CASES = 31
CUT_RE = re.compile(r'docker compose -f "\$BROKER_COMPOSE" (stop|start) hivemq-ce\b')
CASE_RE = re.compile(r'^\s*case_begin\s+"?([A-Za-z0-9_$.-]+)"?')


def broker_cuts(gate):
    cuts, case = [], None
    with open(gate, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            m = CASE_RE.match(line)
            if m:
                case = m.group(1)
            m = CUT_RE.search(line)
            if m and not line.lstrip().startswith("#"):
                cuts.append((case or "setup", m.group(1), n))
    return cuts


def cuts_text(cuts):
    by = {}
    for case, op, n in cuts:
        by.setdefault(case, []).append("%s L%d" % (op, n))
    return "; ".join("%s (%s)" % (c, ", ".join(v)) for c, v in by.items())


def load(path):
    if not os.path.isfile(path):
        return None, "missing"
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f), None
    except Exception as e:  # noqa: BLE001 - any unreadable file is a FAIL with its reason
        return None, "unreadable (%s)" % e


def judge(rc, summary_path, versions_path, gate, hermod, bifrost, twin):
    s, err = load(summary_path)
    if s is None:
        return "FAIL", "summary.json %s after the gate exited %s (%s)" % (err, rc, summary_path)
    counts = s.get("counts") or {}
    cases = s.get("cases") or []
    if rc == "2" and s.get("result") == "BLOCKED" and counts.get("FAIL") == 0:
        first = next((c for c in cases if c.get("result") == "BLOCKED"), {})
        return "BLOCKED", "the gate reported a missing prerequisite: %s" % (first.get("skipReason") or "no reason given")
    bad = []
    if rc != "0":
        bad.append("gate exit %s" % rc)
    if s.get("profile") != "signed":
        bad.append("summary profile %r" % s.get("profile"))
    if s.get("control"):
        bad.append("summary control %r (a negative control run)" % s.get("control"))
    pc = s.get("profileCheck") or ""
    if not pc.startswith("PASS"):
        bad.append("profileCheck %r" % pc)
    if s.get("result") != "PASS":
        bad.append("result %r" % s.get("result"))
    want = {"PASS": EXPECTED_CASES, "FAIL": 0, "BLOCKED": 0}
    got = {k: counts.get(k) for k in want}
    if got != want:
        bad.append("counts PASS=%s FAIL=%s BLOCKED=%s, expected PASS=%d FAIL=0 BLOCKED=0"
                   % (got["PASS"], got["FAIL"], got["BLOCKED"], EXPECTED_CASES))
    if len(cases) != EXPECTED_CASES:
        bad.append("%d case entries, expected %d" % (len(cases), EXPECTED_CASES))
    notpass = [c.get("caseId") for c in cases if c.get("result") != "PASS"]
    if notpass:
        bad.append("not PASS: %s" % ", ".join(map(str, notpass[:8])))
    cuts = broker_cuts(gate) if os.path.isfile(gate) else []
    cut_cases = sorted({c for c, _, _ in cuts})
    if not cut_cases:
        bad.append("the locked gate has no case that stops or starts its emit broker")
    passed = {c.get("caseId") for c in cases if c.get("result") == "PASS"}
    missing_cuts = [c for c in cut_cases if c not in passed]
    if missing_cuts:
        bad.append("broker-cut cases not PASS: %s" % ", ".join(missing_cuts))
    v, verr = load(versions_path)
    if v is None:
        bad.append("versions.json %s" % verr)
    else:
        if v.get("profile") != "signed":
            bad.append("versions profile %r" % v.get("profile"))
        if v.get("control"):
            bad.append("versions control %r" % v.get("control"))
        for k, lock in (("hermod", hermod), ("bifrost", bifrost), ("twin", twin)):
            if v.get(k) != lock:
                bad.append("versions %s %s, locked %s" % (k, v.get(k), lock))
        if v.get("bifrostDirty") is not False:
            bad.append("versions bifrostDirty %r" % v.get("bifrostDirty"))
    if bad:
        return "FAIL", "; ".join(bad)
    return "PASS", ("signed profile: exit 0, profileCheck %r, PASS=%d FAIL=0 BLOCKED=0; versions: hermod %s, bifrost %s "
                    "(bifrostDirty false, hermodDirty %s), twin %s; E07 after a broker cut and reconnect: %s"
                    % (pc, EXPECTED_CASES, hermod[:12], bifrost[:12], json.dumps(v.get("hermodDirty")), twin[:12], cuts_text(cuts)))


def main(argv):
    if len(argv) == 3 and argv[1] == "cuts":
        cuts = broker_cuts(argv[2])
        print(cuts_text(cuts))
        return 0 if cuts else 1
    if len(argv) == 9 and argv[1] == "judge":
        verdict, detail = judge(*argv[2:9])
        print("%s\t%s" % (verdict, detail.replace("\t", " ").replace("\n", " ")))
        return {"PASS": 0, "FAIL": 1, "BLOCKED": 3}[verdict]
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
