# PiPhi Network Bermuda Presence

Selected-device BLE presence and deterministic room inference using PiPhi's
shared BLE gateway. This runtime **does not** import Bleak/BlueZ, open an
adapter, expose ambient devices as entities, or claim precise coordinates.

## Gateway contract

The runtime authenticates with `Authorization: Bearer <api_token>` and consumes:

- `PUT/DELETE /v1/ble/consumers/{consumer_id}`
- `GET /v1/ble/observations/{consumer_id}?after=<sequence>&limit=<n>`
- `GET /v1/ble/snapshot/{consumer_id}` for cursor-gap/restart recovery

Registration sends `piphi.ble.consumer.v1`, an explicit device-handle matcher,
scan mode, and bounded queue capacity. Observation pages contain `observations`,
`cursor`, `gap`, and `receiver_healthy`; HTTP 409 also means a cursor gap.
Snapshots add `topology_revision` and receiver health. Receiver-to-area topology
and calibration remain integration configuration rather than gateway authority.

Only `piphi.ble.observation.v1` data is accepted. Manufacturer and service data
must be bounded hex maps. Raw addresses, identity keys, tokens and advertisement
payloads are never emitted in diagnostics or telemetry.

## Presence semantics

- Only `selected_device_handles` become entities.
- Presence is `home`, `away`, or `unknown`; consider-home is bounded to 30–3600s.
- Gateway/receiver outage produces `unknown` with `coverage_degraded=true`, not
  a false `away` transition.
- Equal/older timestamps for a device/receiver pair are ignored. Stale replay
  cannot restore presence or an area.
- Area inference excludes stale, unhealthy, out-of-radius receivers. Switching
  requires a materially closer candidate for a configured number of samples;
  the state reports `area_switch_reason`.
- Raw and smoothed distances are RSSI-based **estimates**, not coordinates or
  measurements of physical path length. Reference power, attenuation, RSSI
  offset, radius, smoothing, and velocity guard are configurable.

## Configuration

Configure `gateway_url`, `api_token`, `consumer_id`, a nonempty
`selected_device_handles` list and receiver-to-area topology. Outside loopback
development, use a trusted HTTPS endpoint. The default HTTP gateway listener
needs TLS termination for connections from another container.

Before setup, have the gateway operator add the exact `consumer_id` to
`PIPHI_BLE_CONSUMER_TOKEN_SHA256`. Use a dedicated random bearer token,
separate from Core's runtime credentials (16–256 printable ASCII characters
excluding spaces and commas). Set `token_sha256` to the lowercase
SHA-256 hex digest of the UTF-8 `api_token` without a prefix or newline.
Set `device_handles` to the approved opaque handles for this configuration
and leave `allow_active` false. Start the gateway with the updated environment
before configuring Bermuda. The [gateway provisioning guide](../../services/piphi-ble-gateway-sidecar/README.md#consumer-api)
describes the JSON format. Installing the gateway alone does not grant access.

Configuration is transactional: initial gateway registration and snapshot
recovery must succeed before the entry replaces an existing configuration.
Already configured entries degrade to `unknown` during later outages and recover
without emitting a false departure.

## Installation and removal

Install the OCI package through PiPhi after the managed BLE gateway is healthy.
Use `/ui-config` to select opaque device handles, map receivers to areas, and set
the bounded presence, smoothing, calibration, radius, and hysteresis options.
Setup validates the gateway before committing the entry.

Remove the configuration through PiPhi before uninstalling the image. Removal
cancels polling, unregisters the gateway consumer, closes the client, and removes
the selected-device entities and runtime state.

## Automation

The integration exposes the idempotent `refresh` action and `state_matches`
condition. It emits `presence.arrived`, `presence.left`, and
`runtime.config.applied`; transition events are deduplicated by the inference
state machine. No adapter-control or observation-injection action exists.

## Troubleshooting and limitations

- `presence=unknown` with `coverage_degraded=true` indicates unhealthy or stale
  receiver coverage; it is intentionally not converted to `away`.
- Ensure each selected handle is explicitly authorized and every receiver has a
  stable area mapping. Equal or older receiver timestamps are ignored.
- Distance is an RSSI-derived estimate. Walls, body occlusion, radio orientation,
  and calibration affect it; precise coordinates are not supported.
- Private-address resolution is a gateway responsibility. When the gateway keeps
  one opaque handle stable across rotating addresses, this runtime keeps one
  stable entity ID; it never receives raw identity keys or claims to resolve
  private addresses itself. Remote receiver provisioning is out of scope.

## Run and validate

The packaged API and health check use `PORT` (default `4206`). Only
`PIPHI_RUNTIME_MODE=managed` with `PIPHI_RUNTIME_NETWORK_MODE=host` binds
to `127.0.0.1`; bridge and standalone launches bind to `0.0.0.0`.
Core retains the state and ledger mount at `/var/lib/piphi/bermuda-presence`.
Managed `/config/sync` replay requires the Core-issued token and matching
`X-Container-Id` and snapshot identity. `/health` remains public.

On `bermuda.storage_unavailable`, pause replacement and stop all writers.
Inspect the predecessor's mount at `/var/lib/piphi/bermuda-presence` and
verify a private offline backup of `state.json` and the SQLite ledger,
including side files. Core reuses the original source. Repair private access
there for UID/GID `10001:10001`; restore verified files there if damaged.
Before retrying, verify reads and a disposable create/rename/delete as that
worker. Check the same mount after replacement, authenticated replay and a
restored last-seen time with unknown presence and no room until fresh data.

```bash
pdm install -G dev
pdm run uvicorn piphi_network_bermuda_presence.main:app --reload --port 4206
pdm run pytest
pdm run ruff check src tests
pdm run mypy
pdm run pip-audit --ignore-vuln PYSEC-2026-1845
pdm run python scripts/validate.py
docker build -t ghcr.io/piphi-io/piphi-network-bermuda-presence:0.2.3 .
```

The audit exemption is limited to the TestKit-constrained, development-only
pytest 8 dependency; pytest is not installed in the runtime image. Remove the
exemption when `piphi-runtime-testkit-python` supports pytest 9.

## Portability

The gateway HTTP client and inference engine are platform-neutral Python and
have no Linux-only imports. The current manifest advertises Linux only because
this package's release artifact is an OCI Linux image; no package-local Windows
installer or Windows runtime artifact exists. Running the Python entry point on
Windows should be technically possible but is not a qualified/distributed
platform and is therefore intentionally not advertised.

## Quality and release status

Version 0.2.3 is a Bronze quality candidate. `quality-scale.yaml` records the
Home Assistant IQS mapping and evidence. Package metadata requests full CI
(tests, lint, typing, validation, dependency audit, and OCI build); marketplace
rollout remains independently governed and starts at zero. This package-local
evidence is not Home Assistant certification and does not promote marketplace
governance. Physical gateway, radio, private-address resolution, and measured
room-transition qualification remain unverified.
