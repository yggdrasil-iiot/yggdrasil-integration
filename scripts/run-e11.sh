#!/usr/bin/env bash
# E11: signed test material across Bifrost, Muninn, Hermod and the twin (plan section 10; B2-01..03 of
# section 4; re-verification points from the table in section 6).
#
# Every product runs from the commit stack-lock.json names, as a black box: Bifrost's own
# scripts/make-b2-fixtures.sh and gates CLI make and check the signed material, Muninn's jar (feed,
# observe, host), Hermod's authoring API over HTTP, the twin's control application over HTTP. Nothing is
# imported from a product and no product calls into this repository.
#
# Material. Bifrost's generator makes one trust anchor, one policy and the publisher b2-publisher (its
# private key is kept for this run only). Bifrost's CLI then adds two publications to a copy of that
# registry, both signed by b2-publisher: Muninn's UDT Line1-Mixer@1.0.0 (Muninn's own fixture) and the
# setpoint file line1@1.0.0 that Hermod and the twin read (Hermod's model/recipe-setpoints.yaml). Every
# consumer reads this one registry. Each publication gets three variants, each one change to one file:
# tamper-body, tamper-manifest, tamper-attestation.
#
# Cases (scenarios/e11-signed-material.json lists them with their expectations):
#   B2-01  same trust policy for all; Bifrost verifies all three publications; Muninn verifies the signature of
#          the setpoint file the other two read and refuses it as not a UDT definition (exit 1, the refusal
#          names the publisher), and starts on the UDT (publisher match, NBIRTH byte-identical); Hermod
#          boots on the setpoint file and a reconcile request is Ok and starts a run; the twin reports
#          VERIFIED and SIGNED and makes proposals for its drifted nodes.
#   B2-02  per variant: Bifrost refuses it; Muninn refuses it with 0 messages; Hermod (restarted on it) refuses
#          the next reconcile with 0 runs and 0 workflow starts; the twin (restarted on it) reports the hash
#          mismatch or the refused attestation and makes 0 proposals. The observer window closes with a
#          positive start that publishes, so its 0 counts were taken by a live observer.
#   B2-03  the publish grants are removed from the policy all consumers read, and each consumer is checked
#          at its own re-verification point: Muninn at the rebirth of a live session and at its next start,
#          Hermod at the next reconcile request (no restart), the twin at restart (it still reports SIGNED
#          before). The published files hash the same before and after. The grant is restored: each consumer
#          accepts the valid publication again at the same points and still refuses a tampered one.
#
# Ports (each overridable; a busy port is BLOCKED): broker E11_BROKER_PORT=1886, Postgres E11_PG_PORT=15442,
# Hermod API E11_HERMOD_PORT=18190, twin E11_TWIN_PORT=18181, Bifrost's OPC UA sim
# E11_BIFROST_SIM_PORT=48401. Fixed by the products: Temporal 7233 (Hermod connects to localhost:7233) and
# Hermod's OPC UA sim 48400 (the endpoint in the setpoint file the twin reads).
#
# Run from anywhere (Docker, Java 21, Maven, Python 3, git, curl):
#   bash scripts/run-e11.sh
#   # expect: [E11] PASS run-e11.sh ... exit 0; reports/<run-id>/ holds summary.json, junit.xml,
#   # versions.json, policy-check.json and event-diff.json
# Exit 0 PASS, 1 FAIL, 3 BLOCKED.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
LIB="$ROOT/scripts/lib"
SCENARIO="$ROOT/scenarios/e11-signed-material.json"
LOCK="$ROOT/${STACK_LOCK:-stack-lock.json}"
WORK_DIR="${WORK_DIR:-work}"
SRC="$ROOT/$WORK_DIR/src"
E="$ROOT/$WORK_DIR/e11"
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
REPORT_DIR="$ROOT/reports/$RUN_ID"
TAG="e11-$RUN_ID"

E11_BROKER_PORT="${E11_BROKER_PORT:-1886}"
E11_PG_PORT="${E11_PG_PORT:-15442}"
E11_HERMOD_PORT="${E11_HERMOD_PORT:-18190}"
E11_TWIN_PORT="${E11_TWIN_PORT:-18181}"
E11_BIFROST_SIM_PORT="${E11_BIFROST_SIM_PORT:-48401}"
TEMPORAL_PORT=7233
HERMOD_SIM_PORT=48400
# The twin judges freshness by the server timestamp; Hermod's sim sets its values once at start, so the
# default 5000 ms would turn every reading STALE before the first restart. E11 tests trust, not freshness
# (T1 covers that), so the twin runs with a longer maximum age.
E11_TWIN_MAX_AGE_MS="${E11_TWIN_MAX_AGE_MS:-3600000}"
COMPOSE_PROJECT="${E11_COMPOSE_PROJECT:-yggdrasil-e11}"
COMPOSE_FILE="$ROOT/scripts/compose/e11-stack.yaml"

VER="1.0.0"
PUBLISHER="b2-publisher"      # the publisher Bifrost's generator registers and grants
B2_REF="mix-recipe"
UDT_REF="Line1-Mixer"
SP_REF="line1"
NS_URI="urn:bifrost:opcua:sim"
INSTANCE="Line1/Mixer1"
EDGE="recipe-edge"
GROUP="E11:Line1-$$"          # this run's Sparkplug group: the 0-message counts see only this run
MQTT_URL="tcp://localhost:$E11_BROKER_PORT"
CLOSED_MQTT_URL="tcp://127.0.0.1:9"
MUNINN_ENDPOINT="opc.tcp://localhost:$E11_BIFROST_SIM_PORT"
HAPI="http://127.0.0.1:$E11_HERMOD_PORT"
TAPI="http://127.0.0.1:$E11_TWIN_PORT"
VARIANTS=(tamper-body tamper-manifest tamper-attestation)

PY=""
for c in python3 python; do "$c" -c "import sys; assert sys.version_info >= (3, 8)" >/dev/null 2>&1 && { PY="$c"; break; }; done
. "$LIB/gate.sh"

rm -rf "$E"
mkdir -p "$E/logs" "$E/out"
: >"$E/cases.tsv"; : >"$E/policy.tsv"; : >"$E/events.tsv"
[ -n "$PY" ] || { echo "[E11] BLOCKED PRE-TOOLS: python 3.8+ not found"; exit 3; }
load_scenario

dc() { docker compose -p "$COMPOSE_PROJECT" -f "$(jp "$COMPOSE_FILE")" "$@"; }

