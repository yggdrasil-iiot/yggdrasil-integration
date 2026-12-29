#!/usr/bin/env bash
# E29: another gate's story and its checks, with the services in a Kubernetes cluster and the machines outside it.
#
#   bash scripts/run-e29.sh e23|e25|e27  # exit 0 PASS, 1 FAIL or an error
#
# Needs what that gate needs, and Docker, kind and kubectl on Linux. The cluster is made for the run and deleted after it.
# Writes what that gate writes; its report also has the checks of the cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
item="${1:-}"
[ -n "$item" ] && [ -f "scripts/run-$item.sh" ] && grep -q cluster.sh "scripts/run-$item.sh" || { echo "usage: run-e29.sh e23|e25|e27" >&2; exit 2; }
for tool in docker kind kubectl; do command -v "$tool" >/dev/null || { echo "[E29] $tool is not installed" >&2; exit 1; }; done
trap 'bash scripts/cluster.sh down' EXIT
E29=1 bash "scripts/run-$item.sh"
