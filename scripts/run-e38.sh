#!/usr/bin/env bash
# E38: which cars did an incident touch, asked of records whose truth was hidden until the answers were in. Checks Bifrost and Forseti out at
# their locked commits, builds the jars, publishes the rules of the line, and sits the exam of blind/ again from its published seed: the
# questions, the answers of every method and the score must come out as blind/exam.json says.
#
#   bash scripts/run-e38.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 21, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report and the answers, and work/e38/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti
rm -rf work/e38 work/e38-venv
mkdir -p "reports/$RUN_ID" work/e38
python3 -m venv work/e38-venv
work/e38-venv/bin/python -m pip install -q duckdb==2.0.0 cryptography &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,gates package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e38-venv/bin/python scripts/lib/line4.py work/src/bifrost/gates/target/bifrost-gates.jar \
  work/src/forseti/fixtures/registry/mappings/releases/line2-rules/1.0.0/payload work/e38/rules
work/e38-venv/bin/python scripts/blind_exam.py again work/e38/exam --forseti work/src/forseti/cli/target/forseti.jar \
  --registry work/e38/rules/registry --jobs "${E38_JOBS:-4}" || true  # it also compares the wording of the reasons, which the SQL may order in another way
work/e38-venv/bin/python scripts/blind_same.py work/e38/exam || code=$?
for f in report.json answers.sha256.json; do [ ! -f "work/e38/exam/$f" ] || cp "work/e38/exam/$f" "reports/$RUN_ID/"; done
for d in answers-main answers-broken; do [ ! -d "work/e38/exam/$d" ] || cp -r "work/e38/exam/$d" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
