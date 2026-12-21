# PiPhi Network Passive BLE Monitor

Read-only BTHome v2 integration for the authenticated PiPhi BLE gateway v1 API. The integration never owns an adapter, imports Bleak/BlueZ, receives a raw address or name, or exposes an ambient device inventory. A user must explicitly configure an opaque gateway `device_handle`.

## Supported slice

- Authenticated BTHome v2 battery, temperature, and humidity objects, including optional encrypted advertisements mediated by the gateway
- RSSI supplied by `piphi.ble.observation.v1`
- Packet-ID deduplication and malformed-packet isolation
- Ordered cursors, bounded pages/backoff, snapshot resync, and replay-safe restart behavior
- Separate `receiver_healthy`, `observation_fresh`, and `sensor_available` state
- Last good measurements retained with `last_measurement_at` and `measurement_age_seconds`

Arbitrary vendor formats, active BLE sessions, GATT, and raw payload diagnostics are deliberately excluded. An encrypted BTHome bind key is accepted only as a secret; the sidecar decrypts the scoped advertisement while it still has the nonce identity, and neither runtime persists or diagnoses the plaintext key.

## Configuration

```json
{
  "id": "living-room-bthome",
  "gateway_url": "https://ble-gateway.local:4210",
  "gateway_token": "REPLACE_WITH_RANDOM_CONSUMER_TOKEN",
  "device_handle": "ble_c7f2a1b9000000000000000000000000",
  "bind_key": "00112233445566778899aabbccddeeff",
  "alias": "Living room sensor",
  "poll_interval_seconds": 10,
  "stale_after_seconds": 180
}
```

The configured token is a per-consumer capability credential used for registration,
reads, snapshots, and deletion; it grants no gateway-wide administration. It is
never returned in entities, telemetry, events, health, or diagnostics. Registration
requests only the configured handle and BTHome service UUID.
`bind_key` is optional, must be exactly 16 bytes encoded as hexadecimal, and is recursively redacted with the gateway token.

Configuration is committed only after gateway registration and a bounded
snapshot succeed. Reusing the same stable configuration ID updates that entry
rather than creating a duplicate.

## Installation and removal

Version `0.4.1` requests automatic installation of
`piphi-ble-gateway-sidecar >=0.4.0,<0.5.0`. Installation alone does not
provision consumer access. Use a trusted HTTPS gateway endpoint; HTTP is
accepted only on loopback, which normally does not reach another container.
The gateway defaults to plain HTTP on port 4210. Non-loopback connections
require trusted TLS termination in front of that listener.
The parent does not need host Bluetooth or D-Bus access.

Before setup, the gateway operator needs the exact stable runtime configuration
ID. The consumer ID is `pbm-` followed by the first 32 lowercase hexadecimal
characters of SHA-256 over that ID's UTF-8 bytes. Provision both this ID and
the same ID with `-probe` appended in the gateway's
`PIPHI_BLE_CONSUMER_TOKEN_SHA256` JSON allowlist. Each entry is an object:
`token_sha256` is the lowercase SHA-256 hex digest of the UTF-8 gateway token
without the `Bearer ` prefix or a newline, and `device_handles` is a list
containing only the approved `device_handle` (`ble_` plus 32 lowercase hex
digits). Both IDs use the same high-entropy token dedicated to this configuration
(16–256 printable ASCII characters excluding spaces and commas). Never use a
Core runtime token. Use passive scanning: omit `allow_active` or set it to
boolean `false`. Digest-only entries and service UUIDs alone are insufficient.

For `living-room-bthome`, replace both digest placeholders and both example
handles before setting the gateway environment and restarting the gateway:

```json
{
  "pbm-558869c2257544057740815a5fcba338": {"token_sha256":"<64 lowercase hex digits>","device_handles":["ble_c7f2a1b9000000000000000000000000"]},
  "pbm-558869c2257544057740815a5fcba338-probe": {"token_sha256":"<64 lowercase hex digits>","device_handles":["ble_c7f2a1b9000000000000000000000000"]}
}
```

The operator supplies this mapping separately from Core service discovery.
The probe checks access and is removed before permanent registration.
If either entry, the approved handle, or the stable ID is unavailable, setup
is blocked. Adapter power and rfkill state remain under host operator control.

Install the OCI package through PiPhi, ensure the managed BLE gateway is healthy,
then use `/ui-config` to enter the gateway URL, per-consumer token, opaque device
handle, polling interval, and stale timeout. Setup verifies registration before
the entry is stored.

Remove the configuration through PiPhi before uninstalling the image. Removal
unregisters the gateway consumer, stops polling, closes the HTTP client, and
removes runtime state. If the gateway is temporarily unavailable, local cleanup
still completes and the failed remote deletion is logged without exposing the
token.

The packaged API and health check use `PORT` (default `4204`). Only
`PIPHI_RUNTIME_MODE=managed` with `PIPHI_RUNTIME_NETWORK_MODE=host` binds
to `127.0.0.1`; bridge and standalone launches bind to `0.0.0.0`.
The BLE gateway uses its own URL and port.
Managed `/config/sync` replay requires the Core-issued token and matching
`X-Container-Id` and snapshot identity. `/health` remains public.

