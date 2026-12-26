#!/usr/bin/env bash
# E14: the records Sindri writes give the judgements the recording they replace gives. Checks Forseti and Sindri out at
# their locked commits, builds the jar, installs Sindri and Forseti's oracle in two environments, and runs scripts/lib/e14.py.
#
#   bash scripts/run-e14.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ and work/e14/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh forseti sindri
rm -rf work/e14
mkdir -p work/e14 "reports/$RUN_ID"
for part in sindri oracle; do python3 -m venv "work/e14/venv-$part"; done
work/e14/venv-sindri/bin/python -m pip install -q work/src/sindri &
work/e14/venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/forseti && mvn -q -B -ntp install -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e14/venv-sindri/bin/python scripts/lib/e14.py --src work/src --jar work/src/forseti/cli/target/forseti.jar \
  --python "$PWD/work/e14/venv-oracle/bin/python" --out work/e14/runs || code=$?
[ ! -f work/e14/runs/report.json ] || cp work/e14/runs/report.json "reports/$RUN_ID/summary.json"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
