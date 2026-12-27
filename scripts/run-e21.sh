#!/usr/bin/env bash
# E21: what was read from a tag, what was commanded, and what nobody commanded, on one time axis. Checks Bifrost, Forseti,
# Muninn and Sindri out at their locked commits, builds the jars, installs Sindri, and runs scripts/lib/e21.py, which
# starts and stops the live stack.
#
#   bash scripts/run-e21.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E21_BROKER_PORT (1889), E21_SIM_PORT (48404) and
# E21_KAFKA_PORT (9094). Writes reports/<RUN_ID>/ with the report, the history and the recording, and work/e21/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri
rm -rf work/e21 work/e21-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e21-venv
work/e21-venv/bin/python -m pip install -q work/src/sindri &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl bridge -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e21-venv/bin/python scripts/lib/e21.py --src work/src --out work/e21 --broker-port "${E21_BROKER_PORT:-1889}" \
  --sim-port "${E21_SIM_PORT:-48404}" --kafka-port "${E21_KAFKA_PORT:-9094}" || code=$?
[ ! -f work/e21/report.json ] || cp work/e21/report.json "reports/$RUN_ID/summary.json"
for d in history history-torque recording; do [ ! -d "work/e21/$d" ] || cp -r "work/e21/$d" "reports/$RUN_ID/"; done
for log in work/e21/run/*.log; do case "$log" in */bridge.log) ;; *) [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/";; esac; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