on_fail_dump() {
  local f
  for f in "$E"/logs/*.log; do
    [ -s "$f" ] || continue
    echo "--- tail $(basename "$f") ---"; tail -25 "$f" | tr -d '\r'
  done
}

STACK_STARTED=0
cleanup() {
  local rc=$?
  jvm_stop_all session observe feed hermod twin hermod-sim bifrost-sim >/dev/null 2>&1 || true
  if [ "$STACK_STARTED" = 1 ] && [ "${E11_KEEP_STACK:-0}" != 1 ]; then
    dc rm -fsv e11-hivemq e11-postgres e11-temporal >/dev/null 2>&1 || true
  fi
  # Private keys live for this run only.
  rm -rf "$E/keys" "$E/b2/.keys" "$E/b2/.src" "$E/b2/.scratch" 2>/dev/null || true
  if [ "$REPORT_WRITTEN" = 0 ]; then
    [ -n "$CASE" ] && record FAIL "run exited with status $rc inside the case" ""
    write_report "run exited with status $rc"
  fi
}
trap cleanup EXIT

write_versions() {
  local imgs="" s
  for s in e11-hivemq e11-postgres e11-temporal; do
    imgs="$imgs$s=$(dc ps -q "$s" 2>/dev/null | head -1 | xargs -r docker inspect --format '{{.Config.Image}}|{{.Image}}' 2>/dev/null || true);"
  done
  "$PY" - "$(jp "$E/versions.json")" "$(jp "$LOCK")" "$(jp "$SRC")" "$RUN_ID" "$imgs" \
    "$(java -version 2>&1 | head -1 | tr -d '\r')" "$(git rev-parse HEAD 2>/dev/null || echo unknown)" \
    "$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')" "${JAR_SUMS:-}" <<'PY'
import json, os, subprocess, sys
out, lock_path, src, run, imgs, java, ic, idirty, jars = sys.argv[1:]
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
images = {}
for item in imgs.split(";"):
    if "=" not in item:
        continue
    svc, val = item.split("=", 1)
    ref, _, iid = val.partition("|")
    images[svc] = {"reference": ref or None, "imageId": iid or None}
json.dump({"runId": run, "integration": {"commit": ic, "dirtyFiles": int(idirty or 0)},
           "lockImages": lock.get("images", {}), "repos": repos, "containers": images,
           "jarSha256": dict(j.split("=", 1) for j in jars.split(";") if "=" in j),
           "java": java}, open(out, "w", encoding="utf-8", newline="\n"), indent=2)
PY
}

# =======================================================================================================
case_start PRE-TOOLS
for t in docker java jps mvn git curl sha256sum; do
  command -v "$t" >/dev/null 2>&1 || blocked "$t not found on PATH"
done
docker info >/dev/null 2>&1 || blocked "docker daemon not reachable"
docker compose version >/dev/null 2>&1 || blocked "docker compose not available"
pass "all tools found; $(java -version 2>&1 | head -1 | tr -d '\r')"

case_start PRE-LOCK
STACK_LOCK="$(jp "$LOCK")" WORK_DIR="$WORK_DIR" bash scripts/checkout-locked.sh bifrost muninn hermod resequence-twin-lab >"$E/logs/checkout.log" 2>&1 \
  || { cat "$E/logs/checkout.log"; blocked "checkout-locked.sh failed: $(tail -1 "$E/logs/checkout.log")"; }
lock_get() { "$PY" -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8"))
for k in sys.argv[2].split("."): d=d[k]
print(d)' "$(jp "$LOCK")" "$1" | tr -d '\r'; }
for r in bifrost muninn hermod resequence-twin-lab; do
  want="$(lock_get "repos.$r.commit")"
  [ "$(git -C "$SRC/$r" rev-parse HEAD)" = "$want" ] || blocked "$r is not at its locked commit $want"
done
export E11_IMAGE_HIVEMQ E11_IMAGE_POSTGRES E11_IMAGE_TEMPORAL E11_BROKER_PORT E11_PG_PORT
E11_IMAGE_HIVEMQ="$(lock_get images.hivemq-ce)"
E11_IMAGE_POSTGRES="$(lock_get images.postgres)"
E11_IMAGE_TEMPORAL="$(lock_get images.temporal-auto-setup)"
case_inputs "$LOCK"
pass "4 repositories at their locked commits; images pinned by digest"
BIFROST="$SRC/bifrost"; MUNINN="$SRC/muninn"; HERMOD="$SRC/hermod"; TWIN="$SRC/resequence-twin-lab"

case_start PRE-PORTS
for p in "$E11_BROKER_PORT" "$E11_PG_PORT" "$TEMPORAL_PORT" "$E11_HERMOD_PORT" "$E11_TWIN_PORT" \
         "$HERMOD_SIM_PORT" "$E11_BIFROST_SIM_PORT"; do
  port_busy "$p" && blocked "host port $p is already in use"
done
pass "ports $E11_BROKER_PORT $E11_PG_PORT $TEMPORAL_PORT $E11_HERMOD_PORT $E11_TWIN_PORT $HERMOD_SIM_PORT $E11_BIFROST_SIM_PORT free"

case_start PRE-BUILD
GATES_JAR="$BIFROST/gates/target/bifrost-gates.jar"
SIM_JAR="$BIFROST/sim/target/bifrost-sim.jar"
MUNINN_JAR="$MUNINN/target/muninn.jar"
HERMOD_API_LIB="$HERMOD/authoring-api/build/install/authoring-api/lib"
HERMOD_OPCUA_LIB="$HERMOD/opcua/build/install/opcua/lib"
if [ ! -f "$GATES_JAR" ] || [ ! -f "$SIM_JAR" ]; then
  (cd "$BIFROST" && mvn -q -pl core,sim,gates -am install -DskipTests) >"$E/logs/build-bifrost.log" 2>&1 \
    || blocked "Bifrost build failed (logs/build-bifrost.log)"
fi
if [ ! -f "$MUNINN_JAR" ]; then
  (cd "$MUNINN" && mvn -q package -DskipTests) >"$E/logs/build-muninn.log" 2>&1 || blocked "Muninn build failed"
fi
if [ ! -d "$HERMOD_API_LIB" ] || [ ! -d "$HERMOD_OPCUA_LIB" ]; then
  (cd "$HERMOD" && ./gradlew -q --no-daemon :authoring-api:installDist :opcua:installDist) >"$E/logs/build-hermod.log" 2>&1 \
    || blocked "Hermod build failed"
fi
TWIN_JAR="$(ls "$TWIN"/control/target/resequence-twin-control-*.jar 2>/dev/null | grep -v '\.original$' | head -1 || true)"
if [ -z "$TWIN_JAR" ]; then
  (cd "$TWIN" && mvn -q -f control/pom.xml package -DskipTests) >"$E/logs/build-twin.log" 2>&1 || blocked "twin build failed"
  TWIN_JAR="$(ls "$TWIN"/control/target/resequence-twin-control-*.jar 2>/dev/null | grep -v '\.original$' | head -1 || true)"
fi
for f in "$GATES_JAR" "$SIM_JAR" "$MUNINN_JAR" "$HERMOD_API_LIB/authoring-api.jar" "$HERMOD_OPCUA_LIB/opcua.jar" "$TWIN_JAR"; do
  [ -n "$f" ] && [ -f "$f" ] || blocked "missing after build: ${f:-twin control jar}"
done
JAR_SUMS="bifrost-gates=$(sha_of "$GATES_JAR");bifrost-sim=$(sha_of "$SIM_JAR");muninn=$(sha_of "$MUNINN_JAR");hermod-authoring-api=$(sha_of "$HERMOD_API_LIB/authoring-api.jar");hermod-opcua=$(sha_of "$HERMOD_OPCUA_LIB/opcua.jar");twin-control=$(sha_of "$TWIN_JAR")"
CASE_INPUTS="$JAR_SUMS"
pass "jars built from the locked commits"
GATES_W="$(jp "$GATES_JAR")"; MUNINN_W="$(jp "$MUNINN_JAR")"; TWIN_W="$(jp "$TWIN_JAR")"
gates() { java -De11.role="$TAG-gates" -jar "$GATES_W" "$@"; }

# =======================================================================================================
case_start PRE-B2
B2="$E/b2"
B2_REL="../../e11/b2"   # relative to the Bifrost checkout: the generator resolves its output there
[ "$WORK_DIR" = work ] || B2_REL="$(jp "$B2")"
(cd "$BIFROST" && KEEP_KEYS=1 bash scripts/make-b2-fixtures.sh "$B2_REL") >"$E/logs/make-b2.log" 2>&1 \
  || { tail -20 "$E/logs/make-b2.log"; blocked "make-b2-fixtures.sh failed"; }
grep -q '^\[B2\] PASS make-b2-fixtures.sh' "$E/logs/make-b2.log" || blocked "make-b2-fixtures.sh printed no [B2] PASS"
mkdir -p "$E/keys"
mv "$B2/.keys/$PUBLISHER.key" "$E/keys/" || blocked "no private key for $PUBLISHER (KEEP_KEYS not honoured)"
rm -rf "$B2/.keys" "$B2/.src" "$B2/.scratch"
(cd "$B2" && sha256sum -c --quiet SHA256SUMS) || blocked "B2 files do not match their SHA256SUMS"
B2_COMMIT="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["bifrostCommit"])' "$(jp "$B2/b2-summary.json")" | tr -d '\r')"
B2_PUB="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["principals"]["publisher"])' "$(jp "$B2/b2-summary.json")" | tr -d '\r')"
[ "$B2_COMMIT" = "$(lock_get repos.bifrost.commit)" ] || blocked "b2-summary.json names Bifrost $B2_COMMIT, not the locked commit"
[ "$B2_PUB" = "$PUBLISHER" ] || blocked "b2-summary.json names publisher $B2_PUB, expected $PUBLISHER"
case_inputs "$B2/SHA256SUMS" "$B2/b2-summary.json"
pass "B2 material from Bifrost $B2_COMMIT, publisher $B2_PUB, $(wc -l <"$B2/SHA256SUMS" | tr -d ' ') files verified"

# =======================================================================================================
case_start PRE-MATERIAL
LIVE="$E/live/registry"
mkdir -p "$E/live" "$E/srcrepo"
cp -R "$B2/positive/registry" "$LIVE"
POLICY="$LIVE/identity/activation-policy.json"
"$PY" - "$(jp "$POLICY")" "$PUBLISHER" "$UDT_REF" "$SP_REF" <<'PY' || blocked "could not extend the B2 policy"
import json, sys
p, pub, udt, sp = sys.argv[1:]
d = json.load(open(p, encoding="utf-8"))
d["rules"] += [
  {"id": "e11-publish-udt", "principal": pub, "action": "publish", "target": "recipe-publication",
   "kind": "recipe-setpoints", "ref": udt},
  {"id": "e11-publish-setpoints", "principal": pub, "action": "publish", "target": "recipe-publication",
   "kind": "recipe-setpoints", "ref": sp}]
open(p, "w", encoding="utf-8", newline="\n").write(json.dumps(d, indent=1) + "\n")
PY
cp "$MUNINN/scripts/fixtures/Line1-Mixer-1.0.0.json" "$E/srcrepo/"
cp "$HERMOD/model/recipe-setpoints.yaml" "$E/srcrepo/"
git -C "$E/srcrepo" init -q
git -C "$E/srcrepo" config core.autocrlf false
git -C "$E/srcrepo" config user.email e11@local
git -C "$E/srcrepo" config user.name e11
git -C "$E/srcrepo" add Line1-Mixer-1.0.0.json recipe-setpoints.yaml
git -C "$E/srcrepo" commit -qm "E11 sources"
for pub in "Line1-Mixer-1.0.0.json $UDT_REF" "recipe-setpoints.yaml $SP_REF"; do
  set -- $pub
  gates provenance publish "$(jp "$LIVE")" "$(jp "$E/srcrepo")" "$1" "$2" "$VER" \
    --by "$PUBLISHER" --by-key "$(jp "$E/keys/$PUBLISHER.key")" >"$E/logs/publish-$2.log" 2>&1 \
    || { cat "$E/logs/publish-$2.log"; blocked "signed publish of $2@$VER by $PUBLISHER failed"; }
  for f in recipe-setpoints.yaml manifest.json manifest.dsse.json; do
    [ -f "$LIVE/recipe/$2/$VER/$f" ] || blocked "publish of $2 wrote no $f"
  done
  cmp -s "$LIVE/recipe/$2/$VER/recipe-setpoints.yaml" "$E/srcrepo/$1" || blocked "published $2 bytes differ from the source file"
done
diff -r "$B2/positive/registry/recipe/$B2_REF" "$LIVE/recipe/$B2_REF" >/dev/null || blocked "the B2 recipe changed in the copy"
cmp -s "$B2/positive/registry/identity/authorized-keys.jsonl" "$LIVE/identity/authorized-keys.jsonl" \
  || blocked "the trust anchor changed in the copy"
cp "$POLICY" "$E/policy-granted.json"
"$PY" - "$(jp "$POLICY")" "$(jp "$E/policy-revoked.json")" "$PUBLISHER" <<'PY' || blocked "could not derive the revoked policy"
import json, sys
src, out, pub = sys.argv[1:]
d = json.load(open(src, encoding="utf-8"))
before = len(d["rules"])
d["rules"] = [r for r in d["rules"] if not (r.get("principal") == pub and r.get("action") == "publish")]
assert len(d["rules"]) < before
open(out, "w", encoding="utf-8", newline="\n").write(json.dumps(d, indent=1) + "\n")
PY
UDT_DIR="$LIVE/recipe/$UDT_REF/$VER"; SP_DIR="$LIVE/recipe/$SP_REF/$VER"
SP_FILE="$SP_DIR/recipe-setpoints.yaml"
SP_SHA="$(sha_of "$SP_FILE")"
case_inputs "$UDT_DIR" "$SP_DIR" "$POLICY" "$LIVE/identity/authorized-keys.jsonl"
pass "$UDT_REF@$VER and $SP_REF@$VER signed by $PUBLISHER beside $B2_REF@$VER; setpoint file sha256 $SP_SHA"

# =======================================================================================================
case_start PRE-VARIANTS
vreg() { printf '%s' "$E/variants/$1-$2/registry"; }   # $1=udt|setpoints  $2=variant
for pubref in "udt $UDT_REF" "setpoints $SP_REF"; do
  set -- $pubref
  for v in "${VARIANTS[@]}"; do
    reg="$(vreg "$1" "$v")"
    mkdir -p "$(dirname "$reg")"
    cp -R "$LIVE" "$reg"
    case "$v" in
      tamper-body)        file="recipe-setpoints.yaml"; mode=body ;;
      tamper-manifest)    file="manifest.json";         mode=manifest ;;
      tamper-attestation) file="manifest.dsse.json";    mode=attestation ;;
    esac
    "$PY" "$(jp "$LIB/tamper.py")" "$(jp "$reg/recipe/$2/$VER/$file")" "$mode" || blocked "could not make $1 $v"
    changed="$({ diff -rq "$LIVE" "$reg" || true; } | wc -l | tr -d ' ')"
    [ "$changed" = 1 ] || blocked "$1 $v differs from the positive registry in $changed files, expected 1"
    cmp -s "$LIVE/recipe/$2/$VER/$file" "$reg/recipe/$2/$VER/$file" && blocked "$1 $v left $file unchanged"
  done
done
# The changed setpoint body must still be a setpoint file of the same shape (the consumers parse it).
grep -Eq '^  recipe\.rpmSetpoint: +\{ nodeId: "ns=2;s=Recipe/Rpm", +desired: [0-9]+, tolerance: [0-9.]+ \}' \
  "$(vreg setpoints tamper-body)/recipe/$SP_REF/$VER/recipe-setpoints.yaml" || blocked "tampered setpoint body lost its shape"
for v in "${VARIANTS[@]}"; do case_inputs "$(vreg udt "$v")" "$(vreg setpoints "$v")"; done
pass "6 variants, each one changed file; JSON files still parse, setpoint body keeps its shape"

# =======================================================================================================
case_start PRE-STACK
STACK_STARTED=1
dc up -d e11-hivemq e11-postgres e11-temporal >"$E/logs/compose-up.log" 2>&1 \
  || { cat "$E/logs/compose-up.log"; blocked "docker compose up failed (set E11_COMPOSE_PROJECT to reuse an existing network if address pools are exhausted)"; }
wait_port "$E11_BROKER_PORT" 90 || blocked "HiveMQ CE did not open :$E11_BROKER_PORT"
ok=0   # a published port accepts connections before the broker inside is ready
for i in $(seq 1 60); do dc logs e11-hivemq 2>/dev/null | gq "Started HiveMQ" && { ok=1; break; }; sleep 2; done
[ "$ok" = 1 ] || blocked "HiveMQ CE did not log 'Started HiveMQ'"
ok=0
for i in $(seq 1 60); do dc exec -T e11-postgres pg_isready -U hermod >/dev/null 2>&1 && { ok=1; break; }; sleep 2; done
[ "$ok" = 1 ] || blocked "Postgres not ready"
for s in "$HERMOD/registry/src/main/resources/registry-schema.sql" "$HERMOD/app/src/main/resources/schema.sql"; do
  dc exec -T e11-postgres psql -q -v ON_ERROR_STOP=1 -U hermod -d hermod <"$s" >>"$E/logs/schema.log" 2>&1 \
    || { cat "$E/logs/schema.log"; blocked "Hermod schema $(basename "$s") failed"; }
done
ok=0
for i in $(seq 1 90); do
  dc exec -T e11-temporal temporal operator cluster health --address e11-temporal:7233 >/dev/null 2>&1 && { ok=1; break; }
  sleep 2
done
[ "$ok" = 1 ] || blocked "Temporal not healthy on :7233"
temporal_count() {
  dc exec -T e11-temporal temporal workflow count --address e11-temporal:7233 2>/dev/null | tr -d '\r' | grep -oE '[0-9]+' | head -1
}
ok=0   # the default namespace appears a little after the cluster reports healthy
for i in $(seq 1 60); do [ -n "$(temporal_count)" ] && { ok=1; break; }; sleep 2; done
[ "$ok" = 1 ] || blocked "cannot count Temporal workflows"
pass "broker :$E11_BROKER_PORT, Postgres :$E11_PG_PORT with Hermod's schema, Temporal :7233 healthy"

case_start PRE-SIMS
(export SIM_BIND_PORT="$E11_BIFROST_SIM_PORT"; jvm_start bifrost-sim "$E/logs/bifrost-sim.log" -jar "$(jp "$SIM_JAR")")
jvm_start hermod-sim "$E/logs/hermod-sim.log" -cp "$(jp "$HERMOD_OPCUA_LIB")/*" yggdrasil.hermod.opcua.SimMainKt
wait_line "$E/logs/bifrost-sim.log" "OPC-UA sim listening" 60 || blocked "Bifrost's OPC UA sim did not start"
wait_line "$E/logs/hermod-sim.log" "OPC-UA sim listening" 60 || blocked "Hermod's OPC UA sim did not start"
wait_port "$HERMOD_SIM_PORT" 10 || blocked "nothing listens on :$HERMOD_SIM_PORT"
wait_port "$E11_BIFROST_SIM_PORT" 10 || blocked "nothing listens on :$E11_BIFROST_SIM_PORT"
pass "Bifrost sim on :$E11_BIFROST_SIM_PORT, Hermod sim on :$HERMOD_SIM_PORT"

# =======================================================================================================
# Consumer drivers.

# Bifrost's verifier: sets BV_RC and BV_REASON (OK, or the refusal code).
VN=0
bifrost_verify() {  # registry ref
  local log="$E/logs/verify-$((VN += 1)).log"
  set +e; gates provenance verify-attestation "$(jp "$1")" "$2" "$VER" >"$log" 2>&1; BV_RC=$?; set -e
  BV_REASON="$(tr -d '\r' <"$log" | grep -o -E '=> (OK|REFUSED [^ ]+)' | head -1 | sed -e 's/^=> REFUSED //' -e 's/^=> //' || true)"
}

# Muninn: one-shot feed in the foreground; sets code and MLOG.
MN=0
muninn_feed() {  # label registry ref mqtt-url [flags]
  MLOG="$E/logs/muninn-$((MN += 1))-${1//\//_}.log"
  local reg="$2" ref="$3" url="$4"; shift 4
  set +e
  java -De11.role="$TAG-feed" -jar "$MUNINN_W" feed "$(jp "$reg")" "$ref" "$VER" "$MUNINN_ENDPOINT" "$NS_URI" \
    "$INSTANCE" "$url" "$GROUP" "$EDGE" "$@" >"$MLOG" 2>&1
  code=$?
  set -e
}
mlog() { tr -d '\r' <"$MLOG"; }
OBS_LOG=""
obs_start() {  # label: one observer of this run's group until obs_stop
  jvm_stop observe
  OBS_LABEL="$1"; OBS_LOG="$E/logs/observe-$1.log"; : >"$OBS_LOG"
  jvm_start observe "$OBS_LOG" -jar "$MUNINN_W" observe "$MQTT_URL" "$GROUP" \
    "$(jp "$E/out/birth-$1.bin")" "$(jp "$E/out/ndata-$1.txt")" --expect-ndata 1000000 --timeout-ms 3600000
  wait_line "$OBS_LOG" '^\[OBSERVE\] subscribed' 30 || fail "observer $1 never subscribed"
}
obs_stop() { jvm_stop observe; }
MSG_RE='^\[OBSERVE\] (NBIRTH|DBIRTH|NDATA|DDATA|NDEATH|DDEATH)\b'
count_log() { tr -d '\r' <"$OBS_LOG" | grep -Ec "$1" || true; }
msg_count() { count_log "$MSG_RE"; }

muninn_refused() {  # label reason-ERE registry ref: refused before any message, observer window open
  local before after
  before="$(msg_count)"
  muninn_feed "$1" "$3" "$4" "$MQTT_URL"
  [ "$code" -eq 1 ] || { mlog | tail -20; fail "Muninn exit $code, expected 1"; }
  mlog | gq -E "^\[MUNINN\] refuse: .*($2)" \
    || fail "Muninn refusal is not /$2/: $(mlog | grep -m1 refuse || echo none)"
  mlog | gq '\[MUNINN\] birthed' && fail "a refused Muninn start reports a birth"
  sleep 2
  after="$(msg_count)"
  event_record "$CASE" muninn "mqtt messages in $GROUP" "$before" "$after" 0
  [ "$after" -eq "$before" ] || fail "$((after - before)) messages published during a refused Muninn start"
  M_REFUSAL="$(mlog | grep -m1 '\[MUNINN\] refuse' | sed 's/^\[MUNINN\] refuse: //')"
}
muninn_verify_only() {  # label registry ref: verdict before connecting; the broker URL is a closed port
  muninn_feed "$1" "$2" "$3" "$CLOSED_MQTT_URL"
  M_ATTESTED="$(mlog | grep -m1 -E "^\[MUNINN\] $3@$VER attested by " | sed -E 's/.* attested by ([^ ;,]+).*/\1/' || true)"
  M_REFUSAL="$(mlog | grep -m1 '\[MUNINN\] refuse' | sed 's/^\[MUNINN\] refuse: //' || true)"
}

