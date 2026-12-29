#!/usr/bin/env bash
# E31: six bodies get their layers of paint, and nobody calls the paint finished while a layer is missing, raw or unchecked.
# Checks Tyr, Bifrost and Sindri out at their locked commits, builds Bifrost's gates and runs scripts/lib/e31.py.
#
#   bash scripts/run-e31.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report and the recording, and work/e31/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh tyr bifrost sindri
rm -rf work/e31
mkdir -p work/e31 "reports/$RUN_ID"
python3 -m venv work/e31/venv
work/e31/venv/bin/python -m pip install -q work/src/sindri
(cd work/src/bifrost && mvn -q -B -ntp -pl core,sim,gates -am package -DskipTests)
work/e31/venv/bin/python scripts/lib/e31.py --src work/src --gates work/src/bifrost/gates/target/bifrost-gates.jar --out work/e31/runs || code=$?
[ ! -f work/e31/runs/report.json ] || cp work/e31/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e31/runs/recording ] || cp -r work/e31/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
