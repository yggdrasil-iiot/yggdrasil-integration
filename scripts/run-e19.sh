#!/usr/bin/env bash
# E19: a quality incident in the press, body and paint shops, and the cars it concerns. Checks Tyr, Bifrost, Sindri and
# Forseti out at their locked commits, builds the two Java products and runs scripts/lib/e19.py.
#
#   bash scripts/run-e19.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ and work/e19/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh tyr bifrost sindri forseti
rm -rf work/e19
mkdir -p work/e19 "reports/$RUN_ID"
for part in sindri oracle; do python3 -m venv "work/e19/venv-$part"; done
work/e19/venv-sindri/bin/python -m pip install -q work/src/sindri &
work/e19/venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -pl core,sim,gates -am package -DskipTests && cd ../forseti && mvn -q -B -ntp install -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e19/venv-sindri/bin/python scripts/lib/e19.py --src work/src --forseti work/src/forseti/cli/target/forseti.jar \
  --gates work/src/bifrost/gates/target/bifrost-gates.jar --python "$PWD/work/e19/venv-oracle/bin/python" --out work/e19/runs || code=$?
[ ! -f work/e19/runs/report.json ] || cp work/e19/runs/report.json "reports/$RUN_ID/summary.json"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