# Hermod: the authoring API with one canonical; HERMOD_REQUIRE_ATTESTATION=1 names the signed mode.
HERMOD_CP="$(jp "$HERMOD_API_LIB")/*"
HN=0
hermod_start() {  # canonical-file label
  jvm_stop hermod
  HLOG="$E/logs/hermod-$((HN += 1))-${2//\//_}.log"
  mkdir -p "$E/hermod-plugins"
  ( export HERMOD_RECIPE_SETPOINTS="$(jp "$1")" HERMOD_REQUIRE_ATTESTATION=1 \
      HERMOD_DB_URL="jdbc:postgresql://localhost:$E11_PG_PORT/hermod" HERMOD_DB_USER=hermod HERMOD_DB_PASS=hermod \
      HERMOD_PLUGIN_DIR="$(jp "$E/hermod-plugins")" HERMOD_RECONCILER_DISABLED=1 HERMOD_SOAK_DISABLED=1 \
      SERVER_PORT="$E11_HERMOD_PORT"
    jvm_start hermod "$HLOG" -cp "$HERMOD_CP" yggdrasil.hermod.authoring.AuthoringApplicationKt )
  local i
  for i in $(seq 1 120); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$HAPI/api/workflows/ot-recipe-stage-activate/1.0.0" 2>/dev/null)" != 000 ] && return 0
    [ -n "$(jvm_pids hermod)" ] || { tail -30 "$HLOG"; return 1; }
    sleep 1
  done
  return 1
}
hlog() { tr -d '\r' <"$HLOG"; }
hermod_runs() { curl -fsS "$HAPI/api/runs" | "$PY" -c 'import json,sys; print(len(json.load(sys.stdin)))' | tr -d '\r'; }
hermod_reconcile() {  # label: sets HCODE and HBODY
  local id="e11-${1//\//-}-$$"
  HCODE="$(curl -s -o "$E/out/reconcile.json" -w '%{http_code}' -X POST "$HAPI/api/reconciliations" \
    -H 'Content-Type: application/json' \
    -d "{\"reconciliationId\":\"$id\",\"nodes\":[\"recipe.rpmSetpoint\"],\"source\":\"e11\",\"proposalRef\":\"$1\"}")"
  HBODY="$(tr -d '\r\n' <"$E/out/reconcile.json")"
  HRID="$id"
}
json_field() { printf '%s' "$1" | "$PY" -c 'import json,sys; v=json.load(sys.stdin).get(sys.argv[1]); print("" if v is None else v)' "$2" | tr -d '\r'; }
hermod_refused() {  # label error reason-ERE (empty: no reason expected)
  local rb tb ra ta err reason
  rb="$(hermod_runs)"; tb="$(temporal_count)"
  hermod_reconcile "$1"
  [ "$HCODE" = 409 ] || fail "Hermod answered $HCODE ($HBODY), expected 409"
  err="$(json_field "$HBODY" error)"; reason="$(json_field "$HBODY" reason)"
  [ "$err" = "$2" ] || fail "Hermod error '$err', expected '$2'"
  if [ -n "$3" ]; then printf '%s' "$reason" | gq -E "$3" || fail "Hermod reason '$reason' is not /$3/"; fi
  sleep 2
  ra="$(hermod_runs)"; ta="$(temporal_count)"
  event_record "$CASE" hermod "runs in GET /api/runs" "$rb" "$ra" 0
  event_record "$CASE" hermod "Temporal workflow executions" "$tb" "$ta" 0
  [ "$ra" -eq "$rb" ] || fail "$((ra - rb)) Hermod runs started by a refused reconcile"
  [ "$ta" -eq "$tb" ] || fail "$((ta - tb)) Temporal workflows started by a refused reconcile"
  hlog | gq "reconciliation canonical .* attested by" && fail "Hermod logged an attested canonical"
  H_REFUSAL="409 $err${reason:+: $reason}; 0 runs, 0 workflow starts"
}
hermod_ok() {  # label: one run started, attested by the publisher
  local rb tb ra ta
  rb="$(hermod_runs)"; tb="$(temporal_count)"
  hermod_reconcile "$1"
  [ "$HCODE" = 200 ] || fail "Hermod answered $HCODE ($HBODY), expected 200"
  [ "$(json_field "$HBODY" runId)" = "$HRID" ] || fail "Hermod runId is not $HRID: $HBODY"
  wait_line "$HLOG" "reconciliation canonical $SP_SHA attested by $PUBLISHER" 10 \
    || fail "Hermod did not log the canonical $SP_SHA as attested by $PUBLISHER"
  sleep 2
  ra="$(hermod_runs)"; ta="$(temporal_count)"
  event_record "$CASE" hermod "runs in GET /api/runs" "$rb" "$ra" 1
  event_record "$CASE" hermod "Temporal workflow executions" "$tb" "$ta" 1
  [ "$ra" -eq $((rb + 1)) ] || fail "Hermod runs went $rb -> $ra, expected one more"
  [ "$ta" -eq $((tb + 1)) ] || fail "Temporal workflows went $tb -> $ta, expected one more"
}

