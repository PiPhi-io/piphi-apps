# PiPhi BLE Gateway Sidecar

Cross-platform BLE observation transport for PiPhi integrations. Production scanning uses continuous
`BleakScanner` detection callbacks: BlueZ through Bleak on Linux and WinRT through Bleak on Windows.
Linux-specific D-Bus diagnostics and recovery are optional capability adapters and are never imported
or required by the Windows path.

## Implemented boundary

- Versioned `piphi.ble.observation.v1` envelopes with opaque, persisted-secret-keyed device handles.
- No raw MAC address or device name in observations, checkpoints, health, diagnostics, or errors.
- Bounded matcher registration and deterministic `active > auto > passive` scan arbitration.
- Isolated bounded consumer queues with coalescing/drop counters, snapshots, and bounded replay.
- Deduplication, out-of-order rejection, clean scanner restart, and age-checked marked restart replay.
- Linux-only BlueZ Adapter1/rfkill diagnostics and supervised recovery behind an optional capability adapter; WinRT never imports D-Bus.
- Scoped in-memory BTHome bind-key mediation. Authenticated plaintext is delivered only to the matching consumer and keys never enter checkpoints or diagnostics.
- Deterministic fake scanner and fake D-Bus transports for lifecycle, recovery, malformed-input, queue-pressure, and encryption simulation.

Remote receivers, private/rotating identity resolution, GATT, pairing, and destructive host controls are
not implemented. The capability catalog records those as planned or excluded rather than advertising them.

## Runtime authority

Provision `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN` together
for the gateway service. Core requests must include the matching `X-Container-Id`
and `X-PiPhi-Integration-Token` once each. A parent container cannot substitute
its identity. Without an authority pair the gateway stays unready and skips
configuration restore and scanner startup.

## Consumer API

Configure `PIPHI_BLE_HANDLE_KEY_PATH` and `PIPHI_BLE_CHECKPOINT_PATH` on a
persistent, access-controlled path. Provision each integration with a distinct,
high-entropy bearer token and only the opaque handles it is allowed to select.
Before startup, the operator must set `PIPHI_BLE_CONSUMER_TOKEN_SHA256` on
the gateway. Core service discovery does not supply this JSON object. Each
exact consumer ID maps to `token_sha256` (lowercase SHA-256 hex over the
UTF-8 bearer token without prefix or newline), `device_handles` (1–128
approved `ble_` handles, each followed by 32 lowercase hex digits), and
optional boolean `allow_active` (default `false`). Use a high-entropy token
of 16–256 printable ASCII characters excluding spaces and commas. Never
use a Core runtime token. Digest-only entries, missing scopes, and wildcard
handles are denied. Restart the service after changing its environment.

For Passive BLE Monitor, use `pbm-` plus the first 32 lowercase hex digits of
SHA-256 over the exact stable runtime configuration ID's UTF-8 bytes. Add
both this permanent ID and its `-probe` ID with the same dedicated token
digest and single approved handle. For `living-room-bthome`, replace both
digest placeholders and both example handles before use:

```json
{
  "pbm-558869c2257544057740815a5fcba338": {"token_sha256":"<64 lowercase hex digits>","device_handles":["ble_c7f2a1b9000000000000000000000000"]},
  "pbm-558869c2257544057740815a5fcba338-probe": {"token_sha256":"<64 lowercase hex digits>","device_handles":["ble_c7f2a1b9000000000000000000000000"]}
}
```

Setup requires the stable ID, token, and opaque handle from a trusted
operator. The monitor probes, unregisters the probe, then registers its
permanent ID. Use trusted HTTPS termination for non-loopback connections;
the gateway's own listener is HTTP. Neither ID needs active scanning.

- `PUT /v1/ble/consumers/{consumer_id}` — consumer-token registration with a
  bounded manufacturer/service/device-handle matcher, scan mode, and queue capacity.
- `DELETE /v1/ble/consumers/{consumer_id}` — consumer-authorized removal.
- `GET /v1/ble/observations/{consumer_id}?after=&limit=` — consumer-authorized bounded replay.
- `GET /v1/ble/snapshot/{consumer_id}` — latest matching observations.
- `GET /health` — the sole public route, including dependency-aware readiness.
- `GET /diagnostics` — Core-authenticated scanner/backend/receiver/queue health and counters.

