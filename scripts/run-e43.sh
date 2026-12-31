#!/usr/bin/env bash
# E43: the inquiry of E42 reads what the state codes mean from approved releases. Checks Bifrost and Tyr out at their locked commits,
# builds Bifrost's gates, and runs scripts/lib/e43.py.
#
#   bash scripts/run-e43.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git. Writes reports/<RUN_ID>/ with the report, and work/e43/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh bifrost tyr
rm -rf work/e43 work/e43-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e43-venv
work/e43-venv/bin/python -m pip install -q -r work/src/tyr/requirements-contracts.txt &
(cd work/src/bifrost && mvn -q -B -ntp -T 4 -pl gates -am package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
work/e43-venv/bin/python scripts/lib/e43.py --src work/src --out work/e43 --jobs "${E43_JOBS:-4}" || code=$?
[ ! -f work/e43/report.json ] || cp work/e43/report.json "reports/$RUN_ID/summary.json"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
