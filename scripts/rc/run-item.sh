#!/usr/bin/env bash
# One sub-run of the release-candidate run (scenarios/e12-rc.json): check out the repositories it names at the commits
# stack-lock.json locks, build what the owning repository's own workflow builds, and run that repository's gate
# scripts there as black boxes, handing each gate the locked checkouts of the other repositories it reads (never a
# commit of its own choosing). Nothing is retried: every gate runs once and its exit code is what is recorded.
#
#   bash scripts/rc/run-item.sh <sub-run>       # e.g. e10-huginn-seam; `python scripts/rc/rc.py matrix` lists them
#
# Writes $WORK_DIR/rc/$RC_RUN_ID/<sub-run>/: result.json (scripts/rc/rc.py collect), logs/ (every step and gate),
# product/<gate>/ (the gate's own report files, copied as they are). A setup step that fails stops the sub-run and
# leaves the gates it did not reach BLOCKED. Exit 0 PASS, 1 FAIL, 3 BLOCKED (the sub-run's classification).
#
# Environment: RC_RUN_ID (default a UTC timestamp), WORK_DIR (default work), STACK_LOCK (default stack-lock.json),
# RC_KEEP_STACK=1 (leave compose services this script started running).
set -uo pipefail
cd "$(dirname "$0")/../.."
ROOT="$(pwd)"
SUB="${1:-}"
[ -n "$SUB" ] || { echo "usage: bash scripts/rc/run-item.sh <sub-run>"; exit 2; }
export RC_RUN_ID="${RC_RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
WORK_DIR="${WORK_DIR:-work}"
export STACK_LOCK="${STACK_LOCK:-stack-lock.json}"
SRC="$ROOT/$WORK_DIR/src"
OUT="$ROOT/$WORK_DIR/rc/$RC_RUN_ID/$SUB"
LOCK="$ROOT/$STACK_LOCK"
SCENARIO="$ROOT/scenarios/e12-rc.json"

PY=""
for c in python3 python; do "$c" -c "import sys; assert sys.version_info >= (3, 8)" >/dev/null 2>&1 && { PY="$c"; break; }; done
[ -n "$PY" ] || { echo "[RC] BLOCKED $SUB: python 3.8+ not found"; exit 3; }
command -v cygpath >/dev/null 2>&1 || cygpath() { printf '%s\n' "${@: -1}"; }
jp() { cygpath -m "$1"; }
sha_of() { sha256sum "$1" | cut -c1-64; }

sub_json() {  # a value of this sub-run's definition: sub_json repos -> space-separated
  "$PY" - "$(jp "$SCENARIO")" "$SUB" "$1" <<'PY' | tr -d '\r'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))["subRuns"].get(sys.argv[2])
if d is None:
    sys.exit(2)
v = d.get(sys.argv[3], "")
print(" ".join(v) if isinstance(v, list) else v)
PY
}
lock_get() {  # lock_get repos.bifrost.commit
  "$PY" -c 'import json,sys
d=json.load(open(sys.argv[1], encoding="utf-8"))
for k in sys.argv[2].split("."): d=d[k]
print(d)' "$(jp "$LOCK")" "$1" | tr -d '\r'
}

REPOS="$(sub_json repos)" || { echo "[RC] unknown sub-run $SUB (scenarios/e12-rc.json)"; exit 2; }
IMAGES="$(sub_json images)"

rm -rf "$OUT"
mkdir -p "$OUT/logs" "$OUT/product"
: >"$OUT/steps.tsv"; : >"$OUT/gates.tsv"; : >"$OUT/reports.tsv"; : >"$OUT/extra.tsv"
extra() { printf '%s\t%s\n' "$1" "$(printf '%s' "$2" | tr '\t\r\n' '   ')" >>"$OUT/extra.tsv"; }
extra startedAt "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
extra java "$(java -version 2>&1 | head -1 | tr -d '\r')"
extra python "$("$PY" --version 2>&1 | tr -d '\r')"
extra maven "$(mvn -v 2>/dev/null | head -1 | tr -d '\r' | sed 's/\x1b\[[0-9;]*m//g')"