# The twin: the control application with recipe drift on one canonical; the drift bean verifies at start.
TN=0
twin_start() {  # canonical-file label
  jvm_stop twin
  TLOG="$E/logs/twin-$((TN += 1))-${2//\//_}.log"
  jvm_start twin "$TLOG" -jar "$TWIN_W" --server.port="$E11_TWIN_PORT" \
    --pbs.drift.recipe.enabled=true --pbs.drift.recipe.canonical-path="$(jp "$1")" \
    --pbs.drift.quality.max-age-ms="$E11_TWIN_MAX_AGE_MS"
  local i
  for i in $(seq 1 120); do
    if twin_read 2>/dev/null && [ "$T_FIND" -gt 0 ] 2>/dev/null; then return 0; fi
    [ -n "$(jvm_pids twin)" ] || { tail -30 "$TLOG"; return 1; }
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
twin_expect_parsed() {
  [ "$T_KEYS" = "recipe.rpmSetpoint,recipe.tempSetpoint" ] || fail "twin parsed nodes '$T_KEYS'"
  [ "$T_STATES" = "DRIFTED,DRIFTED" ] || fail "twin node states '$T_STATES', expected both DRIFTED (sim values 0)"
}
twin_refused() {  # provenance attestation reason-ERE
  twin_expect_parsed
  [ "$T_PROV" = "$1" ] || fail "twin provenance $T_PROV, expected $1"
  [ "$T_ATT" = "$2" ] || fail "twin attestation $T_ATT, expected $2"
  if [ -n "$3" ]; then printf '%s' "$T_REASON" | gq -E "$3" || fail "twin attestation reason '$T_REASON' is not /$3/"; fi
  [ "$T_FIND" -ge 1 ] || fail "twin reports no drift finding: the observation was not kept"
  event_record "$CASE" twin "setpoint proposals in GET /api/drift" 0 "$T_PROP" 0
  [ "$T_PROP" = 0 ] || fail "twin made $T_PROP proposals"
  [ "$T_ELIG" = 0 ] || fail "twin marked $T_ELIG nodes eligible for reconciliation"
  T_REFUSAL="provenance $T_PROV, attestation $T_ATT${T_REASON:+ ($T_REASON)}; findings $T_FIND ($T_OBS), 0 proposals, eligible 0"
}
twin_signed() {
  twin_expect_parsed
  [ "$T_PROV" = VERIFIED ] || fail "twin provenance $T_PROV, expected VERIFIED"
  [ "$T_ATT" = SIGNED ] || fail "twin attestation $T_ATT ($T_REASON), expected SIGNED"
  [ "$T_PUB" = "$PUBLISHER" ] || fail "twin publisher $T_PUB, expected $PUBLISHER"
  event_record "$CASE" twin "setpoint proposals in GET /api/drift" 0 "$T_PROP" ">0"
  [ "$T_PROP" -ge 1 ] || fail "twin made no proposal for a drifted Good node of a SIGNED canonical"
}

REVOKED_RE="policy does not grant '$PUBLISHER' publish on recipe-setpoints"
NOSIG_RE="no signature verifies for publisher '$PUBLISHER'"

# =======================================================================================================
# B2-01
case_start B2-01/trust-policy
case_inputs "$LIVE/identity/authorized-keys.jsonl" "$POLICY"
for v in "${VARIANTS[@]}"; do
  for p in udt setpoints; do
    for f in authorized-keys.jsonl activation-policy.json; do
      cmp -s "$LIVE/identity/$f" "$(vreg "$p" "$v")/identity/$f" || fail "$p $v carries another $f"
    done
  done
done
[ "$(grep -c '"principal"' "$LIVE/identity/authorized-keys.jsonl")" -eq 2 ] || fail "trust anchor does not hold the 2 B2 principals"
grep -q "\"principal\":\"$PUBLISHER\"\|\"principal\" *: *\"$PUBLISHER\"" "$LIVE/identity/authorized-keys.jsonl" || fail "$PUBLISHER not in the trust anchor"
pass "one trust anchor ($(sha_of "$LIVE/identity/authorized-keys.jsonl" | cut -c1-12)) and one policy ($(sha_of "$POLICY" | cut -c1-12)) for every consumer and variant"

case_start B2-01/bifrost-verify
case_inputs "$LIVE/recipe"
for ref in "$B2_REF" "$UDT_REF" "$SP_REF"; do
  bifrost_verify "$LIVE" "$ref"
  policy_record "$CASE" granted "$LIVE" "$ref@$VER" bifrost "$BV_REASON" "exit $BV_RC"
  [ "$BV_RC" = 0 ] && [ "$BV_REASON" = OK ] || fail "Bifrost verify $ref: exit $BV_RC ($BV_REASON)"
done
pass "verify-attestation OK for $B2_REF, $UDT_REF and $SP_REF"

# The setpoint file is a valid signed publication but not a UDT definition, so Muninn refuses it by kind after the
# hash and signature checks: the refusal names the publisher whose signature verified. The grant is still in place,
# so the entry is recorded under the granted policy with verdict "refused", as every Muninn refusal in this script is.
case_start B2-01/muninn-setpoints
case_inputs "$SP_DIR"
muninn_verify_only "$CASE" "$LIVE" "$SP_REF"
policy_record "$CASE" granted "$LIVE" "$SP_REF@$VER" muninn "${M_REFUSAL:+refused}" "${M_REFUSAL:-exit $code}"
SP_NOT_UDT="definition refused: $SP_REF@$VER (attested by $PUBLISHER) is not a UDT definition: "
[ -n "$M_REFUSAL" ] || { mlog | tail -10; fail "Muninn did not refuse the setpoint file (exit $code), expected the not-a-UDT refusal"; }
[[ "$M_REFUSAL" == "$SP_NOT_UDT"?* ]] || fail "Muninn refused the setpoint file for '$M_REFUSAL', expected '$SP_NOT_UDT<reason>'"
[ -z "$M_ATTESTED" ] || fail "Muninn logged '$SP_REF@$VER attested by $M_ATTESTED' before refusing: the definition was accepted first"
[ "$code" -eq 1 ] || fail "Muninn exit $code, expected 1 (refused before connecting to the closed broker port)"
pass "exit 1 before any connect: $M_REFUSAL (the signature of $PUBLISHER verified; refused by kind)"

case_start B2-01/muninn-start
case_inputs "$UDT_DIR"
obs_start b2-01
before="$(msg_count)"
muninn_feed "$CASE" "$LIVE" "$UDT_REF" "$MQTT_URL"
[ "$code" -eq 0 ] || { mlog | tail -20; fail "Muninn exit $code, expected 0"; }
mlog | gq "^\[MUNINN\] $UDT_REF@$VER attested by $PUBLISHER" || fail "Muninn did not log $UDT_REF attested by $PUBLISHER"
wait_line "$OBS_LOG" '^\[OBSERVE\] NDATA' 20 || fail "no NDATA after the signed start"
after="$(msg_count)"
event_record "$CASE" muninn "mqtt messages in $GROUP" "$before" "$after" ">0"
cmp -s "$E/out/birth-b2-01.bin" "$UDT_DIR/recipe-setpoints.yaml" || fail "NBIRTH bytes are not the published UDT bytes"
for m in Rpm Temp Running Secret; do grep -q "^$m"$'\r'"\?$" "$E/out/ndata-b2-01.txt" || fail "NDATA missing $m"; done
policy_record "$CASE" granted "$LIVE" "$UDT_REF@$VER" muninn "attested by $PUBLISHER" "exit 0"
obs_stop
pass "default trust settings: attested by $PUBLISHER, NBIRTH byte-identical, NDATA with Rpm/Temp/Running/Secret ($((after - before)) messages)"

case_start B2-01/hermod
case_inputs "$SP_FILE"
hermod_start "$SP_FILE" "$CASE" || blocked "Hermod did not start on the setpoint file"
hlog | gq "no published canonical" && fail "Hermod booted without the canonical"
SAVE="$(curl -s -o "$E/out/save-saga.json" -w '%{http_code}' -X POST "$HAPI/api/workflows?version=1.0.0" \
  -H 'Content-Type: application/json' --data-binary "@$(jp "$HERMOD/scripts/fixtures/compose/ot-recipe-stage-activate.json")")"
[ "$SAVE" = 200 ] || blocked "saving ot-recipe-stage-activate@1.0.0 answered $SAVE ($(cat "$E/out/save-saga.json"))"
hermod_ok "$CASE"
policy_record "$CASE" granted "$LIVE" "$SP_REF@$VER" hermod "Ok attested by $PUBLISHER" "200 runId $HRID"
pass "parsed (reconcile reached provenance); Ok, attested by $PUBLISHER, canonical $SP_SHA; one run and one workflow started"

case_start B2-01/twin
case_inputs "$SP_FILE"
twin_start "$SP_FILE" "$CASE" || blocked "the twin did not report recipe drift on the setpoint file"
twin_signed
policy_record "$CASE" granted "$LIVE" "$SP_REF@$VER" twin "$T_ATT $T_PUB" "provenance $T_PROV"
pass "parsed nodes $T_KEYS; provenance $T_PROV; attestation SIGNED by $T_PUB; $T_PROP proposals for $T_OBS"

# =======================================================================================================
# B2-02: one change at a time; each consumer loads the changed material fresh.
obs_start b2-02
for v in "${VARIANTS[@]}"; do
  case "$v" in
    tamper-body)        BIF_RE='^recipe\.attestation-subject'; MUN_RE='provenance mismatch'
                        H_ERR=canonical-tampered; H_RE=''; T_PROV_EXP=MISMATCH; T_ATT_EXP=REFUSED; T_RE='' ;;
    tamper-manifest)    BIF_RE='^recipe\.attestation-subject'; MUN_RE='provenance mismatch'
                        H_ERR=canonical-tampered; H_RE=''; T_PROV_EXP=MISMATCH; T_ATT_EXP=REFUSED; T_RE='' ;;
    tamper-attestation) BIF_RE='^recipe\.attestation-signature'; MUN_RE="attestation refused: $NOSIG_RE"
                        H_ERR=canonical-attestation-refused; H_RE="$NOSIG_RE"; T_PROV_EXP=VERIFIED; T_ATT_EXP=REFUSED; T_RE="$NOSIG_RE" ;;
  esac
  UREG="$(vreg udt "$v")"; SREG="$(vreg setpoints "$v")"

  case_start "B2-02/$v/bifrost"
  case_inputs "$UREG/recipe/$UDT_REF" "$SREG/recipe/$SP_REF"
  for r in "$UREG $UDT_REF" "$SREG $SP_REF"; do
    set -- $r
    bifrost_verify "$1" "$2"
    policy_record "$CASE" granted "$1" "$2@$VER ($v)" bifrost "${BV_REASON:-none}" "exit $BV_RC"
    [ "$BV_RC" = 1 ] || fail "Bifrost verify $2 ($v) exit $BV_RC, expected 1"
    printf '%s' "$BV_REASON" | gq -E "$BIF_RE" || fail "Bifrost refused $2 ($v) for '$BV_REASON', expected /$BIF_RE/"
  done
  pass "both refused: $BV_REASON"

  case_start "B2-02/$v/muninn"
  case_inputs "$UREG/recipe/$UDT_REF" "$SREG/recipe/$SP_REF"
  muninn_refused "$CASE" "$MUN_RE" "$UREG" "$UDT_REF"
  udt_refusal="$M_REFUSAL"
  policy_record "$CASE" granted "$UREG" "$UDT_REF@$VER ($v)" muninn "refused" "$udt_refusal"
  muninn_verify_only "$CASE-setpoints" "$SREG" "$SP_REF"
  policy_record "$CASE" granted "$SREG" "$SP_REF@$VER ($v)" muninn "${M_REFUSAL:+refused}" "${M_REFUSAL:-exit $code}"
  [ "$code" -eq 1 ] || fail "Muninn on the $v setpoint file exit $code, expected 1"
  printf '%s' "$M_REFUSAL" | gq -E "$MUN_RE" || fail "Muninn refused the $v setpoint file for '$M_REFUSAL'"
  pass "UDT: exit 1, $udt_refusal, 0 messages; setpoint file: exit 1, $M_REFUSAL"

  case_start "B2-02/$v/hermod"
  case_inputs "$SREG/recipe/$SP_REF"
  hermod_start "$SREG/recipe/$SP_REF/$VER/recipe-setpoints.yaml" "$CASE" \
    || blocked "Hermod did not boot on the $v setpoint file (a parse failure is not a signature refusal)"
  hermod_refused "$CASE" "$H_ERR" "$H_RE"
  policy_record "$CASE" granted "$SREG" "$SP_REF@$VER ($v)" hermod "refused" "$H_REFUSAL"
  pass "booted and parsed; $H_REFUSAL"

  case_start "B2-02/$v/twin"
  case_inputs "$SREG/recipe/$SP_REF"
  twin_start "$SREG/recipe/$SP_REF/$VER/recipe-setpoints.yaml" "$CASE" \
    || blocked "the twin did not report recipe drift on the $v setpoint file (a parse failure is not a signature refusal)"
  twin_refused "$T_PROV_EXP" "$T_ATT_EXP" "$T_RE"
  policy_record "$CASE" granted "$SREG" "$SP_REF@$VER ($v)" twin "$T_ATT" "provenance $T_PROV; $T_REASON"
  pass "$T_REFUSAL"
