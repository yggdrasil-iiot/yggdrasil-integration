#!/usr/bin/env bash
# E23: a lane of the painted body store is blocked and the twin did not expect it. Checks Bifrost (for the OPC UA server
# library in its sim jar) and the twin out at their locked commits, builds the jars and runs scripts/lib/e23.py, which
# starts and stops the stand-in controller and the twin.
#
#   bash scripts/run-e23.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git, and four ports from E23_PORT (48406): +0, +1, +10 and +11. Writes
# reports/<RUN_ID>/ with the report, the recording and the logs, and work/e23/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost resequence-twin-lab
rm -rf work/e23
mkdir -p "reports/$RUN_ID"
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim package -DskipTests) &
(cd work/src/resequence-twin-lab && mvn -q -B -ntp -f control/pom.xml package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
twin=(work/src/resequence-twin-lab/control/target/resequence-twin-control-*.jar)
entry=(scripts/lib/e23.py)
if [ -n "${E29:-}" ]; then bash scripts/cluster.sh up twin; entry=(scripts/lib/e29.py e23); fi  # the same story in a cluster: run-e29.sh
python3 "${entry[@]}" --src work/src --twin "${twin[0]}" --out work/e23 --port "${E23_PORT:-48406}" || code=$?
[ ! -f work/e23/report.json ] || cp work/e23/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e23/recording ] || cp -r work/e23/recording "reports/$RUN_ID/"
for run in story late; do for log in work/e23/run/"$run"/*.log; do [ ! -f "$log" ] || cp "$log" "reports/$RUN_ID/$run-$(basename "$log")"; done; done
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