STOP=""
STARTED_COMPOSE=()   # "<compose dir>|<service>" this script started
images_snapshot() {
  command -v docker >/dev/null 2>&1 || return 0
  docker images --digests --format '{{.Repository}}\t{{.Tag}}\t{{.Digest}}\t{{.ID}}' 2>/dev/null >"$OUT/$1" || true
}
finish() {
  local rc
  if [ "${RC_KEEP_STACK:-0}" != 1 ]; then
    for e in "${STARTED_COMPOSE[@]+"${STARTED_COMPOSE[@]}"}"; do
      (cd "${e%%|*}" && docker compose rm -fsv "${e##*|}" >/dev/null 2>&1) || true
    done
  fi
  images_snapshot images-after.tsv
  "$PY" "$(jp "$ROOT/scripts/rc/rc.py")" collect --subrun "$SUB" --out "$(jp "$OUT")" --src "$(jp "$SRC")" --stop "$STOP"
  rc=$?
  rm -f "$OUT/steps.tsv.tmp"
  exit "$rc"
}
trap finish EXIT

# A setup step: its output goes to logs/step-<name>.log. A failure stops the sub-run; the gates not reached are BLOCKED.
# It runs in this shell (not a subshell) so the variables a step sets (venv interpreters, started services) remain.
step() {  # name cmd...
  local name="$1" rc; shift
  echo "[RC] step $name"
  "$@" >"$OUT/logs/step-$name.log" 2>&1
  rc=$?
  printf '%s\t%s\t%s\n' "$name" "$rc" "logs/step-$name.log" >>"$OUT/steps.tsv"
  if [ "$rc" != 0 ]; then
    tail -30 "$OUT/logs/step-$name.log"
    STOP="setup step '$name' failed (exit $rc, logs/step-$name.log)"
    echo "[RC] BLOCKED $SUB: $STOP"
    exit 3
  fi
}
# A gate: the owning repository's script, run once; its output is shown and kept in logs/gate-<id>.log.
GATE_RC=0
gate() {  # id dir cmd...
  local id="$1" dir="$2"; shift 2
  echo "[RC] ===== gate $id (in ${dir#"$ROOT"/}): $*"
  ( cd "$dir" && "$@" ) 2>&1 | tee "$OUT/logs/gate-$id.log"
  GATE_RC="${PIPESTATUS[0]}"
  printf '%s\tran\t%s\t%s\t\n' "$id" "$GATE_RC" "logs/gate-$id.log" >>"$OUT/gates.tsv"
  echo "[RC] gate $id exit $GATE_RC"
}
gate_blocked() {  # id reason: the gate is not run
  printf '%s\tBLOCKED\t\t\t%s\n' "$1" "$(printf '%s' "$2" | tr '\t\r\n' '   ')" >>"$OUT/gates.tsv"
  echo "[RC] gate $1 BLOCKED: $2"
}
report() {  # id file...: copy the gate's own report files into product/<id>/
  local id="$1" f; shift
  mkdir -p "$OUT/product/$id"
  for f in "$@"; do
    [ -f "$f" ] || continue
    cp "$f" "$OUT/product/$id/"
    printf '%s\t%s\n' "$id" "product/$id/$(basename "$f")" >>"$OUT/reports.tsv"
  done
}
stop_after() {  # reason: the remaining gates of this sub-run depend on the one that just failed
  STOP="$1"; echo "[RC] stopping $SUB: $1"; exit 0
}
newest_dir() { ls -1dt "$1"/*/ 2>/dev/null | head -1 | sed 's#/$##'; }

venv() {  # name -> prints the interpreter of a fresh venv under $WORK_DIR/rc/venv/<name>
  local d="$ROOT/$WORK_DIR/rc/venv/$1"
  rm -rf "$d"
  "$PY" -m venv "$d" >/dev/null || return 1
  if [ -x "$d/bin/python" ]; then echo "$d/bin/python"; else echo "$d/Scripts/python.exe"; fi
}

checkout() {
  # shellcheck disable=SC2086
  WORK_DIR="$WORK_DIR" bash scripts/checkout-locked.sh $REPOS || return 1
  local r want got
  for r in $REPOS; do
    want="$(lock_get "repos.$r.commit")"; got="$(git -C "$SRC/$r" rev-parse HEAD)"
    [ "$got" = "$want" ] || { echo "$r is at $got, locked $want"; return 1; }
  done
}
# The lock's images, pulled by digest; a product compose file that names a tag gets the lock's digest under that tag.
pin_images() {
  local k ref
  for k in $IMAGES; do
    ref="$(lock_get "images.$k")"
    docker pull -q "$ref" || return 1
    "$PY" - "$(jp "$SCENARIO")" "$k" <<'PY' | tr -d '\r' | while read -r tag; do
import json, sys
for a in json.load(open(sys.argv[1], encoding="utf-8")).get("imageAliases", []):
    if a["lockImage"] == sys.argv[2]:
        print(a["tag"])
PY
      [ -n "$tag" ] || continue
      docker tag "$ref" "$tag" || exit 1
      echo "$tag -> $ref"
    done || return 1
    extra "image:$k" "$ref"
  done
}
compose_up() {  # dir service...: start the services this run needs, remembering the ones it started
  local dir="$1" s; shift
  for s in "$@"; do
    [ -n "$(cd "$dir" && docker compose ps -q "$s" 2>/dev/null)" ] || STARTED_COMPOSE+=("$dir|$s")
  done
  (cd "$dir" && docker compose up -d "$@")
}

BIFROST="$SRC/bifrost"; MUNINN="$SRC/muninn"; MIMIR="$SRC/mimir"; TYR="$SRC/tyr"; VOR="$SRC/vor"
HERMOD="$SRC/hermod"; FORSETI="$SRC/forseti"; HUGINN="$SRC/huginn"; TWIN="$SRC/resequence-twin-lab"

images_snapshot images-before.tsv
step checkout checkout
[ -z "$IMAGES" ] || step pin-images pin_images

# ---- per sub-run ----------------------------------------------------------------------------------------------------
hermod_stack() {  # what hermod's gate workflows do before their gate: compose stack, health, schema, example plugin
  compose_up "$HERMOD" postgres temporal conductor || return 1
  local i
  for i in $(seq 1 60); do
    (cd "$HERMOD" && docker compose exec -T temporal temporal operator cluster health --address temporal:7233) >/dev/null 2>&1 && break
    sleep 5
  done
  (cd "$HERMOD" && docker compose exec -T temporal temporal operator cluster health --address temporal:7233) || return 1
  for i in $(seq 1 60); do curl -sf http://localhost:18088/health | grep -q '"healthy":true' && break; sleep 5; done
  curl -sf http://localhost:18088/health | grep -q '"healthy":true' || return 1
  (cd "$HERMOD" && bash scripts/init-db.sh)
}
vor_venv() { VOR_PY="$(venv vor)" && "$VOR_PY" -m pip install -q -e "$(jp "$VOR")[dev,gate]"; }
tyr_venv() { TYR_PY="$(venv tyr)" && "$TYR_PY" -m pip install -q -r "$(jp "$TYR/requirements-contracts.txt")"; }
oracle_venv() { ORACLE_PY="$(venv forseti-oracle)" && "$ORACLE_PY" -m pip install -q -e "$(jp "$FORSETI/oracle")[dev]"; }
build_bifrost_install() { (cd "$BIFROST" && mvn -B -ntp -q -pl core,sim,gates -am install -DskipTests); }
build_muninn() { (cd "$MUNINN" && mvn -B -ntp -q package -DskipTests); }
build_forseti() { (cd "$FORSETI" && mvn -B -ntp install -DskipTests); }

f106() {  # control: Forseti's F1-06 live replay job (ci.yml flink-live-replay), its reference registered first
  local control="$1" rec="fixtures/live-recordings/bridge-hold" sha
  step oracle-venv oracle_venv
  step build-forseti build_forseti
  step register-reference bash -c "cd '$FORSETI' && mkdir -p build && java -jar cli/target/forseti.jar recordings live-reference \
    '$rec' --registry fixtures/live/registry --out build/live-reference/reference.json > build/live-reference.sha256"
  sha="$(tr -d '\r' <"$FORSETI/build/live-reference.sha256" | grep -E '^[0-9a-f]{64}$' | tail -1)"
  [[ "$sha" =~ ^[0-9a-f]{64}$ ]] || { STOP="the reference registration printed no SHA-256"; exit 3; }
  extra referenceSha256 "$sha"
  extra liveRecording "$rec"
  local nc=""; [ "$control" = none ] || nc="--negative-control $control"
  gate "e09-f106-$control" "$FORSETI" bash -c "
    echo '$sha  build/live-reference/reference.json' | sha256sum -c - || exit 3
    java -Xmx3g -Dforseti.flink.stage1.tm.task.heap=2g -Dforseti.flink.stage2.tm.task.heap=2g \
      -Dforseti.engine.path=engine-flink/target/engine -jar cli/target/forseti.jar gate --engine flink \
      --live-recording '$rec' --registry fixtures/live/registry --reference build/live-reference/reference.json \
      --reference-sha256 '$sha' --out 'build/flink-live/$control' --python '$(jp "$ORACLE_PY")' $nc
    rc=\$?
    echo \"[RC] forseti gate exit \$rc\"
    '$(jp "$ORACLE_PY")' -I scripts/check-control-report.py 'build/flink-live/$control/live-replay-report.json' \"\$rc\" '$control' live --reference-sha256 '$sha'
    crc=\$?
    echo \"[RC] check-control-report exit \$crc\"
    exit \$crc"
  report "e09-f106-$control" "$FORSETI/build/flink-live/$control/live-replay-report.json" \
    "$FORSETI/build/flink-live/$control/reference.sha256"
}

case "$SUB" in
  e01-mimir)
    # MI-01 is mimir's scripts/run-p2-regression-gate.sh, given the locked Bifrost commit in BIFROST_COMMIT. An older mimir
    # commit that fixes BIFROST_COMMIT in the script (not overridable) to another commit is BLOCKED instead of run.
    want="$(lock_get repos.bifrost.commit)"
    p2="$MIMIR/scripts/run-p2-regression-gate.sh"
    line="$(grep -m1 -E '^BIFROST_COMMIT=' "$p2" | tr -d '\r')"
    if grep -q '\${BIFROST_COMMIT:[-=]' "$p2" || [ "$line" = "BIFROST_COMMIT=\"$want\"" ]; then
      gate e01-mi01-p2-regression "$MIMIR" env BIFROST_COMMIT="$want" BIFROST_DIR="$BIFROST" PYTHON="$PY" \
        bash scripts/run-p2-regression-gate.sh
    else
      gate_blocked e01-mi01-p2-regression "mimir scripts/run-p2-regression-gate.sh fixes $line (not overridable), while stack-lock.json locks bifrost $want; the gate would build and use that other Bifrost commit"
    fi
    # The live derive-and-admit gate mimir's CI runs beside it: Bifrost is the sibling checkout (the locked one).
    gate e01-mimir-live "$MIMIR" bash scripts/run-mimir-gate.sh
    ;;
  e02-tyr)
    step build-mimir bash -c "cd '$MIMIR' && mvn -B -ntp -q package -DskipTests"
    step build-bifrost-gates bash -c "cd '$BIFROST' && mvn -B -ntp -q -pl gates -am package -DskipTests"
    step tyr-venv tyr_venv
    gate e02 "$TYR" "$TYR_PY" -B scripts/e02_gate.py --mimir ../mimir --mimir-commit "$(lock_get repos.mimir.commit)" \
      --bifrost ../bifrost --bifrost-commit "$(lock_get repos.bifrost.commit)" --run-id "$RC_RUN_ID-e02"
    report e02 "$TYR/build/e02/reports/$RC_RUN_ID-e02/summary.json" "$TYR/build/e02/reports/$RC_RUN_ID-e02/versions.json"
    report e02 "$TYR/scripts/e02-known-blocked.json"
    ;;
  e03-muninn)
    gate e03 "$MUNINN" env BIFROST_DIR="$BIFROST" BIFROST_SHA="$(lock_get repos.bifrost.commit)" RUN_ID="$RC_RUN_ID-e03" \
      GATE_SKIP_TESTS=1 bash scripts/run-muninn-gate.sh
    report e03 "$MUNINN/reports/$RC_RUN_ID-e03/summary.json" "$MUNINN/reports/$RC_RUN_ID-e03/versions.json"
    ;;
  e04-vor-recipe-allowed-unsigned|e04-vor-all-signed)
    step build-bifrost build_bifrost_install
    step build-muninn build_muninn
    step vor-venv vor_venv
    if [ "$SUB" = e04-vor-recipe-allowed-unsigned ]; then
      gate e04-recipe-allowed-unsigned "$VOR" "$VOR_PY" scripts/vor_gate.py --bifrost ../bifrost --muninn ../muninn \
        --reports "$(jp "$OUT/raw/e04-recipe-allowed-unsigned")"
      d="$(newest_dir "$OUT/raw/e04-recipe-allowed-unsigned")"
      report e04-recipe-allowed-unsigned "$d/summary.json" "$d/versions.json"
    else
      gate e04-all-signed "$VOR" "$VOR_PY" scripts/vor_gate.py --bifrost ../bifrost --muninn ../muninn --all-signed \
        --reports "$(jp "$OUT/raw/e04-all-signed")"
      d="$(newest_dir "$OUT/raw/e04-all-signed")"
      report e04-all-signed "$d/summary.json" "$d/versions.json"
      # vor-gate.yml's negative controls: each must exit 1 at its own case.
      for nc in bad-quality unit vor-publish; do
        gate "e04-nc-$nc" "$VOR" "$VOR_PY" scripts/vor_gate.py --bifrost ../bifrost --muninn ../muninn --all-signed \
          --negative-control "$nc" --reports "$(jp "$OUT/raw/e04-nc-$nc")"
        d="$(newest_dir "$OUT/raw/e04-nc-$nc")"
        report "e04-nc-$nc" "$d/summary.json"
      done
    fi
    ;;
  e05-hermod-r2-ncmd)
    step hermod-stack hermod_stack
    step add-block-gate bash -c "cd '$HERMOD' && bash scripts/run-add-block-gate.sh"
    gate e05 "$HERMOD" env BIFROST_DIR="$BIFROST" E05_RUN_ID="$RC_RUN_ID-e05" bash scripts/run-r2-ncmd-gate.sh
    report e05 "$HERMOD/build/r2-ncmd-gate/reports/$RC_RUN_ID-e05/summary.json" \
      "$HERMOD/build/r2-ncmd-gate/reports/$RC_RUN_ID-e05/versions.json"
    ;;
  e06-vor-gate|e06-vor-nc-previous-value|e06-vor-nc-non-finite|e06-vor-nc-overlap)
    step build-bifrost build_bifrost_install
    step build-muninn build_muninn
    step build-twin bash -c "cd '$TWIN/control' && mvn -B -ntp -q package -DskipTests"
    step vor-venv vor_venv
    step tyr-venv tyr_venv
    if [ "$SUB" = e06-vor-gate ]; then id=e06; args=(--steps tests,fixed-t,live)
    else nc="${SUB#e06-vor-nc-}"; id="e06-nc-$nc"; args=(--steps live --negative-control "$nc"); fi
    gate "$id" "$VOR" "$VOR_PY" scripts/e06_quality_gate.py --bifrost ../bifrost --muninn ../muninn \
      --twin ../resequence-twin-lab --tyr ../tyr --tyr-python "$(jp "$TYR_PY")" "${args[@]}" \
      --hivemq-image "$(lock_get images.hivemq-ce)" --reports "$(jp "$OUT/raw/$id")"
    d="$(newest_dir "$OUT/raw/$id")"
    report "$id" "$d/summary.json" "$d/versions.json"
    ;;
  e07-e08-hermod-outbound)
    step hermod-stack hermod_stack
    step build-twin bash -c "cd '$TWIN' && mvn -B -ntp -q -f control/pom.xml -DskipTests compile"
    step add-block-gate bash -c "cd '$HERMOD' && bash scripts/run-add-block-gate.sh"
    # The signed profile (attestation on, NCMD through Heimdall built from the locked Bifrost checkout), the one E12
    # step 4 accepts; the unsigned-direct profile stays in hermod's own CI. The aggregator checks the profile in the
    # gate's summary.json (report.require in scenarios/e12-rc.json).
    extra "e07Profile" "signed"
    gate e07-e08-outbound "$HERMOD" env HERMOD_EMIT_GATE_PROFILE=signed BIFROST_DIR="$BIFROST" \
      BIFROST_SHA="$(lock_get repos.bifrost.commit)" TWIN_DIR="$TWIN" PYTHON="$PY" GATE_RUN_ID="$RC_RUN_ID-e07-e08" \
      bash scripts/run-outbound-emit-gate.sh
    report e07-e08-outbound "$HERMOD/build/outbound-emit-gate/reports/$RC_RUN_ID-e07-e08/summary.json" \
      "$HERMOD/build/outbound-emit-gate/reports/$RC_RUN_ID-e07-e08/versions.json"
    ;;
  e09-forseti-f101-pinned)
    # F1-01, the fixed arm of E09: Forseti's own pinned baseline as live-loop.yml's full-loop job runs it. The Bifrost and
    # Muninn commits come from live/stack-lock.json inside the locked forseti commit; they are checked out apart from the
    # locked checkouts (under rc/fixed-arm/) and recorded as e09FixedArm.
    base="$FORSETI/live/stack-lock.json"
    FIXED="$ROOT/$WORK_DIR/rc/fixed-arm"
    fixed_checkout() {
      local name commit dir
      for name in bifrost-sim muninn; do
        commit="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["jars"][sys.argv[2]]["commit"])' \
          "$(jp "$base")" "$name" | tr -d '\r')"
        [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || { echo "$name commit '$commit' in the baseline lock is not a full SHA"; return 1; }
        dir="$FIXED/${name%-sim}"
        rm -rf "$dir"; git init -q "$dir"; git -C "$dir" config core.autocrlf false
        git -C "$dir" remote add origin "https://github.com/yggdrasil-iiot/${name%-sim}"
        git -C "$dir" fetch -q --depth 1 origin "$commit" && git -C "$dir" checkout -q --detach FETCH_HEAD || return 1
        [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || return 1
        extra "e09FixedArm:${name%-sim}" "$commit"
      done
    }
    extra "e09FixedArm:baselineLock" "live/stack-lock.json"
    extra "e09FixedArm:baselineLockSha256" "$(sha_of "$base")"
    step fixed-arm-checkout fixed_checkout
    step oracle-venv oracle_venv
    step build-forseti build_forseti
    gate e09-f101-lock "$FORSETI" bash -c "
      bash scripts/build-live-jars.sh '$(jp "$FIXED/bifrost")' '$(jp "$FIXED/muninn")' build/live-jars || exit \$?
      echo '[RC] PASS fixed-arm jars match the baseline lock (live/stack-lock.json)'"
    report e09-f101-lock "$base"
    [ "$GATE_RC" = 0 ] || stop_after "the fixed-arm jars do not match Forseti's baseline lock"
    gate e09-f101-pinned-loop "$FORSETI" bash scripts/run-full-loop-gate.sh --placement dedicated \
      --scenario fixtures/live-scenarios/baseline.json --out build/full-loop/rc --python "$(jp "$ORACLE_PY")"
    report e09-f101-pinned-loop "$FORSETI/build/full-loop/rc/run.json" "$FORSETI/build/full-loop/rc/recording.compare-report.json"
    ;;
  e09-forseti-candidate)
    # Forseti's own way to move its candidate lock to newer upstream commits (docs/LIVE-LOOP.md, "Candidate"):
    # build-live-jars.sh --write-lock builds the locked Bifrost and Muninn checkouts and rewrites the commit and jar
    # SHA-256 of live/stack-lock.candidate.json in the Forseti checkout. The rewritten lock is kept as evidence.
    step oracle-venv oracle_venv
    step build-forseti build_forseti
    cand="$FORSETI/live/stack-lock.candidate.json"
    extra candidateLockSha256Committed "$(sha_of "$cand")"
    gate e09-candidate-lock "$FORSETI" bash -c "
      bash scripts/build-live-jars.sh --lock live/stack-lock.candidate.json --write-lock ../bifrost ../muninn build/live-jars-candidate || exit \$?
      '$(jp "$ORACLE_PY")' - live/stack-lock.candidate.json '$(lock_get repos.bifrost.commit)' '$(lock_get repos.muninn.commit)' <<'PY'
import json, sys
j = json.load(open(sys.argv[1], encoding='utf-8'))['jars']
want = {'bifrost-sim': sys.argv[2], 'bifrost-gates': sys.argv[2], 'muninn': sys.argv[3]}
bad = [k for k, c in want.items() if (j.get(k) or {}).get('commit') != c]
if bad:
    print('[RC] FAIL candidate lock: %s not at the locked commits' % bad); sys.exit(1)
print('[RC] PASS candidate lock names the locked Bifrost and Muninn commits: ' + ', '.join('%s %s sha256 %s' % (k, j[k]['commit'][:7], j[k]['sha256'][:12]) for k in sorted(want)))
PY"
    report e09-candidate-lock "$cand"
    extra candidateLockSha256Run "$(sha_of "$cand")"
    [ "$GATE_RC" = 0 ] || stop_after "the candidate lock could not be moved to the locked commits"
    step prepare-signed bash -c "cd '$FORSETI' && bash scripts/prepare-signed-live-fixtures.sh \
      --gates-jar build/live-jars-candidate/bifrost-gates.jar --out build/signed-fixtures/rc"
    gate e09-signed-offline "$FORSETI" bash scripts/check-signed-live-fixtures.sh --muninn-jar build/live-jars-candidate/muninn.jar \
      --definitions build/signed-fixtures/rc/definitions --out build/signed-fixtures/rc/check
    report e09-signed-offline "$FORSETI/build/signed-fixtures/rc/check/summary.json" "$FORSETI/build/signed-fixtures/rc/check/results.jsonl"
    [ "$GATE_RC" = 0 ] || stop_after "Muninn's offline verification of the signed definitions did not pass"
    gate e09-full-loop-candidate "$FORSETI" bash scripts/run-full-loop-gate.sh --mode candidate \
      --definitions build/signed-fixtures/rc/definitions --placement dedicated --scenario fixtures/live-scenarios/baseline.json \
      --out build/full-loop-candidate/rc --python "$(jp "$ORACLE_PY")"
    report e09-full-loop-candidate "$FORSETI/build/full-loop-candidate/rc/run.json" \
      "$FORSETI/build/full-loop-candidate/rc/recording.compare-report.json"
    ;;
  e09-forseti-f105)
    step build-forseti build_forseti
    gate e09-f105-bridge "$FORSETI" bash -c "
      mvn -B -ntp -pl bridge test -Dtest=BridgeCoreTest -Dsurefire.failIfNoSpecifiedTests=false || exit \$?
      '$PY' - bridge/target/surefire-reports/TEST-yggdrasil.forseti.bridge.BridgeCoreTest.xml <<'PY'
import sys, xml.etree.ElementTree as ET
s = ET.parse(sys.argv[1]).getroot()
n = {k: int(s.get(k, 0)) for k in ('tests', 'failures', 'errors', 'skipped')}
case = [c for c in s.iter('testcase') if (c.get('name') or '').rstrip('()') == 'deviceDataIsProcessInputAndNodeOnlyDataWithoutADeviceIsSplitOffAsNoDevice']
ok = len(case) == 1 and not any(ch.tag in ('failure', 'error', 'skipped') for ch in case[0])
line = 'BridgeCoreTest tests=%(tests)d failures=%(failures)d errors=%(errors)d skipped=%(skipped)d' % n
line += ' noDevice=' + ('passed' if ok else 'missing-or-not-passed')
good = ok and n['tests'] > 0 and n['failures'] == n['errors'] == n['skipped'] == 0
print('[RC] %s %s' % ('PASS' if good else 'FAIL', line)); sys.exit(0 if good else 1)
PY"
    report e09-f105-bridge "$FORSETI/bridge/target/surefire-reports/TEST-yggdrasil.forseti.bridge.BridgeCoreTest.xml"
    ;;
  e09-forseti-f106-*)
    f106 "${SUB#e09-forseti-f106-}"
    ;;
  e10-huginn-seam)
    gate e10 "$BIFROST" env HUGINN_HOME="$HUGINN" bash scripts/test-huginn-seam-gate.sh
    ;;
  e11)
    gate e11 "$ROOT" env RUN_ID="$RC_RUN_ID-e11" WORK_DIR="$WORK_DIR" bash scripts/run-e11.sh
    for f in summary.json junit.xml versions.json policy-check.json event-diff.json; do
      report e11 "$ROOT/reports/$RC_RUN_ID-e11/$f"
    done
    ;;
  *)
    STOP="run-item.sh has no commands for $SUB"; exit 3 ;;
esac
exit 0