done

case_start B2-02/muninn-control
before="$(msg_count)"
[ "$(count_log '^\[OBSERVE\] NBIRTH')" -eq 0 ] || fail "the observer saw a birth during the refusals"
muninn_feed "$CASE" "$LIVE" "$UDT_REF" "$MQTT_URL"
[ "$code" -eq 0 ] || { mlog | tail -20; fail "Muninn exit $code, expected 0"; }
wait_line "$OBS_LOG" '^\[OBSERVE\] NDATA' 20 || fail "the control start published no NDATA"
after="$(msg_count)"
event_record "$CASE" muninn "mqtt messages in $GROUP" "$before" "$after" ">0"
[ "$after" -gt "$before" ] || fail "no message after the control start"
obs_stop
pass "the same observer counted 0 messages for the 3 refusals, then $((after - before)) for the positive start"

# =======================================================================================================
# B2-03: revoke the publish grant on the registry every consumer reads, check each re-verification point.
case_start B2-03/baseline
hermod_start "$SP_FILE" "$CASE" || blocked "Hermod did not start on the positive setpoint file"
twin_start "$SP_FILE" "$CASE" || blocked "the twin did not start on the positive setpoint file"
twin_signed
obs_start b2-03-session
java -De11.role="$TAG-session" -jar "$MUNINN_W" feed "$(jp "$LIVE")" "$UDT_REF" "$VER" "$MUNINN_ENDPOINT" "$NS_URI" \
  "$INSTANCE" "$MQTT_URL" "$GROUP" "$EDGE" --session 300 >"$E/logs/muninn-session.log" 2>&1 &
