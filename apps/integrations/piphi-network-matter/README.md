# PiPhi Matter integration

This package is the Core-facing parent for the managed Matter sidecar. The parent owns stable PiPhi entity/device projection, aliases, capability normalization, command policy, telemetry delivery, and restart reconciliation. The existing sidecar remains the sole owner of the Matter fabric, subscriptions, commissioning, protocol state, and command transport.

## Initial supported slice

- Commissioned endpoints project only clusters present in the authenticated snapshot: connectivity, On/Off, level, temperature, humidity, battery, contact, occupancy, and raw Matter illuminance. Only On/Off has mutating commands in this release.
- Stable entity IDs in the form `matter:<controller-identity-hash>:<encoded-node-id>:<endpoint-id>` so replacing a fabric cannot collide with the previous controller.
- `GET/POST /config`, `GET /entities`, `GET /state`, `POST /telemetry`, and `POST /command`.
- Authenticated `GET /ui-config` supplies Core's form for an already commissioned endpoint. Submit its read-only `controller_identity_hash` with the string `node_id` and integer `endpoint_id` from entity metadata. `POST /config` verifies all three against a fresh sidecar snapshot before saving the optional string `alias` and boolean `enabled`. Disabling removes the endpoint from `/entities` and signals `device.state_changed` with `current: { connected: false, removed: true }`. The same identity can re-enable it. Commissioning uses the separate routes below.
- Redacted `GET /diagnostics` and typed `GET /repairs` contracts for future PiPhi Core support workflows.
- Authenticated `GET /preflight` proxies controller, selected-interface, and IPv6 readiness without exposing addresses or credentials.
- Network-only commissioning plus an experimental, preflight-gated BLE/Wi-Fi provisioning API.
- Node removal revokes endpoint control durably before dispatch. Controller absence does not prove physical fabric removal.
- Confirmed backup quiesce/resume APIs let Core snapshot the sidecar volume while its exclusive fabric lease remains held.
- Authenticated sidecar snapshot and event polling.
- Cursor-expiry recovery by fetching a complete snapshot before resuming at the sidecar's latest cursor.
- Optional Core REST telemetry delivery using the Runtime/TestKit-compatible headers and payload.
- New and changed normalized entity state is pushed to Core automatically after snapshot reconciliation; delivery failures are reported separately from sidecar availability.
- Core's authenticated `/config` replay binds each endpoint to its saved integration and configuration UUIDs. Draft IDs never route events. A failed removal keeps its event ID across retries on subsequent polls so Core can deduplicate it.
- Authenticated `POST /deconfigure` accepts Core's `{ "config": ... }` wrapper and clears that endpoint's preferences, event binding and control. It requests endpoint-only cleanup via `DELETE /v1/configs/:nodeId/:endpointId`. Discovery remains visible without commands, including after restart. Explicit configuration restores control.
- A two-process regression harness proves authenticated parent-to-sidecar commands, Core telemetry delivery, explicit event-gap recovery, sidecar stream restart detection, and stable entity identity.

## Runtime configuration

| Variable | Purpose |
|---|---|
| `PIPHI_MATTER_SIDECAR_URL` | Required literal loopback HTTP origin with port, e.g. `http://127.0.0.1:8710`. |
| `PIPHI_MATTER_SIDECAR_TOKEN` | Required dedicated service credential; sent only as a sidecar Bearer token. |
| `PIPHI_MATTER_CONFIG_PATH` | Alias/config persistence path. |
| `PIPHI_MATTER_RECONCILE_INTERVAL_MS` | Event poll interval (minimum 250 ms). |
| `PIPHI_MATTER_ALLOW_CONTROL` | Opt in to negotiated On/Off mutations; disabled by default. |
| `PIPHI_TELEMETRY_ENDPOINT` | Optional PiPhi Core telemetry endpoint. |
| `PIPHI_EVENTS_ENDPOINT` | Optional override for `PIPHI_CORE_BASE_URL/api/v2/events/ingest`. |
| `PIPHI_CONTAINER_ID` | Required Core container UUID; must match the `X-Container-Id` header and saved bindings. |
| `PIPHI_INTEGRATION_ID` | Required Core installation UUID; must match saved bindings. |
| `PIPHI_INTEGRATION_INTERNAL_TOKEN` | Required Core runtime credential, distinct from the service token. |

Tokens and the sidecar URL are intentionally absent from public API responses. `/config` reports only whether authenticated sidecar access is configured.
Managed installation must provision the same high-entropy service credential to both processes.
Except for `/health`, the parent requires one `X-Container-Id` and one `X-PiPhi-Integration-Token`;
it rejects `Authorization`. Core delivery uses a separate loopback HTTP origin. Neither client follows redirects.
Draft `/config` requests validate only. Only Core's saved replay can persist a binding or enable commands.
Missing or foreign restored bindings stop startup before polling. Restore matching Core identities
and saved configuration before restarting; retain pending departure records.
Aliases and endpoint enablement are persisted against the hashed controller identity as well as
the node and endpoint IDs, preventing stale configuration from attaching to a replacement fabric.

