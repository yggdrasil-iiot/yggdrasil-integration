#!/usr/bin/env bash
# E33: did each weld robot run the program its work permit names? Checks Bifrost, Forseti, Muninn, Sindri and Tyr out at their
# locked commits, builds the jars, installs Sindri and Forseti's oracle, and runs scripts/lib/e33.py, which starts and stops the
# live stack.
#
#   bash scripts/run-e33.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E33_TELEMETRY_PORT (1897), E33_SIM_PORT (48416) and
# E33_KAFKA_PORT (9097). Writes reports/<RUN_ID>/ with the report and the recording, and work/e33/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri tyr
rm -rf work/e33 work/e33-venv work/e33-venv-oracle
mkdir -p "reports/$RUN_ID"
for venv in work/e33-venv work/e33-venv-oracle; do python3 -m venv "$venv"; done
work/e33-venv/bin/python -m pip install -q work/src/sindri &
work/e33-venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e33-venv/bin/python scripts/lib/e33.py --src work/src --python "$PWD/work/e33-venv-oracle/bin/python" --out work/e33 \
  --telemetry-port "${E33_TELEMETRY_PORT:-1897}" --sim-port "${E33_SIM_PORT:-48416}" --kafka-port "${E33_KAFKA_PORT:-9097}" || code=$?
[ ! -f work/e33/report.json ] || cp work/e33/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e33/recording ] || cp -r work/e33/recording "reports/$RUN_ID/"
[ ! -d work/e33/live ] || cp -r work/e33/live "reports/$RUN_ID/"
for log in work/e33/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
