#!/usr/bin/env bash
# E27: a command whose answer never came is held until a person says what happened, and values are put back afterwards.
# Checks Bifrost and Hermod out at their locked commits, builds them, and runs scripts/lib/e27.py, which starts and stops
# the live stack.
#
#   bash scripts/run-e27.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 21, Maven, Python 3.11+ and git, and the ports E27_BROKER_PORT (1897), E27_RELAY_PORT (1898),
# E27_SIM_PORT (48416), E27_PG_PORT (15446), E27_API_PORT (18196) and 7233 for Temporal. Writes reports/<RUN_ID>/ with the
# report and the recording, and work/e27/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost hermod
rm -rf work/e27 work/e27-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e27-venv
work/e27-venv/bin/python -m pip install -q cryptography &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/hermod && ./gradlew -q --no-daemon :app:installDist :authoring-api:installDist :core:publishToMavenLocal :sdk:publishToMavenLocal \
  && cd examples/greet-plugin && ./gradlew -q --no-daemon build) &
for job in $(jobs -p); do wait "$job"; done
entry=(scripts/lib/e27.py)
if [ -n "${E29:-}" ]; then bash scripts/cluster.sh up heimdall hermod; entry=(scripts/lib/e29.py "$E29"); fi  # the same story in a cluster: run-e29.sh
work/e27-venv/bin/python "${entry[@]}" --src work/src --out work/e27 --broker-port "${E27_BROKER_PORT:-1897}" --relay-port "${E27_RELAY_PORT:-1898}" \
  --sim-port "${E27_SIM_PORT:-48416}" --pg-port "${E27_PG_PORT:-15446}" --api-port "${E27_API_PORT:-18196}" || code=$?
[ ! -f work/e27/report.json ] || cp work/e27/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e27/recording ] || cp -r work/e27/recording "reports/$RUN_ID/"
for log in work/e27/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
