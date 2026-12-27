#!/usr/bin/env bash
# E22: a write to approved equipment from a peer nobody declared, found on the wire. Checks Bifrost and Huginn out at
# their locked commits, builds their jars and runs scripts/lib/e22.py, which writes the synthetic capture itself.
#
#   bash scripts/run-e22.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report and the recording, and work/e22/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost huginn
rm -rf work/e22
mkdir -p "reports/$RUN_ID"
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl core,sim,gates package -DskipTests) &
(cd work/src/huginn && mvn -q -B -ntp package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
python3 scripts/lib/e22.py --src work/src --out work/e22 || code=$?
[ ! -f work/e22/report.json ] || cp work/e22/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e22/recording ] || cp -r work/e22/recording "reports/$RUN_ID/"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
