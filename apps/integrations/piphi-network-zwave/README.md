# PiPhi Network Z-Wave

Homeowner-facing Z-Wave runtime backed by the managed
`piphi-zwave-js-sidecar`. The sidecar owns the serial controller and Z-Wave JS
driver; this parent integration owns stable node/endpoint entities, normalized
state, safe controls, replay reconciliation, and Core delivery.

## Implemented boundary

- Authenticated `piphi.zwave.snapshot.v1` reconciliation and bounded
  `piphi.zwave.event.v1` replay.
- Automatic recovery after sidecar outages, replay gaps, or stream restarts.
- Stable entities include the full SHA-256 network/controller fingerprint plus
  node fingerprint and endpoint; each value carries its own stable hash.
- Transactional configure/reconfigure, durable restart restoration, last-good
  state during bounded dependency backoff, and explicit stale/degraded health.
- Switch, level, lock, thermostat, sensor, meter, and battery normalization.
- Controls only for metadata-declared writable, non-secret values, with type,
  range, and state validation.
- No arbitrary driver calls, raw serial/NVM access, full DSKs, network keys, or
  unrestricted value writes.

The sidecar supplies commissioning, exclusion, failed-node reconciliation
and controller memory (NVM) backup. **NVM restore is disabled**: the legacy
route returns HTTP 501. Restarting from saved configuration does not restore
controller memory. Physical security-class negotiation, radio behavior,
controllers, devices and firmware remain unverified.

## Development

```bash
pdm install --check
pdm run pytest
pdm run python scripts/validate.py
```

Run the sidecar on port `4211`, set the same long random token in
`PIPHI_ZWAVE_SIDECAR_TOKEN` for both processes, then start the parent:

```bash
pdm run uvicorn piphi_network_zwave.main:app --host 127.0.0.1 --port 4221
```

Only `GET /health` is public. In every mode Core must provision
`PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN` before operational
requests or restart recovery. Each saved record must match the provisioned
container and identify the same controller and network by their saved hashes.
If any record has missing or conflicting identities, startup skips the entire
store before contacting the sidecar. Verify the controller and network, then
explicitly reapply the configuration through Core.
Startup reads the complete store without rewriting it, so a failed controller
probe leaves the original file available for a later retry.

## Runtime routes

The parent exposes the standard PiPhi health, diagnostics, discovery,
configuration, entities, state, events, telemetry, command, and contract routes.
See [`docs/contract.md`](docs/contract.md) for the parent/sidecar boundary and
[`docs/privacy.md`](docs/privacy.md) for data handling and runtime requirements.

## Container

Provision both processes with the same dedicated sidecar token, distinct
from their Core credentials. The sidecar requires an absolute, private,
durable `PIPHI_ZWAVE_STATE_DIR`. This example shares the sidecar's network
namespace so the parent can reach it on loopback. If local host access is
needed, publish `127.0.0.1:4221:4221` when creating the sidecar container.
Keep port `4211` private. Separate bridge containers do not share loopback.

Mount the same private parent data volume on every restart. The container
user (UID `10001`) needs read and write access to `/app/data`. It holds the
configuration and write reservations. Replacing it can bypass protection
against repeating an unresolved write. Use a new volume only for a new
installation. For recovery, see [write reconciliation](docs/contract.md).

```bash
docker build -t ghcr.io/piphi-io/piphi-network-zwave:0.4.0 .
docker run --rm --network container:piphi-zwave-js-sidecar \
  --mount type=volume,source=piphi-zwave-parent-data,target=/app/data \
  -e PIPHI_CONTAINER_ID -e PIPHI_INTEGRATION_INTERNAL_TOKEN \
  -e PIPHI_ZWAVE_SIDECAR_URL=http://127.0.0.1:4211 \
  -e PIPHI_ZWAVE_SIDECAR_TOKEN \
  ghcr.io/piphi-io/piphi-network-zwave:0.4.0
```
