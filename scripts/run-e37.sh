#!/usr/bin/env bash
# E37: one number for a change at a tool, from the question that was asked to the cars worked on in that state. Checks
# Bifrost, Forseti, Muninn and Sindri out at their locked commits, builds the jars, installs Sindri and Forseti's oracle, and
# runs scripts/lib/e37.py, which starts and stops the live stack.
#
#   bash scripts/run-e37.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E37_BROKER_PORT (1914), E37_TELEMETRY_PORT (1915),
# E37_SIM_PORT (48434) and E37_KAFKA_PORT (9115). Writes reports/<RUN_ID>/ with the report and the recording, and work/e37/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri
rm -rf work/e37 work/e37-venv work/e37-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e37-venv work/e37-venv-oracle; do python3 -m venv "$venv"; done
work/e37-venv/bin/python -m pip install -q work/src/sindri &
work/e37-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e37-venv/bin/python scripts/lib/e37.py --src work/src --python "$PWD/work/e37-venv-oracle/bin/python" --out work/e37 \
  --broker-port "${E37_BROKER_PORT:-1914}" --telemetry-port "${E37_TELEMETRY_PORT:-1915}" --sim-port "${E37_SIM_PORT:-48434}" --kafka-port "${E37_KAFKA_PORT:-9115}" || code=$?
[ ! -f work/e37/report.json ] || cp work/e37/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e37/recording ] || cp -r work/e37/recording "reports/$RUN_ID/"
for trace in work/e37/trace-*.json; do [ ! -f "$trace" ] || cp "$trace" "reports/$RUN_ID/"; done
for log in work/e37/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
