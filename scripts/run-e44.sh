#!/usr/bin/env bash
# E44: a new machine is accepted against the approved release, first as a virtual one, then as installed. Checks Bifrost, Mimir, Tyr and Sindri
# out at their locked commits, builds the jars, and runs scripts/lib/e44.py.
#
#   bash scripts/run-e44.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report, and work/e44/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost mimir tyr sindri
rm -rf work/e44 work/e44-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e44-venv
work/e44-venv/bin/python -m pip install -q -r work/src/tyr/requirements-contracts.txt ./work/src/sindri 'asyncua>=1.1,<3' &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl gates,sim,heimdall -am package -DskipTests) &
(cd work/src/mimir && mvn -q -B -ntp package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e44-venv/bin/python scripts/lib/e44.py --src work/src --out work/e44 --jobs "${E44_JOBS:-4}" || code=$?
[ ! -f work/e44/report.json ] || cp work/e44/report.json "reports/$RUN_ID/summary.json"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
