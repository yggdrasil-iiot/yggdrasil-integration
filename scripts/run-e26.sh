#!/usr/bin/env bash
# E26: a Muninn that is cut off from its broker and one that is stopped, in one recording. Checks Bifrost, Forseti, Muninn and
# Sindri out at their locked commits, builds the jars, installs Sindri and Forseti's oracle, and runs scripts/lib/e26.py, which
# starts and stops the live stack.
#
#   bash scripts/run-e26.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E26_BROKER_PORT (1894), E26_TELEMETRY_PORT (1895),
# E26_SIM_PORT (48414) and E26_KAFKA_PORT (9095). Writes reports/<RUN_ID>/ with the report and the recording, and work/e26/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri
rm -rf work/e26 work/e26-venv work/e26-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e26-venv work/e26-venv-oracle; do python3 -m venv "$venv"; done
work/e26-venv/bin/python -m pip install -q work/src/sindri &
work/e26-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e26-venv/bin/python scripts/lib/e26.py --src work/src --python "$PWD/work/e26-venv-oracle/bin/python" --out work/e26 \
  --broker-port "${E26_BROKER_PORT:-1894}" --telemetry-port "${E26_TELEMETRY_PORT:-1895}" --sim-port "${E26_SIM_PORT:-48414}" --kafka-port "${E26_KAFKA_PORT:-9095}" || code=$?
[ ! -f work/e26/report.json ] || cp work/e26/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e26/recording ] || cp -r work/e26/recording "reports/$RUN_ID/"
for log in work/e26/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
