# Case bookkeeping and process helpers shared by the scenario scripts. Sourced, not run.
#
# A scenario names its cases in scenarios/<name>.json. case_start refuses an id that is not listed there,
# so the script and the scenario cannot drift apart. Every case ends in exactly one of pass, fail or
# blocked, each printing one '[<GATE_ID>] PASS|FAIL|BLOCKED <case>: ...' line. fail and blocked stop the run
# (exit 1 and 3); the cases not reached are written as BLOCKED by report.py.
#
# The caller sets: SCENARIO (json path), E (work dir of this run), REPORT_DIR, RUN_ID, TAG (process
# marker), PY (python), and may define on_fail_dump (extra log tails) and GATE_ID (default E11).

GATE_ID="${GATE_ID:-E11}"
command -v cygpath >/dev/null 2>&1 || cygpath() { printf '%s\n' "${@: -1}"; }
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) ON_WINDOWS=1; CPSEP=";" ;; *) ON_WINDOWS=0; CPSEP=":" ;; esac

jp() { cygpath -m "$1"; }   # a path the JVM, Python and Docker can open on either OS
now_ms() { "$PY" -c 'import time; print(int(time.time() * 1000))'; }
clean() { printf '%s' "$*" | tr '\t\r\n' '   ' | cut -c1-900; }

sha_of() {  # sha256 of a file, or of a directory's sorted 'sha256  path' listing
  if [ -d "$1" ]; then
    (cd "$1" && find . -type f | LC_ALL=C sort | while IFS= read -r f; do sha256sum "$f"; done) | sha256sum | cut -c1-64
  else
    sha256sum "$1" | cut -c1-64
  fi
}

declare -A CASE_EXPECTED_OF=()
load_scenario() {
  local id exp
  while IFS=$'\t' read -r id exp; do
    [ -n "$id" ] && CASE_EXPECTED_OF["$id"]="$exp"
  done < <("$PY" -c 'import json,sys
for c in json.load(open(sys.argv[1], encoding="utf-8"))["cases"]: print(c["id"] + "\t" + c["expected"])' \
    "$(jp "$SCENARIO")" | tr -d '\r')
  [ "${#CASE_EXPECTED_OF[@]}" -gt 0 ] || { echo "[$GATE_ID] no cases in $SCENARIO"; exit 3; }
}

CASE=""; CASE_INPUTS=""; CASE_T0=0; REPORT_WRITTEN=0
case_start() {  # $1=case id from the scenario
  [ -n "${CASE_EXPECTED_OF[$1]+x}" ] || { echo "[$GATE_ID] case $1 is not in $SCENARIO"; exit 3; }
  CASE="$1"; CASE_INPUTS=""; CASE_T0="$(now_ms)"
  echo "[$GATE_ID] ===== $CASE: ${CASE_EXPECTED_OF[$1]} ====="
}
case_inputs() {  # files or directories this case reads; hashed now
  local p
  for p in "$@"; do CASE_INPUTS="${CASE_INPUTS:+$CASE_INPUTS;}${p#"$E"/}=$(sha_of "$p")"; done
}
record() {  # $1=result $2=actual $3=skip reason
  [ -n "$CASE" ] || return 0
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$CASE" "$1" "$(clean "${CASE_EXPECTED_OF[$CASE]}")" "$(clean "$2")" \
    "$CASE_INPUTS" "$(clean "$3")" "$(( $(now_ms) - CASE_T0 ))" >>"$E/cases.tsv"
  echo "[$GATE_ID] $1 $CASE: $2${3:+$3}"
  CASE=""
}
pass() { record PASS "$*" ""; }
fail() {
  local c="$CASE"
  record FAIL "$*" ""
  declare -F on_fail_dump >/dev/null && on_fail_dump || true
  write_report "stopped by FAIL in $c"
  exit 1
}
blocked() {
  local c="$CASE"
  record BLOCKED "" "$*"
  declare -F on_fail_dump >/dev/null && on_fail_dump || true
  write_report "stopped by BLOCKED in $c"
  exit 3
}

event_record() {  # case consumer counter before after expected-delta (a number, or >0)
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$@" >>"$E/events.tsv"
}
policy_record() {  # case state registry-dir publication verifier verdict reason
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$(sha_of "$3/identity/activation-policy.json")" \
    "$(sha_of "$3/identity/authorized-keys.jsonl")" "$4" "$5" "$6" "$(clean "$7")" >>"$E/policy.tsv"
}

write_report() {  # $1=why the remaining cases were not reached ("" when the run finished)
  [ "$REPORT_WRITTEN" = 0 ] || return 0
  REPORT_WRITTEN=1
  [ -n "$PY" ] || { echo "[$GATE_ID] no python: $REPORT_DIR not written"; return 0; }
  declare -F write_versions >/dev/null && { write_versions || echo "[$GATE_ID] versions.json could not be written"; }
  touch "$E/cases.tsv" "$E/policy.tsv" "$E/events.tsv"
  "$PY" "$(jp "$LIB/report.py")" "$(jp "$E")" "$(jp "$REPORT_DIR")" "$(jp "$SCENARIO")" "$RUN_ID" "$1"
}

# --- processes ----------------------------------------------------------------------------------------
# Every JVM of a run carries -De11.role=<TAG>-<role>; jps -lvm finds it again on both OSes (a backgrounded
# native JVM's $! is not its Windows PID under Git Bash), and other checkouts' JVMs are never matched.
jvm_start() {  # role log java-args...
  local role="$1" log="$2"; shift 2
  java "-De11.role=$TAG-$role" "$@" >"$log" 2>&1 &
}
jvm_pids() { { jps -lvm 2>/dev/null | tr -d '\r' | grep -E -- "-De11\.role=$TAG-$1( |$)" || true; } | awk '{print $1}'; }
jvm_stop() {  # role; waits until the JVM is gone
  local p i
  for p in $(jvm_pids "$1"); do
    if [ "$ON_WINDOWS" = 1 ]; then taskkill //F //T //PID "$p" >/dev/null 2>&1 || true
    else kill -9 "$p" >/dev/null 2>&1 || true; fi
  done
  for i in $(seq 1 40); do [ -z "$(jvm_pids "$1")" ] && return 0; sleep 0.25; done
  echo "[$GATE_ID] warning: $1 JVM still listed after kill"
}
jvm_stop_all() { local r; for r in "$@"; do jvm_stop "$r"; done; }

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") >/dev/null 2>&1; }
wait_port() {  # port seconds
  local i
  for i in $(seq 1 "$2"); do port_busy "$1" && return 0; sleep 1; done
  return 1
}
# gq: grep -q that reads its whole input. Under pipefail, `producer | grep -q` can report "no match" for a line
# that is there: grep -q exits at the first match and the producer then dies of SIGPIPE (exit 141), which the
# pipeline returns. This showed up on a long Hermod log in CI.
gq() { grep "$@" >/dev/null; }

wait_line() {  # file ERE seconds
  local i
  for i in $(seq 1 $(( $3 * 2 ))); do tr -d '\r' <"$1" 2>/dev/null | gq -E -- "$2" && return 0; sleep 0.5; done
  return 1
}