SESSION_JOB=$!
wait_line "$OBS_LOG" '^\[OBSERVE\] NDATA seq=2$' 30 || fail "the signed Muninn session never reached NDATA seq=2"
PUB_SUM_BEFORE="$(sha_of "$LIVE/recipe")"; ANCHOR_SUM_BEFORE="$(sha_of "$LIVE/identity/authorized-keys.jsonl")"
case_inputs "$LIVE/recipe" "$POLICY"
pass "Hermod booted, twin SIGNED with $T_PROP proposals, Muninn session publishing; publications $PUB_SUM_BEFORE"

case_start B2-03/revoke
cp "$E/policy-revoked.json" "$POLICY"
case_inputs "$POLICY"
[ "$(sha_of "$LIVE/recipe")" = "$PUB_SUM_BEFORE" ] || fail "revoking changed a published file"
for ref in "$B2_REF" "$UDT_REF" "$SP_REF"; do
  bifrost_verify "$LIVE" "$ref"
  policy_record "$CASE" revoked "$LIVE" "$ref@$VER" bifrost "${BV_REASON:-none}" "exit $BV_RC"
  [ "$BV_RC" = 1 ] && [ "$BV_REASON" = recipe.publish-denied ] || fail "Bifrost verify $ref after revoking: exit $BV_RC ($BV_REASON)"
