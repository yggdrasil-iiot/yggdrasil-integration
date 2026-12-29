#!/usr/bin/env bash
# E28: parts are put on six cars, and their doors are worked on elsewhere and come back. Checks Tyr, Bifrost and Sindri out
# at their locked commits, builds Bifrost's gates and runs scripts/lib/e28.py.
#
#   bash scripts/run-e28.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report and the recording, and work/e28/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh tyr bifrost sindri
rm -rf work/e28
mkdir -p work/e28 "reports/$RUN_ID"
python3 -m venv work/e28/venv
work/e28/venv/bin/python -m pip install -q work/src/sindri
(cd work/src/bifrost && mvn -q -B -ntp -pl core,sim,gates -am package -DskipTests)
work/e28/venv/bin/python scripts/lib/e28.py --src work/src --gates work/src/bifrost/gates/target/bifrost-gates.jar --out work/e28/runs || code=$?
[ ! -f work/e28/runs/report.json ] || cp work/e28/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e28/runs/recording ] || cp -r work/e28/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
