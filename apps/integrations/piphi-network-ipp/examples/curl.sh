#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8090}"
TOKEN="${PIPHI_INTEGRATION_INTERNAL_TOKEN:?set PIPHI_INTEGRATION_INTERNAL_TOKEN}"
AUTH=(-H "X-Container-Id: ${PIPHI_CONTAINER_ID:?set PIPHI_CONTAINER_ID}" -H "X-PiPhi-Integration-Token: $TOKEN")

curl -sS "$BASE_URL/health"
curl -sS "${AUTH[@]}" "$BASE_URL/diagnostics"
curl -sS "${AUTH[@]}" "$BASE_URL/ui-config"
curl -sS "${AUTH[@]}" -X POST "$BASE_URL/discover" -H 'content-type: application/json' -d '{"inputs":{}}'
curl -sS "${AUTH[@]}" -X POST "$BASE_URL/config" -H 'content-type: application/json' -d @config.json
curl -sS "${AUTH[@]}" "$BASE_URL/entities"
curl -sS "${AUTH[@]}" -X POST "$BASE_URL/command" -H 'content-type: application/json' -d @command.json
