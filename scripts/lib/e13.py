"""Inputs and checks of E13 (scripts/run-e13.sh). Reads and writes files only; imports nothing from a product.

    python e13.py scene   <locked-scene> <summary.json> <out>      the scene with this run's release 1.0.0 as its basis
    python e13.py unbind  <scene> <equipment> <out>                the scene without that equipment's id
    python e13.py trust   <authorized-keys.jsonl> <publisher> <approver> <out-dir>    the operator's trust file
    python e13.py signature <registry>                             alters the first signature of the head attestation
    python e13.py expect  <report> <scene> <exit> <checker-exit> <summary.json> <case|-> <rule|->

`expect` prints what the report says and exits 1 when it is not what the case expects. With a case name
(base, revised, republished) the equipment and release come from the summary Bifrost's generator wrote,
which compares the definitions with its own code; with a rule the report must hold that one finding.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sys

EQUIPMENT = {"nutrunner1", "nutrunner2", "station1", "station2", "station3"}
BASIS = re.compile(r'(yggdrasil:authoredRelease:sha256 = ")([0-9a-f]{64})(")')


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8")


def write(path, text):
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def scene(source, summary, out):
    text, sha = read(source), load(summary)["cases"]["base"]["head"]["sha256"]
    found = BASIS.findall(text)
    if len(found) != 1:
        sys.exit("the scene names %d authored release hashes, expected 1" % len(found))
    if found[0][1] == sha:
        sys.exit("the locked scene already names this run's release: U3/other-basis would check nothing")
    write(out, BASIS.sub(lambda m: m[1] + sha + m[3], text))
    print("authored release 1.0.0 %s -> %s" % (found[0][1][:12], sha[:12]))


def unbind(source, equipment, out):
    lines = read(source).splitlines(keepends=True)
    kept = [l for l in lines if 'yggdrasil:equipmentInstanceId = "%s"' % equipment not in l]
    if len(lines) - len(kept) != 1:
        sys.exit("%s is bound %d times, expected 1" % (equipment, len(lines) - len(kept)))
    write(out, "".join(kept))


def trust(keys, publisher, approver, out):
    os.makedirs(out)
    shutil.copy(keys, os.path.join(out, "authorized-keys.jsonl"))
    doc = {"authorizedKeys": "authorized-keys.jsonl",
           "streams": {"line2": {"publishers": [publisher], "approvers": [approver]}}}
    write(os.path.join(out, "head-trust.json"), json.dumps(doc, indent=2) + "\n")


def signature(registry):
    path = os.path.join(registry, "mappings", "head-attestations", "line2.dsse.json")
    doc = load(path)
    first = doc["signatures"][0]
    raw = bytearray(base64.b64decode(first["sig"].replace("-", "+").replace("_", "/")))
    raw[0] ^= 1
    first["sig"] = base64.b64encode(bytes(raw)).decode()
    write(path, json.dumps(doc))


def expect(report, scene_path, want_exit, got_exit, summary, case, rule):
    if not os.path.isfile(report):
        sys.exit("the checker exited %s and wrote no report" % got_exit)
    d, s = load(report), load(summary)
    findings = [(f["code"], f["equipmentInstanceId"]) for f in d["findings"]]
    status = {e["equipmentInstanceId"]: e["status"] for e in d["equipment"]}
    head = d["head"] or {}
    print("exit %s, head version %s, findings %s, %d equipment" % (
        got_exit, head.get("headVersion"), ", ".join("%s %s" % (c, e or "-") for c, e in findings) or "none", len(status)))
    problems = []

    def need(ok, what):
        if not ok:
            problems.append(what)

    need(got_exit == want_exit, "expected exit %s" % want_exit)
    need(str(d["exitCode"]) == got_exit, "the report says exit code %s" % d["exitCode"])
    with open(scene_path, "rb") as f:
        need(d["sceneSha256"] == hashlib.sha256(f.read()).hexdigest(), "the report is for another scene")
    if case != "-":
        changed = s["cases"][case]["equipmentWithChangedDefinition"]
        need(d["current"] == s["cases"][case]["head"], "the current release is not the one Bifrost published")
        need(d["authoredAgainst"] == s["cases"]["base"]["head"], "the authored release is not Bifrost's 1.0.0")
        need(head.get("headVersion") == (1 if case == "base" else 2), "unexpected head version")
        need(findings == [("usd-binding.definition-changed", e) for e in changed], "Bifrost names %s" % (changed or "none"))
        need(status == {e: "definition-changed" if e in changed else "match" for e in EQUIPMENT}, "statuses %s" % status)
        need(all(len(e["primPaths"]) == 1 for e in d["equipment"]), "an equipment without exactly one prim")
        need(all(f["primPaths"] for f in d["findings"]), "a finding without its prim path")
    else:
        code, _, equipment = rule.partition(":")
        need(findings == [("usd-binding." + code, equipment or None)], "expected the one finding %s" % rule)
        if equipment:
            need(status == {e: "missing" if e == equipment else "match" for e in EQUIPMENT}, "statuses %s" % status)
        elif code == "authored-release-unreadable":
            need(status == dict.fromkeys(EQUIPMENT, "unverifiable"), "statuses %s" % status)
        else:
            need(not status and d["head"] is None and d["current"] is None, "equipment was judged")
    if problems:
        sys.exit("; ".join(problems))


if __name__ == "__main__":
    {f.__name__: f for f in (scene, unbind, trust, signature, expect)}[sys.argv[1]](*sys.argv[2:])