done
pass "policy file only; Bifrost refuses all three: recipe.publish-denied"

case_start B2-03/muninn-rebirth
case_inputs "$POLICY"
births_before="$(count_log '^\[OBSERVE\] NBIRTH')"
java -De11.role="$TAG-feed" -jar "$MUNINN_W" host "$MQTT_URL" rebirth "$GROUP" "$EDGE" >"$E/logs/muninn-host.log" 2>&1 \
  || fail "muninn host rebirth failed"
wait_line "$OBS_LOG" '^\[OBSERVE\] NDEATH bdSeq=0$' 30 || fail "no NDEATH after the refused rebirth"
set +e; wait "$SESSION_JOB"; code=$?; set -e
births_after="$(count_log '^\[OBSERVE\] NBIRTH')"
event_record "$CASE" muninn "NBIRTH in $GROUP" "$births_before" "$births_after" 0
[ "$code" -eq 1 ] || fail "the session exited $code, expected 1"
[ "$births_after" -eq "$births_before" ] || fail "a second NBIRTH was published after revoking"
tr -d '\r' <"$E/logs/muninn-session.log" | gq -E "\[MUNINN\] refuse: attestation refused: $REVOKED_RE $UDT_REF" \
  || fail "the rebirth refusal is not the missing grant: $(tr -d '\r' <"$E/logs/muninn-session.log" | grep -m1 refuse || echo none)"
policy_record "$CASE" revoked "$LIVE" "$UDT_REF@$VER" muninn refused "rebirth: $(tr -d '\r' <"$E/logs/muninn-session.log" | grep -m1 refuse)"
obs_stop
pass "rebirth refused ($REVOKED_RE $UDT_REF), NDEATH, exit 1, no second NBIRTH"

