#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:4205}"
TOKEN="${PIPHI_INTEGRATION_INTERNAL_TOKEN:?set PIPHI_INTEGRATION_INTERNAL_TOKEN}"
AUTH="X-PiPhi-Integration-Token: ${TOKEN}"

curl -sS "$BASE_URL/health"
curl -sS "$BASE_URL/diagnostics" -H "$AUTH"
curl -sS "$BASE_URL/ui-config" -H "$AUTH"
curl -sS -X POST "$BASE_URL/config" -H "$AUTH" -H 'content-type: application/json' \
  --data @examples/config.json
curl -sS "$BASE_URL/entities" -H "$AUTH"
curl -sS -X POST "$BASE_URL/command" -H "$AUTH" -H 'content-type: application/json' \
  -d '{"contract_version":"automation.runtime.command.v1","command":"refresh","target":{"config_id":"home","device_id":"home:refuse"},"params":{},"capability":"device.refresh","capability_requirements":["device.refresh"]}'
