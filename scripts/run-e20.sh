#!/usr/bin/env bash
# E20: eight cars through press, body, paint, the painted body store and the assembly line in one run on one release.
# Checks Tyr, Bifrost, Sindri, Forseti, the twin and idavoll out at their locked commits, builds the three Java products and runs
# scripts/lib/e20.py.
#
#   bash scripts/run-e20.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Java 17+, Maven, Python 3.11+ and git, and the network for the third-party models idavoll's export downloads. Writes reports/<RUN_ID>/ with the report and the recording, and work/e20/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
bash scripts/checkout-locked.sh tyr bifrost sindri forseti resequence-twin-lab idavoll
rm -rf work/e20
mkdir -p work/e20 "reports/$RUN_ID"
for part in venv venv-oracle; do python3 -m venv "work/e20/$part"; done
work/e20/venv/bin/python -m pip install -q work/src/sindri -e 'work/src/idavoll/checker[dev]' &
work/e20/venv-oracle/bin/python -m pip install -q -e work/src/forseti/oracle &
(cd work/src/bifrost && mvn -q -B -ntp -pl core,sim,gates -am package -DskipTests && cd ../forseti && mvn -q -B -ntp install -DskipTests) &
(cd work/src/resequence-twin-lab && mvn -q -B -ntp -f control/pom.xml package -DskipTests) &
for job in $(jobs -p); do wait "$job"; done
twin=(work/src/resequence-twin-lab/control/target/resequence-twin-control-*.jar)
work/e20/venv/bin/python scripts/lib/e20.py --src work/src --forseti work/src/forseti/cli/target/forseti.jar \
  --gates work/src/bifrost/gates/target/bifrost-gates.jar --twin "${twin[0]}" --python "$PWD/work/e20/venv-oracle/bin/python" --out work/e20/runs || code=$?
[ ! -f work/e20/runs/report.json ] || cp work/e20/runs/report.json "reports/$RUN_ID/summary.json"
[ ! -d work/e20/runs/recording ] || cp -r work/e20/runs/recording "reports/$RUN_ID/recording"
cp stack-lock.json "reports/$RUN_ID/versions.json"
exit "${code:-0}"
