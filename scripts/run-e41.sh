#!/usr/bin/env bash
# E41: every check of a tool on record with what the tool had counted, and what that says once it fails a check. Checks
# Bifrost, Forseti, Muninn and Sindri out at their locked commits, builds the jars, installs Sindri and runs
# scripts/lib/e41.py, which starts and stops the live stack.
#
#   bash scripts/run-e41.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E41_BROKER_PORT (1917), E41_TELEMETRY_PORT (1918),
# E41_SIM_PORT (48437) and E41_KAFKA_PORT (9118). Writes reports/<RUN_ID>/ with the report and the recording, and work/e41/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost forseti muninn sindri
rm -rf work/e41 work/e41-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e41-venv
work/e41-venv/bin/python -m pip install -q work/src/sindri &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
(cd work/src/muninn && mvn -q -B -ntp package -DskipTests && mvn -q -B -ntp -f confirm/pom.xml package -DskipTests) &
(cd work/src/forseti && mvn -q -B -ntp -pl cli,bridge,loop -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
cmp scenarios/counter-cases.json work/src/sindri/tests/counter-cases.json  # both answer the same cases, each with its own code
python3 scripts/lib/tool_checks_test.py
work/e41-venv/bin/python scripts/lib/e41.py --src work/src --out work/e41 \
  --broker-port "${E41_BROKER_PORT:-1917}" --telemetry-port "${E41_TELEMETRY_PORT:-1918}" --sim-port "${E41_SIM_PORT:-48437}" --kafka-port "${E41_KAFKA_PORT:-9118}" || code=$?
[ ! -f work/e41/report.json ] || cp work/e41/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e41/recording ] || cp -r work/e41/recording "reports/$RUN_ID/"
[ ! -f work/e41/answer.json ] || cp work/e41/answer.json "reports/$RUN_ID/"
for log in work/e41/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
