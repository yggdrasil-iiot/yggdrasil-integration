#!/usr/bin/env bash
# E40: which cars did an incident touch, when tightenings left no record and times were written by hand? Tests the test plant and the SQL
# baselines, takes the guards of the answering tool away one at a time, and sits the exam of blind2/ again from its published seed: the
# questions, the answers of every method and the score must come out as blind2/exam.json says.
#
#   bash scripts/run-e40.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Python 3.11+. Writes reports/<RUN_ID>/ with the report and the answers, and work/e40/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
rm -rf work/e40 work/e40-venv
mkdir -p "reports/$RUN_ID" work/e40
python3 -m venv work/e40-venv
work/e40-venv/bin/python -m pip install -q duckdb==2.0.0 cryptography
py="$PWD/work/e40-venv/bin/python"
(cd blind2/plant && "$py" -m unittest test_plant)
(cd blind2/sql && "$py" -m unittest test_sql)
"$py" scripts/lost_controls.py work/e40/controls
"$py" scripts/lost_exam.py again work/e40/exam --jobs "${E40_JOBS:-4}" || code=$?
for f in report.json answers.sha256.json; do [ ! -f "work/e40/exam/$f" ] || cp "work/e40/exam/$f" "reports/$RUN_ID/"; done
for d in work/e40/exam/answers-*/; do [ ! -d "$d" ] || cp -r "$d" "reports/$RUN_ID/"; done
exit "${code:-0}"
