#!/usr/bin/env bash
# E32: six bodies from the coil to the body check, and every panel is followed through the part it was welded into.
# Checks Tyr, Bifrost and Sindri out at their locked commits, builds Bifrost's gates and runs scripts/lib/e32.py.
#
#   bash scripts/run-e32.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report and the recording, and work/e32/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh tyr bifrost sindri
rm -rf work/e32
mkdir -p work/e32 "reports/$RUN_ID"
python3 -m venv work/e32/venv
work/e32/venv/bin/python -m pip install -q work/src/sindri
(cd work/src/bifrost && mvn -q -B -ntp -pl core,sim,gates -am package -DskipTests)
work/e32/venv/bin/python scripts/lib/e32.py --src work/src --gates work/src/bifrost/gates/target/bifrost-gates.jar --out work/e32/runs || code=$?
[ ! -f work/e32/runs/report.json ] || cp work/e32/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e32/runs/recording ] || cp -r work/e32/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