## Commissioning and removal

The supported release accepts devices already reachable on Ethernet or Wi-Fi. Core first checks
`GET /preflight`, optionally lists `GET /commissioning/commissionables`, and then—only when the managed sidecar has commissioning explicitly enabled—submits the
write-only setup payload to `POST /commissioning/code` with `network_only: true`. Factory-reset Wi-Fi devices may use experimental
`POST /commissioning/wifi` only when preflight reports `ready_for_ble_wifi: true`; setup payload,
SSID, and password are write-only and discarded after the request.

Thread commissioning returns `410` and is deliberately outside this release. Thread credentials,
border-router selection, routing qualification, and physical profiles require a separate workstream.

`POST /nodes/:nodeId/decommission` requires the reviewed `controller_identity_hash`,
matching `confirm_node_id`, and `confirm_enrollment_id` if `GET /registry` shows an enrollment.
All endpoints must have matching Core records with one verified owner. An uncertain outcome
blocks reconfiguration across restarts. Repeating the request while pending checks inventory
only. A connected controller reporting absence yields `controller_absent: true` and
`physical_fabric_removal_confirmed: false`: upstream may have deleted only its local record.

Disabling or uninstalling the parent integration must not delete the sidecar volume or silently
decommission devices. To retire the controller, decommission reachable nodes first, take a final
backup if retention is required, stop the sidecar, and only then explicitly remove its persistent
volume. Reinstalling the parent against a retained sidecar preserves the controller fabric and
stable entity identities.

Before copying controller storage, Core must call `POST /backup/quiesce` with the explicit
confirmation, snapshot the complete sidecar volume, and call `POST /backup/resume` in a finally
path. A restore targets an empty volume and must never run concurrently with its source.

## Automation

- **Condition:** `switch_on == true|false`, using reconciled state no older than 60 seconds.
- **Trigger:** `device.state_changed`, emitted only for an actual post-discovery state transition.
- **Actions:** read-only `refresh`, plus opt-in `turn_on` and `turn_off`. Toggle is disabled.
  The parent rejects conflicting targets and commands not negotiated for the selected endpoint.
  Confirmation requires a fresh sidecar readback and a subsequent connected snapshot agreeing on
  the same controller, node, endpoint, and boolean OnOff value. A missing or conflicting observation
  returns HTTP 422 `matter_write_unconfirmed` with `retryable: false`. Inspect state before acting again.

Example command body:

```json
{"entity_id":"matter:<controller>:<node>:1","command":"turn_on"}
```

State changes automatically send normalized telemetry and the transition event to Core. A Core
delivery outage appears as `matter_core_delivery_failed` in `/repairs` without falsely marking the
Matter controller or device unavailable.

## Known limitations

The executable fixture coverage includes read-only level, temperature, humidity, battery, contact,
occupancy, and raw illuminance projection. It does not qualify those capabilities across physical
device profiles. Color, bridges, Thread, multi-admin sharing, broader physical-device qualification,
and Core-native UI remain out of scope. The marketplace quality tier remains `unrated`.

The required private-Core onboarding, repair, backup, and removal orchestration is specified in
[`docs/core-workflows.md`](docs/core-workflows.md), including acceptance cases and secret-handling
rules. That document is an implementation contract, not evidence that the private Core UI exists.

## Development

```bash
npm ci
npm run check
npm test
npm run test:coverage
npm run build
```

To qualify the exact OCI image before publishing it, build or pull the image and run:

```bash
docker build -t piphi-network-matter:candidate .
npm run qualify:release-image -- piphi-network-matter:candidate
```

The qualification runs the production parent image as its declared non-root user with a read-only
root filesystem, host networking, a bounded `/tmp` tmpfs, and a named `/app/data` volume. It uses an authenticated sidecar fixture, verifies
production Core and sidecar authentication, then removes and recreates the parent container and
proves health, entity identity, alias projection, and persisted configuration still hold. The
harness removes its container and volume on success, failure, or termination. See
[`docs/release.md`](docs/release.md) for the release gate and troubleshooting details.

This package does not import the Matter service's source and does not replace, rename, or supervise it.
The standard test command includes a real two-process parent/sidecar/Core harness. The coverage
command scopes measurement to parent production modules, enforces a 95% line threshold, and
currently reports 100% lines overall and per module.

Sidecar HTTP failures are reduced to stable parent error codes rather than forwarding upstream
response bodies. This gives Core actionable commissioning/recovery categories without risking
setup-payload or credential disclosure.
