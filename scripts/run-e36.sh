#!/usr/bin/env bash
# E36: a body shop whose approval is split into zones. Checks Bifrost, Forseti, Muninn, Sindri and Tyr out at their locked
# commits, builds the jars, installs Sindri and Forseti's oracle, and runs scripts/lib/e36.py, which starts and stops the live
# stacks of two zones.
#
#   bash scripts/run-e36.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E36_TELEMETRY_PORT (1901), E36_SIM_PORT (48421) and
# E36_KAFKA_PORT (9101), each with the one after it. Writes reports/<RUN_ID>/ with the report and the recording, and work/e36/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri tyr
rm -rf work/e36 work/e36-venv work/e36-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e36-venv work/e36-venv-oracle; do python3 -m venv "$venv"; done
work/e36-venv/bin/python -m pip install -q work/src/sindri &
work/e36-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e36-venv/bin/python scripts/lib/e36.py --src work/src --python "$PWD/work/e36-venv-oracle/bin/python" --out work/e36 \
  --telemetry-port "${E36_TELEMETRY_PORT:-1901}" --sim-port "${E36_SIM_PORT:-48421}" --kafka-port "${E36_KAFKA_PORT:-9101}" || code=$?
[ ! -f work/e36/report.json ] || cp work/e36/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e36/recording ] || cp -r work/e36/recording "reports/$RUN_ID/"
for zone in framing closure1 closure2; do
  for log in "work/e36/zones/$zone/run/"*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/$zone-$(basename "$log")"; done
done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
