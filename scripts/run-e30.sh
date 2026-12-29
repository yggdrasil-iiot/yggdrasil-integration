#!/usr/bin/env bash
# E30: six cars are inspected at the end of the line, repaired where they failed, and shipped only if nothing speaks against it.
# Checks Tyr, Bifrost and Sindri out at their locked commits, builds Bifrost's gates and runs scripts/lib/e30.py.
#
#   bash scripts/run-e30.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report and the recording, and work/e30/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh tyr bifrost sindri
rm -rf work/e30
mkdir -p work/e30 "reports/$RUN_ID"
python3 -m venv work/e30/venv
work/e30/venv/bin/python -m pip install -q work/src/sindri
(cd work/src/bifrost && mvn -q -B -ntp -pl core,sim,gates -am package -DskipTests)
work/e30/venv/bin/python scripts/lib/e30.py --src work/src --gates work/src/bifrost/gates/target/bifrost-gates.jar --out work/e30/runs || code=$?
[ ! -f work/e30/runs/report.json ] || cp work/e30/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e30/runs/recording ] || cp -r work/e30/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
