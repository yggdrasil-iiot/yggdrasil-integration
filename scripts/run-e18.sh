#!/usr/bin/env bash
# E18: eight painted bodies through the approved store and lift to the assembly line, and the 3D scene of the same
# equipment. Checks Sindri, the twin and idavoll out at their locked commits and runs scripts/lib/e18.py.
#
#   bash scripts/run-e18.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git, and the network for the third-party models idavoll's export downloads.
# Writes reports/<RUN_ID>/ with the report and the recording, and work/e18/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh sindri resequence-twin-lab idavoll
rm -rf work/e18
mkdir -p work/e18 "reports/$RUN_ID"
python3 -m venv work/e18/venv
work/e18/venv/bin/python -m pip install -q work/src/sindri -e 'work/src/idavoll/checker[dev]' &
(cd work/src/resequence-twin-lab && mvn -q -B -ntp -f control/pom.xml package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
twin=(work/src/resequence-twin-lab/control/target/resequence-twin-control-*.jar)
work/e18/venv/bin/python scripts/lib/e18.py --src work/src --twin "${twin[0]}" --out work/e18/runs || code=$?
[ ! -f work/e18/runs/report.json ] || cp work/e18/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e18/runs/recording ] || cp -r work/e18/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
