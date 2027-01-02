#!/usr/bin/env bash
# E47: does scripts/past_change.py say of a change that a plant once made only what its files show: whether the reason was written before it, when it
# was applied, which cars came before and after it, whether the time before may be compared with the time after, and what was measured in both?
# Shifts of the test plant of blind3/, whose truth is known, go through it as the files of a Korean and a German plant; a line of a hundred cars then
# loses one guarantee, one record after another, and lines made up at random are asked as well.
#
#   bash scripts/run-e47.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Python 3.11+. Writes reports/<RUN_ID>/e47.json and work/e47/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
SEED="${E47_SEED:-e47-gate-1}"
JOBS="${E47_JOBS:-4}"
rm -rf work/e47 work/e47-plant work/e47-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e47-venv
work/e47-venv/bin/python -m pip install -q tzdata cryptography
work/e47-venv/bin/python blind3/plant/plant.py --seed "$SEED" --shifts 100 --breached 0 --out work/e47-plant --jobs "$JOBS"
work/e47-venv/bin/python scripts/lib/e47.py work/e47 work/e47-plant "$SEED" "reports/$RUN_ID/e47.json" --jobs "$JOBS"
