#!/usr/bin/env bash
# The cluster of gate E29. The jars must be built under work/src.
#
#   bash scripts/cluster.sh up <service>...    # a new kind cluster with the images of these services in it
#   bash scripts/cluster.sh down
#
# Needs Docker, kind and kubectl. The machines run on the host, outside the cluster, as they do in a plant: the address at
# which a pod reaches the host goes to work/cluster/plant, and into the one network policy that lets a pod out to it.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME=yggdrasil-e29
W=work/cluster
export KUBECONFIG="$PWD/$W/kubeconfig"

jars() {  # the jar of a service
  case "$1" in
    twin) echo work/src/resequence-twin-lab/control/target/resequence-twin-control-*.jar ;;
    heimdall) echo work/src/bifrost/heimdall/target/bifrost-heimdall.jar ;;
    muninn) echo work/src/muninn/target/muninn.jar ;;
    confirm) echo work/src/muninn/confirm/target/muninn-confirm.jar ;;
    bridge) echo work/src/forseti/bridge/target/forseti-bridge.jar ;;
    *) echo "[E29] there is no image for $1" >&2; exit 2 ;;
  esac
}

image() {
  local context="$W/image-$1"
  mkdir -p "$context"
  if [ "$1" = hermod ]; then  # an application is a folder of jars
    for app in app authoring-api; do cp -r "work/src/hermod/$app/build/install/$app/lib" "$context/$app"; done
    docker build -q -t "yggdrasil/$1:locked" -f deploy/images/hermod.Dockerfile "$context" >/dev/null
    return
  fi
  if [ "$1" = heimdall ]; then  # it has a Dockerfile of its own
    mkdir -p "$context/heimdall/target"
    cp "$(jars heimdall)" "$context/heimdall/target/"
    docker build -q -t "yggdrasil/$1:locked" -f work/src/bifrost/heimdall/Dockerfile "$context" >/dev/null
    return
  fi
  mkdir -p "$context/app"
  # shellcheck disable=SC2046
  cp $(jars "$1") "$context/app/app.jar"
  cp deploy/images/logback.xml "$context/"
  docker build -q -t "yggdrasil/$1:locked" -f deploy/images/service.Dockerfile "$context" >/dev/null
}

case "${1:-}" in
  up)
    shift
    rm -rf "$W"
    mkdir -p "$W"
    for service in "$@"; do image "$service" & done
    kind create cluster -q --name "$NAME" --config deploy/test/kind.yaml --wait 120s
    for job in $(jobs -p); do wait "$job"; done
    # shellcheck disable=SC2046
    kind load docker-image -q --name "$NAME" $(printf 'yggdrasil/%s:locked ' "$@")
    docker network inspect kind -f '{{range .IPAM.Config}}{{.Gateway}}{{"\n"}}{{end}}' | grep -m1 -E '^[0-9.]+$' >"$W/plant"
    kubectl apply -k deploy/common >/dev/null
    kubectl -n yggdrasil patch networkpolicy plant --type=json \
      -p "[{\"op\": \"replace\", \"path\": \"/spec/egress/0/to/0/ipBlock/cidr\", \"value\": \"$(cat "$W/plant")/32\"}]" >/dev/null
    echo "[E29] $(kubectl version -o json | python3 -c 'import json, sys; print(json.load(sys.stdin)["serverVersion"]["gitVersion"])'), the plant is at $(cat "$W/plant")"
    ;;
  down) kind delete cluster -q --name "$NAME" ;;
  *) echo "usage: cluster.sh up <service>... | down" >&2; exit 2 ;;
esac
