#!/usr/bin/env bash
# E13: USD scene binding, from a signed Bifrost release to the checker's judgement of a 3D scene.
#
# Both products run from the commit stack-lock.json names, as black boxes: Bifrost's own
# scripts/make-definition-revision-fixtures.sh makes the keys, signs and publishes the releases;
# idavoll's command python -m checker.check_binding judges the scene. Nothing is imported from a product.
#
# Material. The generator publishes stream line2 three ways: base (release 1.0.0, head version 1), revised
# (plus 1.1.0, in which one equipment's definition changes) and republished (plus 1.0.1, in which none does).
# Keys and release hashes are new in every run, so the scene is idavoll's example scene with one value
# replaced: the hash of the release it was authored against. The operator's trust file and keys lie outside
# the registries.
#
# Cases (scenarios/e13-usd-binding.json lists them with their expectations):
#   U1  the judgement names exactly the equipment Bifrost's own comparison names, in all three registries
#   U2  a head that must not be trusted: older, forked, altered, signed by other keys or in other roles, or
#       pointing at an altered release. Nothing is judged.
#   U3  a scene that lacks an equipment or was authored against another registry; the checks write nothing
#       into a registry
#
# Run from anywhere (Java 17+, Maven, Python 3.11+, git; no Docker, no ports):
#   bash scripts/run-e13.sh
#   # expect: [E13] PASS run-e13.sh ... exit 0; reports/<run-id>/ holds summary.json, junit.xml,
#   # versions.json, policy-check.json and event-diff.json
# Exit 0 PASS, 1 FAIL, 3 BLOCKED.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LIB="$ROOT/scripts/lib"
SCENARIO="$ROOT/scenarios/e13-usd-binding.json"
LOCK="$ROOT/${STACK_LOCK:-stack-lock.json}"
WORK_DIR="${WORK_DIR:-work}"
SRC="$ROOT/$WORK_DIR/src"
E="$ROOT/$WORK_DIR/e13"
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
REPORT_DIR="$ROOT/reports/$RUN_ID"
GATE_ID=E13
BIFROST="$SRC/bifrost"; IDAVOLL="$SRC/idavoll"

PY=""
for c in python3 python; do "$c" -c "import sys; assert sys.version_info >= (3, 11)" >/dev/null 2>&1 && { PY="$c"; break; }; done
. "$LIB/gate.sh"

rm -rf "$E"
mkdir -p "$E/logs" "$E/out"
: >"$E/cases.tsv"; : >"$E/policy.tsv"; : >"$E/events.tsv"
[ -n "$PY" ] || { echo "[E13] BLOCKED PRE-TOOLS: python 3.11+ not found"; exit 3; }
load_scenario

