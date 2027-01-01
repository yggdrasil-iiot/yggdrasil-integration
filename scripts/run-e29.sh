#!/usr/bin/env bash
# E29: another gate's story and its checks, with the services in a Kubernetes cluster and the machines outside it.
#
#   bash scripts/run-e29.sh e23|e25|e27    # exit 0 PASS, 1 FAIL or an error
#   bash scripts/run-e29.sh restart        # what is still there after a pod was killed
#   bash scripts/run-e29.sh procedures     # what docs/OPERATIONS.md tells a person to do, done
#   bash scripts/run-e29.sh several        # two workers and two control planes of Hermod, and pods that go away
#
# Needs what that gate needs, and Docker, kind and kubectl on Linux. The cluster is made for the run and deleted after it.
# Writes what that gate writes; its report also has the checks of the cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
item="${1:-}"
case "$item" in
  e23 | e25 | e27) gate="$item" ;;
  restart) gate=e25 ;;  # its stack, and a story of its own: scripts/lib/e29_restart.py
  procedures) gate=e25 ;;  # likewise: scripts/lib/e29_procedures.py
  several) gate=e27 ;;  # likewise: scripts/lib/e29_several.py
  *) echo "usage: run-e29.sh e23|e25|e27|restart|procedures|several" >&2; exit 2 ;;
esac
for tool in docker kind kubectl; do command -v "$tool" >/dev/null || { echo "[E29] $tool is not installed" >&2; exit 1; }; done
trap 'bash scripts/cluster.sh down' EXIT
E29="$item" bash "scripts/run-$gate.sh"
