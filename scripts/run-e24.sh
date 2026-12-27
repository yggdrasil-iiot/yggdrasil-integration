#!/usr/bin/env bash
# E24: a line of mixed equipment runs for hours under one Heimdall. Checks Bifrost, Tyr and Mimir out at their locked
# commits, builds the jars, and runs scripts/lib/e24.py, which starts and stops the live stack.
#
#   bash scripts/run-e24.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, a JDK 17+, Maven, Python 3.11+ and git, and the ports 1893 (E24_BROKER_PORT), 48412 (E24_SIM_PORT) and 48413.
# E24_MINUTES (10), E24_TOOLS (40) and E24_PERIOD_MS (1000) set the length, the line and the time between two commands.
# With libfaketime installed the UTC day changes at half time. Writes reports/<RUN_ID>/ and work/e24/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost tyr mimir
rm -rf work/e24 work/e24-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e24-venv
work/e24-venv/bin/python -m pip install -q -r work/src/tyr/requirements-contracts.txt &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/mimir && mvn -q -B -ntp package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
shift_day=()
for f in /usr/lib/*/faketime/libfaketimeMT.so.1; do [ ! -f "$f" ] || shift_day=(--faketime "$f"); done
work/e24-venv/bin/python scripts/lib/e24.py --src work/src --out work/e24 --minutes "${E24_MINUTES:-10}" --tools "${E24_TOOLS:-40}" \
  --period-ms "${E24_PERIOD_MS:-1000}" --broker-port "${E24_BROKER_PORT:-1893}" --sim-port "${E24_SIM_PORT:-48412}" "${shift_day[@]}" || code=$?
[ ! -f work/e24/report.json ] || cp work/e24/report.json "reports/$RUN_ID/summary.json"
for f in work/e24/preflight-*.json work/e24/run/*.log work/e24/run/load/commands.jsonl work/e24/history-*/manifest.json; do
  [ ! -f "$f" ] || cp "$f" "reports/$RUN_ID/$(echo "${f#work/e24/}" | tr / -)"
done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
