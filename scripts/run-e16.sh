#!/usr/bin/env bash
# E16: a line of 100 tools is brought under governance from its equipment register. Checks Bifrost, Tyr and Mimir out at
# their locked commits, builds the jars, and runs scripts/lib/e16.py, which starts and stops the live stack.
#
#   bash scripts/run-e16.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+, git and kubectl, and the ports E16_BROKER_PORT (1888) and E16_SIM_PORT (48403).
# E16_TOOLS (100) and E16_WRONG (5) set the size of the line and how many of its register rows are wrong.
# Writes reports/<RUN_ID>/ with the report and both preflight reports, and work/e16/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost tyr mimir
rm -rf work/e16 work/e16-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e16-venv
work/e16-venv/bin/python -m pip install -q -r work/src/tyr/requirements-contracts.txt &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/mimir && mvn -q -B -ntp package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e16-venv/bin/python scripts/lib/e16.py --src work/src --out work/e16 --tools "${E16_TOOLS:-100}" --wrong "${E16_WRONG:-5}" \
  --broker-port "${E16_BROKER_PORT:-1888}" --sim-port "${E16_SIM_PORT:-48403}" || code=$?
[ ! -f work/e16/report.json ] || cp work/e16/report.json "reports/$RUN_ID/summary.json"
for f in work/e16/preflight-*.json work/e16/run/*.log; do [ ! -f "$f" ] || cp "$f" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
