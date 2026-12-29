#!/usr/bin/env bash
# E25: three cars at one tool, from a refused command to the cars a failed tool check concerns, in one recording. Checks
# Bifrost, Forseti, Muninn and Sindri out at their locked commits, builds the jars, installs Sindri and Forseti's oracle, and
# runs scripts/lib/e25.py, which starts and stops the live stack.
#
#   bash scripts/run-e25.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E25_BROKER_PORT (1894), E25_TELEMETRY_PORT (1895),
# E25_SIM_PORT (48414) and E25_KAFKA_PORT (9095). Writes reports/<RUN_ID>/ with the report and the recording, and work/e25/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri
rm -rf work/e25 work/e25-venv work/e25-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e25-venv work/e25-venv-oracle; do python3 -m venv "$venv"; done
work/e25-venv/bin/python -m pip install -q work/src/sindri &
work/e25-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
entry=(scripts/lib/e25.py)
if [ -n "${E29:-}" ]; then bash scripts/cluster.sh up heimdall muninn bridge confirm; entry=(scripts/lib/e29.py "$E29"); fi  # the same story in a cluster: run-e29.sh
work/e25-venv/bin/python "${entry[@]}" --src work/src --python "$PWD/work/e25-venv-oracle/bin/python" --out work/e25 \
  --broker-port "${E25_BROKER_PORT:-1894}" --telemetry-port "${E25_TELEMETRY_PORT:-1895}" --sim-port "${E25_SIM_PORT:-48414}" --kafka-port "${E25_KAFKA_PORT:-9095}" || code=$?
[ ! -f work/e25/report.json ] || cp work/e25/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e25/recording ] || cp -r work/e25/recording "reports/$RUN_ID/"
[ ! -d work/e25/live ] || cp -r work/e25/live "reports/$RUN_ID/"
for log in work/e25/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
