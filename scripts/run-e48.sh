#!/usr/bin/env bash
# E48: a tool had the wrong program for a while. Does scripts/past_incident.py let no car go that was worked on in that time, when a plant warrants
# less about its records than ours does, or what is not so? Shifts of the test plant of blind2/ go through it as the files of a Korean and a German
# plant; a plant of a few cars then loses one guarantee, one record after another; and every history that fits a few readings is asked.
#
#   bash scripts/run-e48.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Python 3.11+. Writes reports/<RUN_ID>/e48.json and work/e48/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
rm -rf work/e48 work/e48-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e48-venv
work/e48-venv/bin/python -m pip install -q tzdata cryptography
work/e48-venv/bin/python scripts/lib/e48.py work/e48 "reports/$RUN_ID/e48.json" --jobs "${E48_JOBS:-4}"
