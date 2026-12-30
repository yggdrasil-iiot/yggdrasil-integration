#!/usr/bin/env bash
# E42: which station held the line, did that move, and may the time before a change be compared with the time after it? Tests the test plant
# and the SQL baselines, takes the guards of the answering tool away one at a time, and sits the exam of blind3/ again from its published
# seed: the questions, the answers of every method and the score must come out as blind3/exam.json says.
#
#   bash scripts/run-e42.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Python 3.11+. Writes reports/<RUN_ID>/ with the report and the answers, and work/e42/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
rm -rf work/e42 work/e42-venv
mkdir -p "reports/$RUN_ID" work/e42
python3 -m venv work/e42-venv
work/e42-venv/bin/python -m pip install -q duckdb==2.0.0
py="$PWD/work/e42-venv/bin/python"
(cd blind3/plant && "$py" -m unittest test_plant) & plant=$!
(cd blind3/sql && "$py" -m unittest test_sql) & sql=$!
wait "$plant"
wait "$sql"
"$py" scripts/flow_exam.py controls work/e42/controls --jobs "${E42_JOBS:-4}"
"$py" scripts/flow_exam.py again work/e42/exam --jobs "${E42_JOBS:-4}" || code=$?
for f in report.json answers.sha256.json; do [ ! -f "work/e42/exam/$f" ] || cp "work/e42/exam/$f" "reports/$RUN_ID/"; done
for d in work/e42/exam/answers-*/; do [ ! -d "$d" ] || cp -r "$d" "reports/$RUN_ID/"; done
exit "${code:-0}"