Every registration must name a nonempty subset of approved handles. UUID
and manufacturer filters can only narrow this selection. Passive is the
default; `active` and `auto` both require explicit `allow_active: true`
because Bleak maps `auto` to active scanning. Scan mode is adapter-wide.
Changing a matcher or bind key discards queued samples and snapshots. Only
matched frames are checkpointed, encrypted for the same consumer, token,
matcher and bind-key scope. The gateway authenticates the entire checkpoint,
including the receiver, timestamp and cursor, before restoring it. Older
checkpoints without an authenticated index are ignored.

On Linux, passive scanning requires BlueZ AdvertisementMonitor1 support.
The gateway uses at most 32 distinct nonempty BlueZ patterns across passive
registrations. It matches company IDs at the start of manufacturer data or
service UUIDs at the start of service data and UUID lists. Handle-only
presence uses BTHome (`0xfcd2`), Eddystone (`0xfeaa`) and iBeacon prefixes.
Other handle-only advertisements and UUIDs later in a list may not be seen.
Every delivered frame still has to pass the full authorized matcher.
Passive startup never falls back to active discovery. A failed scanner
start returns HTTP 503; retry registration after the adapter is available.

## Platforms and packaging

Linux remains the OCI release target. The same namespaced release also publishes a
platform-neutral Python wheel, qualified on `windows-latest`, for the manifest's
Windows proxy runtime. Installing that wheel provides the supervised
`piphi_ble_gateway_sidecar` executable and lets Bleak select WinRT without D-Bus.

## Installation and removal

PiPhi installs the Linux OCI image as a singleton platform service on a private
application network shared with compatible parents. Select the approved adapter
(or `default`), mount `/var/lib/piphi/ble-gateway`, the system bus socket
read-only, and `/sys/class/rfkill` read-only. The image runs as UID/GID `65532`
with a read-only root filesystem; the persistent directory must be owned by that
identity and mode `0700`. No privileged container, host network, blanket `/dev`,
or broad capability grant is required. Windows installs the wheel from the matching
GitHub release and supervises the `piphi_ble_gateway_sidecar` entry point.

BlueZ mediation uses `GetManagedObjects` to read Adapter1 health. Grant UID
`65532` read access and the ordinary discovery calls Bleak requires, not
adapter power control. Keep the sidecar port on the private network.

Before removal, deconfigure parent consumers so their registrations are deleted.
Then stop the supervised process and remove the container or wheel. The handle
key and checkpoint may be deleted when stable handles and restart replay are no
longer needed; neither file contains raw Bluetooth addresses.

## Automation

The service exposes the idempotent `refresh` action. Runtime configuration and
command audit events are `runtime.config.applied`, `runtime.config.removed`, and
`runtime.command.received`. It defines no user automation conditions or BLE
device triggers; parent integrations own device semantics.

## Troubleshooting and limitations

- `adapter_powered=false` or an rfkill flag requires host operator attention.
  The gateway never changes power or rfkill state.
- The supervisor retries stopped or failed plans for existing authorized
  consumers after the configured adapter or BlueZ daemon returns. A passive
  monitor need not set the BlueZ `Discovering` flag.
- Remote receivers, rotating/private identity resolution, pairing, connection
  slots, and GATT are not part of this release.
- Diagnostics intentionally omit addresses, names, keys, raw advertisements,
  and the D-Bus object tree.
- BlueZ discovery is host-global. Multiple consumers are arbitrated to one
  effective scan mode (`active > auto > passive`), but unrelated host BLE
  software can contend for discovery and radio airtime. This can delay or drop
  advertisements. The tests simulate transport behavior; they do not qualify a
  physical adapter, antenna, device model, room, range, or RF environment.

## Validate

```bash
pdm install -G dev --check
pdm run pytest
pdm run python scripts/validate.py
pdm export --prod --output /tmp/piphi-ble-gateway-sidecar-requirements.txt
pdm run pip-audit --disable-pip -r /tmp/piphi-ble-gateway-sidecar-requirements.txt
docker build -t ghcr.io/piphi-io/piphi-ble-gateway-sidecar:0.4.0 .
```

Deterministic fake-D-Bus evidence covers configured-adapter power loss,
disappearance, reappearance, retryable scanner startup, and least-privilege
recovery. Physical hardware evidence remains useful compatibility input, not a
release or quality-tier gate.
