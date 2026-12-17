#!/usr/bin/env bash
# E12 release-candidate acceptance (plan section 10, release-candidate acceptance, steps 1-5), one run under one
# integration test id (the run id), every product at the commit stack-lock.json names.
#
# Every product runs as a black box: Bifrost's make-b2-fixtures.sh, gates CLI, Heimdall jar and RogueNcmd; Hermod's
# installed worker and authoring API, its OPC UA sim, its Gradle perturb/readNode helpers and its scripts/lib/e05.py
# (relay, ledger counts, cross-check) and scripts/lib/emit_recovery_check.py (H3 dump, twin state, consistency); the
# twin's control jar; Muninn's jar; sparkplug-governance-lab's run-json-bridge-muninn-gate.sh; Vor's
# scripts/vor_gate.py; Forseti's `forseti gate --engine flink`; Huginn's jar and Bifrost's seam capture generator;
# this repository's scripts/run-e11.sh. Nothing is imported from a product and no product calls into this repository.
#
# Order of the run (the case ids follow the plan's steps; scenarios/e12-acceptance.json lists them):
#   1  S1/*  tools, lock, ports, builds, the inputs of every path (signing tools and fixtures, E09 Flink engine and
#            oracle on Linux, E10 Huginn jar and synthetic capture, the JSON bridge, Vor)
#   3a S3/bridge-*, S3/vor*, S3/forseti-flink: the product gates that bind fixed ports (1883, 48400), run before the
#            E12 stack takes 48400
#   1  S1/services, S1/sims: HiveMQ CE, Postgres, Temporal from their locked digests; Hermod's sim (the device) and
#            Bifrost's sim (Muninn's OPC UA source)
#   2  S2/*  temporary keys, approver and policy; Heimdall with the signing defaults kept; Hermod (NCMD, attestation,
#            emit); the twin (subscribed, signed setpoints); Muninn with a signed hierarchy and a floor file kept
#            across a restart; the profile check of everything the run launched, with its negative controls
#   3b S3/path-b, S3/forseti-live, S3/ids
#   4  S4/*  signed command vs ledger, device and twin; unsigned command refused; H1-03; publish-grant revocation;
#            broker cut and reconnect; E07 consistency subset in the E12 environment
#   5  S5/*  DB and broker outage, then within 60 s: engine terminal set = ledger, compensation per generation,
#            0 pending creation / publish / unprocessed, 0 duplicate business applies, 0 per-key mismatches; step
#            records; cleanup of services and keys
#   4  S4/e11-repeat: this repository's run-e11.sh, after the E12 stack is down (it binds Temporal 7233 and 48400)
#   4  S4/e07-full: E07 repeated with hermod's own scripts/run-outbound-emit-gate.sh in its signed profile, last
#            (its fixed ports: 1883, 1884, 7233, 8081, 15432, 18088-18090, 48400); its cases gate-T4,
#            E07-H2-01-resend, E07-T3-replay and E07-T3-03-reconnect stop and start its emit broker
#
# A case that cannot run does not stop the run: it is BLOCKED with its reason and the run goes on. Exit 0 when every
# case passed, 1 when a case failed, 3 otherwise. Ports (each overridable; a busy one is BLOCKED): broker
# E12_BROKER_PORT=1887, Postgres E12_PG_PORT=15443, Hermod API E12_HERMOD_PORT=18191, twin E12_TWIN_PORT=18182,
# Bifrost sim E12_BIFROST_SIM_PORT=48402, worker relay E12_RELAY_PORT=18832. Fixed by the products: Temporal 7233,
# Hermod's sim 48400; the JSON bridge and Vor gates bind 1883 and 48400 themselves.
#
#   bash scripts/run-e12.sh
#   # expect: [E12] report reports/<run-id>: N PASS, ... ; reports/<run-id>/ holds summary.json, junit.xml,
#   # versions.json, policy-check.json, event-diff.json, steps.json, ids.json
#
# Inputs from the environment: E12_AWARE_ZIP (the HiveMQ Sparkplug Aware Extension 4.33.4 zip; its SHA-256 is
# checked) or E12_AWARE_EXT (an extracted copy), E12_VOR_PYTHON (a Python with Vor's gate extra), E12_COMPOSE_PROJECT
# (an existing Compose project whose network to reuse), E12_FORSETI_SHARD (default inj-baseline), E12_SKIP (space-
# separated: bridge vor forseti e11 e07full; a skipped case is BLOCKED, never PASS), E12_HERMOD_COMPOSE_PROJECT (the
# Compose project hermod's stack and gate run under for S4/e07-full; default: the E12 project).
set -euo pipefail
# The whole script is one brace group, so bash parses all of it before running any of it.
{
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LIB="$ROOT/scripts/lib"
SCENARIO="$ROOT/scenarios/e12-acceptance.json"
LOCK="$ROOT/${STACK_LOCK:-stack-lock.json}"
WORK_DIR="${WORK_DIR:-work}"
SRC="$ROOT/$WORK_DIR/src"
E="$ROOT/$WORK_DIR/e12"
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
REPORT_DIR="$ROOT/reports/$RUN_ID"
TAG="e12-$RUN_ID"

E12_BROKER_PORT="${E12_BROKER_PORT:-1887}"
E12_PG_PORT="${E12_PG_PORT:-15443}"
E12_HERMOD_PORT="${E12_HERMOD_PORT:-18191}"
E12_TWIN_PORT="${E12_TWIN_PORT:-18182}"
E12_BIFROST_SIM_PORT="${E12_BIFROST_SIM_PORT:-48402}"
E12_RELAY_PORT="${E12_RELAY_PORT:-18832}"
TEMPORAL_PORT=7233
HERMOD_SIM_PORT=48400
PRODUCT_GATE_PORTS="1883 48400"
COMPOSE_PROJECT="${E12_COMPOSE_PROJECT:-yggdrasil-e12}"
COMPOSE_FILE="$ROOT/scripts/compose/e12-stack.yaml"
E12_SKIP=" ${E12_SKIP:-} "
FORSETI_SHARD="${E12_FORSETI_SHARD:-inj-baseline}"
AWARE_SHA256="e70014e239b41f896fb5f179f37dfbb1b92ff3933ffbf9e3b7ab8f404876ad39"   # 4.33.4, as sparkplug-governance-lab's CI pins it
CONVERGE_S=60

VER="1.0.0"
B2_PUBLISHER="b2-publisher"; B2_REF="mix-recipe"; UDT_REF="Line1-Mixer"; SP_REF="line1"
WRITER="recipe-writer"; ACTIVATOR="e12-activator"; APPROVER="e12-approver"; PROPOSER="proposer"; HAPPROVER="approver"   # the principal names Bifrost's hierarchy fixture names (submission.json proposedBy)
CMD_GROUP="Bifrost:Line1"; CMD_EDGE="recipe-edge-cmd"
EMIT_GROUP="Hermod"; EMIT_EDGE="Governance"; STREAM_ID="line-1"; EQUIPMENT_REF="e12-line-1"
MUNINN_GROUP="E12:Line1-$$"; MUNINN_EDGE="recipe-edge"; NS_URI="urn:bifrost:opcua:sim"; INSTANCE="Line1/Mixer1"
HSTREAM="hierarchy-line"; HEQUIP="record-line-a"
RPM_NODE="ns=2;s=Recipe/Rpm"
BROKER_URL="tcp://localhost:$E12_BROKER_PORT"
HAPI="http://127.0.0.1:$E12_HERMOD_PORT"
TAPI="http://127.0.0.1:$E12_TWIN_PORT"

PY=""
for c in python3 python; do "$c" -c "import sys; assert sys.version_info >= (3, 8)" >/dev/null 2>&1 && { PY="$c"; break; }; done
. "$LIB/gate.sh"     # jp, sha_of, now_ms, clean, jvm_*, port_busy, wait_port, wait_line (its case helpers are not used)
. "$LIB/e12.sh"

rm -rf "$E"
mkdir -p "$E/logs" "$E/out" "$E/keys"
: >"$E/cases.tsv"; : >"$E/policy.tsv"; : >"$E/events.tsv"; : >"$E/steps.tsv"; : >"$E/ids.tsv"; : >"$E/profile.tsv"
[ -n "$PY" ] || { echo "[E12] BLOCKED S1/tools: python 3.8+ not found"; exit 3; }
e12_load_scenario
skipped() { case "$E12_SKIP" in *" $1 "*) return 0 ;; esac; return 1; }
SKIP_WHY="skipped by E12_SKIP (a development switch); a skipped case is not an acceptance result"

