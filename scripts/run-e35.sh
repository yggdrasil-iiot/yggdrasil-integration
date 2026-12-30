#!/usr/bin/env bash
# E35: 24 painted bodies in a store of four lanes with ten places, while the assembly line stands still.
# Checks Sindri and the twin out at their locked commits and runs scripts/lib/e35.py.
#
#   bash scripts/run-e35.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. No Docker and no ports.
# Writes reports/<RUN_ID>/ with the report and the recording, and work/e35/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh sindri resequence-twin-lab
rm -rf work/e35
mkdir -p work/e35 "reports/$RUN_ID"
python3 -m venv work/e35/venv
work/e35/venv/bin/python -m pip install -q work/src/sindri 'jsonschema>=4.18' &
(cd work/src/resequence-twin-lab && mvn -q -B -ntp -f control/pom.xml package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
twin=(work/src/resequence-twin-lab/control/target/resequence-twin-control-*.jar)
work/e35/venv/bin/python scripts/lib/e35.py --src work/src --twin "${twin[0]}" --out work/e35/runs || code=$?
[ ! -f work/e35/runs/report.json ] || cp work/e35/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e35/runs/recording ] || cp -r work/e35/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
