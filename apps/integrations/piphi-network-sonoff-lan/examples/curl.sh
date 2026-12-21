#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:4202}"

curl -sS "$BASE_URL/health"
auth=(-H "X-PiPhi-Integration-Token: ${PIPHI_INTEGRATION_INTERNAL_TOKEN:?Core runtime token is required}" -H "X-Container-Id: ${PIPHI_CONTAINER_ID:?Core container ID is required}")
curl -sS "${auth[@]}" "$BASE_URL/diagnostics"
curl -sS "${auth[@]}" "$BASE_URL/ui-config"
curl -sS "${auth[@]}" -X POST "$BASE_URL/discover" -H 'content-type: application/json' -d '{"inputs":{"host":"127.0.0.1"}}'
curl -sS "${auth[@]}" -X POST "$BASE_URL/config" -H 'content-type: application/json' -d '{"id":"demo-device","host":"127.0.0.1","diy_device_id":"100000140e","alias":"Demo Device"}'
curl -sS "${auth[@]}" "$BASE_URL/entities"
curl -sS "${auth[@]}" -X POST "$BASE_URL/command" -H 'content-type: application/json' -d '{"contract_version":"automation.runtime.command.v1","command":"refresh","target":{"config_id":"demo-device","device_id":"demo-device"},"params":{},"capability":"device.refresh","capability_requirements":["device.refresh"]}'
