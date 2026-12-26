#!/usr/bin/env bash
# E15: a tool changes its joining process only on a work order. Checks Bifrost and Sindri out at their locked commits,
# builds Bifrost's jars, installs Sindri, and runs scripts/lib/e15.py, which starts and stops the live stack.
#
#   bash scripts/run-e15.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Docker, Java 17+, Maven, Python 3.11+ and git, and the ports E15_BROKER_PORT (1887) and E15_SIM_PORT (48402).
# Writes reports/<RUN_ID>/ with the report and the recording, and work/e15/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost sindri
rm -rf work/e15 work/e15-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e15-venv
work/e15-venv/bin/python -m pip install -q work/src/sindri &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates,heimdall package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e15-venv/bin/python scripts/lib/e15.py --src work/src --out work/e15 \
  --broker-port "${E15_BROKER_PORT:-1887}" --sim-port "${E15_SIM_PORT:-48402}" || code=$?
[ ! -f work/e15/report.json ] || cp work/e15/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e15/recording ] || cp -r work/e15/recording "reports/$RUN_ID/recording"
for log in work/e15/run/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/"; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