obs_start b2-03-after
case_start B2-03/muninn-next-start
case_inputs "$POLICY"
muninn_refused "$CASE" "attestation refused: $REVOKED_RE $UDT_REF" "$LIVE" "$UDT_REF"
policy_record "$CASE" revoked "$LIVE" "$UDT_REF@$VER" muninn refused "$M_REFUSAL"
pass "exit 1, $M_REFUSAL, 0 messages"

case_start B2-03/hermod-next-reconcile
case_inputs "$POLICY"
hermod_refused "$CASE" canonical-attestation-refused "$REVOKED_RE $SP_REF"
policy_record "$CASE" revoked "$LIVE" "$SP_REF@$VER" hermod refused "$H_REFUSAL"
pass "same process, no restart: $H_REFUSAL"

case_start B2-03/twin-before-restart
twin_read || fail "cannot read the twin"
[ "$T_ATT" = SIGNED ] || fail "the running twin changed to $T_ATT before a restart"
pass "still SIGNED by $T_PUB until its drift bean is rebuilt (documented re-verification point: restart)"

case_start B2-03/twin-restart
case_inputs "$POLICY"
twin_start "$SP_FILE" "$CASE" || blocked "the twin did not restart on the setpoint file"
twin_refused VERIFIED REFUSED "$REVOKED_RE $SP_REF"
policy_record "$CASE" revoked "$LIVE" "$SP_REF@$VER" twin "$T_ATT" "$T_REASON"
pass "$T_REFUSAL"

case_start B2-03/publications-unchanged
case_inputs "$LIVE/recipe" "$LIVE/identity/authorized-keys.jsonl"
[ "$(sha_of "$LIVE/recipe")" = "$PUB_SUM_BEFORE" ] || fail "a published file changed"
[ "$(sha_of "$LIVE/identity/authorized-keys.jsonl")" = "$ANCHOR_SUM_BEFORE" ] || fail "the trust anchor changed"
(cd "$B2" && sha256sum -c --quiet SHA256SUMS) || fail "Bifrost's B2 output changed"
pass "recipe/ tree $PUB_SUM_BEFORE and trust anchor unchanged; B2 SHA256SUMS still hold"

case_start B2-03/restore
cp "$E/policy-granted.json" "$POLICY"
cmp -s "$E/policy-granted.json" "$POLICY" || fail "the restored policy differs"
case_inputs "$POLICY"
for ref in "$B2_REF" "$UDT_REF" "$SP_REF"; do
  bifrost_verify "$LIVE" "$ref"
  policy_record "$CASE" restored "$LIVE" "$ref@$VER" bifrost "${BV_REASON:-none}" "exit $BV_RC"
  [ "$BV_RC" = 0 ] && [ "$BV_REASON" = OK ] || fail "Bifrost verify $ref after restoring: exit $BV_RC ($BV_REASON)"
done
pass "granted policy back byte for byte; Bifrost OK for all three"

case_start B2-03/muninn-restored
case_inputs "$POLICY" "$UDT_DIR"
[ "$(count_log '^\[OBSERVE\] NBIRTH')" -eq 0 ] || fail "a birth was published while the grant was missing"
before="$(msg_count)"
muninn_feed "$CASE" "$LIVE" "$UDT_REF" "$MQTT_URL" --session 300 --max-cycles 3
[ "$code" -eq 0 ] || { mlog | tail -20; fail "the restored session exited $code, expected 0"; }
mlog | gq "^\[MUNINN\] $UDT_REF@$VER attested by $PUBLISHER" || fail "the restored session did not verify $PUBLISHER"
wait_line "$OBS_LOG" '^\[OBSERVE\] NDEATH bdSeq=0' 20 || fail "no NDEATH after the restored session"
after="$(msg_count)"
event_record "$CASE" muninn "mqtt messages in $GROUP" "$before" "$after" ">0"
[ "$(count_log '^\[OBSERVE\] NBIRTH')" -eq 1 ] || fail "expected one NBIRTH in the window"
[ "$(count_log '^\[OBSERVE\] NDATA')" -eq 3 ] || fail "expected 3 NDATA"
first="$(grep -Em1 "$MSG_RE" "$OBS_LOG" | tr -d '\r' || true)"
[[ "$first" == *NBIRTH* ]] || fail "the first message in the window is not the new NBIRTH: $first"
cmp -s "$E/out/birth-b2-03-after.bin" "$UDT_DIR/recipe-setpoints.yaml" || fail "the restored NBIRTH is not the published UDT"
policy_record "$CASE" restored "$LIVE" "$UDT_REF@$VER" muninn "attested by $PUBLISHER" "exit 0"
pass "0 messages while revoked; new session: one NBIRTH byte-identical, NDATA x3, NDEATH"

case_start B2-03/hermod-restored
case_inputs "$POLICY"
hermod_ok "$CASE"
policy_record "$CASE" restored "$LIVE" "$SP_REF@$VER" hermod "Ok attested by $PUBLISHER" "200 runId $HRID"
pass "same process: Ok, attested by $PUBLISHER, one run and one workflow started"

case_start B2-03/twin-restored
case_inputs "$POLICY"
twin_start "$SP_FILE" "$CASE" || blocked "the twin did not restart on the setpoint file"
twin_signed
policy_record "$CASE" restored "$LIVE" "$SP_REF@$VER" twin "$T_ATT $T_PUB" "provenance $T_PROV"
pass "SIGNED by $T_PUB, $T_PROP proposals"

ATT_U="$(vreg udt tamper-attestation)"; ATT_S="$(vreg setpoints tamper-attestation)"
case_start B2-03/muninn-restored-invalid
case_inputs "$ATT_U/recipe/$UDT_REF"
muninn_refused "$CASE" "attestation refused: $NOSIG_RE" "$ATT_U" "$UDT_REF"
policy_record "$CASE" restored "$ATT_U" "$UDT_REF@$VER (tamper-attestation)" muninn refused "$M_REFUSAL"
obs_stop
pass "exit 1, $M_REFUSAL, 0 messages"

case_start B2-03/hermod-restored-invalid
case_inputs "$ATT_S/recipe/$SP_REF"
hermod_start "$ATT_S/recipe/$SP_REF/$VER/recipe-setpoints.yaml" "$CASE" || blocked "Hermod did not boot on the tamper-attestation file"
hermod_refused "$CASE" canonical-attestation-refused "$NOSIG_RE"
policy_record "$CASE" restored "$ATT_S" "$SP_REF@$VER (tamper-attestation)" hermod refused "$H_REFUSAL"
pass "$H_REFUSAL"

case_start B2-03/twin-restored-invalid
case_inputs "$ATT_S/recipe/$SP_REF"
twin_start "$ATT_S/recipe/$SP_REF/$VER/recipe-setpoints.yaml" "$CASE" || blocked "the twin did not start on the tamper-attestation file"
twin_refused VERIFIED REFUSED "$NOSIG_RE"
policy_record "$CASE" restored "$ATT_S" "$SP_REF@$VER (tamper-attestation)" twin "$T_ATT" "$T_REASON"
pass "$T_REFUSAL"

# =======================================================================================================
write_report ""
"$PY" -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d["result"]=="PASS" else 1)' "$(jp "$REPORT_DIR/summary.json")" \
  || { echo "[E11] FAIL run-e11.sh: not every case passed (see $REPORT_DIR/summary.json)"; exit 1; }
echo "[E11] PASS run-e11.sh run $RUN_ID: $(grep -c . "$E/cases.tsv") cases, reports/$RUN_ID"
exit 0
