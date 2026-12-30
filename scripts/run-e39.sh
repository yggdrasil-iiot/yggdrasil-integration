#!/usr/bin/env bash
# E39: ten incidents on the running products, asked with the tool that sat the exam of E38. Checks Bifrost, Forseti, Muninn and
# Sindri out at their locked commits, builds the jars, installs Sindri and Forseti's oracle, and runs scripts/lib/e39.py,
# which starts and stops the live stack.
#
#   bash scripts/run-e39.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E39_BROKER_PORT (1924), E39_TELEMETRY_PORT (1925),
# E39_SIM_PORT (48444) and E39_KAFKA_PORT (9125). Writes reports/<RUN_ID>/ with the report and the recording, and work/e39/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri
rm -rf work/e39 work/e39-venv work/e39-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e39-venv work/e39-venv-oracle; do python3 -m venv "$venv"; done
work/e39-venv/bin/python -m pip install -q work/src/sindri &
work/e39-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e39-venv/bin/python scripts/lib/e39.py --src work/src --python "$PWD/work/e39-venv-oracle/bin/python" --out work/e39 \
  --broker-port "${E39_BROKER_PORT:-1924}" --telemetry-port "${E39_TELEMETRY_PORT:-1925}" --sim-port "${E39_SIM_PORT:-48444}" --kafka-port "${E39_KAFKA_PORT:-9125}" || code=$?
[ ! -f work/e39/report.json ] || cp work/e39/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e39/recording ] || cp -r work/e39/recording "reports/$RUN_ID/"
[ ! -f work/e39/checks/answers.json ] || cp work/e39/checks/answers.json "reports/$RUN_ID/"
[ ! -d work/e39/checks/shift ] || cp -r work/e39/checks/shift "reports/$RUN_ID/"
for log in work/e39/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
