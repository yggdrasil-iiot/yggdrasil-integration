#!/usr/bin/env bash
# E34: twelve cars go through the whole plant in one run. Checks Bifrost, Forseti, Muninn, the twin, Sindri and Tyr out at their
# locked commits, builds the jars, installs Sindri and Forseti's oracle, and runs scripts/lib/e34.py, which starts and stops the
# live stack.
#
#   bash scripts/run-e34.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 21, Maven, Python 3.11+ and git, and the ports E34_TELEMETRY_PORT (1898), E34_SIM_PORT (48418) and
# E34_KAFKA_PORT (9098). Writes reports/<RUN_ID>/ with the report and the recording, and work/e34/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn resequence-twin-lab sindri tyr
rm -rf work/e34 work/e34-venv work/e34-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e34-venv work/e34-venv-oracle; do python3 -m venv "$venv"; done
work/e34-venv/bin/python -m pip install -q work/src/sindri &
work/e34-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
(cd work/src/resequence-twin-lab/control && mvn -q -B -ntp package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e34-venv/bin/python scripts/lib/e34.py --src work/src \
  --twin work/src/resequence-twin-lab/control/target/resequence-twin-control-0.0.1-SNAPSHOT.jar --python "$PWD/work/e34-venv-oracle/bin/python" --out work/e34 \
  --telemetry-port "${E34_TELEMETRY_PORT:-1898}" --sim-port "${E34_SIM_PORT:-48418}" --kafka-port "${E34_KAFKA_PORT:-9098}" || code=$?
[ ! -f work/e34/report.json ] || cp work/e34/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e34/recording ] || cp -r work/e34/recording "reports/$RUN_ID/"
[ ! -d work/e34/scene ] || cp -r work/e34/scene "reports/$RUN_ID/"
for log in work/e34/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
