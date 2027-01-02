#!/usr/bin/env bash
# E46: may a car be released on what a tool had counted at its checks? Tests the test plant and the SQL
# baselines, takes the guards of the answering tool away one at a time, and sits the exam of blind4/ again from its published seed: the
# questions, the answers of every method and the score must come out as blind4/exam.json says.
#
#   bash scripts/run-e46.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Python 3.11+. Writes reports/<RUN_ID>/ with the report and the answers, and work/e46/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
rm -rf work/e46 work/e46-venv
mkdir -p "reports/$RUN_ID" work/e46
python3 -m venv work/e46-venv
work/e46-venv/bin/python -m pip install -q duckdb==2.0.0 cryptography
py="$PWD/work/e46-venv/bin/python"
(cd blind4/plant && "$py" -m unittest test_plant)
(cd blind4/sql && "$py" -m unittest test_sql)
"$py" scripts/lib/checkwork_test.py traps
"$py" scripts/lib/checkwork_test.py 1 60
"$py" scripts/lib/checkwork_gaps.py 1 400
"$py" scripts/lib/checkwork_test.py controls
"$py" scripts/check_exam.py again work/e46/exam --jobs "${E46_JOBS:-4}" || code=$?
for f in report.json unproven.csv answers.sha256.json; do [ ! -f "work/e46/exam/$f" ] || cp "work/e46/exam/$f" "reports/$RUN_ID/"; done
for d in work/e46/exam/answers-*/; do [ ! -d "$d" ] || cp -r "$d" "reports/$RUN_ID/"; done
exit "${code:-0}"
