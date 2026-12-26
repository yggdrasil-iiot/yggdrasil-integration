#!/usr/bin/env bash
# E17: eight cars from coil to assembly without a screen. Checks Sindri and the twin out at their locked commits, installs
# the one, builds the other, and runs scripts/lib/e17.py.
#
#   bash scripts/run-e17.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ and work/e17/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh sindri resequence-twin-lab
rm -rf work/e17
mkdir -p work/e17 "reports/$RUN_ID"
python3 -m venv work/e17/venv
work/e17/venv/bin/python -m pip install -q work/src/sindri &
(cd work/src/resequence-twin-lab && mvn -q -B -ntp -f control/pom.xml package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
twin=(work/src/resequence-twin-lab/control/target/resequence-twin-control-*.jar)
work/e17/venv/bin/python scripts/lib/e17.py --src work/src --twin "${twin[0]}" --out work/e17/runs || code=$?
[ ! -f work/e17/runs/report.json ] || cp work/e17/runs/report.json "reports/$RUN_ID/summary.json"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
