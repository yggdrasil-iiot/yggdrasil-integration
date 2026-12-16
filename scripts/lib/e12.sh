# Case bookkeeping of the E12 acceptance run. Sourced by scripts/run-e12.sh after scripts/lib/gate.sh, whose path,
# hashing, process and port helpers it reuses (jp, sha_of, now_ms, clean, jvm_start, jvm_pids, jvm_stop, port_busy,
# wait_port, wait_line). Not run on its own.
#
# E12 differs from E11 in one point: a case that cannot run does not end the run. Every case of
# scenarios/e12-acceptance.json ends in exactly one PASS, FAIL or BLOCKED line, and the run goes on with the next
# case, so a missing prerequisite in one path leaves the other paths measured. A case names the cases it depends on;
# when one of them is not PASS, the case is BLOCKED with that reason and its check is not run. The run exits 0 only
# when every case passed, 1 when any case failed, 3 otherwise.
#
# The caller sets: SCENARIO, E (work dir of this run), REPORT_DIR, RUN_ID, TAG, PY, LIB.

# A pipe into 'grep -q' under 'set -o pipefail' can report no match for a line that is there: grep stops at the
# first match and the producer dies of SIGPIPE, which the pipeline returns. 'producer | e12_has PATTERN' reads all
# of its input (grep -c) and succeeds when at least one line matches; extra grep options go first ('e12_has -E ...').
e12_has() { local n; n="$(grep -c "$@" 2>/dev/null || true)"; [ "${n:-0}" -gt 0 ]; }

declare -A E12_EXPECTED=() E12_RESULT=()
E12_ORDER=()
e12_load_scenario() {
  local id exp
  while IFS=$'\t' read -r id exp; do
    [ -n "$id" ] || continue
    E12_EXPECTED["$id"]="$exp"; E12_ORDER+=("$id")
  done < <("$PY" -c 'import json,sys
for c in json.load(open(sys.argv[1], encoding="utf-8"))["cases"]: print(c["id"] + "\t" + c["expected"])' \
    "$(jp "$SCENARIO")" | tr -d '\r')
  [ "${#E12_ORDER[@]}" -gt 0 ] || { echo "[E12] no cases in $SCENARIO"; exit 3; }
}

CASE=""; CASE_INPUTS=""; CASE_T0=0; ACTUAL=""; WHY=""
case_inputs() {  # files or directories this case reads; hashed now
  local p
  for p in "$@"; do [ -e "$p" ] && CASE_INPUTS="${CASE_INPUTS:+$CASE_INPUTS;}${p#"$E"/}=$(sha_of "$p")"; done
  return 0
}
case_input_value() {  # name value: a non-file input (an id, a setting), hashed as text
  CASE_INPUTS="${CASE_INPUTS:+$CASE_INPUTS;}$1=$(printf '%s' "$2" | sha256sum | cut -c1-64)"
}
e12_record() {  # id result actual skip-reason
  E12_RESULT["$1"]="$2"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$(clean "${E12_EXPECTED[$1]}")" "$(clean "$3")" \
    "$CASE_INPUTS" "$(clean "$4")" "$(( $(now_ms) - CASE_T0 ))" >>"$E/cases.tsv"
  if [ "$2" = PASS ]; then echo "[E12] PASS $1: $(clean "$3")"
  else echo "[E12] $2 $1: $(clean "${4:-$3}")"; fi
}
no() { WHY="$*"; return 1; }        # in a check: '<test> || no "why" || return 1'
blk() { WHY="$*"; return 3; }       # in a check: 'blk "why"; return 3' (or '|| { blk ...; return 3; }')

# run_case <id> [dependency ...] -- <check function> [args ...]
# The check returns 0 (PASS), 3 (BLOCKED, WHY says why) or anything else (FAIL, WHY says why); it sets ACTUAL.
run_case() {
  local id="$1" d rc; shift
  local deps=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do deps+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift
  [ -n "${E12_EXPECTED[$id]+x}" ] || { echo "[E12] case $id is not in $SCENARIO"; exit 3; }
  [ -z "${E12_RESULT[$id]+x}" ] || { echo "[E12] case $id ran twice"; exit 3; }
  CASE="$id"; CASE_INPUTS=""; CASE_T0="$(now_ms)"; ACTUAL=""; WHY=""
  echo "[E12] ===== $id: ${E12_EXPECTED[$id]} ====="
  for d in "${deps[@]}"; do
    if [ "${E12_RESULT[$d]:-}" != PASS ]; then
      e12_record "$id" BLOCKED "" "prerequisite $d is ${E12_RESULT[$d]:-not run}"
      CASE=""; return 0
    fi
  done
  if "$@"; then rc=0; else rc=$?; fi
  case "$rc" in
    0) e12_record "$id" PASS "$ACTUAL" "" ;;
    3) e12_record "$id" BLOCKED "$ACTUAL" "${WHY:-blocked}" ;;
    *) e12_record "$id" FAIL "${ACTUAL:+$ACTUAL; }${WHY:-check failed}" ""
       declare -F on_fail_dump >/dev/null && on_fail_dump || true ;;
  esac
  CASE=""
  return 0
}
block_case() {  # id reason: a case recorded BLOCKED without running its check
  [ -n "${E12_EXPECTED[$1]+x}" ] || { echo "[E12] case $1 is not in $SCENARIO"; exit 3; }
  CASE_INPUTS=""; CASE_T0="$(now_ms)"
  e12_record "$1" BLOCKED "" "$2"
}
passed() { [ "${E12_RESULT[$1]:-}" = PASS ]; }

# Evidence beside the case lines (tab-separated; scripts/lib/e12_report.py turns them into the report files).
step_record() {  # case request-id version verdict reason: one step of the procedure, with its time
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)" "$1" "$2" "$3" "$4" "$(clean "$5")" >>"$E/steps.tsv"
}
id_record() {  # kind id case detail: kind is command, workflow, observation, execution, request or event
  printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$(clean "$4")" >>"$E/ids.tsv"
}
event_record() {  # case consumer counter before after expected-delta (a number, or >0)
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$@" >>"$E/events.tsv"
}
policy_note() {  # case setting expected observed verdict source
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$(clean "$4")" "$5" "$(clean "$6")" >>"$E/policy.tsv"
}

e12_write_report() {  # $1 = why the cases not reached were not reached ("" when the run reached its end)
  [ "${E12_REPORT_WRITTEN:-0}" = 0 ] || return 0
  E12_REPORT_WRITTEN=1
  local id
  for id in "${E12_ORDER[@]}"; do
    [ -n "${E12_RESULT[$id]+x}" ] || { CASE_INPUTS=""; CASE_T0="$(now_ms)"; e12_record "$id" BLOCKED "" "not reached: ${1:-the run ended before it}"; }
  done
  declare -F write_versions >/dev/null && { write_versions || echo "[E12] versions.json could not be written"; }
  touch "$E/cases.tsv" "$E/policy.tsv" "$E/events.tsv" "$E/steps.tsv" "$E/ids.tsv"
  "$PY" "$(jp "$LIB/e12_report.py")" "$(jp "$E")" "$(jp "$REPORT_DIR")" "$(jp "$SCENARIO")" "$RUN_ID" "$1"
}