Fresh managed installs use the dedicated Docker volume
`piphi-network-passive-ble-monitor-data` at `/var/lib/piphi/passive-ble` for
the last-good checkpoint and automation ledger. Docker initializes an empty
volume from the image directory (UID/GID `65532`, mode `0700`). The root
filesystem stays read-only. On replacement Core reuses the inspected mount,
including an existing `/var/lib/piphi/passive-ble-monitor` bind at this destination.
On Core restart, configurations are rehydrated transactionally and the persisted
last-good state is restored as stale until a live advertisement arrives.

### Recovering a legacy bind or named volume

On `passive_ble.storage_unavailable`, managed startup blocks replay and
polling. Changing the manifest volume name will not redirect replacement:
Core reuses the inspected predecessor mount.

1. Pause Core retries, stop both runtimes and keep the predecessor container.
   Run `docker inspect --format '{{json .Mounts}}' "$PREDECESSOR"` and locate
   `/var/lib/piphi/passive-ble`. Record `RW` and the original volume `Name`
   or bind `Source`. Never substitute Docker's internal volume path.
2. With writers stopped, privately back up the whole mount with metadata,
   including `state.json`, `automation-actions.sqlite3` and SQLite side files.
   Verify checksums against the original and check the JSON and SQLite
   `PRAGMA integrity_check` on a copy. Retain the backup through verification.
3. Ask the storage administrator to repair the **original** bind directory or
   named volume offline. Restore its read/write mount policy and private access
   for UID/GID `65532:65532` (directory `0700`, checkpoint `0600`). This worker
   must be able to traverse the directory, create and replace files, and read
   and write the ledger. Limit repairs to this integration's files. Restore
   damaged files from a verified backup at the same location.
4. As `65532:65532` in an offline maintenance container with that mount,
   read the checkpoint and ledger, then create, rename and delete a unique
   disposable file beside them. Verify the original checksums. Keep the
   runtime stopped if any check fails.
5. Retry through Core and confirm the same volume name or bind source with
   `RW=true`. Check `/health` and the authenticated `/config/sync` generation.
   Before any fresh advertisement, compare the saved `last_measurement_at` and
   measurement in authenticated `/state` with the checkpoint for that device.
   `observation_fresh` and `sensor_available` should be false. A replayed
   entity name alone does not demonstrate checkpoint recovery.

## Automation

The integration exposes the idempotent `refresh` action and the `state_matches`
condition. `runtime.config.applied` is the only public behavior event in the
current slice; no measurement-change trigger is advertised. Refresh failures are
reported as action failures rather than fabricated sensor updates.

## Troubleshooting and limitations

- `receiver_healthy=false` means the gateway path is degraded;
  `sensor_available=false` means no fresh usable measurement is available.
- Cursor gaps trigger a bounded snapshot resync. Replay warms state but never
  counts as a live observation.
- Verify that the configured handle is opaque, the token is scoped to this
  consumer, and the advertiser includes authenticated BTHome v2 service data.
- Only battery, temperature, humidity, and RSSI are currently supported. Other
  BTHome measurements remain unadvertised until authoritative fixtures and
  capability negotiation cover them.
- A shared adapter has one effective scan plan. Other host BLE software can
  change BlueZ discovery state or consume radio time, reducing observation
  reliability; no room, device model, radio, antenna, or adapter has been
  physically qualified by this software-only workstream.
- `/health` is the sole public route. Every other runtime route requires Core's
  internal token; gateway calls independently require the scoped bearer token.

## Runtime and portability

The HTTP consumer is pure async Python/httpx and has no OS-specific imports, so source execution is platform-neutral. The manifest remains Linux-only because this repository currently publishes only Linux OCI images (`linux/amd64` and `linux/arm64`); it has no native Windows runtime artifact. Windows can be declared once root release metadata can build and qualify one. The gateway may run elsewhere on the network.

## Validation

```bash
PDM_IGNORE_ACTIVE_VENV=1 pdm install -G dev
PDM_IGNORE_ACTIVE_VENV=1 pdm run pytest
PDM_IGNORE_ACTIVE_VENV=1 pdm run python scripts/validate.py
docker build -t ghcr.io/piphi-io/piphi-network-passive-ble-monitor:0.4.1 .
```

`piphi-app.json` opts this package into full CI, dependency audit, tests, package validation, and portable Linux image builds. `capability-catalog.json` is the machine-readable capability inventory.

## Gateway v1 assumptions

- Bearer authentication is required for every request; the same per-consumer capability token authorizes registration and reads without granting gateway administration.
- Pages use `{observations, cursor, gap, receiver_healthy}`; snapshots additionally report receiver topology/health metadata.
- Sequence numbers are monotonic. HTTP 409 or `gap: true` triggers snapshot resync; numeric jumps alone do not, because sequences may be gateway-global.
- Snapshot observations are marked `replayed`; this consumer also treats the entire snapshot as non-live.
- Hex maps are bounded to 32 entries and 255 bytes per value.
- Matcher categories must be conjunctive: the device-handle and BTHome UUID scopes together define the authorized stream. The consumer still drops any non-matching handle and non-BTHome service data defensively.
- Poll and snapshot pages must report `receiver_healthy`; absence is treated as unhealthy rather than guessed healthy.
