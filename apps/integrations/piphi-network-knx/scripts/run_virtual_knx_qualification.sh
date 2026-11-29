#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
IMAGE=piphi-knxd-virtual:0.14.73-1
CONTAINER=piphi-knxd-virtual
NETWORK=piphi-knxd-virtual
PORT=3671

cleanup() {
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  docker network rm "$NETWORK" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker build -t "$IMAGE" "$ROOT/tests/virtual_knx/knxd"
cleanup
docker network create "$NETWORK" >/dev/null
docker run --detach --rm \
  --name "$CONTAINER" \
  --network "$NETWORK" \
  "$IMAGE" >/dev/null

HOST=$(docker inspect \
  --format "{{with index .NetworkSettings.Networks \"$NETWORK\"}}{{.IPAddress}}{{end}}" \
  "$CONTAINER")
LOCAL_IP=$(docker network inspect --format "{{(index .IPAM.Config 0).Gateway}}" "$NETWORK")
if [[ -z "$HOST" || -z "$LOCAL_IP" ]]; then
  echo "could not determine the virtual knxd bridge addresses" >&2
  exit 1
fi

for _ in $(seq 1 50); do
  if docker logs "$CONTAINER" 2>&1 | grep -q "Layer 0"; then
    break
  fi
  if ! docker inspect "$CONTAINER" >/dev/null 2>&1; then
    docker logs "$CONTAINER" >&2 || true
    exit 1
  fi
  sleep 0.1
done

cd "$ROOT"
PIPHI_KNX_VIRTUAL_TEST=1 \
PIPHI_KNX_VIRTUAL_HOST="$HOST" \
PIPHI_KNX_VIRTUAL_LOCAL_IP="$LOCAL_IP" \
PIPHI_KNX_VIRTUAL_PORT="$PORT" \
PDM_IGNORE_ACTIVE_VENV=1 pdm run pytest --no-cov -q tests/test_virtual_knx.py