dc() { docker compose -p "$COMPOSE_PROJECT" -f "$(jp "$COMPOSE_FILE")" "$@"; }
lock_get() { "$PY" -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8"))
for k in sys.argv[2].split("."): d=d[k]
print(d)' "$(jp "$LOCK")" "$1" | tr -d '\r'; }
json_get() { "$PY" -c 'import json,sys
d=json.load(open(sys.argv[1], encoding="utf-8"))
for k in sys.argv[2].split("."):
    d = d[int(k)] if isinstance(d, list) else d.get(k) if isinstance(d, dict) else None
    if d is None: break
print("" if d is None else d)' "$(jp "$1")" "$2" 2>/dev/null | tr -d '\r'; }
jbody() { printf '%s' "$1" | "$PY" -c 'import json,sys
try: d=json.loads(sys.stdin.buffer.read())
except Exception: print(""); sys.exit(0)
for k in sys.argv[1].split("."):
    d = d[int(k)] if isinstance(d, list) else d.get(k) if isinstance(d, dict) else None
    if d is None: break
print("" if d is None else d)' "$2" 2>/dev/null | tr -d '\r'; }
newid() { "$PY" -c 'import uuid; print(uuid.uuid4())' | tr -d '\r'; }

on_fail_dump() {
  local f
  for f in "$E"/logs/*.log; do
    [ -s "$f" ] || continue
    case "$f" in *gate-*|*e11-run*|*forseti*) continue ;; esac
    echo "--- tail $(basename "$f") ---"; tail -8 "$f" | tr -d '\r'
  done
}

# ---- process launch: the exact environment and arguments go into profile.tsv, which S2/policy-env checks -----
profile_env() { local p="$1" kv; shift; for kv in "$@"; do printf '%s\tenv\t%s\t%s\n' "$p" "${kv%%=*}" "${kv#*=}" >>"$E/profile.tsv"; done; }
profile_args() { local p="$1" i=0 a; shift; for a in "$@"; do printf '%s\targ\t%s\t%s\n' "$p" "$i" "$a" >>"$E/profile.tsv"; i=$((i + 1)); done; }
profile_props() { local p="$1" a k; shift
  for a in "$@"; do case "$a" in --*=*) k="${a%%=*}"; printf '%s\tprop\t%s\t%s\n' "$p" "${k#--}" "${a#*=}" >>"$E/profile.tsv" ;; esac; done; }
# The two Heimdall signing settings are removed from every launched process's environment, so neither a caller's
# shell nor a product default can slip an `off` in; S2/policy-env also records the run's own shell.
SCRUB=(-u REQUIRE_SIGNED_COMMAND -u REQUIRE_SIGNED_ACTIVATION -u ENFORCEMENT_LOG_ONLY)
e12_jvm() {  # role log profile-name [VAR=value ...] -- java-args...
  local role="$1" log="$2" prof="$3"; shift 3
  local envs=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do envs+=("$1"); shift; done
  shift
  [ -n "$prof" ] && { profile_env "$prof" "${envs[@]}"; profile_args "$prof" "$@"; profile_props "$prof" "$@"; }
  env "${SCRUB[@]}" "${envs[@]}" java "-De11.role=$TAG-$role" "$@" >"$log" 2>&1 &
}

STACK_STARTED=0; PROXY_STARTED=0
stop_e12_processes() {
  jvm_stop_all heimdall worker api twin muninn muninn-obs hermod-sim bifrost-sim rogue gates >/dev/null 2>&1 || true
  if [ "$PROXY_STARTED" = 1 ] && [ -f "$E/relay/pid" ]; then
    local p; p="$(cat "$E/relay/pid" 2>/dev/null || true)"
    if [ -n "$p" ]; then
      if [ "$ON_WINDOWS" = 1 ]; then taskkill //F //T //PID "$p" >/dev/null 2>&1 || true; else kill "$p" >/dev/null 2>&1 || true; fi
    fi
    PROXY_STARTED=0
  fi
}
stop_e12_stack() {
  if [ "$STACK_STARTED" = 1 ]; then
    # Kept for diagnosis: the broker's own log and the relay's connection and command events.
    dc logs --timestamps e12-hivemq >"$E/logs/hivemq.log" 2>&1 || true
    [ -f "$E/relay/events.log" ] && cp "$E/relay/events.log" "$E/logs/relay-events.log" 2>/dev/null || true
  fi
  if [ "$STACK_STARTED" = 1 ] && [ "${E12_KEEP_STACK:-0}" != 1 ]; then
    dc rm -fsv e12-hivemq e12-postgres e12-temporal >/dev/null 2>&1 || true
    STACK_STARTED=0
  fi
}
delete_keys() {
  rm -rf "$E/keys" "$E/b2/.keys" "$E/b2/.src" "$E/b2/.scratch" "$E/hermod/recovery.token" 2>/dev/null || true
  find "$E" -name '*.key' -type f -delete 2>/dev/null || true
}
cleanup() {
  local rc=$?
  stop_e12_processes
  stop_e12_stack
  declare -F stop_hermod_stack >/dev/null && stop_hermod_stack
  delete_keys
  if [ "${E12_REPORT_WRITTEN:-0}" = 0 ]; then
    [ -n "$CASE" ] && e12_record "$CASE" FAIL "run exited with status $rc inside the case" ""
    e12_write_report "run exited with status $rc"
  fi
}
trap cleanup EXIT

stack_images() {  # the image each E12 service runs: reference|image id; read while the containers exist
  local imgs="" s
  for s in e12-hivemq e12-postgres e12-temporal; do
    imgs="$imgs$s=$(dc ps -aq "$s" 2>/dev/null | head -1 | xargs -r docker inspect --format '{{.Config.Image}}|{{.Image}}' 2>/dev/null || true);"
  done
  printf '%s' "$imgs"
}
STACK_IMAGES=""
write_versions() {
  local imgs="${STACK_IMAGES:-$(stack_images)}"
  "$PY" - "$(jp "$E/versions.json")" "$(jp "$LOCK")" "$(jp "$SRC")" "$RUN_ID" "$imgs" \
    "$(java -version 2>&1 | head -1 | tr -d '\r')" "$(git rev-parse HEAD 2>/dev/null || echo unknown)" \
    "$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')" "${JAR_SUMS:-}" "${EXTRA_IMAGES:-}" "$(jp "$E/sub-runs.tsv")" <<'PY'
import json, os, subprocess, sys
out, lock_path, src, run, imgs, java, ic, idirty, jars, extra, subs = sys.argv[1:]
lock = json.load(open(lock_path, encoding="utf-8"))
repos = {}
for name, r in lock["repos"].items():
    d = os.path.join(src, name)
    def git(*a):
        try:
            return subprocess.run(["git", "-C", d] + list(a), capture_output=True, text=True, check=True).stdout.strip()
        except Exception:
            return None
    head = git("rev-parse", "HEAD")
    st = git("status", "--porcelain", "--untracked-files=no")
    repos[name] = {"locked": r["commit"], "checkedOut": head, "matchesLock": head == r["commit"],
                   "dirtyTrackedFiles": None if st is None else len([l for l in st.splitlines() if l.strip()])}
containers = {}
for item in imgs.split(";"):
    if "=" not in item:
        continue
    svc, val = item.split("=", 1)
    ref, _, iid = val.partition("|")
    containers[svc] = {"reference": ref or None, "imageId": iid or None}
extra_images = {}
for item in extra.split(";"):
    if "=" in item:
        k, v = item.split("=", 1)
        extra_images[k] = v
sub_runs = []
if os.path.isfile(subs):
    for line in open(subs, encoding="utf-8"):
        p = line.rstrip("\r\n").split("\t")
        if len(p) >= 4:
            sub_runs.append({"case": p[0], "tool": p[1], "exitCode": p[2], "report": p[3]})
json.dump({"runId": run, "integrationTestId": "E12-" + run,
           "integration": {"commit": ic, "dirtyFiles": int(idirty or 0)},
           "lockImages": lock.get("images", {}), "repos": repos, "containers": containers,
           "productGateImages": extra_images,
           "productGateImagesNote": "images that product gates and product locks name by digest but stack-lock.json "
                                    "does not list yet (proposed lock additions)",
           "jarSha256": dict(j.split("=", 1) for j in jars.split(";") if "=" in j),
           "subRuns": sub_runs, "java": java}, open(out, "w", encoding="utf-8", newline="\n"), indent=2)
PY
}
sub_run() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >>"$E/sub-runs.tsv"; }

# =======================================================================================================
# Step 1: preflight
c_tools() {
  local t
  for t in docker java jps mvn git curl sha256sum; do command -v "$t" >/dev/null 2>&1 || { blk "$t not found on PATH"; return 3; }; done
  docker info >/dev/null 2>&1 || { blk "docker daemon not reachable"; return 3; }
  docker compose version >/dev/null 2>&1 || { blk "docker compose not available"; return 3; }
  ACTUAL="docker, java, jps, mvn, git, curl, sha256sum, python found; $(java -version 2>&1 | head -1 | tr -d '\r')"
}
run_case S1/tools -- c_tools

REPOS="bifrost forseti hermod huginn mimir muninn resequence-twin-lab sparkplug-governance-lab tyr vor"
c_lock() {
  STACK_LOCK="$(jp "$LOCK")" WORK_DIR="$WORK_DIR" bash scripts/checkout-locked.sh >"$E/logs/checkout.log" 2>&1 \
    || { blk "checkout-locked.sh failed: $(tail -1 "$E/logs/checkout.log")"; return 3; }
  local r want n=0
  for r in $REPOS; do
    want="$(lock_get "repos.$r.commit")"
    [ "$(git -C "$SRC/$r" rev-parse HEAD 2>/dev/null)" = "$want" ] || { blk "$r is not at its locked commit $want"; return 3; }
    n=$((n + 1))
  done
  export E12_IMAGE_HIVEMQ E12_IMAGE_POSTGRES E12_IMAGE_TEMPORAL E12_BROKER_PORT E12_PG_PORT
  E12_IMAGE_HIVEMQ="$(lock_get images.hivemq-ce)"; E12_IMAGE_POSTGRES="$(lock_get images.postgres)"
  E12_IMAGE_TEMPORAL="$(lock_get images.temporal-auto-setup)"
  # Images the product gates pin themselves (the json bridge recorder and Forseti's Kafka), recorded per run.
  local mosq kafka
  mosq="$(grep -m1 -o 'eclipse-mosquitto@sha256:[0-9a-f]\{64\}' "$SRC/sparkplug-governance-lab/scripts/run-json-bridge-muninn-gate.sh" || true)"
  kafka="apache/kafka@$(json_get "$SRC/forseti/live/stack-lock.json" images.kafka.digest)"
  # The product-pinned images must be the ones stack-lock.json locks.
  [ -n "$mosq" ] && [ "$mosq" = "$(lock_get images.mosquitto)" ] || no "the json bridge gate pins '${mosq:-nothing}', stack-lock.json locks '$(lock_get images.mosquitto)'" || return 1
  [ "$kafka" = "$(lock_get images.kafka)" ] || no "forseti's live lock pins '$kafka', stack-lock.json locks '$(lock_get images.kafka)'" || return 1
  EXTRA_IMAGES="eclipse-mosquitto (sparkplug-governance-lab json bridge recorder)=${mosq:-unknown};apache/kafka (forseti live/stack-lock.json)=$kafka;hivemq/hivemq-ce:latest (vor docker-compose.yml, unpinned)=see S1/inputs-bridge"
  case_inputs "$LOCK"
  ACTUAL="$n repositories at their locked commits; images pinned by digest; product-pinned images equal the lock: $mosq, $kafka"
}
run_case S1/lock S1/tools -- c_lock
BIFROST="$SRC/bifrost"; MUNINN="$SRC/muninn"; HERMOD="$SRC/hermod"; TWIN="$SRC/resequence-twin-lab"
SGL="$SRC/sparkplug-governance-lab"; VOR="$SRC/vor"; FORSETI="$SRC/forseti"; HUGINN="$SRC/huginn"

# A build output is reused only when it was built from the checkout's current commit: build-stamps/<repo> records the
# commit of the last successful E12 build, so moving a repository in stack-lock.json rebuilds it.
stale() { [ "$(cat "$WORK_DIR/build-stamps/$1" 2>/dev/null)" != "$(git -C "$SRC/$1" rev-parse HEAD)" ]; }
stamp() { mkdir -p "$WORK_DIR/build-stamps"; git -C "$SRC/$1" rev-parse HEAD >"$WORK_DIR/build-stamps/$1"; }
c_build() {
  local f
  if stale bifrost || [ ! -f "$BIFROST/gates/target/bifrost-gates.jar" ] || [ ! -f "$BIFROST/sim/target/bifrost-sim.jar" ] || [ ! -f "$BIFROST/heimdall/target/bifrost-heimdall.jar" ]; then
    (cd "$BIFROST" && mvn -q -pl core,sim,gates,heimdall -am install -DskipTests) >"$E/logs/build-bifrost.log" 2>&1 || { blk "Bifrost build failed"; return 3; }
  fi
  ! stale muninn && [ -f "$MUNINN/target/muninn.jar" ] || (cd "$MUNINN" && mvn -q package -DskipTests) >"$E/logs/build-muninn.log" 2>&1 || { blk "Muninn build failed"; return 3; }
  if stale hermod || [ ! -d "$HERMOD/authoring-api/build/install/authoring-api/lib" ] || [ ! -d "$HERMOD/opcua/build/install/opcua/lib" ] || [ ! -d "$HERMOD/app/build/install/app/lib" ]; then
    (cd "$HERMOD" && ./gradlew -q --no-daemon :authoring-api:installDist :opcua:installDist :app:installDist) >"$E/logs/build-hermod.log" 2>&1 || { blk "Hermod build failed"; return 3; }
  fi
  # The worker binds every packaged workflow, demo-with-greet included, so io.example.greet must be published before
  # it starts (hermod scripts/run-r2-ncmd-gate.sh names run-add-block-gate.sh for that). Built as that gate builds it.
  if stale hermod || [ ! -f "$HERMOD/examples/greet-plugin/build/libs/greet-plugin.jar" ]; then
    { (cd "$HERMOD" && ./gradlew -q --no-daemon :core:publishToMavenLocal :sdk:publishToMavenLocal) \
      && (cd "$HERMOD/examples/greet-plugin" && ./gradlew -q build); } >"$E/logs/build-greet.log" 2>&1 || { blk "Hermod's greet plugin build failed"; return 3; }
  fi
  GREET_JAR="$HERMOD/examples/greet-plugin/build/libs/greet-plugin.jar"
  TWIN_JAR="$(ls "$TWIN"/control/target/resequence-twin-control-*.jar 2>/dev/null | grep -v '\.original$' | head -1 || true)"
  if stale resequence-twin-lab || [ -z "$TWIN_JAR" ]; then
    (cd "$TWIN" && mvn -q -f control/pom.xml package -DskipTests) >"$E/logs/build-twin.log" 2>&1 || { blk "twin build failed"; return 3; }
    TWIN_JAR="$(ls "$TWIN"/control/target/resequence-twin-control-*.jar 2>/dev/null | grep -v '\.original$' | head -1 || true)"
  fi
  ! stale huginn && [ -f "$HUGINN/cli/target/huginn.jar" ] || (cd "$HUGINN" && mvn -q install -DskipTests) >"$E/logs/build-huginn.log" 2>&1 || { blk "Huginn build failed"; return 3; }
  GATES_JAR="$BIFROST/gates/target/bifrost-gates.jar"; SIM_JAR="$BIFROST/sim/target/bifrost-sim.jar"
  HEIMDALL_JAR="$BIFROST/heimdall/target/bifrost-heimdall.jar"; MUNINN_JAR="$MUNINN/target/muninn.jar"
  HAPI_LIB="$HERMOD/authoring-api/build/install/authoring-api/lib"; HOPC_LIB="$HERMOD/opcua/build/install/opcua/lib"
  HAPP_LIB="$HERMOD/app/build/install/app/lib"; HUGINN_JAR="$HUGINN/cli/target/huginn.jar"
  for f in "$GATES_JAR" "$SIM_JAR" "$HEIMDALL_JAR" "$MUNINN_JAR" "$HAPI_LIB/authoring-api.jar" "$HOPC_LIB/opcua.jar" "$HAPP_LIB/app.jar" "$TWIN_JAR" "$HUGINN_JAR" "$GREET_JAR"; do
    [ -n "$f" ] && [ -f "$f" ] || { blk "missing after build: ${f:-twin control jar}"; return 3; }
  done
  for f in bifrost muninn hermod resequence-twin-lab huginn; do stamp "$f"; done
  JAR_SUMS="bifrost-gates=$(sha_of "$GATES_JAR");bifrost-sim=$(sha_of "$SIM_JAR");bifrost-heimdall=$(sha_of "$HEIMDALL_JAR");muninn=$(sha_of "$MUNINN_JAR");hermod-authoring-api=$(sha_of "$HAPI_LIB/authoring-api.jar");hermod-opcua=$(sha_of "$HOPC_LIB/opcua.jar");hermod-app=$(sha_of "$HAPP_LIB/app.jar");twin-control=$(sha_of "$TWIN_JAR");huginn=$(sha_of "$HUGINN_JAR");hermod-greet-plugin=$(sha_of "$GREET_JAR")"
  CASE_INPUTS="$JAR_SUMS"
  ACTUAL="10 jars built from the locked commits (Bifrost gates, sim, Heimdall; Muninn; Hermod API, OPC UA, worker, greet plugin; twin; Huginn)"
}
run_case S1/build S1/lock -- c_build
GATES_W="$(jp "${GATES_JAR:-/nonexistent}")"
gates() { java "-De11.role=$TAG-gates" -jar "$GATES_W" "$@"; }

c_inputs_signing() {
  local f
  for f in "$BIFROST/scripts/make-b2-fixtures.sh" "$BIFROST/scripts/_publish-recipe.sh" "$BIFROST/scripts/fixtures/activation/udt-Line1-Mixer.json" \
           "$BIFROST/scripts/fixtures/activation/conformance-recipe.json" "$BIFROST/heimdall/registry/policy.command.json" \
           "$BIFROST/core/src/test/resources/mapping-fixtures/equipment-hierarchy/proposal.json" \
           "$MUNINN/scripts/fixtures/Line1-Mixer-1.0.0.json" "$HERMOD/model/recipe-setpoints.yaml" \
           "$HERMOD/scripts/fixtures/compose/ot-recipe-stage-activate.json" "$HERMOD/scripts/lib/e05.py" \
           "$HERMOD/scripts/lib/emit_recovery_check.py" "$HERMOD/registry/src/main/resources/registry-schema.sql" \
           "$HERMOD/app/src/main/resources/schema.sql"; do
    [ -f "$f" ] || { blk "missing input ${f#"$SRC"/}"; return 3; }
  done
  # The key tool works from an empty directory (the signed material is generated per run, never committed).
  mkdir -p "$E/out/keyprobe"
  gates identity keygen e12-probe --out "$(jp "$E/out/keyprobe")" >"$E/out/keyprobe.txt" 2>"$E/logs/keyprobe.log" || { blk "gates identity keygen failed"; return 3; }
  grep -q '"principal" *: *"e12-probe"' "$E/out/keyprobe.txt" || { blk "identity keygen printed no authorized-keys line"; return 3; }
  rm -rf "$E/out/keyprobe"
  case_inputs "$BIFROST/heimdall/registry/policy.command.json" "$HERMOD/model/recipe-setpoints.yaml" "$MUNINN/scripts/fixtures/Line1-Mixer-1.0.0.json"
  ACTUAL="empty work directory; Bifrost's generator, publish helper, activation, hierarchy and command-policy fixtures, Muninn's UDT, Hermod's setpoints, saga and helpers present; keygen works"
}
run_case S1/inputs-signing S1/build -- c_inputs_signing

c_inputs_e09() {
  if skipped forseti; then blk "$SKIP_WHY"; return 3; fi
  [ "$(uname -s)" = Linux ] || { blk "the E09 Flink replay runs Flink's application-mode cluster on a Linux runner (plan E12 step 1); this host is $(uname -s)"; return 3; }
  [ -f "$FORSETI/gate/flink-shards.json" ] || { blk "forseti has no gate/flink-shards.json"; return 3; }
  "$PY" -c 'import json,sys; d=json.load(open(sys.argv[1])); assert sys.argv[2] in [s["name"] for s in d["shards"]]' \
    "$FORSETI/gate/flink-shards.json" "$FORSETI_SHARD" || { blk "shard $FORSETI_SHARD is not in gate/flink-shards.json"; return 3; }
  if [ ! -f "$FORSETI/cli/target/forseti.jar" ] || [ ! -d "$FORSETI/engine-flink/target/engine" ]; then
    (cd "$FORSETI" && mvn -B -ntp -q install -DskipTests) >"$E/logs/build-forseti.log" 2>&1 || { blk "forseti build failed (logs/build-forseti.log)"; return 3; }
  fi
  [ -f "$FORSETI/cli/target/forseti.jar" ] && [ -d "$FORSETI/engine-flink/target/engine" ] || { blk "the Flink provided modules (engine-flink/target/engine) are missing after the build"; return 3; }
  FORSETI_PY="${E12_FORSETI_PYTHON:-$PY}"
  "$FORSETI_PY" -c 'import forseti_oracle' >/dev/null 2>&1 \
    || { blk "Forseti's oracle is not installed for $FORSETI_PY (pip install -e 'forseti/oracle[dev]')"; return 3; }
  ACTUAL="Linux; forseti.jar and engine-flink/target/engine built from the locked commit; oracle importable; shard $FORSETI_SHARD"
}
run_case S1/inputs-e09 S1/build -- c_inputs_e09

c_inputs_e10() {
  local cap="$E/out/huginn-seam-s7.pcap" want got
  "$PY" -X utf8 "$(jp "$BIFROST/scripts/make-huginn-seam-capture.py")" "$(jp "$cap")" >"$E/logs/huginn-capture.log" 2>&1 \
    || { blk "Bifrost's synthetic capture generator failed"; return 3; }
  want="$(awk '$2 == "huginn-seam-s7.pcap" { print $1 }' "$BIFROST/scripts/fixtures/huginn-seam/SHA256SUMS" | tr -d '\r')"
  got="$(sha_of "$cap")"
  [ -n "$want" ] || { blk "scripts/fixtures/huginn-seam/SHA256SUMS pins no capture"; return 3; }
  [ "$got" = "$want" ] || no "the synthetic capture hashes to $got, pinned $want" || return 1
  [ "$(stat -c %s "$cap")" -gt 24 ] || no "the capture holds no packet" || return 1
  case_inputs "$HUGINN_JAR" "$cap"
  ACTUAL="Huginn jar from the locked commit ($(sha_of "$HUGINN_JAR" | cut -c1-12)); synthetic capture regenerated, sha256 $got = pinned"
}
run_case S1/inputs-e10 S1/build -- c_inputs_e10

AWARE_DIR="$E/aware/hivemq-sparkplug-aware-extension"
c_inputs_bridge() {
  [ -f "$SGL/scripts/run-json-bridge-muninn-gate.sh" ] || { blk "sparkplug-governance-lab has no run-json-bridge-muninn-gate.sh"; return 3; }
  [ -f "$VOR/scripts/vor_gate.py" ] || { blk "vor has no scripts/vor_gate.py"; return 3; }
  if [ -n "${E12_AWARE_EXT:-}" ]; then
    [ -f "$E12_AWARE_EXT/hivemq-extension.xml" ] || { blk "E12_AWARE_EXT has no hivemq-extension.xml"; return 3; }
    mkdir -p "$E/aware"; cp -R "$E12_AWARE_EXT" "$AWARE_DIR"
  elif [ -n "${E12_AWARE_ZIP:-}" ] && [ -f "$E12_AWARE_ZIP" ]; then
    [ "$(sha_of "$E12_AWARE_ZIP")" = "$AWARE_SHA256" ] || { blk "E12_AWARE_ZIP sha256 is not the pinned $AWARE_SHA256"; return 3; }
    mkdir -p "$E/aware"
    "$PY" -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$(jp "$E12_AWARE_ZIP")" "$(jp "$E/aware")" \
      || { blk "could not extract E12_AWARE_ZIP"; return 3; }
  else
    blk "the HiveMQ Sparkplug Aware Extension is not provided (set E12_AWARE_ZIP to the 4.33.4 zip, sha256 $AWARE_SHA256)"; return 3
  fi
  ls "$AWARE_DIR"/hivemq-sparkplug-aware-extension-*.jar >/dev/null 2>&1 || { blk "the aware extension has no jar"; return 3; }
  VOR_PY="${E12_VOR_PYTHON:-$PY}"
  "$VOR_PY" -c 'import asyncua, mcp, paho.mqtt.client' >/dev/null 2>&1 || { blk "no Python with Vor's gate extra (set E12_VOR_PYTHON; pip install -e 'vor[gate]')"; return 3; }
  # The gate starts Vor's server as 'python -m vor.server': the installed package must be this locked checkout.
  local vorpkg; vorpkg="$("$VOR_PY" -c 'import os, vor; print(os.path.realpath(vor.__file__))' 2>/dev/null | tr -d '\r' | tr '\\' '/')"
  case "${vorpkg,,}" in "$(jp "$VOR" | tr '[:upper:]' '[:lower:]')"/*) ;;
    *) blk "E12_VOR_PYTHON imports vor from '${vorpkg:-nowhere}', not from the locked checkout (pip install -e work/src/vor[gate])"; return 3 ;; esac
  # vor's docker-compose.yml names hivemq/hivemq-ce:latest, not a digest: run it only when that tag is the locked image.
  docker image inspect hivemq/hivemq-ce:latest --format '{{.Id}}' >"$E/out/vor-latest.txt" 2>/dev/null \
    || { blk "hivemq/hivemq-ce:latest is not present locally; vor's compose would pull an unpinned image"; return 3; }
  [ "$(tr -d '\r\n' <"$E/out/vor-latest.txt")" = "$(lock_get images.hivemq-ce | sed 's/.*@//')" ] \
    || { blk "hivemq/hivemq-ce:latest is $(cat "$E/out/vor-latest.txt"), not the locked digest; vor's compose names the tag only"; return 3; }
  EXTRA_IMAGES="${EXTRA_IMAGES/see S1\/inputs-bridge/$(tr -d '\r\n' <"$E/out/vor-latest.txt") (= the locked hivemq-ce digest)}"
  case_inputs "$AWARE_DIR"
  ACTUAL="JSON bridge gate, Vor gate, aware extension 4.33.4 (sha256 pinned), Vor Python, hivemq-ce:latest = locked digest"
}
run_case S1/inputs-bridge S1/build -- c_inputs_bridge

c_ports() {
  local p
  for p in "$E12_BROKER_PORT" "$E12_PG_PORT" "$TEMPORAL_PORT" "$E12_HERMOD_PORT" "$E12_TWIN_PORT" "$HERMOD_SIM_PORT" "$E12_BIFROST_SIM_PORT" "$E12_RELAY_PORT"; do
    port_busy "$p" && { blk "host port $p is already in use"; return 3; }
  done
  ACTUAL="ports $E12_BROKER_PORT $E12_PG_PORT $TEMPORAL_PORT $E12_HERMOD_PORT $E12_TWIN_PORT $HERMOD_SIM_PORT $E12_BIFROST_SIM_PORT $E12_RELAY_PORT free"
}
run_case S1/ports S1/tools -- c_ports

# =======================================================================================================
# Step 3, part a: the product gates that bind fixed ports, before the E12 stack takes 48400.
product_ports_free() { local p; for p in $PRODUCT_GATE_PORTS; do port_busy "$p" && return 1; done; return 0; }
sgl_gate() {  # label args...: sparkplug-governance-lab's own gate at the locked commit; sets GATE_RC, GATE_LOG, GATE_WORK
  local label="$1"; shift
  GATE_LOG="$E/logs/gate-$label.log"
  profile_args "gate:sgl-$label" "$@"
  set +e
  ( cd "$SGL" && MUNINN_CP="$(jp "$MUNINN_JAR")" SIM_CP="$(jp "$SIM_JAR")" HEIMDALL_CP="$(jp "$HEIMDALL_JAR")" GATES_JAR="$(jp "$GATES_JAR")" \
      AWARE_EXT="$(jp "$AWARE_DIR")" MUNINN_FIXTURE="../muninn/scripts/fixtures/Line1-Mixer-1.0.0.json" \
      HIER_BUNDLE="../bifrost/core/src/test/resources/mapping-fixtures/equipment-hierarchy" \
      bash scripts/run-json-bridge-muninn-gate.sh "$@" ) >"$GATE_LOG" 2>&1
  GATE_RC=$?
  set -e
  local dev=""; for a in "$@"; do [ "$a" = --device ] && dev="-device"; done
  GATE_WORK="$SGL/build/json-bridge-gate$dev"
  local c; c="$(printf '%s\n' "$@" | grep -A1 -- '--control' | tail -1 || true)"
  [ -z "$c" ] || [ "$c" = "--control" ] || GATE_WORK="$GATE_WORK-control-$c"
  sub_run "$CASE" "sparkplug-governance-lab run-json-bridge-muninn-gate.sh $*" "$GATE_RC" "${GATE_WORK#"$ROOT"/}"
  mkdir -p "$E/product/sgl-$label"; cp -R "$GATE_WORK/logs" "$E/product/sgl-$label/" 2>/dev/null || true
}
c_bridge() {  # node|device
  if skipped bridge; then blk "$SKIP_WHY"; return 3; fi
  product_ports_free || { blk "port 1883 or 48400 is busy (the JSON bridge gate binds both itself)"; return 3; }
  local mode="$1" args=()
  [ "$mode" = device ] && args=(--device)
  sgl_gate "$mode" "${args[@]}"
  local L="$GATE_WORK/logs"
  local outcome; outcome="$(grep -m1 '^outcome=' "$L/outcome.txt" 2>/dev/null | cut -d= -f2 | tr -d '\r')"
  local starts; starts="$(grep -m1 '^muninnStarts=' "$L/outcome.txt" 2>/dev/null | cut -d= -f2 | tr -d '\r')"
  local gmode; gmode="$(grep -m1 '^mode=' "$L/outcome.txt" 2>/dev/null | cut -d= -f2- | tr -d '\r')"
  case_inputs "$L/verification.txt" "$L/order.txt"
  [ "$GATE_RC" = 3 ] && { blk "the product gate is BLOCKED: $(grep -m1 '^\[GATE\] BLOCKED' "$GATE_LOG" | tr -d '\r')"; return 3; }
  [ "$GATE_RC" = 0 ] || no "the product gate exited $GATE_RC: $(grep -E '^\[GATE\] (FAIL|PASS)' "$GATE_LOG" | tail -1 | tr -d '\r')" || return 1
  grep -q "^\[GATE\] PASS run-json-bridge-muninn-gate.sh" "$GATE_LOG" || no "no [GATE] PASS line" || return 1
  grep -q "not a signed result" "$GATE_LOG" && { no "the gate reported an unsigned result"; return 1; }
  [ "$outcome" = PASS ] || no "outcome.txt says $outcome" || return 1
  printf '%s' "$gmode" | e12_has "signed" && ! printf '%s' "$gmode" | e12_has unsigned || no "mode '$gmode' is not signed" || return 1
  [ "${starts:-0}" -ge 1 ] || no "Muninn started ${starts:-0} times" || return 1
  grep -q "recipes verified: 2/2" "$L/verification.txt" || no "the recipes were not verified 2/2" || return 1
  head -1 "$L/order.txt" | e12_has "init: .* emptied" || no "the first step was not the initialisation of an empty work directory" || return 1
  ! grep -q -- "--allow-unsigned" "$L/order.txt" "$L/muninn.log" 2>/dev/null || no "Muninn was given an allow-unsigned flag" || return 1
  if [ "$mode" = device ]; then
    grep -q "hierarchy verified: 1/1" "$L/verification.txt" || no "the hierarchy was not verified 1/1" || return 1
    # init -> signed material -> verification -> start, in that order, in one empty work directory (SP-01 step 5)
    "$PY" - "$(jp "$L/order.txt")" <<'PY' || { no "order.txt is not init -> signed recipes -> hierarchy -> keys deleted -> verify -> Muninn start"; return 1; }
import sys
lines = [l.strip() for l in open(sys.argv[1], encoding="utf-8")]
want = ["init:", "signed material: recipes", "signed material: hierarchy", "private keys deleted", "recipes verified 2/2",
        "hierarchy verified 1/1", "Muninn start 1:"]
pos = []
for w in want:
    hit = [i for i, l in enumerate(lines) if w in l]
    if not hit:
        sys.exit(1)
    pos.append(hit[0])
sys.exit(0 if pos == sorted(pos) else 1)
PY
  fi
  local sp02; sp02="$(grep -E '^\[GATE\] .*(phase 1[1-4]|SP-02|session)' "$GATE_LOG" | wc -l | tr -d ' ')"
  [ "$sp02" -ge 4 ] || no "the session cut and recovery phases (11-14, SP-02) did not all run ($sp02 lines)" || return 1
  observation_ids_from "$L" "$mode"
  ACTUAL="product gate PASS ($gmode); Muninn started $starts times from verified paths; recipes 2/2$([ "$mode" = device ] && echo ', hierarchy 1/1, first device start from an empty work directory' || true); phases 1-14 incl. SP-02 session cut/recovery"
}
observation_ids_from() {  # logs-dir mode: Sparkplug observations the gate recorded (first NBIRTH, DBIRTH, DDATA)
  local L="$1" m="$2" t
  for t in NBIRTH DBIRTH DDATA NDATA; do
    grep -m1 -o "spBv1.0/[^ ]*/$t/[^ ]*" "$L/spb.log" 2>/dev/null | head -1 | while read -r topic; do id_record observation "$m:$t:$topic" "$CASE" "first $t on the bridge gate's broker"; done
  done
}
run_case S3/bridge-node S1/inputs-bridge S1/inputs-signing -- c_bridge node
run_case S3/bridge-device S1/inputs-bridge S1/inputs-signing -- c_bridge device

c_bridge_control() {
  if skipped bridge; then blk "$SKIP_WHY"; return 3; fi
  product_ports_free || { blk "port 1883 or 48400 is busy"; return 3; }
  sgl_gate control-head-changed --device --control head-changed
  local L="$GATE_WORK/logs"
  [ "$GATE_RC" = 0 ] || no "the control exited $GATE_RC: $(grep -E '^\[GATE\]' "$GATE_LOG" | tail -1 | tr -d '\r')" || return 1
  grep -q "^\[GATE\] PASS control head-changed --device: FAIL (prestart-mismatch" "$GATE_LOG" || no "the control did not fail at the pre-start comparison" || return 1
  grep -q '^muninnStarts=0' "$L/outcome.txt" || no "Muninn was started" || return 1
  ACTUAL="negative control: head changed after verification -> FAIL prestart-mismatch, Muninn started 0 times"
}
run_case S3/bridge-control S1/inputs-bridge -- c_bridge_control

vor_gate() {  # label args...
  local label="$1"; shift
  GATE_LOG="$E/logs/gate-vor-$label.log"
  profile_args "gate:vor-$label" "$@"
  # Vor's compose names its broker container vor-hivemq-ce and the gate only stops it; remove it after the gate when
  # this run created it (a container of that name that existed before is not ours and is left alone).
  local had_vor=0; docker inspect vor-hivemq-ce >/dev/null 2>&1 && had_vor=1
  set +e
  ( cd "$VOR" && COMPOSE_PROJECT_NAME="$COMPOSE_PROJECT" "$VOR_PY" -X utf8 scripts/vor_gate.py --bifrost "$(jp "$BIFROST")" --muninn "$(jp "$MUNINN")" \
      --reports "$(jp "$E/product/vor-$label")" "$@" ) >"$GATE_LOG" 2>&1
  GATE_RC=$?
  [ "$had_vor" = 1 ] || docker rm -f vor-hivemq-ce >/dev/null 2>&1
  set -e
  sub_run "$CASE" "vor scripts/vor_gate.py $*" "$GATE_RC" "${WORK_DIR}/e12/product/vor-$label"
  VOR_SUMMARY="$(ls "$E/product/vor-$label"/*/summary.json 2>/dev/null | head -1 || true)"
}
c_vor() {
  if skipped vor; then blk "$SKIP_WHY"; return 3; fi
  product_ports_free || { blk "port 1883 or 48400 is busy (the Vor gate binds both itself)"; return 3; }
  vor_gate all-signed --all-signed
  [ "$GATE_RC" = 2 ] && { blk "the Vor gate is BLOCKED: $(grep -m1 BLOCKED "$GATE_LOG" | tr -d '\r')"; return 3; }
  [ -n "$VOR_SUMMARY" ] || no "the Vor gate wrote no summary.json (exit $GATE_RC)" || return 1
  case_inputs "$VOR_SUMMARY"
  local res mode n bad
  res="$(json_get "$VOR_SUMMARY" result)"; mode="$(json_get "$VOR_SUMMARY" mode)"
  n="$("$PY" -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["cases"]))' "$(jp "$VOR_SUMMARY")" | tr -d '\r')"
  bad="$("$PY" -c 'import json,sys; print(sum(1 for c in json.load(open(sys.argv[1]))["cases"] if str(c.get("result", c.get("status", ""))).upper() != "PASS"))' "$(jp "$VOR_SUMMARY")" | tr -d '\r')"
  [ "$GATE_RC" = 0 ] && [ "$res" = PASS ] || no "the Vor gate exited $GATE_RC with result $res" || return 1
  [ "$mode" = all-signed ] || no "the Vor gate ran in mode $mode" || return 1
  [ "${n:-0}" -gt 0 ] && [ "$bad" = 0 ] || no "$bad of $n Vor cases not PASS" || return 1
  ACTUAL="vor_gate.py --all-signed PASS: $n cases (V1-02, V2-01, V2-02, refusal, side-by-side), Muninn fed only signed inputs"
}
run_case S3/vor S1/inputs-bridge -- c_vor

c_vor_control() {
  if skipped vor; then blk "$SKIP_WHY"; return 3; fi
  product_ports_free || { blk "port 1883 or 48400 is busy"; return 3; }
  vor_gate control --all-signed --negative-control bad-quality
  [ -n "$VOR_SUMMARY" ] || no "the control wrote no summary.json (exit $GATE_RC)" || return 1
  case_inputs "$VOR_SUMMARY"
  local res why; res="$(json_get "$VOR_SUMMARY" result)"
  [ "$GATE_RC" = 1 ] && [ "$res" = FAIL ] || no "the control exited $GATE_RC with result $res, expected 1 FAIL" || return 1
  # Its intended reason: gate-ii.bad (the case the control inverts) is the one FAIL, every case before it PASS.
  why="$("$PY" - "$(jp "$VOR_SUMMARY")" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
if d.get("negativeControl") != "bad-quality":
    print("negativeControl is %r" % d.get("negativeControl")); sys.exit()
res = {c["caseId"]: c["result"] for c in d["cases"]}
if res.get("gate-ii.bad") != "FAIL":
    print("gate-ii.bad is %s (error %s)" % (res.get("gate-ii.bad"), d.get("error"))); sys.exit()
order = [c["caseId"] for c in d["cases"]]
before = [c for c in order[:order.index("gate-ii.bad")] if res[c] != "PASS"]
fails = [c for c, r in res.items() if r == "FAIL"]
if before or fails != ["gate-ii.bad"]:
    print("not PASS before gate-ii.bad: %s; FAIL: %s" % (before, fails))
PY
)"
  [ -z "$why" ] || no "the control failed for another reason: $why" || return 1
  ACTUAL="negative control bad-quality: exit 1, the only FAIL is gate-ii.bad (the case the control inverts), every case before it PASS"
}
run_case S3/vor-control S1/inputs-bridge -- c_vor_control

c_forseti_flink() {
  local out="$E/product/forseti-$FORSETI_SHARD"
  GATE_LOG="$E/logs/forseti-flink.log"
  set +e
  ( cd "$FORSETI" && "${E12_FORSETI_JAVA:-java}" -Xmx3g -Dforseti.engine.path=engine-flink/target/engine -jar cli/target/forseti.jar \
      gate --engine flink --shard "$FORSETI_SHARD" --out "$(jp "$out")" --python "$(command -v "$FORSETI_PY")" ) >"$GATE_LOG" 2>&1
  GATE_RC=$?
  set -e
  sub_run "$CASE" "forseti gate --engine flink --shard $FORSETI_SHARD" "$GATE_RC" "${WORK_DIR}/e12/product/forseti-$FORSETI_SHARD"
  [ -f "$out/report.json" ] || no "the Flink gate wrote no report.json (exit $GATE_RC)" || return 1
  case_inputs "$out/report.json"
  [ "$GATE_RC" = 0 ] || no "the Flink gate exited $GATE_RC" || return 1
  ACTUAL="forseti gate --engine flink shard $FORSETI_SHARD exit 0: committed synthetic captures replayed through Flink and the oracle, report.json written"
}
run_case S3/forseti-flink S1/inputs-e09 -- c_forseti_flink

# =======================================================================================================
# Step 1 (continued): the E12 stack and the simulators
c_services() {
  STACK_STARTED=1
  dc up -d e12-hivemq e12-postgres e12-temporal >"$E/logs/compose-up.log" 2>&1 \
    || { cat "$E/logs/compose-up.log"; blk "docker compose up failed (set E12_COMPOSE_PROJECT to reuse an existing network when address pools are exhausted)"; return 3; }
  wait_port "$E12_BROKER_PORT" 90 || { blk "HiveMQ CE did not open :$E12_BROKER_PORT"; return 3; }
  local ok=0 i s
  for i in $(seq 1 60); do [ "$(dc logs e12-hivemq 2>/dev/null | grep -c "Started HiveMQ")" -gt 0 ] && { ok=1; break; }; sleep 2; done
  [ "$ok" = 1 ] || { blk "HiveMQ CE did not log 'Started HiveMQ'"; return 3; }
  ok=0; for i in $(seq 1 60); do dc exec -T e12-postgres pg_isready -U hermod >/dev/null 2>&1 && { ok=1; break; }; sleep 2; done
  [ "$ok" = 1 ] || { blk "Postgres not ready"; return 3; }
  for s in "$HERMOD/registry/src/main/resources/registry-schema.sql" "$HERMOD/app/src/main/resources/schema.sql"; do
    dc exec -T e12-postgres psql -q -v ON_ERROR_STOP=1 -U hermod -d hermod <"$s" >>"$E/logs/schema.log" 2>&1 \
      || { blk "Hermod schema $(basename "$s") failed"; return 3; }
  done
  ok=0; for i in $(seq 1 90); do dc exec -T e12-temporal temporal operator cluster health --address e12-temporal:7233 >/dev/null 2>&1 && { ok=1; break; }; sleep 2; done
  [ "$ok" = 1 ] || { blk "Temporal not healthy on :7233"; return 3; }
  ok=0; for i in $(seq 1 60); do [ -n "$(temporal_count)" ] && { ok=1; break; }; sleep 2; done
  [ "$ok" = 1 ] || { blk "cannot count Temporal workflows"; return 3; }
  STACK_IMAGES="$(stack_images)"
  ACTUAL="MQTT broker :$E12_BROKER_PORT, test DB Postgres :$E12_PG_PORT with Hermod's schemas, workflow engine Temporal :7233 healthy (locked digests)"
}
psql_q() { dc exec -T e12-postgres psql -U hermod -d hermod -tA -F'|' -c "$1" 2>/dev/null | tr -d '\r'; }
temporal_count() { dc exec -T e12-temporal temporal workflow count --address e12-temporal:7233 2>/dev/null | tr -d '\r' | grep -oE '[0-9]+' | head -1; }
run_case S1/services S1/ports S1/lock -- c_services

c_sims() {
  e12_jvm hermod-sim "$E/logs/hermod-sim.log" "" -- -cp "$(jp "$HOPC_LIB")/*" yggdrasil.hermod.opcua.SimMainKt
  e12_jvm bifrost-sim "$E/logs/bifrost-sim.log" "" SIM_BIND_PORT="$E12_BIFROST_SIM_PORT" -- -jar "$(jp "$SIM_JAR")"
  wait_line "$E/logs/hermod-sim.log" "OPC-UA sim listening" 60 || { blk "Hermod's OPC UA sim (the device) did not start"; return 3; }
  wait_line "$E/logs/bifrost-sim.log" "OPC-UA sim listening" 60 || { blk "Bifrost's OPC UA sim did not start"; return 3; }
  wait_port "$HERMOD_SIM_PORT" 10 || { blk "nothing listens on :$HERMOD_SIM_PORT"; return 3; }
  wait_port "$E12_BIFROST_SIM_PORT" 10 || { blk "nothing listens on :$E12_BIFROST_SIM_PORT"; return 3; }
  ACTUAL="simulated device: Hermod's OPC UA sim :$HERMOD_SIM_PORT; Bifrost's OPC UA sim :$E12_BIFROST_SIM_PORT (Muninn's source)"
}
run_case S1/sims S1/services S1/build -- c_sims

# =======================================================================================================
# Step 2: temporary keys, approver and policy; the processes in the required profile
REG="$E/registry"; HREG="$E/hierarchy"; KEYS="$E/keys"
POLICY="$REG/identity/activation-policy.json"
SP_DIR="$REG/recipe/$SP_REF/$VER"; SP_FILE="$SP_DIR/recipe-setpoints.yaml"; UDT_DIR="$REG/recipe/$UDT_REF/$VER"
keygen_into() {  # principal anchor-file
  gates identity keygen "$1" --out "$(jp "$KEYS")" 2>>"$E/logs/keys.log" | head -1 >>"$2"
  [ -f "$KEYS/$1.key" ] && grep -q "\"principal\" *: *\"$1\"" "$2"
}
c_material() {
  local B2="$E/b2" rel="../../e12/b2" v
  [ "$WORK_DIR" = work ] || rel="$(jp "$B2")"
  (cd "$BIFROST" && KEEP_KEYS=1 bash scripts/make-b2-fixtures.sh "$rel") >"$E/logs/make-b2.log" 2>&1 || { blk "make-b2-fixtures.sh failed"; return 3; }
  grep -q '^\[B2\] PASS make-b2-fixtures.sh' "$E/logs/make-b2.log" || { blk "make-b2-fixtures.sh printed no [B2] PASS"; return 3; }
  mv "$B2/.keys/$B2_PUBLISHER.key" "$KEYS/" || { blk "no private key for $B2_PUBLISHER"; return 3; }
  rm -rf "$B2/.keys" "$B2/.src" "$B2/.scratch"
  (cd "$B2" && sha256sum -c --quiet SHA256SUMS) || { blk "B2 files do not match their SHA256SUMS"; return 3; }
  [ "$(json_get "$B2/b2-summary.json" bifrostCommit)" = "$(lock_get repos.bifrost.commit)" ] || { blk "b2-summary.json names another Bifrost commit"; return 3; }
  cp -R "$B2/positive/registry" "$REG"
  local anchor="$REG/identity/authorized-keys.jsonl"
  for v in "$WRITER" "$ACTIVATOR" "$APPROVER"; do keygen_into "$v" "$anchor" || { blk "identity keygen $v failed"; return 3; }; done
  "$PY" - "$(jp "$POLICY")" "$B2_PUBLISHER" "$UDT_REF" "$SP_REF" "$ACTIVATOR" "$APPROVER" "$B2_REF" <<'PY' || { blk "could not extend the B2 policy"; return 3; }
import json, sys
p, pub, udt, sp, act, appr, b2 = sys.argv[1:]
d = json.load(open(p, encoding="utf-8"))
d["rules"] += [
  {"id": "e12-publish-udt", "principal": pub, "action": "publish", "target": "recipe-publication", "kind": "recipe-setpoints", "ref": udt},
  {"id": "e12-publish-setpoints", "principal": pub, "action": "publish", "target": "recipe-publication", "kind": "recipe-setpoints", "ref": sp},
  {"id": "e12-activate", "principal": act, "action": "activate", "target": "Line1", "kind": "recipe", "ref": b2},
  {"id": "e12-approve", "principal": appr, "action": "approve", "target": "Line1", "kind": "recipe", "ref": b2}]
open(p, "w", encoding="utf-8", newline="\n").write(json.dumps(d, indent=1) + "\n")
PY
  mkdir -p "$E/srcrepo"
  cp "$MUNINN/scripts/fixtures/Line1-Mixer-1.0.0.json" "$HERMOD/model/recipe-setpoints.yaml" "$E/srcrepo/"
  git -C "$E/srcrepo" init -q; git -C "$E/srcrepo" config core.autocrlf false
  git -C "$E/srcrepo" config user.email e12@local; git -C "$E/srcrepo" config user.name e12
  git -C "$E/srcrepo" add Line1-Mixer-1.0.0.json recipe-setpoints.yaml; git -C "$E/srcrepo" commit -qm "E12 sources"
  local pub
  for pub in "Line1-Mixer-1.0.0.json $UDT_REF" "recipe-setpoints.yaml $SP_REF"; do
    set -- $pub
    gates provenance publish "$(jp "$REG")" "$(jp "$E/srcrepo")" "$1" "$2" "$VER" --by "$B2_PUBLISHER" --by-key "$(jp "$KEYS/$B2_PUBLISHER.key")" \
      >"$E/logs/publish-$2.log" 2>&1 || { blk "signed publish of $2@$VER failed"; return 3; }
  done
  # Heimdall's activation target: the Line1-Mixer UDT and its recipe conformance, and mix-recipe@1.0.0 (B2's signed
  # publication) activated on Line1 by the activator with the approver's second signature.
  mkdir -p "$REG/udt/$UDT_REF" "$REG/conformance/$UDT_REF"
  cp "$BIFROST/scripts/fixtures/activation/udt-Line1-Mixer.json" "$REG/udt/$UDT_REF/1.0.0.json"
  cp "$BIFROST/scripts/fixtures/activation/conformance-recipe.json" "$REG/conformance/$UDT_REF/recipe.json"
  gates activate "$(jp "$REG")" Line1 recipe "$B2_REF" "$VER" --by "$ACTIVATOR" --approved-by "$APPROVER" \
    --by-key "$(jp "$KEYS/$ACTIVATOR.key")" --approved-by-key "$(jp "$KEYS/$APPROVER.key")" >"$E/logs/activate.log" 2>&1 \
    || { blk "gates activate $B2_REF@$VER on Line1 failed: $(tail -1 "$E/logs/activate.log")"; return 3; }
  ls "$REG"/activation/*.jsonl >/dev/null 2>&1 || { blk "activation wrote no ledger"; return 3; }
  # Heimdall's command policy: Bifrost's command-only example, unchanged.
  cp "$BIFROST/heimdall/registry/policy.command.json" "$E/policy.command.json"
  # Muninn's hierarchy: Bifrost's equipment-hierarchy fixture, approved and published with two more temporary keys.
  mkdir -p "$HREG/identity"; : >"$HREG/identity/authorized-keys.jsonl"
  keygen_into "$PROPOSER" "$HREG/identity/authorized-keys.jsonl" && keygen_into "$HAPPROVER" "$HREG/identity/authorized-keys.jsonl" \
    || { blk "hierarchy keygen failed"; return 3; }
  printf '%s\n' "{\"version\":\"1\",\"default\":\"deny\",\"rules\":[{\"id\":\"publish-$HSTREAM\",\"principal\":\"$PROPOSER\",\"action\":\"publish\",\"target\":\"mapping-publication\",\"kind\":\"mapping-release\",\"ref\":\"$HSTREAM\"},{\"id\":\"approve-$HSTREAM\",\"principal\":\"$HAPPROVER\",\"action\":\"approve\",\"target\":\"mapping-publication\",\"kind\":\"mapping-release\",\"ref\":\"$HSTREAM\"}]}" \
    >"$HREG/identity/activation-policy.json"
  cp -R "$BIFROST/core/src/test/resources/mapping-fixtures/equipment-hierarchy" "$E/srcrepo-hierarchy"
  local signers=(--by "$PROPOSER" --by-key "$(jp "$KEYS/$PROPOSER.key")" --approved-by "$HAPPROVER" --approved-by-key "$(jp "$KEYS/$HAPPROVER.key")")
  gates mapping approve "$(jp "$HREG")" "$(jp "$E/srcrepo-hierarchy")" approval-line-a "${signers[@]}" >"$E/logs/mapping.log" 2>&1 \
    || { blk "mapping approve failed"; return 3; }
  gates mapping publish "$(jp "$HREG")" "$(jp "$E/srcrepo-hierarchy")" release 1.0.0 --approval approval-line-a "${signers[@]}" >>"$E/logs/mapping.log" 2>&1 \
    || { blk "mapping publish failed"; return 3; }
  # Every publication verifies with Bifrost's own verifiers before any consumer reads it.
  local r out
  for r in "$B2_REF" "$UDT_REF" "$SP_REF"; do
    out="$(gates provenance verify-attestation "$(jp "$REG")" "$r" "$VER" 2>&1 || true)"
    printf '%s' "$out" | e12_has '=> OK' || no "verify-attestation $r: $(printf '%s' "$out" | tail -1)" || return 1
  done
  gates mapping verify-head "$(jp "$HREG")" "$HSTREAM" >"$E/logs/verify-head.log" 2>&1 || no "mapping verify-head $HSTREAM failed" || return 1
  cp "$POLICY" "$E/policy-granted.json"
  "$PY" - "$(jp "$POLICY")" "$(jp "$E/policy-revoked.json")" "$B2_PUBLISHER" "$SP_REF" <<'PY' || { blk "could not derive the revoked policy"; return 3; }
import json, sys
src, out, pub, sp = sys.argv[1:]
d = json.load(open(src, encoding="utf-8"))
before = len(d["rules"])
d["rules"] = [r for r in d["rules"] if not (r.get("principal") == pub and r.get("action") == "publish" and r.get("ref") == sp)]
assert len(d["rules"]) == before - 1
open(out, "w", encoding="utf-8", newline="\n").write(json.dumps(d, indent=1) + "\n")
PY
  [ "$(find "$E" -name '*.key' -not -path "$KEYS/*" | wc -l | tr -d ' ')" = 0 ] || no "a private key lies outside the run's key directory" || return 1
  case_inputs "$REG/identity" "$SP_DIR" "$UDT_DIR" "$REG/activation" "$HREG/mappings/heads"
  step_record "$CASE" "-" "$B2_REF@$VER,$UDT_REF@$VER,$SP_REF@$VER,$HSTREAM@1.0.0" ok "signed by $B2_PUBLISHER; activation by $ACTIVATOR approved by $APPROVER; hierarchy by $PROPOSER/$HAPPROVER"
  ACTUAL="temporary keys ($B2_PUBLISHER, $WRITER, $ACTIVATOR, $APPROVER, $PROPOSER, $HAPPROVER) under the run only; $B2_REF, $UDT_REF, $SP_REF verify OK; $B2_REF@$VER activated on Line1 (signed, approved); hierarchy $HSTREAM head verified"
}
run_case S2/material S1/inputs-signing S1/build -- c_material

# Heimdall: no REQUIRE_SIGNED_* in its environment (the default stays on); signed publication required, log-only off.
LEDGER="$E/heimdall/ledger"
HEIMDALL_ENV=()
heimdall_start() {  # log
  HEIMDALL_ENV=(MQTT_URL="$BROKER_URL" OPCUA_URL="opc.tcp://localhost:$HERMOD_SIM_PORT" SPB_GROUP="$CMD_GROUP" SPB_EDGE="$CMD_EDGE"
    POLICY_PATH="$(jp "$E/policy.command.json")" REQUIRE_MATCHING_RULE=on REGISTRY_PATH="$(jp "$REG")" ACTIVATION_PATH="$(jp "$REG")"
    CONFORMANCE_PATH="$(jp "$REG/conformance/$UDT_REF/recipe.json")" ACTIVATION_TARGET=Line1 REQUIRE_PUBLISHED_ACTIVATION=on
    ENFORCEMENT_LOG_ONLY=off COMMAND_LEDGER_PATH="$(jp "$LEDGER")" REQUIRE_COMMAND_LEDGER=on HEALTH_PORT=0)
  local prof=""; [ "${HEIMDALL_PROFILED:-0}" = 1 ] || { prof=heimdall; HEIMDALL_PROFILED=1; }
  e12_jvm heimdall "$1" "$prof" "${HEIMDALL_ENV[@]}" -- -jar "$(jp "$HEIMDALL_JAR")"
  local i
  for i in $(seq 1 90); do
    grep -q "\[BRIDGE\] ready" "$1" 2>/dev/null && return 0
    [ -n "$(jvm_pids heimdall)" ] || return 1
    sleep 1
  done
  return 1
}
c_heimdall() {
  mkdir -p "$E/heimdall"
  HLOG="$E/logs/heimdall.log"
  heimdall_start "$HLOG" || no "Heimdall did not reach ready: $(grep -m1 -E 'ERROR|refus|activation\.edge' "$HLOG" | tr -d '\r')" || return 1
  local start; start="$(grep -m1 '\[BRIDGE\] start group=' "$HLOG" | tr -d '\r')"
  policy_note "$CASE" "heimdall start line" "requireSignedCommand=true requireSignedActivation=true logOnly=false requireMatchingRule=true" "$start" \
    "$(printf '%s' "$start" | e12_has 'requireSignedCommand=true requireSignedActivation=true logOnly=false requireMatchingRule=true' && echo ok || echo VIOLATION)" heimdall-log
  printf '%s' "$start" | e12_has "edge=$CMD_EDGE .*requireSignedCommand=true requireSignedActivation=true logOnly=false requireMatchingRule=true" \
    || no "start line is not the required profile: $start" || return 1
  printf '%s' "$start" | e12_has "commandLedger=.* (required)" || no "the command ledger is not required" || return 1
  grep -q "\[BRIDGE\] activation trust = signed (target Line1)" "$HLOG" || no "activation trust is not signed for Line1" || return 1
  grep -qE "\[BRIDGE\] activation bound $B2_REF@$VER .*signed\)" "$HLOG" || no "no signed activation of $B2_REF@$VER bound" || return 1
  grep -q "\[BRIDGE\] enforcement = enforcing" "$HLOG" || no "Heimdall is not enforcing" || return 1
  grep -q "rules for this edge=3" "$HLOG" || no "the command policy does not grant 3 rules on $CMD_EDGE" || return 1
  case_inputs "$E/policy.command.json" "$REG/activation"
  step_record "$CASE" "-" "heimdall@$(lock_get repos.bifrost.commit | cut -c1-12)" ok "ready; signed command and activation by default; $B2_REF@$VER bound"
  ACTUAL="ready, enforcing; REQUIRE_SIGNED_COMMAND and REQUIRE_SIGNED_ACTIVATION unset (default on, start line true/true), log-only off, signed publication required, matching rule on, ledger required; signed activation $B2_REF@$VER bound on Line1"
}
run_case S2/heimdall S2/material S1/sims -- c_heimdall

# Hermod: the relay (Hermod's scripts/lib/e05.py) between the worker and the broker; worker in NCMD mode, signing as
# recipe-writer; authoring API requiring attestation and emitting governance events to the same broker the twin reads.
E05() { "$PY" "$(jp "$HERMOD/scripts/lib/e05.py")" "$@"; }
RELAY="$E/relay"; EVENTS="$RELAY/events.log"
pcount() { E05 count --events "$(jp "$EVENTS")" "$@" | tr -d '\r'; }
ledger_of() { E05 ledger --dir "$(jp "$LEDGER")" --cmd-id "$1" --field "$2" | tr -d '\r'; }
ledger_total() { E05 ledger --dir "$(jp "$LEDGER")" --field "$1" | tr -d '\r'; }
WORKER_N=0; API_N=0
worker_start() {
  WORKER_N=$((WORKER_N + 1)); WLOG="$E/logs/worker-$WORKER_N.log"
  local prof=""; [ "$WORKER_N" = 1 ] && prof=worker
  e12_jvm worker "$WLOG" "$prof" HERMOD_APPLY_MODE=ncmd HERMOD_MQTT_URL="tcp://localhost:$E12_RELAY_PORT" HERMOD_SPB_GROUP="$CMD_GROUP" \
    HERMOD_SPB_EDGE="$CMD_EDGE" HERMOD_REQUIRE_SIGNED_COMMANDS=true HERMOD_COMMAND_PRINCIPAL="$WRITER" \
    HERMOD_COMMAND_KEY_FILE="$(jp "$KEYS/$WRITER.key")" HERMOD_DB_URL="jdbc:postgresql://localhost:$E12_PG_PORT/hermod" \
    HERMOD_DB_USER=hermod HERMOD_DB_PASS=hermod HERMOD_PLUGIN_DIR="$(jp "$E/hermod/plugins")" HERMOD_WF_POLL_MS=3000 \
    HERMOD_OPCUA_URL="opc.tcp://localhost:$HERMOD_SIM_PORT" HERMOD_WORKER_NAME=e12-worker HERMOD_REQUIRE_ATTESTATION=1 \
    HERMOD_RECIPE_SETPOINTS="$(jp "$SP_FILE")" HERMOD_STREAM_REGISTRY="$(jp "$E/hermod/streams.json")" \
    -- -cp "$(jp "$HAPP_LIB")/*" yggdrasil.hermod.app.WorkerKt
  wait_line "$WLOG" "starting; polling" 90
}
api_start() {
  API_N=$((API_N + 1)); ALOG="$E/logs/api-$API_N.log"
  local prof=""; [ "$API_N" = 1 ] && prof=api
  e12_jvm api "$ALOG" "$prof" HERMOD_RECIPE_SETPOINTS="$(jp "$SP_FILE")" HERMOD_REQUIRE_ATTESTATION=1 \
    HERMOD_DB_URL="jdbc:postgresql://localhost:$E12_PG_PORT/hermod" HERMOD_DB_USER=hermod HERMOD_DB_PASS=hermod \
    HERMOD_PLUGIN_DIR="$(jp "$E/hermod/plugins")" HERMOD_SOAK_DISABLED=1 HERMOD_WF_POLL_MS=3000 \
    HERMOD_OPCUA_URL="opc.tcp://localhost:$HERMOD_SIM_PORT" \
    HERMOD_EMIT_MODE=1 HERMOD_EMIT_MQTT_URL="$BROKER_URL" HERMOD_EMIT_GROUP="$EMIT_GROUP" HERMOD_EMIT_EDGE="$EMIT_EDGE" \
    HERMOD_STREAM_REGISTRY="$(jp "$E/hermod/streams.json")" HERMOD_RECOVERY_TOKENS="$(jp "$E/hermod/tokens.jsonl")" \
    SERVER_PORT="$E12_HERMOD_PORT" -- -cp "$(jp "$HAPI_LIB")/*" yggdrasil.hermod.authoring.AuthoringApplicationKt
  local i
  for i in $(seq 1 120); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$HAPI/api/workflows" 2>/dev/null)" = 200 ] && return 0
    [ -n "$(jvm_pids api)" ] || return 1
    sleep 1
  done
  return 1
}
relay_start() {
  rm -rf "$RELAY"; mkdir -p "$RELAY"
  "$PY" "$(jp "$HERMOD/scripts/lib/e05.py")" proxy --listen "$E12_RELAY_PORT" --upstream "localhost:$E12_BROKER_PORT" --dir "$(jp "$RELAY")" >"$E/logs/relay.log" 2>&1 &
  PROXY_STARTED=1
  local i; for i in $(seq 1 20); do [ -f "$RELAY/ready" ] && break; sleep 1; done
  [ -f "$RELAY/ready" ] && touch "$EVENTS"
}
c_hermod() {
  mkdir -p "$E/hermod/plugins"
  printf '{"version":1,"streams":[{"streamId":"%s","group":"%s","edge":"%s","equipmentRef":"%s"}]}\n' "$STREAM_ID" "$EMIT_GROUP" "$EMIT_EDGE" "$EQUIPMENT_REF" >"$E/hermod/streams.json"
  RECOVERY_TOKEN="e12-$(newid)"
  printf '{"consumer":"e12-twin","sha256":"%s","streams":["%s"]}\n' "$(printf %s "$RECOVERY_TOKEN" | sha256sum | cut -c1-64)" "$STREAM_ID" >"$E/hermod/tokens.jsonl"
  printf %s "$RECOVERY_TOKEN" >"$E/hermod/recovery.token"
  HERMOD_DB_URL="jdbc:postgresql://localhost:$E12_PG_PORT/hermod" HERMOD_DB_USER=hermod HERMOD_DB_PASS=hermod \
    HERMOD_PLUGIN_DIR="$(jp "$E/hermod/plugins")" java "-De11.role=$TAG-cli" -cp "$(jp "$HAPP_LIB")/*" yggdrasil.hermod.app.CliKt \
    publish "$(jp "$GREET_JAR")" </dev/null >"$E/logs/greet-publish.log" 2>&1 || true
  grep -q "Published greet-plugin.jar successfully." "$E/logs/greet-publish.log" \
    || { blk "publishing Hermod's greet plugin with Hermod's CLI failed: $(tail -1 "$E/logs/greet-publish.log" | tr -d '\r')"; return 3; }
  relay_start || { blk "the relay (hermod scripts/lib/e05.py proxy) did not start on :$E12_RELAY_PORT"; return 3; }
  worker_start || no "the worker did not reach 'starting; polling': $(tail -3 "$WLOG" | tr -d '\r' | tr '\n' ' ')" || return 1
  grep -q "ncmd target spBv1.0/$CMD_GROUP/NCMD/$CMD_EDGE, commands signed as $WRITER (required)" "$WLOG" \
    || no "the worker did not report the signed NCMD profile for $CMD_EDGE" || return 1
  api_start || no "the authoring API did not answer on :$E12_HERMOD_PORT: $(tail -3 "$ALOG" | tr -d '\r' | tr '\n' ' ')" || return 1
  grep -q "execution instances: stream $STREAM_ID ($EQUIPMENT_REF)" "$ALOG" || no "the API did not load stream $STREAM_ID" || return 1
  local code; code="$(curl -s -o "$E/out/save-saga.json" -w '%{http_code}' -X POST "$HAPI/api/workflows?version=1.0.0" \
    -H 'Content-Type: application/json' --data-binary "@$(jp "$HERMOD/scripts/fixtures/compose/ot-recipe-stage-activate.json")")"
  [ "$code" = 200 ] || no "saving ot-recipe-stage-activate@1.0.0 answered $code" || return 1
  wait_line "$WLOG" "\[worker\] bound workflow ot-recipe-stage-activate@1.0.0" 30 || no "the worker did not bind the saga" || return 1
  case_inputs "$SP_FILE" "$E/hermod/streams.json" "$HERMOD/scripts/fixtures/compose/ot-recipe-stage-activate.json"
  step_record "$CASE" "-" "hermod@$(lock_get repos.hermod.commit | cut -c1-12)" ok "worker NCMD signed as $WRITER; API attestation required, emit $EMIT_GROUP/$EMIT_EDGE, stream $STREAM_ID"
  ACTUAL="worker: NCMD to spBv1.0/$CMD_GROUP/NCMD/$CMD_EDGE signed as $WRITER (required), through the relay; API: HERMOD_REQUIRE_ATTESTATION=1, emit to $BROKER_URL as $EMIT_GROUP/$EMIT_EDGE, stream $STREAM_ID ($EQUIPMENT_REF); saga bound"
}
run_case S2/hermod S2/heimdall -- c_hermod

TWIN_N=0
twin_start() {
  TWIN_N=$((TWIN_N + 1)); TLOG="$E/logs/twin-$TWIN_N.log"
  local prof=""; [ "$TWIN_N" = 1 ] && prof=twin
  mkdir -p "$E/twin"
  e12_jvm twin "$TLOG" "$prof" -- -jar "$(jp "$TWIN_JAR")" --server.port="$E12_TWIN_PORT" \
    --pbs.drift.recipe.enabled=true --pbs.drift.recipe.canonical-path="$(jp "$SP_FILE")" \
    --pbs.drift.recipe.opcua.endpoint="opc.tcp://localhost:$HERMOD_SIM_PORT" --pbs.drift.quality.max-age-ms=3600000 \
    --hermod.subscribe.enabled=true --hermod.subscribe.mqtt-url="$BROKER_URL" --hermod.subscribe.group="$EMIT_GROUP" \
    --hermod.subscribe.edge="$EMIT_EDGE" --hermod.subscribe.stream="$STREAM_ID" --hermod.subscribe.equipment-ref="$EQUIPMENT_REF" \
    --hermod.subscribe.state-file="$(jp "$E/twin/state.db")" --hermod.subscribe.recovery.url="$HAPI" \
    --hermod.subscribe.recovery.token-file="$(jp "$E/hermod/recovery.token")" --hermod.subscribe.recovery.interval-ms=5000
  local i
  for i in $(seq 1 120); do
    if twin_read 2>/dev/null && [ "$T_FIND" -gt 0 ] 2>/dev/null; then return 0; fi
    [ -n "$(jvm_pids twin)" ] || return 1
    sleep 1
  done
  return 1
}
twin_read() {  # sets T_PROV T_ATT T_PUB T_REASON T_KEYS T_STATES T_ELIG T_FIND T_PROP T_OBS
  local line
  curl -fsS "$TAPI/api/drift" >"$E/out/drift.json" 2>/dev/null || return 1
  line="$("$PY" "$(jp "$LIB/drift.py")" <"$E/out/drift.json" | tr -d '\r')" || return 1
  IFS=$'\t' read -r T_PROV T_ATT T_PUB T_REASON T_KEYS T_STATES T_ELIG T_FIND T_PROP T_OBS <<<"$line"
}
c_twin() {
  twin_start || no "the twin did not report recipe drift: $(grep -m1 -E 'ERROR|Exception' "$TLOG" | tr -d '\r')" || return 1
  [ "$T_PROV" = VERIFIED ] && [ "$T_ATT" = SIGNED ] && [ "$T_PUB" = "$B2_PUBLISHER" ] \
    || no "setpoints not loaded as signed: provenance $T_PROV, attestation $T_ATT ($T_REASON), publisher $T_PUB" || return 1
  [ "$T_KEYS" = "recipe.rpmSetpoint,recipe.tempSetpoint" ] || no "twin parsed nodes '$T_KEYS'" || return 1
  wait_line "$TLOG" "hermod governance subscriber connected to .*$E12_BROKER_PORT" 30 || no "the twin did not subscribe on $BROKER_URL" || return 1
  local topic; topic="$(grep -m1 -o 'hermod governance subscriber connected to [^ ]* on [^ ]*' "$TLOG" | sed 's/.* on //' | tr -d '\r')"
  # A test NBIRTH: Hermod births at start, before the twin subscribed; a Sparkplug Node Control/Rebirth NCMD (sent
  # with Muninn's own host command) makes Hermod's emitter birth again, and the twin must receive it.
  java "-De11.role=$TAG-host" -jar "$(jp "$MUNINN_JAR")" host "$BROKER_URL" rebirth "$EMIT_GROUP" "$EMIT_EDGE" >"$E/logs/rebirth.log" 2>&1 \
    || no "the rebirth request failed: $(tail -1 "$E/logs/rebirth.log" | tr -d '\r')" || return 1
  wait_line "$TLOG" "hermod NBIRTH received" 60 || no "the twin received no NBIRTH from Hermod ($EMIT_GROUP/$EMIT_EDGE) after a rebirth request" || return 1
  local eq; eq="$(json_get "$E/hermod/streams.json" streams.0.equipmentRef)"
  [ "$eq" = "$EQUIPMENT_REF" ] || no "Hermod's stream maps to $eq, the twin follows $EQUIPMENT_REF" || return 1
  id_record observation "twin:NBIRTH:$EMIT_GROUP/$EMIT_EDGE" "$CASE" "$(grep -m1 'hermod NBIRTH received' "$TLOG" | tr -d '\r' | cut -c1-120)"
  case_inputs "$SP_FILE"
  ACTUAL="setpoints loaded: VERIFIED, SIGNED by $T_PUB ($T_KEYS); stream $STREAM_ID -> equipment $EQUIPMENT_REF on both sides; subscribed ($topic); Hermod NBIRTH received"
}
run_case S2/twin S2/hermod -- c_twin

# Muninn: the equipment definition and the signed hierarchy, a session on the E12 broker, and the hierarchy floor
# file kept across a restart (a later start with the same file still accepts the same head).
FLOOR="$E/muninn/hierarchy-floor.json"
MN=0
muninn_session() {  # label [extra args]: one Muninn session in the background
  MN=$((MN + 1)); MLOG="$E/logs/muninn-$MN-$1.log"; shift
  local prof=""; [ "$MN" = 1 ] && prof=muninn
  e12_jvm muninn "$MLOG" "$prof" -- -jar "$(jp "$MUNINN_JAR")" feed "$(jp "$REG")" "$UDT_REF" "$VER" "opc.tcp://localhost:$E12_BIFROST_SIM_PORT" \
    "$NS_URI" "$INSTANCE" "$BROKER_URL" "$MUNINN_GROUP" "$MUNINN_EDGE" --session 1000 \
    --hierarchy "$(jp "$HREG/mappings")" "$HSTREAM" "$HEQUIP" --hierarchy-floor "$(jp "$FLOOR")" "$@"
}
obs_start() {  # label
  jvm_stop muninn-obs
  OBS_LOG="$E/logs/observe-$1.log"; : >"$OBS_LOG"
  e12_jvm muninn-obs "$OBS_LOG" "" -- -jar "$(jp "$MUNINN_JAR")" observe "$BROKER_URL" "$MUNINN_GROUP" \
    "$(jp "$E/out/birth-$1.bin")" "$(jp "$E/out/ndata-$1.txt")" --expect-ndata 1000000 --timeout-ms 3600000
  wait_line "$OBS_LOG" '^\[OBSERVE\] subscribed' 30
}
c_muninn_floor() {
  mkdir -p "$E/muninn"
  obs_start first || { blk "Muninn's observer did not subscribe"; return 3; }
  muninn_session first
  wait_line "$OBS_LOG" '^\[OBSERVE\] (DDATA|NDATA)' 40 || no "no data from the first Muninn start: $(grep -m1 -E 'refuse|ERROR' "$MLOG" | tr -d '\r')" || return 1
  grep -q "\[MUNINN\] $UDT_REF@$VER attested by $B2_PUBLISHER" "$MLOG" || no "Muninn did not verify $UDT_REF as signed by $B2_PUBLISHER" || return 1
  grep -qiE "hierarch.*attest|head.*attest" "$MLOG" || no "Muninn did not report the hierarchy attestations" || return 1
  [ -s "$FLOOR" ] || no "Muninn wrote no hierarchy floor file" || return 1
  local f1; f1="$(sha_of "$FLOOR")"; cp "$FLOOR" "$E/out/floor-after-first.json"
  jvm_stop muninn
  [ -s "$FLOOR" ] && [ "$(sha_of "$FLOOR")" = "$f1" ] || no "the floor file changed or vanished when Muninn stopped" || return 1
  obs_start second || { blk "observer did not resubscribe"; return 3; }
  muninn_session second
  wait_line "$OBS_LOG" '^\[OBSERVE\] (DDATA|NDATA)' 40 || no "the restart with the kept floor file published nothing: $(grep -m1 -E 'refuse|floor' "$MLOG" | tr -d '\r')" || return 1
  ! grep -qE "head (floor refused|rollback)" "$MLOG" || no "the restart was refused by its own floor" || return 1
  [ "$(sha_of "$FLOOR")" = "$f1" ] || no "the floor file changed on a restart at the same head" || return 1
  local births; births="$(tr -d '\r' <"$OBS_LOG" | grep -c '^\[OBSERVE\] NBIRTH' || true)"
  id_record observation "muninn:NBIRTH:$MUNINN_GROUP/$MUNINN_EDGE" "$CASE" "$births NBIRTH after restart with the floor file"
  case_inputs "$FLOOR" "$HREG/mappings/heads"
  ACTUAL="definition $UDT_REF@$VER and hierarchy $HSTREAM -> $HEQUIP signed; floor file $(cut -c1-12 <<<"$f1") written at the first start, unchanged across stop and restart; the restart published again (NBIRTH $births)"
}
run_case S2/muninn-floor S2/material S1/sims -- c_muninn_floor

c_muninn_floor_control() {
  # The same floor file, raised above the published head: the next start must refuse before publishing anything.
  jvm_stop muninn
  cp "$FLOOR" "$E/out/floor-saved.json"
  "$PY" - "$(jp "$FLOOR")" <<'PY' || { blk "the floor file has no version to raise"; return 3; }
import json, sys
p = sys.argv[1]
d = json.load(open(p, encoding="utf-8"))
changed = 0
def bump(o):
    global changed
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("version", "headVersion") and isinstance(v, int):
                o[k] = v + 100; changed += 1
            else:
                bump(v)
bump(d)
assert changed
open(p, "w", encoding="utf-8", newline="\n").write(json.dumps(d))
PY
  obs_start control || { blk "observer did not subscribe"; return 3; }
  local before; before="$(tr -d '\r' <"$OBS_LOG" | grep -cE '^\[OBSERVE\] (NBIRTH|DBIRTH|NDATA|DDATA)' || true)"
  MN=$((MN + 1)); MLOG="$E/logs/muninn-$MN-control.log"
  set +e
  java "-De11.role=$TAG-muninn" -jar "$(jp "$MUNINN_JAR")" feed "$(jp "$REG")" "$UDT_REF" "$VER" "opc.tcp://localhost:$E12_BIFROST_SIM_PORT" \
    "$NS_URI" "$INSTANCE" "$BROKER_URL" "$MUNINN_GROUP" "$MUNINN_EDGE" --hierarchy "$(jp "$HREG/mappings")" "$HSTREAM" "$HEQUIP" \
    --hierarchy-floor "$(jp "$FLOOR")" >"$MLOG" 2>&1
  local rc=$?
  set -e
  sleep 2
  local after; after="$(tr -d '\r' <"$OBS_LOG" | grep -cE '^\[OBSERVE\] (NBIRTH|DBIRTH|NDATA|DDATA)' || true)"
  jvm_stop muninn-obs
  cp "$E/out/floor-saved.json" "$FLOOR"
  event_record "$CASE" muninn "Sparkplug messages in $MUNINN_GROUP" "$before" "$after" 0
  [ "$rc" != 0 ] || no "Muninn started on a floor above the head" || return 1
  grep -q "\[MUNINN\] refuse: head rollback: $HSTREAM head version .* is below version .* trusted before" "$MLOG" \
    || no "the refusal is not the floor: $(grep -m1 refuse "$MLOG" | tr -d '\r')" || return 1
  [ "$after" = "$before" ] || no "$((after - before)) messages published by a refused start" || return 1
  ACTUAL="negative control: floor raised above the head -> exit $rc, '$(grep -m1 -o 'head rollback[^;]*' "$MLOG" | cut -c1-120 | tr -d '\r')', 0 messages"
}
run_case S2/muninn-floor-control S2/muninn-floor -- c_muninn_floor_control

c_policy_env() {
  env | grep -E '^(REQUIRE_SIGNED_COMMAND|REQUIRE_SIGNED_ACTIVATION|ENFORCEMENT_LOG_ONLY)=' | sed 's/^/shell\tenv\t/; s/=/\t/' >>"$E/profile.tsv" || true
  case_inputs "$E/profile.tsv"
  local out rc
  set +e; out="$("$PY" "$(jp "$LIB/e12_policy.py")" check "$(jp "$E/profile.tsv")" "$CASE" 2>"$E/out/policy-check.err")"; rc=$?; set -e
  printf '%s\n' "$out" | tr -d '\r' >>"$E/policy.tsv"
  local n; n="$(printf '%s\n' "$out" | grep -c . || true)"
  [ "$rc" = 0 ] || no "$(cat "$E/out/policy-check.err" | tr -d '\r')" || return 1
  [ "$n" -ge 25 ] || no "only $n settings checked" || return 1
  ACTUAL="$n settings of heimdall, worker, api, twin, muninn and the product gates in the required profile; no REQUIRE_SIGNED_* off anywhere (shell included)"
}
run_case S2/policy-env S2/heimdall S2/hermod S2/twin S2/muninn-floor -- c_policy_env

c_policy_control() {
  local out rc
  set +e; out="$("$PY" "$(jp "$LIB/e12_policy.py")" control "$(jp "$E/profile.tsv")" "$CASE" 2>&1)"; rc=$?; set -e
  printf '%s\n' "$out" >"$E/out/policy-controls.txt"
  [ "$rc" = 0 ] || no "$(printf '%s' "$out" | grep -E 'NOT refused|already' | tr '\n' ';')" || return 1
  ACTUAL="negative controls: $(printf '%s\n' "$out" | grep -c 'refused for') changed profiles each refused for its own setting (activation/command signing off, off in the shell, log-only on, attestation off, direct apply, allow-unsigned, other edge, other broker, unsigned canonical)"
}
run_case S2/policy-control S2/policy-env -- c_policy_control

# =======================================================================================================
# Step 3b and 4: the command path
API_RUNS=()
reconcile() {  # reconciliation-id business-request-id: sets HCODE and HBODY
  HCODE="$(curl -s -o "$E/out/reconcile.json" -w '%{http_code}' -X POST "$HAPI/api/reconciliations" \
    -H "Idempotency-Key: $2" -H 'Content-Type: application/json' \
    -d "{\"reconciliationId\":\"$1\",\"nodes\":[\"recipe.rpmSetpoint\"],\"source\":\"e12\",\"proposalRef\":\"$1\"}")"
  HBODY="$(tr -d '\r\n' <"$E/out/reconcile.json")"
}
wait_node() {  # run node state tries
  local i; for i in $(seq 1 "${4:-60}"); do curl -fsS "$HAPI/api/runs/$1/nodes" 2>/dev/null | e12_has "\"$2\":\"$3\"" && return 0; sleep 2; done; return 1
}
completed() { curl -s --max-time "${2:-150}" "$HAPI/api/runs/$1?wait=true" 2>/dev/null; }
hermod_runs() { curl -fsS "$HAPI/api/runs" | "$PY" -c 'import json,sys; print(len(json.loads(sys.stdin.buffer.read())))' | tr -d '\r'; }
attempts_of() {  # run op -> cmdId|state|attemptNo|step|businessRequestId|executionInstanceId rows
  psql_q "SELECT a.cmd_id, a.state, a.attempt_no, a.step_id, a.business_request_id, a.execution_instance_id FROM command_attempt a JOIN run_index r ON r.execution_instance_id = a.execution_instance_id WHERE r.run_id='$1' AND a.op='$2' ORDER BY a.attempt_no"
}
exec_of() { psql_q "SELECT execution_instance_id FROM run_index WHERE run_id='$1'"; }
gradle_opcua() {  # task -Pnode=... [-Pvalue=...]: Hermod's own test helpers against its sim
  (cd "$HERMOD" && ./gradlew -q --no-daemon ":opcua:$1" "${@:2}") 2>>"$E/logs/opcua-helpers.log" | tr -d '\r'
}
read_device() { gradle_opcua readNode -Pnode="$1" | sed -n 's/^\[read\] .* value=\([^ ]*\) good=true$/\1/p'; }
perturb() { gradle_opcua perturb -Pnode="$1" -Pvalue="$2" >>"$E/logs/opcua-helpers.log"; }
twin_finding() {  # key -> "state|runId" from the twin's drift findings (reconciliation annotation), or empty
  curl -fsS "$TAPI/api/drift" 2>/dev/null | "$PY" -c 'import json,sys
d=json.loads(sys.stdin.buffer.read())
for f in d.get("setpointFindings") or []:
    if f.get("key")==sys.argv[1]:
        r=f.get("reconciliation") or {}
        print("%s|%s|%s|%s" % (r.get("state",""), r.get("runId",""), f.get("observed",""), f.get("breached")))
        break' "$1" 2>/dev/null | tr -d '\r'
}
signed_run() {  # label: reconcile -> approve -> completed; sets RUN, RUN_REQ, RUN_BODY
  RUN="e12-$1-$$"; RUN_REQ="req-$1-$(newid)"
  reconcile "$RUN" "$RUN_REQ"
  [ "$HCODE" = 200 ] || { WHY="reconcile answered $HCODE ($HBODY)"; return 1; }
  [ "$(jbody "$HBODY" runId)" = "$RUN" ] || { WHY="runId is not $RUN: $HBODY"; return 1; }
  wait_node "$RUN" activateRecipe AWAITING_APPROVAL 60 || { WHY="$RUN never reached the activate gate"; return 1; }
  curl -fsS -X POST "$HAPI/api/runs/$RUN/approve" >/dev/null || { WHY="approve failed"; return 1; }
  RUN_BODY="$(completed "$RUN" 150)"
  printf '%s' "$RUN_BODY" | e12_has '"completed":true' || { WHY="$RUN did not complete: $RUN_BODY"; return 1; }
  id_record workflow "$RUN" "$CASE" "Temporal workflow id / Hermod run id"
  id_record request "$RUN_REQ" "$CASE" "Idempotency-Key of the reconciliation $RUN"
  id_record execution "$(exec_of "$RUN")" "$CASE" "execution instance of $RUN"
  step_record "$CASE" "$RUN_REQ" "$SP_REF@$VER sha256 $(sha_of "$SP_FILE" | cut -c1-12)" completed "$RUN reconciled and approved"
}
twin_key() {  # key -> "state|runId|executionInstanceId" of the twin's persisted annotation
  "$PY" "$(jp "$HERMOD/scripts/lib/emit_recovery_check.py")" twin-state "$(jp "$E/twin/state.db")" "$STREAM_ID" 2>/dev/null \
    | "$PY" -c 'import json,sys
k=(json.loads(sys.stdin.buffer.read()).get("keys") or {}).get(sys.argv[1]) or {}
a=k.get("annotation") or {}
print("%s|%s|%s" % (a.get("state",""), a.get("runId",""), a.get("executionInstanceId","")))' "$1" | tr -d '\r'
}
twin_cleared() {  # run: the twin recorded a CONFIRMED event of this run in its state (a cleared finding leaves /api/drift)
  "$PY" "$(jp "$HERMOD/scripts/lib/emit_recovery_check.py")" twin-state "$(jp "$E/twin/state.db")" "$STREAM_ID" >"$E/out/twin-now.json" 2>/dev/null || return 1
  grep -q "$1" "$E/out/twin-now.json"
}

c_path_b() {
  local runs0 t0 led0; runs0="$(hermod_runs)"; t0="$(temporal_count)"; led0="$(ledger_total applied)"
  signed_run path-b || return 1
  local exec; exec="$(exec_of "$RUN")"
  local rows; rows="$(attempts_of "$RUN" write)"
  local cmd; cmd="$(printf '%s\n' "$rows" | head -1 | cut -d'|' -f1)"
  [ -n "$cmd" ] || no "no write attempt recorded for $RUN" || return 1
  id_record command "$cmd" "$CASE" "write $RPM_NODE of $RUN"
  [ "$(ledger_of "$cmd" applied)" = 1 ] || no "Heimdall's ledger does not show $cmd applied once" || return 1
  # Hermod's reconciler archives a completed run and stores its terminal event on its sweep (every 10 s by default).
  local gev i; for i in $(seq 1 60); do
    gev="$(psql_q "SELECT event_id, event_type, published_at IS NOT NULL FROM governance_event WHERE execution_instance_id='$exec' AND terminal")"
    [ "$(printf '%s' "$gev" | cut -d'|' -f3)" = t ] && break; sleep 1
  done
  [ "$(printf '%s' "$gev" | cut -d'|' -f2)" = CONFIRMED ] || no "no CONFIRMED governance event for $exec: '$gev'" || return 1
  id_record event "$(printf '%s' "$gev" | cut -d'|' -f1)" "$CASE" "CONFIRMED of $exec"
  local ok=0 i; for i in $(seq 1 30); do twin_cleared "$RUN" && { ok=1; break; }; sleep 1; done
  [ "$ok" = 1 ] || no "the twin did not record the CONFIRMED event of $RUN" || return 1
  event_record "$CASE" hermod "runs in GET /api/runs" "$runs0" "$(hermod_runs)" 1
  event_record "$CASE" heimdall "ledger applied entries" "$led0" "$(ledger_total applied)" ">0"
  id_record observation "twin:$STREAM_ID:$RUN" "$CASE" "twin state records CONFIRMED of $RUN"
  case_inputs "$SP_FILE"
  ACTUAL="signed setpoints -> Hermod run $RUN (exec $exec) -> NCMD $cmd signed -> Heimdall applied once -> device -> CONFIRMED event $(printf '%s' "$gev" | cut -d'|' -f1 | cut -c1-8) -> twin recorded it"
}
run_case S3/path-b S2/twin S2/policy-env -- c_path_b

# ---- Step 4 ------------------------------------------------------------------------------------------------
c_signed_command() {
  local run="$RUN" exec cmd rows
  exec="$(exec_of "$run")"; rows="$(attempts_of "$run" write)"
  IFS='|' read -r cmd state attempt step breq aexec <<<"$(printf '%s\n' "$rows" | head -1)"
  [ "$(printf '%s\n' "$rows" | grep -c .)" = 1 ] || no "expected 1 write attempt, got $(printf '%s\n' "$rows" | grep -c .)" || return 1
  [ "$aexec" = "$exec" ] || no "attempt execution $aexec != run_index execution $exec" || return 1
  [ "$state" = APPLIED ] || no "Hermod's attempt is $state" || return 1
  [ "$attempt" = 1 ] || no "attempt number $attempt" || return 1
  local req_exec; req_exec="$(psql_q "SELECT execution_instance_id FROM execution_request WHERE idempotency_key='$RUN_REQ'")"
  [ "$req_exec" = "$exec" ] || no "business request $RUN_REQ maps to execution '$req_exec', not $exec" || return 1
  [ -n "$breq" ] && [ -n "$step" ] || no "attempt carries no business request id or step" || return 1
  local intents applied subj; intents="$(ledger_of "$cmd" intents)"; applied="$(ledger_of "$cmd" applied)"; subj="$(ledger_of "$cmd" subjects)"
  [ "$intents" = 1 ] && [ "$applied" = 1 ] || no "ledger: intents $intents, applied $applied for $cmd" || return 1
  printf '%s' "$subj" | e12_has "$WRITER" || no "ledger subject '$subj' is not $WRITER" || return 1
  [ "$(pcount --kind NCMD --uuid "$cmd")" = 1 ] && [ "$(pcount --kind RESULT --uuid "$cmd")" -ge 1 ] || no "the relay did not see exactly one NCMD and its RESULT for $cmd" || return 1
  local dev; dev="$(read_device "$RPM_NODE")"
  [ "$dev" = "1500.0" ] || no "device Rpm=$dev, desired 1500.0" || return 1
  twin_cleared "$run" || no "the twin has no CONFIRMED of $run" || return 1
  # The twin lists breached setpoints only: no rpm finding means the observed device value is within tolerance.
  local tobs tkey i; for i in $(seq 1 30); do tobs="$(twin_finding recipe.rpmSetpoint)"; [ -z "$tobs" ] && break; sleep 1; done
  [ -z "$tobs" ] || no "the twin still reports rpm drifted: $tobs" || return 1
  tkey="$(twin_key recipe.rpmSetpoint)"
  [ "$tkey" = "CLEARED|$run|$exec" ] || no "the twin's rpm annotation is '$tkey', expected CLEARED|$run|$exec" || return 1
  case_input_value cmdId "$cmd"
  step_record "$CASE" "$RUN_REQ" "cmd $cmd" ok "exec $exec step $step attempt $attempt; ledger applied 1 by $WRITER; device 1500.0; twin CONFIRMED"
  ACTUAL="execution $exec, step $step, business request $breq (Idempotency-Key $RUN_REQ), attempt $attempt, cmdId $cmd: ledger received 1 applied 1 by $WRITER; RESULT with the same uuid; device Rpm 1500.0; twin rpm annotation CLEARED by $run, no rpm drift finding"
}
run_case S4/signed-command S3/path-b -- c_signed_command

rogue() {  # cmdId value [args]: Heimdall's own single-metric NCMD publisher on the command edge's topic
  MQTT_URL="$BROKER_URL" SPB_GROUP="$CMD_GROUP" SPB_EDGE="$CMD_EDGE" java "-De11.role=$TAG-rogue" -cp "$(jp "$HEIMDALL_JAR")" \
    yggdrasil.bifrost.heimdall.RogueNcmd "$RPM_NODE" "$2" Double --cmd-id "$1" "${@:3}" >>"$E/logs/rogue.log" 2>&1
}
wait_ledger() { local i; for i in $(seq 1 "$2"); do [ "$(ledger_of "$1" intents)" -ge 1 ] && return 0; sleep 1; done; return 1; }
c_unsigned() {
  local cmd a0 att0 apply0; cmd="$(newid)"; a0="$(ledger_total applied)"
  att0="$(psql_q "SELECT count(*) FROM command_attempt")"; apply0="$(grep -c '\[BRIDGE\] APPLY' "$HLOG" || true)"
  rogue "$cmd" 1600 || no "the unsigned publish failed" || return 1
  wait_ledger "$cmd" 15 || no "Heimdall did not receive the unsigned command (no ledger intent)" || return 1
  sleep 2
  local reasons applied; reasons="$(ledger_of "$cmd" reasons)"; applied="$(ledger_of "$cmd" applied)"
  event_record "$CASE" heimdall "ledger applied entries" "$a0" "$(ledger_total applied)" 0
  event_record "$CASE" heimdall "APPLY log lines" "$apply0" "$(grep -c '\[BRIDGE\] APPLY' "$HLOG" || true)" 0
  event_record "$CASE" hermod "command attempts" "$att0" "$(psql_q "SELECT count(*) FROM command_attempt")" 0
  id_record command "$cmd" "$CASE" "unsigned Rpm=1600 (refused)"
  printf '%s' "$reasons" | e12_has "command.unsigned" || no "refused for '$reasons', expected command.unsigned" || return 1
  grep -qE "\[BRIDGE\] DENY cmd=$RPM_NODE val=1600(\.0)? reason=command.unsigned" "$HLOG" || no "no DENY command.unsigned line" || return 1
  [ "$applied" = 0 ] && [ "$(ledger_total applied)" = "$a0" ] || no "the unsigned command was applied" || return 1
  [ "$(grep -c '\[BRIDGE\] APPLY' "$HLOG" || true)" = "$apply0" ] || no "an APPLY line appeared" || return 1
  local dev; dev="$(read_device "$RPM_NODE")"
  [ "$dev" = "1500.0" ] || no "device Rpm=$dev after the refused command, expected 1500.0" || return 1
  case_input_value cmdId "$cmd"
  step_record "$CASE" "-" "cmd $cmd" refused "command.unsigned; applied 0; device unchanged"
  ACTUAL="unsigned Rpm=1600 ($cmd): received 1, refused command.unsigned, applied 0 (ledger total $a0 -> $(ledger_total applied)), no APPLY, 0 Hermod attempts, device still 1500.0"
}
run_case S4/unsigned-command S4/signed-command -- c_unsigned

c_unsigned_control() {
  # The same publisher and value, signed by recipe-writer: the measurement above can see an apply when there is one.
  local cmd a0; cmd="$(newid)"; a0="$(ledger_total applied)"
  rogue "$cmd" 1500 --sign "$WRITER" "$(jp "$KEYS/$WRITER.key")" || no "the signed publish failed" || return 1
  wait_ledger "$cmd" 15 || no "not received" || return 1
  local i; for i in $(seq 1 10); do [ "$(ledger_of "$cmd" applied)" = 1 ] && break; sleep 1; done
  event_record "$CASE" heimdall "ledger applied entries" "$a0" "$(ledger_total applied)" 1
  id_record command "$cmd" "$CASE" "signed control Rpm=1500"
  [ "$(ledger_of "$cmd" applied)" = 1 ] || no "the signed control was not applied (reasons $(ledger_of "$cmd" reasons))" || return 1
  ACTUAL="control: the same publisher signed as $WRITER is applied once ($cmd); the 0 of S4/unsigned-command is a refusal, not a blind counter"
}
run_case S4/unsigned-control S4/unsigned-command -- c_unsigned_control

# H1-03 (Temporal; write and call): run B's answer is held by the relay right after Heimdall applied it.
unconfirmed_ids() { curl -fsS "$HAPI/api/commands/unconfirmed" | "$PY" -c 'import json,sys; d=json.loads(sys.stdin.buffer.read()); print(" ".join(sorted(x["cmdId"] + "@" + x["executionInstanceId"] for x in d)))' | tr -d '\r'; }
H103_OTHER_CODE=""; H103_OTHER_BODY=""
c_h1_03() {  # write|call
  local v="$1" step held i
  [ "$v" = write ] && step=stageRecipe || step=activateRecipe
  perturb "$RPM_NODE" 1490
  signed_run "h103-$v-a" || return 1
  local ra="$RUN" acmd; acmd="$(attempts_of "$ra" "$v" | head -1 | cut -d'|' -f1)"
  [ -n "$acmd" ] && [ "$(attempts_of "$ra" "$v" | head -1 | cut -d'|' -f2)" = APPLIED ] || no "run A's $v attempt is not APPLIED" || return 1
  perturb "$RPM_NODE" 1490
  local rb="e12-h103-$v-b-$$" rbreq="req-h103-$v-b-$(newid)"
  rm -f "$RELAY/held-last"
  if [ "$v" = write ]; then
    : >"$RELAY/arm"; reconcile "$rb" "$rbreq"; [ "$HCODE" = 200 ] || no "run B did not start ($HCODE $HBODY)" || return 1
  else
    reconcile "$rb" "$rbreq"; [ "$HCODE" = 200 ] || no "run B did not start ($HCODE $HBODY)" || return 1
    wait_node "$rb" activateRecipe AWAITING_APPROVAL 60 || no "run B never reached the gate" || return 1
    : >"$RELAY/arm"; curl -fsS -X POST "$HAPI/api/runs/$rb/approve" >/dev/null || no "run B approve failed" || return 1
  fi
  id_record workflow "$rb" "$CASE" "H1-03 run B"; id_record request "$rbreq" "$CASE" "H1-03 run B request"
  for i in $(seq 1 60); do [ -s "$RELAY/held-last" ] && break; sleep 1; done
  held="$(tr -d '\r\n' <"$RELAY/held-last" 2>/dev/null || true)"
  [ -n "$held" ] || no "the relay held no $v answer of run B" || return 1
  id_record command "$held" "$CASE" "H1-03 held $v of run B"; id_record command "$acmd" "$CASE" "H1-03 $v of run A"
  wait_node "$rb" "$step" HELD 75 || no "run B's $step did not hold" || return 1
  local execb; execb="$(exec_of "$rb")"
  [ "$(attempts_of "$rb" "$v" | head -1 | cut -d'|' -f1-2)" = "$held|UNCONFIRMED" ] || no "run B's attempt is not $held UNCONFIRMED" || return 1
  [ "$(ledger_of "$held" intents)" = 1 ] && [ "$(ledger_of "$held" applied)" = 1 ] || no "Heimdall did not apply the held command exactly once" || return 1
  [ "$(unconfirmed_ids)" = "$held@$execb" ] || no "unresolved before the restart: '$(unconfirmed_ids)'" || return 1
  local aud0 mark li0 n1=0
  aud0="$(psql_q "SELECT count(*) FROM command_audit WHERE run_id='$rb' AND outcome='UNCONFIRMED'")"
  mark="$(wc -l <"$EVENTS" | tr -d ' ')"; li0="$(ledger_total intents)"
  jvm_stop worker
  worker_start || no "the worker did not restart" || return 1
  for i in $(seq 1 60); do
    n1="$(psql_q "SELECT count(*) FROM command_audit WHERE run_id='$rb' AND outcome='UNCONFIRMED'")"
    [ "$n1" -gt "$aud0" ] && break; sleep 2
  done
  [ "$n1" -gt "$aud0" ] || no "the held step did not run again after the restart" || return 1
  local sends i2 restored comp
  sends="$(pcount --kind NCMD --after "$mark")"; i2="$(ledger_total intents)"
  restored="$(psql_q "SELECT count(*) FROM command_audit WHERE run_id='$rb' AND outcome='RESTORED'")"
  comp="$(curl -fsS "$HAPI/api/runs/$rb/compensation" | "$PY" -c 'import json,sys; print(len(json.loads(sys.stdin.buffer.read())))' | tr -d '\r')"
  event_record "$CASE" relay "NCMD sent after the restart" 0 "$sends" 0
  event_record "$CASE" heimdall "ledger intents across the restart" "$li0" "$i2" 0
  [ "$sends" = 0 ] && [ "$i2" = "$li0" ] || no "after the restart: $sends NCMD, ledger intents $li0 -> $i2" || return 1
  [ "$restored" = 0 ] && [ "$comp" = 0 ] || no "compensation ran before reconciliation (RESTORED $restored, timeline $comp)" || return 1
  [ "$(unconfirmed_ids)" = "$held@$execb" ] || no "unresolved after the restart: '$(unconfirmed_ids)'" || return 1
  : >"$RELAY/released/$held" 2>/dev/null || { mkdir -p "$RELAY/released"; : >"$RELAY/released/$held"; }
  E05 publish --broker "localhost:$E12_BROKER_PORT" --topic "$(cat "$RELAY/held/$held.topic")" --file "$(jp "$RELAY/held/$held.bin")" >>"$E/logs/late.log" 2>&1 \
    || no "could not deliver the held answer" || return 1
  local late=""
  for i in $(seq 1 30); do
    late="$(curl -fsS "$HAPI/api/commands/$held" | "$PY" -c 'import json,sys; d=json.loads(sys.stdin.buffer.read()); print(",".join(str(x["ok"]) for x in d["lateResponses"]))' | tr -d '\r')"
    [ -n "$late" ] && break; sleep 1
  done
  [ -n "$late" ] && ! printf '%s' "$late" | e12_has False || no "the late answer was not recorded as ok ($late)" || return 1
  ledger_of "$held" outcomes | e12_has "outcome:applied" || no "the ledger has no applied outcome for $held" || return 1
  local dev="n/a (call)"; [ "$v" = write ] && dev="$(read_device "$RPM_NODE")"
  H103_OTHER_CODE="$(curl -s -o "$E/out/h103-$v-other.json" -w '%{http_code}' -X POST "$HAPI/api/commands/$acmd/resolution" -H 'Content-Type: application/json' \
    -d '{"resolvedBy":"e12","outcome":"APPLIED","evidence":"control","note":"other run"}')"
  H103_OTHER_BODY="$(tr -d '\r\n' <"$E/out/h103-$v-other.json")"
  local code; code="$(curl -s -o "$E/out/h103-$v-resolve.json" -w '%{http_code}' -X POST "$HAPI/api/commands/$held/resolution" -H 'Content-Type: application/json' \
    -d "{\"resolvedBy\":\"e12\",\"outcome\":\"APPLIED\",\"evidence\":\"bifrost-ledger cmdId=$held outcome=applied; late ok=$late; device=$dev\",\"note\":\"H1-03 $v\"}")"
  [ "$code" = 200 ] || no "resolution of $held answered $code" || return 1
  if [ "$v" = write ]; then
    wait_node "$rb" activateRecipe AWAITING_APPROVAL 60 || no "run B did not go on after the resolution" || return 1
    curl -fsS -X POST "$HAPI/api/runs/$rb/approve" >/dev/null || no "run B approve failed" || return 1
  fi
  completed "$rb" 150 | e12_has '"completed":true' || no "run B did not complete after the resolution" || return 1
  local nb; nb="$(attempts_of "$rb" "$v" | grep -c . || true)"
  [ "$(pcount --kind NCMD --uuid "$held")" = 1 ] && [ "$nb" = 1 ] || no "run B's $v was sent again" || return 1
  [ "$(ledger_of "$held" applied)" = 1 ] && [ "$(ledger_of "$acmd" applied)" = 1 ] || no "a command was applied more than once" || return 1
  [ -z "$(unconfirmed_ids)" ] || no "attempts still unresolved: $(unconfirmed_ids)" || return 1
  [ "$v" != write ] || [ "$dev" = "1500.0" ] || no "device Rpm=$dev" || return 1
  step_record "$CASE" "$rbreq" "cmd $held" resolved "held answer delivered late; ledger applied; resolved APPLIED"
  ACTUAL="run A $ra ($acmd) and run B $rb ($held), same target/value: each applied once; only B unresolved (1) before and after a worker restart; 0 NCMD and 0 compensation after the restart; late answer ok=$late, ledger applied, device $dev; B resolved and completed"
}
c_h1_03_control() {
  ACTUAL="POST /api/commands/<run A cmdId>/resolution -> $H103_OTHER_CODE $H103_OTHER_BODY"
  [ "$H103_OTHER_CODE" = 409 ] && printf '%s' "$H103_OTHER_BODY" | e12_has not-unconfirmed || no "resolving run A's applied attempt was not refused 409 not-unconfirmed" || return 1
}
for v in write call; do
  H103_OTHER_CODE=""; H103_OTHER_BODY=""
  run_case "S4/h1-03-$v" S4/signed-command -- c_h1_03 "$v"
  if [ -n "$H103_OTHER_CODE" ]; then run_case "S4/h1-03-$v-control" -- c_h1_03_control
  else block_case "S4/h1-03-$v-control" "S4/h1-03-$v stopped before the resolution step"; fi
  dc exec -T e12-temporal temporal workflow terminate --address e12-temporal:7233 --workflow-id "e12-h103-$v-b-$$" --reason e12-cleanup >/dev/null 2>&1 || true
done

c_revocation() {
  local rb tb lb nb
  rb="$(hermod_runs)"; tb="$(temporal_count)"; lb="$(ledger_total intents)"; nb="$(pcount --kind NCMD)"
  local spsha; spsha="$(sha_of "$REG/recipe")"
  cp "$E/policy-revoked.json" "$POLICY"
  case_inputs "$POLICY"
  local rid="e12-revoked-$$" req="req-revoked-$(newid)"
  reconcile "$rid" "$req"
  local err reason; err="$(jbody "$HBODY" error)"; reason="$(jbody "$HBODY" reason)"
  sleep 3
  event_record "$CASE" hermod "runs in GET /api/runs" "$rb" "$(hermod_runs)" 0
  event_record "$CASE" temporal "workflow executions" "$tb" "$(temporal_count)" 0
  event_record "$CASE" heimdall "ledger intents" "$lb" "$(ledger_total intents)" 0
  event_record "$CASE" relay "NCMD sent" "$nb" "$(pcount --kind NCMD)" 0
  step_record "$CASE" "$req" "$SP_REF@$VER" refused "$HCODE $err: $reason"
  [ "$HCODE" = 409 ] && [ "$err" = canonical-attestation-refused ] || { cp "$E/policy-granted.json" "$POLICY"; no "Hermod answered $HCODE $err ($HBODY), expected 409 canonical-attestation-refused"; return 1; }
  printf '%s' "$reason" | e12_has "policy does not grant '$B2_PUBLISHER' publish on recipe-setpoints $SP_REF" || { cp "$E/policy-granted.json" "$POLICY"; no "reason '$reason' is not the missing grant"; return 1; }
  [ "$(hermod_runs)" = "$rb" ] && [ "$(temporal_count)" = "$tb" ] && [ "$(ledger_total intents)" = "$lb" ] && [ "$(pcount --kind NCMD)" = "$nb" ] \
    || { cp "$E/policy-granted.json" "$POLICY"; no "a refused reconcile had side effects"; return 1; }
  [ "$(sha_of "$REG/recipe")" = "$spsha" ] || { cp "$E/policy-granted.json" "$POLICY"; no "revoking changed a published file"; return 1; }
  cp "$E/policy-granted.json" "$POLICY"
  signed_run restored || return 1
  ACTUAL="publish grant of $B2_PUBLISHER on $SP_REF removed: next reconcile 409 canonical-attestation-refused ($reason), 0 runs, 0 workflows, 0 NCMD, 0 ledger intents, publications unchanged; grant restored: $RUN completed"
}
run_case S4/revocation S4/signed-command -- c_revocation

TCONN='hermod governance subscriber (re)?connected'
c_broker_cut() {
  local mark_t mark_h started0 i
  mark_t="$(grep -cE "$TCONN" "$TLOG" || true)"; mark_h="$(grep -c '\[BRIDGE\] reconnected to' "$HLOG" || true)"
  started0="$(dc logs e12-hivemq 2>/dev/null | grep -c "Started HiveMQ" || true)"
  dc stop e12-hivemq >"$E/logs/broker-cut.log" 2>&1 || { blk "could not stop the broker"; return 3; }
  step_record "$CASE" "-" "hivemq" cut "broker stopped"
  sleep 8
  wait_line "$TLOG" "hermod governance subscriber (lost|cannot reach)" 20 || no "the twin did not notice the broker cut" || return 1
  grep -q '\[BRIDGE\] connection lost' "$HLOG" || no "Heimdall did not notice the broker cut" || return 1
  dc start e12-hivemq >>"$E/logs/broker-cut.log" 2>&1 || { blk "could not start the broker again"; return 3; }
  wait_port "$E12_BROKER_PORT" 60 || { blk "the broker did not come back"; return 3; }
  local ok=0; for i in $(seq 1 60); do [ "$(dc logs e12-hivemq 2>/dev/null | grep -c "Started HiveMQ" || true)" -gt "$started0" ] && { ok=1; break; }; sleep 2; done
  [ "$ok" = 1 ] || { blk "HiveMQ did not restart"; return 3; }
  step_record "$CASE" "-" "hivemq" reconnected "broker started"
  for i in $(seq 1 120); do
    [ "$(grep -cE "$TCONN" "$TLOG" || true)" -gt "$mark_t" ] && [ "$(grep -c '\[BRIDGE\] reconnected to' "$HLOG" || true)" -gt "$mark_h" ] && break; sleep 1
  done
  [ "$(grep -cE "$TCONN" "$TLOG" || true)" -gt "$mark_t" ] || no "the twin did not reconnect" || return 1
  if [ "$(grep -c '\[BRIDGE\] reconnected to' "$HLOG" || true)" -le "$mark_h" ]; then
    local hp; hp="$(jvm_pids heimdall | head -1 || true)"
    { echo "heimdall pid: ${hp:-not found}"; jps -lvm 2>&1 | tr -d '\r' | grep -- "-De11.role=$TAG-" || true
      echo "--- sockets to :$E12_BROKER_PORT"; { netstat -an 2>/dev/null || ss -tan 2>/dev/null || true; } | tr -d '\r' | grep -- ":$E12_BROKER_PORT" || true
      [ -z "$hp" ] || { echo "--- jstack"; jstack "$hp" 2>&1 || true; }; } >"$E/logs/heimdall-threads.txt" 2>&1 || true
    if [ -z "$hp" ]; then
      # Seen at the locked bifrost commit: NcmdOpcUaBridgeMain.main returns after connect(), and the reconnect
      # thread ("heimdall-reconnect") is a daemon, so when Paho's threads end on the loss the JVM can exit.
      no "the Heimdall JVM is gone after the broker cut: last line '$(tail -1 "$HLOG" | tr -d '\r' | cut -c1-120)', no 'reconnected to' (jps and sockets in logs/heimdall-threads.txt)"
    else
      no "Heimdall is running but logged neither 'reconnected to' nor 'reconnect failed' within 120 s after the broker was back (thread dump in logs/heimdall-threads.txt)"
    fi
    return 1
  fi
  # Hermod's worker logs nothing when its NCMD client reconnects (Paho automatic reconnect, growing back-off). A run
  # started before it is back must fail closed: no NCMD, no ledger intent, compensated. Up to four runs, 30 s apart.
  local n=0 done_run="" refused="" wmark umark amark li0 nc0 st cmark armark res
  while [ "$n" -lt 4 ] && [ -z "$done_run" ]; do
    n=$((n + 1))
    wmark="$(grep -c 'ncmd write not sent' "$WLOG" || true)"; umark="$(grep -c 'is unconfirmed: ncmd write timeout' "$WLOG" || true)"
    amark="$(grep -c '\[BRIDGE\] APPLY cmd=ns=2;s=Recipe/Rpm ok=true' "$HLOG" || true)"; li0="$(ledger_total intents)"; nc0="$(pcount --kind NCMD)"
    cmark="$(grep -c 'ncmd call not sent' "$WLOG" || true)"; armark="$(grep -c '\[BRIDGE\] APPLY cmd=ns=2;s=Recipe/ApplyRecipe' "$HLOG" || true)"
    RUN="e12-after-cut-$n-$$"; RUN_REQ="req-after-cut-$n-$(newid)"
    reconcile "$RUN" "$RUN_REQ"
    [ "$HCODE" = 200 ] || no "reconcile after the cut answered $HCODE ($HBODY)" || return 1
    id_record workflow "$RUN" "$CASE" "run after the broker cut, attempt $n"; id_record request "$RUN_REQ" "$CASE" "request of $RUN"
    st=""
    for i in $(seq 1 60); do
      if curl -fsS "$HAPI/api/runs/$RUN/nodes" 2>/dev/null | e12_has '"activateRecipe":"AWAITING_APPROVAL"'; then st=gate; break; fi
      if [ "$(grep -c 'ncmd write not sent' "$WLOG" || true)" -gt "$wmark" ]; then st=notsent; break; fi
      if [ "$(grep -c 'is unconfirmed: ncmd write timeout' "$WLOG" || true)" -gt "$umark" ]; then st=unconfirmed; break; fi
      sleep 2
    done
    case "$st" in
      gate)
        curl -fsS -X POST "$HAPI/api/runs/$RUN/approve" >/dev/null || no "approve of $RUN failed" || return 1
        res="$(completed "$RUN" 150)"
        if ! printf '%s' "$res" | e12_has '"completed":true'; then
          # Seen once on CI: the write went through after the reconnect, then the worker's call client (a second
          # MQTT connection, one per apply block) reported 'ncmd call not sent: Connection lost'. That is fail-closed
          # only if the call reached no device (no ApplyRecipe at Heimdall) and the write was compensated.
          if [ "$(grep -c 'ncmd call not sent' "$WLOG" || true)" -gt "$cmark" ]; then
            sleep 2
            [ "$(grep -c '\[BRIDGE\] APPLY cmd=ns=2;s=Recipe/ApplyRecipe' "$HLOG" || true)" = "$armark" ] \
              || no "$RUN: the worker reported the call not sent, but Heimdall applied ApplyRecipe" || return 1
            printf '%s' "$res" | e12_has '"compensatedInReverseOrder":\["opcua.write"' \
              || no "$RUN: the call was not sent but the write was not compensated first ($res)" || return 1
            event_record "$CASE" heimdall "ApplyRecipe applies of fail-closed $RUN" "$armark" "$(grep -c '\[BRIDGE\] APPLY cmd=ns=2;s=Recipe/ApplyRecipe' "$HLOG" || true)" 0
            step_record "$CASE" "$RUN_REQ" "$SP_REF@$VER" refused "call not sent after the gate ($(grep 'ncmd call not sent' "$WLOG" | tail -1 | sed 's/.*not sent: //' | tr -d "\r'" | cut -c1-60)): 0 ApplyRecipe, write compensated"
            refused="$refused $RUN(call)"
            sleep 30; continue
          fi
          no "$RUN did not complete ($res)" || return 1
        fi
        id_record execution "$(exec_of "$RUN")" "$CASE" "execution of $RUN"
        step_record "$CASE" "$RUN_REQ" "$SP_REF@$VER" completed "$RUN after the broker cut"
        done_run="$RUN" ;;
      notsent)
        completed "$RUN" 150 >/dev/null || true
        sleep 2
        [ "$(ledger_total intents)" = "$li0" ] && [ "$(pcount --kind NCMD)" = "$nc0" ] \
          || no "$RUN failed with 'ncmd write not sent' but NCMD/ledger moved ($nc0 -> $(pcount --kind NCMD), $li0 -> $(ledger_total intents))" || return 1
        event_record "$CASE" heimdall "ledger intents of fail-closed $RUN" "$li0" "$(ledger_total intents)" 0
        step_record "$CASE" "$RUN_REQ" "$SP_REF@$VER" refused "worker NCMD client not reconnected yet: not sent, 0 ledger intents"
        refused="$refused $RUN"
        sleep 30 ;;
      unconfirmed)
        # Heimdall applied the write and answered, but the worker never saw the answer. Seen before hermod 0a9cf74
        # (yggdrasil-iiot/hermod#50): its NCMD transport did not subscribe again after an automatic reconnect.
        local ap; ap="$(grep -c '\[BRIDGE\] APPLY cmd=ns=2;s=Recipe/Rpm ok=true' "$HLOG" || true)"
        no "$RUN after the reconnect: Heimdall applied the write ($amark -> $ap APPLY ok=true) but the worker reported 'unconfirmed: ncmd write timeout' (no RESULT received after the reconnect)${refused:+; failed closed before:$refused}" || return 1 ;;
      *) no "$RUN neither reached the activate gate nor failed closed in 120 s" || return 1 ;;
    esac
  done
  [ -n "$done_run" ] || no "no run completed in 4 attempts after the reconnect (fail-closed:$refused)" || return 1
  local ok2=0; for i in $(seq 1 40); do twin_cleared "$done_run" && { ok2=1; break; }; sleep 1; done
  [ "$ok2" = 1 ] || no "the twin did not record $done_run after the reconnect" || return 1
  ACTUAL="broker stopped 8 s and started; twin and Heimdall lost and regained the broker; ${refused:+runs that failed closed first (write not sent: 0 ledger intents; (call) not sent after the gate: 0 ApplyRecipe, write compensated):$refused; }$done_run completed and reached the twin"
}
run_case S4/broker-cut S4/revocation -- c_broker_cut

H3DUMP() { "$PY" "$(jp "$HERMOD/scripts/lib/emit_recovery_check.py")" "$@"; }
c_e07_subset() {
  H3DUMP h3-all "$HAPI" "$(jp "$E/hermod/recovery.token")" "$STREAM_ID" 0 100 >"$E/out/ledger.json" 2>"$E/out/h3.err" \
    || no "H3 paging rules broken: $(head -c 300 "$E/out/h3.err")" || return 1
  local ok=0 i
  for i in $(seq 1 30); do
    H3DUMP twin-state "$(jp "$E/twin/state.db")" "$STREAM_ID" >"$E/out/twin.json" 2>/dev/null \
      && H3DUMP consistency "$(jp "$E/out/twin.json")" "$(jp "$E/out/ledger.json")" >"$E/out/consistency.json" 2>/dev/null && { ok=1; break; }
    sleep 2
  done
  case_inputs "$E/out/ledger.json" "$E/out/twin.json"
  local c; c="$(tr -d '\r\n' <"$E/out/consistency.json")"
  [ "$ok" = 1 ] || no "twin vs ledger after the broker cut: $c" || return 1
  # Negative controls on Hermod's own checker: the cursor moved back, one key moved to a foreign execution.
  "$PY" - "$(jp "$E/out/twin.json")" "$(jp "$E/out")" <<'PY' || { no "could not derive the control states"; return 1; }
import copy, json, os, sys
t = json.load(open(sys.argv[1], encoding="utf-8"))
a = copy.deepcopy(t); a["cursor"] = (a.get("cursor") or 1) - 1
json.dump(a, open(os.path.join(sys.argv[2], "twin-cursor-back.json"), "w"))
b = copy.deepcopy(t)
k = sorted(b["keys"])[0]
b["keys"][k]["annotation"]["executionInstanceId"] = "foreign-execution"
json.dump(b, open(os.path.join(sys.argv[2], "twin-foreign.json"), "w"))
PY
  local ca cb
  ca="$(H3DUMP consistency "$(jp "$E/out/twin-cursor-back.json")" "$(jp "$E/out/ledger.json")" 2>/dev/null && echo CLEAN || true)"
  cb="$(H3DUMP consistency "$(jp "$E/out/twin-foreign.json")" "$(jp "$E/out/ledger.json")" 2>/dev/null && echo CLEAN || true)"
  printf '%s' "$ca" | e12_has '"unprocessed": [1-9]' || no "control cursor-back was not counted as unprocessed: $ca" || return 1
  printf '%s' "$cb" | e12_has -E '"(mixing|keyMismatch)": [1-9]' || no "control foreign-execution was not counted as mixing: $cb" || return 1
  ACTUAL="after the broker cut: H3 pages from 0 clean; twin vs ledger $c; controls: cursor back -> unprocessed, foreign execution -> mixing/keyMismatch"
}
run_case S4/e07-subset S3/path-b -- c_e07_subset

# S4/e07-full (hermod's own E07/E08 gate in its signed profile) runs at the end, after the E12 stack and the E11
# repeat are gone: the gate binds fixed ports (1883, 1884, 7233, 8081, 15432, 18088-18090, 48400). See c_e07_full.

# =======================================================================================================
# Step 5: DB and broker outage, then convergence within 60 s.
OUTAGE_END=0
c_outage() {
  dc stop e12-postgres e12-hivemq >"$E/logs/outage.log" 2>&1 || { blk "could not stop Postgres and the broker"; return 3; }
  step_record "$CASE" "-" "postgres,hivemq" cut "DB and broker stopped"
  sleep 10
  dc start e12-postgres e12-hivemq >>"$E/logs/outage.log" 2>&1 || { blk "could not start Postgres and the broker"; return 3; }
  local ok=0 i; for i in $(seq 1 60); do dc exec -T e12-postgres pg_isready -U hermod >/dev/null 2>&1 && { ok=1; break; }; sleep 1; done
  [ "$ok" = 1 ] || { blk "Postgres did not come back"; return 3; }
  wait_port "$E12_BROKER_PORT" 60 || { blk "the broker did not come back"; return 3; }
  OUTAGE_END="$(now_ms)"
  step_record "$CASE" "-" "postgres,hivemq" recovered "DB and broker back"
  ACTUAL="Postgres and HiveMQ stopped 10 s and started; recovery at $(date -u +%H:%M:%SZ)"
}
run_case S5/outage S3/path-b -- c_outage

# One measurement, polled until it holds or 60 s pass after the recovery; the cases below report its parts.
CONV_OK=0; CONV_MS=0
pjson() {  # sql out-file: the rows of one query as a JSON array
  psql_q "SELECT COALESCE(json_agg(t), '[]'::json) FROM ($1) t" >"$2" && [ -s "$2" ]
}
converge_once() {
  local O="$E/out/converge"; mkdir -p "$O"
  pjson "SELECT run_id, final_status, comp_outcome, execution_instance_id FROM run_index" "$O/run_index.json" || return 1
  pjson "SELECT event_id, execution_instance_id, run_id, run_generation, event_type, terminal, published_at, event_json FROM governance_event" "$O/governance_event.json" || return 1
  pjson "SELECT execution_instance_id, run_id, final_status, attempts, last_error FROM event_pending" "$O/event_pending.json" || return 1
  pjson "SELECT run_id, node, outcome FROM command_audit" "$O/command_audit.json" || return 1
  pjson "SELECT a.cmd_id, a.state, r.outcome AS resolution, a.business_request_id, a.step_id, a.op, a.execution_instance_id FROM command_attempt a LEFT JOIN command_resolution r ON r.cmd_id = a.cmd_id" "$O/command_attempt.json" || return 1
  "$PY" -c 'import json,sys
for a in json.load(open(sys.argv[1])): print("%s|%s|%s" % (a["cmd_id"], a["state"], a["resolution"] or ""))' "$(jp "$O/command_attempt.json")" >"$O/attempts.txt" || return 1
  dc exec -T e12-temporal temporal workflow list --address e12-temporal:7233 -o json >"$O/temporal.json" 2>"$O/temporal.err" || return 1
  H3DUMP h3-all "$HAPI" "$(jp "$E/hermod/recovery.token")" "$STREAM_ID" 0 100 >"$O/ledger.json" 2>"$O/h3.err" || return 1
  H3DUMP twin-state "$(jp "$E/twin/state.db")" "$STREAM_ID" >"$O/twin.json" 2>/dev/null || return 1
  H3DUMP consistency "$(jp "$O/twin.json")" "$(jp "$O/ledger.json")" >"$O/consistency.json" 2>/dev/null || true
  E05 crosscheck --ledger "$(jp "$LEDGER")" --events "$(jp "$EVENTS")" --attempts "$(jp "$O/attempts.txt")" \
    --out "$(jp "$O/crosscheck.json")" >"$O/crosscheck.txt" 2>&1 || true
  awk -F'\t' '$1 == "command" && $4 ~ /^(unsigned|signed control)/ {print $2}' "$E/ids.tsv" >"$O/controls.txt"
  "$PY" "$(jp "$LIB/e12_converge.py")" "$(jp "$O")" "$(jp "$LEDGER")" >"$E/out/converge.json"
}
c_converge() {
  local i deadline; deadline=$(( OUTAGE_END + CONVERGE_S * 1000 ))
  while :; do
    if converge_once && [ "$(json_get "$E/out/converge.json" ok)" = True ]; then CONV_OK=1; break; fi
    [ "$(now_ms)" -lt "$deadline" ] || break
    sleep 3
  done
  CONV_MS=$(( $(now_ms) - OUTAGE_END ))
  case_inputs "$E/out/converge.json"
  step_record "$CASE" "-" "converge" "$([ "$CONV_OK" = 1 ] && echo ok || echo not-converged)" "$(($CONV_MS / 1000)) s after recovery"
  [ -s "$E/out/converge.json" ] || no "no measurement could be taken after the recovery" || return 1
  [ "$CONV_OK" = 1 ] || no "not converged $((CONV_MS / 1000)) s after the recovery: $(json_get "$E/out/converge.json" failures)" || return 1
  [ "$CONV_MS" -le $((CONVERGE_S * 1000)) ] || no "converged only after $((CONV_MS / 1000)) s" || return 1
  ACTUAL="all step-5 checks held $((CONV_MS / 1000)) s after the DB and broker came back (limit $CONVERGE_S s)"
}
run_case S5/converged-60s S5/outage -- c_converge
conv_part() {  # field expected-description
  local v; v="$(json_get "$E/out/converge.json" "$1")"
  local d; d="$(json_get "$E/out/converge.json" "$1Detail")"
  case_inputs "$E/out/converge.json"
  [ -n "$v" ] || no "no measurement" || return 1
  [ "$v" = 0 ] || no "$1 = $v: $d" || return 1
  ACTUAL="$1 = 0 ($d)"
}
run_case S5/engine-vs-ledger S5/converged-60s -- conv_part engineLedgerMismatch
run_case S5/compensation S5/converged-60s -- conv_part compensationMismatch
run_case S5/pending S5/converged-60s -- conv_part pendingTotal
run_case S5/duplicate-applies S5/converged-60s -- conv_part duplicateApplies
run_case S5/per-key S5/converged-60s -- conv_part keyMismatch

c_ids() {
  local k n missing=""
  for k in command workflow execution request observation event; do
    n="$(awk -F'\t' -v k="$k" '$1 == k' "$E/ids.tsv" | wc -l | tr -d ' ')"
    [ "$n" -ge 1 ] || missing="$missing $k"
  done
  [ -z "$missing" ] || no "no identifier recorded for:$missing" || return 1
  # The kinds stay apart: no value is recorded under two kinds.
  local dup; dup="$(awk -F'\t' '{print $2}' "$E/ids.tsv" | sort | uniq -d | head -3 | tr '\n' ' ')"
  local cross; cross="$(awk -F'\t' '{print $1"\t"$2}' "$E/ids.tsv" | sort -u | awk -F'\t' '{print $2}' | sort | uniq -d | head -3 | tr '\n' ' ')"
  [ -z "$cross" ] || no "the same id under two kinds: $cross" || return 1
  ACTUAL="$(cut -f1 "$E/ids.tsv" | sort | uniq -c | awk '{printf "%s %s, ", $1, $2}')kept apart"
}
run_case S3/ids S3/path-b -- c_ids

c_records() {
  local n; n="$(grep -c . "$E/steps.tsv" || true)"
  [ "$n" -ge 5 ] || no "only $n step records" || return 1
  awk -F'\t' 'NF < 6 || $1 == "" || $5 == "" { bad++ } END { exit bad > 0 }' "$E/steps.tsv" || no "a step record lacks its time or verdict" || return 1
  ACTUAL="$n step records with UTC time, case, request id, version and verdict/reason (steps.json)"
}
run_case S5/records S5/converged-60s -- c_records

# ---- teardown, then the E11 repeat (it needs Temporal 7233 and 48400, which the E12 stack held) -----------------
c_cleanup() {
  stop_e12_processes
  local left=""
  for r in heimdall worker api twin muninn muninn-obs hermod-sim bifrost-sim; do [ -z "$(jvm_pids "$r")" ] || left="$left $r"; done
  local was=$STACK_STARTED
  stop_e12_stack
  delete_keys
  [ -z "$left" ] || no "processes still running:$left" || return 1
  if [ "$was" = 1 ]; then
    [ -z "$(dc ps -aq 2>/dev/null | head -1)" ] || [ -z "$(dc ps -aq e12-hivemq e12-postgres e12-temporal 2>/dev/null)" ] || no "E12 containers still present" || return 1
  fi
  local keys; keys="$(find "$E" \( -name '*.key' -o -name 'recovery.token' \) -type f 2>/dev/null | wc -l | tr -d ' ')"
  [ "$keys" = 0 ] || no "$keys private key or token files left" || return 1
  [ -z "$(grep -rlE 'PRIVATE KEY|"d" *: *"' "$E" --include='*.json' --include='*.jsonl' 2>/dev/null || true)" ] \
    || { no "private key material found in the work directory"; return 1; }
  ACTUAL="every process and container the run started is gone; 0 private key and token files left under ${WORK_DIR}/e12"
}
run_case S5/cleanup S1/tools -- c_cleanup

# ---- Step 3, run last: Forseti's synthetic production records through its own live loop -------------------------------
# Forseti's documented candidate path (docs/LIVE-LOOP.md, "Candidate"): build-live-jars.sh --write-lock builds the locked
# Bifrost and Muninn checkouts and rewrites the commit and jar SHA-256 of live/stack-lock.candidate.json; the signed
# definitions are prepared and verified offline by Muninn; then run-full-loop-gate.sh --mode candidate drives the loop.
# It runs after the E12 stack is gone because the loop starts its own broker, Kafka and simulator (OPC UA :48400, fixed),
# and because the build rewrites jars in the Bifrost and Muninn checkouts. The committed lock file is restored afterwards;
# both versions are kept as evidence.
FORSETI_MQTT_PORT_E12="${E12_FORSETI_MQTT_PORT:-1889}"
FORSETI_KAFKA_PORT_E12="${E12_FORSETI_KAFKA_PORT:-19092}"
c_forseti_live() {  # the loop reads the rewritten lock; the committed one is put back whatever the outcome
  local r=0
  forseti_live_inner || r=$?
  git -C "$FORSETI" checkout -- live/stack-lock.candidate.json 2>/dev/null || true
  return "$r"
}
forseti_live_inner() {
  if skipped forseti; then blk "$SKIP_WHY"; return 3; fi
  local cand="$FORSETI/live/stack-lock.candidate.json" out="$E/product/forseti-live" fx="build/signed-fixtures/e12-$RUN_ID"
  local loop="build/full-loop-candidate/e12-$RUN_ID" fpy fjava p
  [ -f "$cand" ] || { blk "forseti has no live/stack-lock.candidate.json"; return 3; }
  fpy="${E12_FORSETI_PYTHON:-$PY}"
  "$fpy" -c 'import forseti_oracle' >/dev/null 2>&1 || { blk "Forseti's oracle is not installed for $fpy (set E12_FORSETI_PYTHON; pip install -e 'forseti/oracle[dev]')"; return 3; }
  fjava="${E12_FORSETI_JAVA:-$(command -v java)}"
  for p in "$FORSETI_MQTT_PORT_E12" "$FORSETI_KAFKA_PORT_E12" 48400; do
    port_busy "$p" && { blk "port $p is busy (Forseti's live loop: MQTT E12_FORSETI_MQTT_PORT, Kafka E12_FORSETI_KAFKA_PORT, OPC UA 48400 fixed)"; return 3; }
  done
  mkdir -p "$out"
  local committed; committed="$(sha_of "$cand")"; cp "$cand" "$out/stack-lock.candidate.committed.json"
  local fenv=(env "PATH=$(dirname "$fjava"):$PATH" "FORSETI_MQTT_PORT=$FORSETI_MQTT_PORT_E12" "FORSETI_KAFKA_PORT=$FORSETI_KAFKA_PORT_E12")
  if [ ! -f "$FORSETI/cli/target/forseti.jar" ]; then
    (cd "$FORSETI" && "${fenv[@]}" mvn -B -ntp -q install -DskipTests) >"$E/logs/build-forseti.log" 2>&1 || { blk "forseti build failed (logs/build-forseti.log)"; return 3; }
  fi
  set +e
  (cd "$FORSETI" && "${fenv[@]}" bash scripts/build-live-jars.sh --lock live/stack-lock.candidate.json --write-lock ../bifrost ../muninn build/live-jars-candidate) \
    >"$E/logs/forseti-candidate-lock.log" 2>&1
  local rc=$?
  set -e
  cp "$cand" "$out/stack-lock.candidate.run.json"
  local rewritten; rewritten="$(sha_of "$cand")"
  sub_run "$CASE" "forseti scripts/build-live-jars.sh --lock live/stack-lock.candidate.json --write-lock" "$rc" "${WORK_DIR}/e12/product/forseti-live"
  event_record "$CASE" forseti "candidate lock SHA-256 committed -> rewritten" "$committed" "$rewritten" -
  [ "$rc" = 0 ] || { blk "build-live-jars.sh --write-lock exited $rc: $(tail -1 "$E/logs/forseti-candidate-lock.log" | tr -d '\r' | cut -c1-200)"; return 3; }
  local bad
  bad="$("$PY" - "$(jp "$out/stack-lock.candidate.run.json")" "$(lock_get repos.bifrost.commit)" "$(lock_get repos.muninn.commit)" <<'PY'
import json, sys
j = json.load(open(sys.argv[1], encoding="utf-8"))["jars"]
want = {"bifrost-sim": sys.argv[2], "bifrost-gates": sys.argv[2], "muninn": sys.argv[3]}
print(" ".join("%s=%s" % (k, (j.get(k) or {}).get("commit")) for k, c in sorted(want.items()) if (j.get(k) or {}).get("commit") != c))
PY
)"
  [ -z "$bad" ] || no "the rewritten candidate lock does not name the locked commits: $bad" || return 1
  set +e
  (cd "$FORSETI" && "${fenv[@]}" bash scripts/prepare-signed-live-fixtures.sh --gates-jar build/live-jars-candidate/bifrost-gates.jar --out "$fx") \
    >"$E/logs/forseti-prepare-signed.log" 2>&1
  rc=$?
  set -e
  [ "$rc" = 0 ] || { blk "prepare-signed-live-fixtures.sh exited $rc: $(tail -1 "$E/logs/forseti-prepare-signed.log" | tr -d '\r' | cut -c1-200)"; return 3; }
  set +e
  (cd "$FORSETI" && "${fenv[@]}" bash scripts/check-signed-live-fixtures.sh --muninn-jar build/live-jars-candidate/muninn.jar \
      --definitions "$fx/definitions" --out "$fx/check") >"$E/logs/forseti-signed-offline.log" 2>&1
  rc=$?
  set -e
  sub_run "$CASE" "forseti scripts/check-signed-live-fixtures.sh" "$rc" "${WORK_DIR}/e12/product/forseti-live"
  [ -f "$FORSETI/$fx/check/summary.json" ] || no "the offline check wrote no summary.json (exit $rc)" || return 1
  cp "$FORSETI/$fx/check/summary.json" "$out/signed-offline.summary.json"
  local s; s="$("$PY" - "$(jp "$out/signed-offline.summary.json")" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
ok = d.get("failed") == 0 and (d.get("cases") or 0) > 0 and d.get("passed") == d.get("cases")
print(("ok " if ok else "bad ") + "cases %s passed %s failed %s" % (d.get("cases"), d.get("passed"), d.get("failed")))
PY
)"
  [ "$rc" = 0 ] && [ "${s%% *}" = ok ] || no "Muninn's offline check of the signed definitions: exit $rc, ${s#* }" || return 1
  set +e
  (cd "$FORSETI" && "${fenv[@]}" bash scripts/run-full-loop-gate.sh --mode candidate --definitions "$fx/definitions" --placement dedicated \
      --scenario fixtures/live-scenarios/baseline.json --out "$loop" --python "$(jp "$(command -v "$fpy")")") >"$E/logs/forseti-full-loop.log" 2>&1
  rc=$?
  set -e
  sub_run "$CASE" "forseti scripts/run-full-loop-gate.sh --mode candidate" "$rc" "${WORK_DIR}/e12/product/forseti-live"
  local f; for f in run.json recording.compare-report.json; do [ -f "$FORSETI/$loop/$f" ] && cp "$FORSETI/$loop/$f" "$out/" || true; done
  [ -f "$out/run.json" ] || no "the full loop wrote no run.json (exit $rc)" || return 1
  local fid left=0; fid="$(json_get "$out/run.json" runId 2>/dev/null || true)"
  [ -z "$fid" ] || left="$(docker ps -a --filter "label=com.docker.compose.project=forseti-live-$fid" --format '{{.Names}}' 2>/dev/null | grep -c . || true)"
  case_inputs "$out/stack-lock.candidate.run.json" "$out/run.json"
  local outcome mode step failure
  outcome="$(json_get "$out/run.json" outcome)"; mode="$(json_get "$out/run.json" mode)"
  step="$(json_get "$out/run.json" failedStep 2>/dev/null || true)"; failure="$(json_get "$out/run.json" failure 2>/dev/null || true)"
  if [ "$outcome" != passed ] && [ "$step" = compose-up ] && e12_has 'address pools' "$FORSETI/$loop/logs/compose-up.log"; then
    blk "Forseti's live loop starts its own Compose project (forseti-live-<run>, a new network) and this Docker host has no free address pool ('all predefined address pools have been fully subnetted'); the candidate lock was moved and the signed definitions checked (${s#* })"
    return 3
  fi
  [ "$outcome" = passed ] && [ "$mode" = candidate ] && [ "$rc" = 0 ] \
    || no "run-full-loop-gate.sh --mode candidate: exit $rc, outcome $outcome, mode $mode${step:+, step $step}${failure:+: $failure}" || return 1
  [ "$left" = 0 ] || no "the live loop left $left containers" || return 1
  [ -z "$(grep -rlE 'PRIVATE KEY' "$FORSETI/$fx" 2>/dev/null || true)" ] || no "private key material left under forseti/$fx" || return 1
  local cmp=""; [ -f "$out/recording.compare-report.json" ] && cmp="; $("$PY" -c 'import json,sys; d=json.load(open(sys.argv[1],encoding="utf-8")); print("compare %s, %s cuts, %s rows, %s differences" % (d.get("outcome"), d.get("cutsCompared"), d.get("rowsCompared"), d.get("differences")))' "$(jp "$out/recording.compare-report.json")")"
  ACTUAL="candidate lock moved to the locked Bifrost and Muninn commits (sha256 ${committed:0:12} -> ${rewritten:0:12}); signed definitions ${s#* }; run-full-loop-gate.sh --mode candidate outcome passed$cmp"
}
run_case S3/forseti-live S1/build -- c_forseti_live


c_e11() {
  if skipped e11; then blk "$SKIP_WHY"; return 3; fi
  local rid="$RUN_ID-e11"
  set +e
  RUN_ID="$rid" WORK_DIR="$WORK_DIR" E11_COMPOSE_PROJECT="${E12_COMPOSE_PROJECT:-yggdrasil-e11}" bash scripts/run-e11.sh >"$E/logs/e11-run.log" 2>&1
  local rc=$?
  set -e
  sub_run "$CASE" "scripts/run-e11.sh" "$rc" "reports/$rid"
  local s="$ROOT/reports/$rid/summary.json"
  [ -f "$s" ] || no "run-e11.sh wrote no summary (exit $rc)" || return 1
  case_inputs "$s"
  local res cnt; res="$(json_get "$s" result)"; cnt="$(json_get "$s" counts)"
  [ "$rc" = 3 ] && { blk "run-e11.sh is BLOCKED: $(json_get "$s" stopReason)"; return 3; }
  [ "$rc" = 0 ] && [ "$res" = PASS ] || no "run-e11.sh exit $rc, result $res $cnt" || return 1
  ACTUAL="scripts/run-e11.sh at the same lock: PASS $cnt (B2-01..03 incl. revocation at each re-verification point), reports/$rid"
}
run_case S4/e11-repeat S1/lock -- c_e11

# ---- Step 4, run last: E07 repeated with hermod's own gate in its signed profile --------------------------------------
# hermod's scripts/run-outbound-emit-gate.sh at the locked commit, run from the locked hermod checkout as hermod's
# .github/workflows/outbound-emit-gate.yml runs it (its stack: Postgres, Temporal, Conductor from hermod's
# docker-compose.yml; init-db.sh; the twin compiled; run-add-block-gate.sh), with HERMOD_EMIT_GATE_PROFILE=signed and
# the locked Bifrost checkout. It runs after the E12 stack and the E11 repeat are down because it binds fixed ports
# (API 18090, twin 8081, Postgres 15432, Temporal 7233, Conductor 18088, proxy 18089, emit broker 1883, command broker
# 1884, Hermod's sim 48400). The gate's compose commands run under one Compose project (E12_HERMOD_COMPOSE_PROJECT,
# default: the E12 project), so its broker joins the stack's network and no other network is made; a project that
# already holds hermod's services is BLOCKED, never reused. Its verdict comes from its own summary.json and
# versions.json (scripts/lib/e12_e07full.py); a skip, a busy port or a missing image is BLOCKED.
E07FULL_PORTS="1883 1884 7233 8081 15432 18088 18089 18090 48400"
HERMOD_PROJECT="${E12_HERMOD_COMPOSE_PROJECT:-$COMPOSE_PROJECT}"
HSTACK_STARTED=0; HSTACK_NET_MADE=0
hdc() { (cd "$HERMOD" && COMPOSE_PROJECT_NAME="$HERMOD_PROJECT" docker compose "$@"); }
stop_hermod_stack() {  # only what c_e07_full started; the network only when this run made it
  [ "$HSTACK_STARTED" = 1 ] || return 0
  hdc logs --timestamps postgres temporal conductor >"$E/logs/e07-full-stack.log" 2>&1 || true
  (cd "$HERMOD" && COMPOSE_PROJECT_NAME="$HERMOD_PROJECT" docker compose -f "$(jp "$HERMOD/scripts/compose/broker.yml")" --profile signed rm -fsv) >/dev/null 2>&1 || true
  hdc rm -fsv postgres temporal conductor >/dev/null 2>&1 || true
  if [ "$HSTACK_NET_MADE" = 1 ] && [ -z "$(docker network inspect "${HERMOD_PROJECT}_default" --format '{{range .Containers}}x{{end}}' 2>/dev/null)" ]; then
    docker network rm "${HERMOD_PROJECT}_default" >/dev/null 2>&1 || true
  fi
  HSTACK_STARTED=0
}
hermod_image_tags() {  # the tags hermod's compose files name, each with the lock image it must be (scenarios/e12-rc.json)
  "$PY" - "$(jp "$ROOT/scenarios/e12-rc.json")" <<'PY' | tr -d '\r'
import json, sys
for a in json.load(open(sys.argv[1], encoding="utf-8"))["imageAliases"]:
    if "hermod" in a["usedBy"]:
        print(a["tag"] + "\t" + a["lockImage"])
PY
}
c_e07_full() {
  local r=0
  e07_full_inner || r=$?
  stop_hermod_stack
  local left; left="$(docker ps -aq --filter "label=com.docker.compose.project=$HERMOD_PROJECT" 2>/dev/null \
    | xargs -r docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' 2>/dev/null \
    | grep -xE 'postgres|temporal|conductor|hivemq-ce|hivemq-cmd' | tr '\n' ' ' || true)"
  if [ "$r" = 0 ] && [ -n "$left" ]; then no "containers of hermod's stack left after the case: $left"; return 1; fi
  return "$r"
}
e07_full_inner() {
  if skipped e07full; then blk "$SKIP_WHY"; return 3; fi
  local gate="$HERMOD/scripts/run-outbound-emit-gate.sh" rid="$RUN_ID-e07-full" out="$E/product/hermod-e07-full"
  local lh lb lt p tag img ref i rc cuts line verdict
  lh="$(lock_get repos.hermod.commit)"; lb="$(lock_get repos.bifrost.commit)"; lt="$(lock_get repos.resequence-twin-lab.commit)"
  [ -f "$gate" ] || { blk "hermod has no scripts/run-outbound-emit-gate.sh"; return 3; }
  grep -q '^  signed)' "$gate" || { blk "hermod's gate at $lh has no signed profile (HERMOD_EMIT_GATE_PROFILE=signed)"; return 3; }
  [ "$(git -C "$HERMOD" rev-parse HEAD)" = "$lh" ] || { blk "hermod is not at its locked commit $lh"; return 3; }
  [ "$(git -C "$BIFROST" rev-parse HEAD)" = "$lb" ] || { blk "bifrost is not at its locked commit $lb"; return 3; }
  [ "$(git -C "$TWIN" rev-parse HEAD)" = "$lt" ] || { blk "resequence-twin-lab is not at its locked commit $lt"; return 3; }
  for p in $E07FULL_PORTS; do port_busy "$p" && { blk "host port $p is busy (hermod's gate binds it)"; return 3; }; done
  # Lock-only: hermod's compose files name tags; each must already be the locked digest (e12.yml tags them).
  while IFS=$'\t' read -r tag img; do
    [ -n "$tag" ] || continue
    ref="$(lock_get "images.$img")"
    docker image inspect "$tag" --format '{{range .RepoDigests}}{{println .}}{{end}}' 2>/dev/null | tr -d '\r' | grep -qxF "$ref" \
      || { blk "$tag is not present as the locked $ref (hermod's compose names the tag; tag the locked digest first)"; return 3; }
    EXTRA_IMAGES="${EXTRA_IMAGES:+$EXTRA_IMAGES;}$tag (hermod compose, S4/e07-full)=$ref"
  done < <(hermod_image_tags)
  [ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$HERMOD_PROJECT" --filter "label=com.docker.compose.service=postgres" 2>/dev/null)$(docker ps -aq --filter "label=com.docker.compose.project=$HERMOD_PROJECT" --filter "label=com.docker.compose.service=conductor" 2>/dev/null)" ] \
    || { blk "Compose project $HERMOD_PROJECT already holds hermod services; set E12_HERMOD_COMPOSE_PROJECT to a project of this run"; return 3; }
  cuts="$("$PY" "$(jp "$LIB/e12_e07full.py")" cuts "$(jp "$gate")" | tr -d '\r')" || no "hermod's gate at $lh stops and starts no emit broker, so it cannot repeat E07 after a broker cut" || return 1
  docker network inspect "${HERMOD_PROJECT}_default" >/dev/null 2>&1 || HSTACK_NET_MADE=1
  HSTACK_STARTED=1
  hdc up -d postgres temporal conductor >"$E/logs/e07-full-stack-up.log" 2>&1 \
    || { blk "hermod's stack did not start (project $HERMOD_PROJECT): $(grep -m1 -iE 'error|pool' "$E/logs/e07-full-stack-up.log" | tr -d '\r' | cut -c1-200)"; return 3; }
  for i in $(seq 1 60); do hdc exec -T temporal temporal operator cluster health --address temporal:7233 >/dev/null 2>&1 && break; sleep 5; done
  hdc exec -T temporal temporal operator cluster health --address temporal:7233 >/dev/null 2>&1 || { blk "Temporal in hermod's stack is not healthy"; return 3; }
  for i in $(seq 1 60); do curl -sf http://localhost:18088/health 2>/dev/null | grep -q '"healthy":true' && break; sleep 5; done
  curl -sf http://localhost:18088/health 2>/dev/null | grep -q '"healthy":true' || { blk "Conductor in hermod's stack is not healthy on :18088"; return 3; }
  (cd "$HERMOD" && COMPOSE_PROJECT_NAME="$HERMOD_PROJECT" bash scripts/init-db.sh) >"$E/logs/e07-full-init-db.log" 2>&1 || { blk "hermod's init-db.sh failed"; return 3; }
  (cd "$TWIN" && mvn -B -ntp -q -f control/pom.xml -DskipTests compile) >"$E/logs/e07-full-twin.log" 2>&1 || { blk "the twin did not compile"; return 3; }
  (cd "$HERMOD" && env "${SCRUB[@]}" COMPOSE_PROJECT_NAME="$HERMOD_PROJECT" bash scripts/run-add-block-gate.sh) >"$E/logs/e07-full-add-block.log" 2>&1 \
    || { blk "hermod's run-add-block-gate.sh failed (the worker binds demo-with-greet): $(tail -1 "$E/logs/e07-full-add-block.log" | tr -d '\r' | cut -c1-200)"; return 3; }
  # The gate is run with no HERMOD_* setting from this shell: it sets its own for the signed profile.
  local unset_h=(); for p in $(compgen -e | grep '^HERMOD_' || true); do unset_h+=(-u "$p"); done
  rm -rf "$HERMOD/build/outbound-emit-gate/reports/$rid"
  profile_env gate:hermod-e07-full HERMOD_EMIT_GATE_PROFILE=signed "BIFROST_DIR=$BIFROST" "BIFROST_SHA=$lb" "TWIN_DIR=$TWIN" "GATE_RUN_ID=$rid" "COMPOSE_PROJECT_NAME=$HERMOD_PROJECT"
  set +e
  (cd "$HERMOD" && env "${SCRUB[@]}" "${unset_h[@]}" -u HERMOD_EMIT_GATE_CONTROL COMPOSE_PROJECT_NAME="$HERMOD_PROJECT" \
      HERMOD_EMIT_GATE_PROFILE=signed BIFROST_DIR="$BIFROST" BIFROST_SHA="$lb" TWIN_DIR="$TWIN" PYTHON="$PY" GATE_RUN_ID="$rid" \
      bash scripts/run-outbound-emit-gate.sh) >"$E/logs/gate-e07-full.log" 2>&1
  rc=$?
  set -e
  local rep="$HERMOD/build/outbound-emit-gate/reports/$rid"
  mkdir -p "$out"
  cp -R "$rep/." "$out/" 2>/dev/null || true
  local f; for f in api.log worker.log twin.log bridge.log conductor-proxy.jsonl; do cp "$HERMOD/build/outbound-emit-gate/$f" "$out/" 2>/dev/null || true; done
  sub_run "$CASE" "hermod scripts/run-outbound-emit-gate.sh (HERMOD_EMIT_GATE_PROFILE=signed)" "$rc" "${WORK_DIR}/src/hermod/build/outbound-emit-gate/reports/$rid"
  case_inputs "$gate" "$rep/summary.json" "$rep/versions.json"
  line="$("$PY" "$(jp "$LIB/e12_e07full.py")" judge "$rc" "$(jp "$rep/summary.json")" "$(jp "$rep/versions.json")" "$(jp "$gate")" "$lh" "$lb" "$lt" | tr -d '\r' || true)"
  verdict="${line%%$'\t'*}"; line="${line#*$'\t'}"
  case "$verdict" in
    PASS) ACTUAL="hermod gate run $rid, summary ${WORK_DIR}/src/hermod/build/outbound-emit-gate/reports/$rid/summary.json (copied to ${WORK_DIR}/e12/product/hermod-e07-full): $line" ;;
    BLOCKED) blk "hermod gate run $rid (exit $rc): $line"; return 3 ;;
    *) no "hermod gate run $rid (exit $rc): ${line:-no verdict}" || return 1 ;;
  esac
}
run_case S4/e07-full S1/lock -- c_e07_full

e12_write_report ""
"$PY" -c 'import json,sys; d=json.load(open(sys.argv[1])); r=d["result"]; sys.exit(0 if r=="PASS" else (1 if r=="FAIL" else 3))' "$(jp "$REPORT_DIR/summary.json")"
exit
}