on_fail_dump() {
  local f
  for f in "$E"/logs/*.log; do
    [ -s "$f" ] || continue
    echo "--- tail $(basename "$f") ---"; tail -25 "$f" | tr -d '\r'
  done
}
cleanup() {
  local rc=$?
  rm -rf "$E/material/.keys" "$E/material/.scratch" "$E/other-keys" 2>/dev/null || true
  if [ "$REPORT_WRITTEN" = 0 ]; then
    [ -n "$CASE" ] && record FAIL "run exited with status $rc inside the case" ""
    write_report "run exited with status $rc"
  fi
}
trap cleanup EXIT

write_versions() {
  "$PY" - "$(jp "$E/versions.json")" "$(jp "$LOCK")" "$(jp "$SRC")" "$RUN_ID" \
    "$(java -version 2>&1 | head -1 | tr -d '\r')" "$(git rev-parse HEAD 2>/dev/null || echo unknown)" \
    "$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')" "${GATES_SHA:-}" "$(jp "$E/packages.txt")" <<'PY'
import json, os, subprocess, sys
out, lock_path, src, run, java, commit, dirty, jar, packages = sys.argv[1:]
lock = json.load(open(lock_path, encoding="utf-8"))
def git(name, *a):
    p = subprocess.run(["git", "-C", os.path.join(src, name), *a], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else None
repos = {}
for name in ("bifrost", "idavoll"):
    locked, head = lock["repos"][name]["commit"], git(name, "rev-parse", "HEAD")
    status = git(name, "status", "--porcelain", "--untracked-files=no")
    repos[name] = {"locked": locked, "checkedOut": head, "matchesLock": head == locked,
                   "dirtyTrackedFiles": None if status is None else len(status.splitlines())}
json.dump({"runId": run, "integration": {"commit": commit, "dirtyFiles": int(dirty or 0)}, "repos": repos,
           "jarSha256": {"bifrost-gates": jar} if jar else {}, "java": java, "python": sys.version.split()[0],
           "pythonPackages": open(packages).read().split() if os.path.isfile(packages) else []},
          open(out, "w", encoding="utf-8", newline="\n"), indent=2)
PY
}
e13() { "$PY" "$(jp "$LIB/e13.py")" "$@"; }

# =======================================================================================================
case_start PRE-TOOLS
for t in java mvn git sha256sum; do command -v "$t" >/dev/null 2>&1 || blocked "$t not found on PATH"; done
pass "all tools found; $(java -version 2>&1 | head -1 | tr -d '\r'); $("$PY" -V | tr -d '\r')"

case_start PRE-LOCK
STACK_LOCK="$(jp "$LOCK")" WORK_DIR="$WORK_DIR" bash scripts/checkout-locked.sh bifrost idavoll >"$E/logs/checkout.log" 2>&1 \
  || blocked "checkout-locked.sh failed: $(tail -1 "$E/logs/checkout.log")"
case_inputs "$LOCK"
pass "bifrost and idavoll at their locked commits"

# The generator and the checker's environment do not depend on each other.
"$PY" -m venv "$E/venv" >"$E/logs/checker-install.log" 2>&1 || blocked "no Python environment (logs/checker-install.log)"
CHECKER_PY="$E/venv/bin/python"; [ -x "$CHECKER_PY" ] || CHECKER_PY="$E/venv/Scripts/python.exe"
"$CHECKER_PY" -m pip install -q --disable-pip-version-check -e "$(jp "$IDAVOLL/checker")" >>"$E/logs/checker-install.log" 2>&1 &
INSTALL_PID=$!

case_start PRE-MATERIAL
M="$E/material"
bash "$BIFROST/scripts/make-definition-revision-fixtures.sh" "$M" >"$E/logs/material.log" 2>&1 \
  || { wait "$INSTALL_PID" || true; fail "Bifrost's generator failed: $(tail -1 "$E/logs/material.log")"; }
gq '^\[DEFREV\] PASS' "$E/logs/material.log" || fail "Bifrost's generator did not print PASS"
(cd "$M" && sha256sum --quiet -c SHA256SUMS) >"$E/logs/sums.log" 2>&1 || fail "SHA256SUMS do not hold"
[ ! -d "$M/.keys" ] || fail "the generator left private keys behind"
"$PY" -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["bifrostCommit"] != json.load(open(sys.argv[2]))["repos"]["bifrost"]["commit"])' \
  "$(jp "$M/summary.json")" "$(jp "$LOCK")" || fail "summary.json does not name the locked Bifrost commit"
GATES_SHA="$(sha_of "$BIFROST/gates/target/bifrost-gates.jar")"
case_inputs "$M/summary.json" "$M/SHA256SUMS"
REGISTRIES_BEFORE="$(sha_of "$M")"
pass "three signed registries, $(grep -c . "$M/SHA256SUMS") files hashed"

case_start PRE-CHECKER
wait "$INSTALL_PID" || blocked "the checker's dependencies did not install (logs/checker-install.log)"
"$CHECKER_PY" -m pip freeze --exclude-editable 2>/dev/null | tr -d '\r' >"$E/packages.txt"
pass "$(tr '\n' ' ' <"$E/packages.txt")"

case_start PRE-SCENE
EXAMPLE="$IDAVOLL/public/examples/line2.usda"; SCENE="$E/line2.usda"
note="$(e13 scene "$(jp "$EXAMPLE")" "$(jp "$M/summary.json")" "$(jp "$SCENE")" 2>&1)" || blocked "$note"
[ "$(diff "$EXAMPLE" "$SCENE" | grep -c '^>')" = 1 ] || fail "the scene differs from the locked one in more than one line"
case_inputs "$EXAMPLE" "$SCENE"
e13 trust "$(jp "$M/base/registry/identity/authorized-keys.jsonl")" proposer approver "$(jp "$E/trust")"
pass "$note"

# judge <scene> <registry> <trust dir> <state file> <exit> <bifrost case|-> <rule|->: runs the checker once
# and closes the case. States: "chain" is one operator's memory across cases, the others start empty.
judge() {
  local id="$CASE" out rc=0 note
  out="$E/out/${id//\//-}.json"
  case_inputs "$1" "$2" "$3/head-trust.json"
  (cd "$IDAVOLL" && "$CHECKER_PY" -m checker.check_binding "$(jp "$1")" --registry "$(jp "$2")" \
    --stream line2 --scene-id line2-cell --scope-root line2 \
    --head-trust "$(jp "$3/head-trust.json")" --trusted-heads "$(jp "$E/$4.json")" --out "$(jp "$out")") \
    >"$E/logs/${id//\//-}.log" 2>&1 || rc=$?
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$id" "operator trust file" "$(sha_of "$3/head-trust.json")" \
    "$(sha_of "$3/authorized-keys.jsonl")" "line2" "idavoll checker" "exit $rc" \
    "$(tr -d '\r' <"$E/logs/${id//\//-}.log" | head -1 | cut -c1-300)" >>"$E/policy.tsv"
  note="$(e13 expect "$(jp "$out")" "$(jp "$1")" "$5" "$rc" "$(jp "$M/summary.json")" "$6" "$7" 2>&1)" || fail "$note"
  pass "$note"
}
altered() { mkdir -p "$E/altered"; cp -R "$M/revised/registry" "$E/altered/$1"; }

case_start U1/authoring-basis
judge "$SCENE" "$M/base/registry" "$E/trust" chain 0 base -

case_start U1/definition-changed
judge "$SCENE" "$M/revised/registry" "$E/trust" chain 1 revised -

case_start U1/republished
judge "$SCENE" "$M/republished/registry" "$E/trust" state-republished 0 republished -

case_start U2/rollback
judge "$SCENE" "$M/base/registry" "$E/trust" chain 2 - head-rollback

case_start U2/fork
judge "$SCENE" "$M/republished/registry" "$E/trust" chain 2 - head-fork

case_start U2/signature
altered signature
e13 signature "$(jp "$E/altered/signature")"
judge "$SCENE" "$E/altered/signature" "$E/trust" state-signature 2 - head-attestation-signature

case_start U2/other-keys
mkdir -p "$E/other-keys"
for who in proposer approver; do
  java -jar "$(jp "$BIFROST/gates/target/bifrost-gates.jar")" identity keygen "$who" --out "$(jp "$E/other-keys")" \
    2>"$E/logs/keygen-$who.log" >>"$E/other-keys/authorized-keys.jsonl" || blocked "Bifrost's keygen failed for $who"
done
e13 trust "$(jp "$E/other-keys/authorized-keys.jsonl")" proposer approver "$(jp "$E/trust-other-keys")"
judge "$SCENE" "$M/revised/registry" "$E/trust-other-keys" state-other-keys 2 - head-attestation-signature

case_start U2/signer-roles
e13 trust "$(jp "$M/base/registry/identity/authorized-keys.jsonl")" approver proposer "$(jp "$E/trust-roles")"
judge "$SCENE" "$M/revised/registry" "$E/trust-roles" state-roles 2 - head-signer-untrusted

case_start U2/release-altered
altered release
printf ' ' >>"$E/altered/release/mappings/releases/line2-release/1.1.0/payload/semantics/tool.json"
judge "$SCENE" "$E/altered/release" "$E/trust" state-release 2 - current-release-unreadable

case_start U3/equipment-missing
e13 unbind "$(jp "$SCENE")" nutrunner1 "$(jp "$E/line2-unbound.usda")"
judge "$E/line2-unbound.usda" "$M/republished/registry" "$E/trust" state-missing 1 - equipment-missing:nutrunner1

case_start U3/other-basis
judge "$EXAMPLE" "$M/republished/registry" "$E/trust" state-basis 2 - authored-release-unreadable

case_start U3/registry-unchanged
[ "$(sha_of "$M")" = "$REGISTRIES_BEFORE" ] || fail "a file under the registries changed during the checks"
pass "$(grep -c . "$M/SHA256SUMS") published files unchanged, none added"

# =======================================================================================================
write_report ""
"$PY" -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d["result"]=="PASS" else 1)' "$(jp "$REPORT_DIR/summary.json")" \
  || { echo "[E13] FAIL run-e13.sh: not every case passed (see $REPORT_DIR/summary.json)"; exit 1; }
echo "[E13] PASS run-e13.sh run $RUN_ID: $(grep -c . "$E/cases.tsv") cases, reports/$RUN_ID"
