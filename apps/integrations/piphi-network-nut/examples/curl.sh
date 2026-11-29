#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8090}"
CONTAINER_ID="${CONTAINER_ID:-nut-container}"
RUNTIME_TOKEN="${RUNTIME_TOKEN:?Set RUNTIME_TOKEN}"
AUTH=(-H "x-container-id: $CONTAINER_ID" -H "x-piphi-integration-token: $RUNTIME_TOKEN")

curl -fsS "$BASE_URL/health"
curl -fsS "${AUTH[@]}" "$BASE_URL/ui-config"
curl -fsS "${AUTH[@]}" -X POST "$BASE_URL/config" -H 'content-type: application/json' --data @config.json
curl -fsS "${AUTH[@]}" "$BASE_URL/entities"
