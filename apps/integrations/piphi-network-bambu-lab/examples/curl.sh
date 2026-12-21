#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:4203}"

curl -fsS "$BASE_URL/health"
: "${PIPHI_INTEGRATION_INTERNAL_TOKEN:?Set the runtime token for authenticated reads}"
: "${PIPHI_CONTAINER_ID:?Set the Core container ID}"
for path in diagnostics ui-config entities; do
  printf 'X-Container-Id: %s\nX-PiPhi-Integration-Token: %s\n' "$PIPHI_CONTAINER_ID" "$PIPHI_INTEGRATION_INTERNAL_TOKEN" |
    curl -fsS -H @- "$BASE_URL/$path"
done
# Configuration and refresh are separate operations. See docs/contract.md.
