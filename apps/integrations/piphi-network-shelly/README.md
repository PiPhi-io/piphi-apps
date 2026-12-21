# Shelly Gen2+ for PiPhi Network

Local integration for mains-powered Shelly Gen2, Gen3, and Gen4 devices. It discovers devices over mDNS or accepts a manual local host. It reads status and accepts push updates on a verified WebSocket, checking the device MAC before and after HTTP configuration reads.

## Bounded v1

Implemented static components:

- `switch:N`: on/off, power, voltage, current, energy, temperature, and explicitly allowlisted `Switch.Set`;
- `input:N`: state and deduplicated input events;
- `pm1:N`, `em1:N`, and `em:N`: available electrical telemetry.

Component IDs `200-299` and every unknown type are excluded. Gen1/CoIoT, battery sleepers, covers, lights, climate, cameras, scripts, virtual components, BLE proxy/range extender, OTA, and arbitrary RPC are not reachable. See `capability-matrix.json` for the machine-readable contract.

Writes are disabled until their channel appears in `allowed_switches`. `set_switch` shares one 15-second deadline across lock acquisition, identity checks, dispatch, and confirmation on the same WebSocket. Unknown outcomes are not automatically retried.

## Configuration

Core provisions `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`.
Only `/health` is public. Every other route requires exactly one matching
`X-Container-Id` and one `X-PiPhi-Integration-Token` header in all modes.
Any `container_id` or `containerId` in the query or body must also match.
Both spellings may appear together. Only current authorized Core rows can
activate devices or set the configuration generation on restart. If Core
denies or cannot deliver them, the runtime waits for authenticated configuration.

- `host` and `port`: local target; DNS answers must all be private/link-local and are pinned per connection;
- `scheme`: `http` or certificate-validating `https`;
- `password`: optional Shelly digest password (username is always `admin`);
- `custom_ca_path`: optional mounted CA under `/app/certs`;
- `allowed_switches`: explicit writable channel IDs;
- reconciliation and stale thresholds.

No password, CA body, raw host, SSID, or runtime token is exposed in state, events, telemetry, or diagnostics. Diagnostics use host/config fingerprints.

## Development

```bash
pdm lock -G dev
pdm install -G dev --check
pdm run ruff check src tests
pdm run pytest --cov=piphi_network_shelly --cov-fail-under=80
pdm run python scripts/validate.py
npx --yes @piphi-network/cli@0.6.0 validate -C .
npx --yes @piphi-network/cli@0.6.0 inspect -C .
npx --yes @piphi-network/cli@0.6.0 publish-check -C .
```

## Container

The image runs as UID/GID `10001`, drops every Linux capability, enables `no-new-privileges`, and is declared read-only. Only `/app/data` is writable for the idempotency ledger; `/app/certs` is a read-only optional CA mount.

Physical model/firmware qualification is separate from protocol-fake and frozen-fixture evidence. Marketplace governance remains draft, 0% rollout, active, unrated, and unverified until that evidence and an immutable release exist. Research and scaffold revisions are recorded in `docs/provenance.md`.
