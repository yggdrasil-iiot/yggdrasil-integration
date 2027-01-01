#!/usr/bin/env bash
# E45: does scripts/past_incident.py let no affected car go when a plant warrants less about its records than ours does, or warrants what is
# not so, and does it say which record is missing? Shifts of the test plant of blind2/, whose truth is known, go through it as the files of a
# Korean and a German plant; a plant of a few cars then loses one guarantee, one record, one word after another.
#
#   bash scripts/run-e45.sh        # exit 0 PASS, 1 FAIL or an error
#
# Needs Python 3.11+. Writes reports/<RUN_ID>/e45.json and work/e45/.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN_ID="${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
rm -rf work/e45 work/e45-venv
mkdir -p "reports/$RUN_ID"
python3 -m venv work/e45-venv
work/e45-venv/bin/python -m pip install -q tzdata cryptography
work/e45-venv/bin/python scripts/lib/e45.py work/e45 "reports/$RUN_ID/e45.json" --jobs "${E45_JOBS:-4}"
