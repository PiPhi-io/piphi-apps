# PiPhi Network Zigbee

Generic Zigbee integration runtime for PiPhi Network. It uses the shared
Zigbee2MQTT sidecar for coordinator setup and bridge supervision, then exposes
Zigbee devices as PiPhi entities.

## Run locally

```bash
pdm install -G dev
ZIGBEE2MQTT_SIDECAR_URL=http://127.0.0.1:8720 pdm run uvicorn piphi_network_zigbee.main:app --reload --port 8730
pdm run pytest
pdm run python scripts/validate.py
```

The packaged API and health check use `PORT` (default `8730`). Only
`PIPHI_RUNTIME_MODE=managed` with `PIPHI_RUNTIME_NETWORK_MODE=host` binds
to `127.0.0.1`; bridge and standalone launches bind to `0.0.0.0`.
The sidecar and MQTT broker use their own ports.
Managed `/config/sync` replay requires the Core-issued token and matching
`X-Container-Id` and snapshot identity. `/health` remains public.

The runtime exposes the common PiPhi runtime route contract:

- `GET /health`
- `GET /diagnostics`
- `POST /discover`
- `POST /config`
- `POST /config/sync`
- `POST /deconfigure`
- `POST /deconfigure/{config_id}`
- `GET /state`
- `GET /contract`
- `GET /entities`
- `GET /events`
- `POST /events/example` and `POST /events/device/{config_id}/example` return `410 Gone`
- `POST /command`

## Sidecar Dependency

This integration declares a required shared service:

- `piphi.service.zigbee2mqtt-sidecar`
- `piphi.service.mqtt-broker`

PiPhi Core should install/reuse those services before installing this runtime. The
integration discovers Zigbee2MQTT device definitions when the sidecar exposes
them, and it also accepts Zigbee2MQTT device objects through `/discover` inputs
for setup flows.

The managed candidate pairs parent `0.1.14` with sidecar `>=0.1.28,<1.0.0`.
Core supplies separate internal tokens for each worker. Managed discovery,
subscriptions and commands require `PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN` and an
exact match to Core's `ZIGBEE2MQTT_SIDECAR_URL`. Managed workers use this
injected address instead of saved discovery URLs, including after a port or
network change. Missing bindings block requests. Only `/health` is public in production.

## MQTT Runtime

Configured devices publish commands through Zigbee2MQTT topics:

Use a single MQTT topic level for the friendly name, such as `kitchen_lamp`.
Rename hierarchical names like `kitchen/lamp` in Zigbee2MQTT before importing.
Legacy unsupported topics are skipped so other devices continue polling.

- `POST /command` with `set_state`, `set_brightness`, or `set_color_temperature` publishes to `<base_topic>/<friendly_name>/set`
- `POST /command` with `refresh` publishes a read request to `<base_topic>/<friendly_name>/get`
- `GET /state?refresh=true` polls the sidecar journal for new reports. Retained messages and history at startup, after gaps, or after topic ownership changes are excluded from live state.
- the runtime also keeps a background MQTT subscriber for configured devices and their `<base_topic>/<friendly_name>/availability` topics

Zigbee2MQTT `last_seen` dates device contact. With `cache_state`, a new
message can include older properties. Neither a report timestamp nor a
journal sequence dates those properties. The current sidecar supplies no
independent per-property measurement times, so reports update local state
without exporting measurements. Export requires a source observation binding
the exact published property and value to a fresh measurement time.

IEEE address is the physical identity. Endpoint IDs are appended to it for
stable endpoint entities; friendly names remain routing metadata and may change.
Composite exposes are retained in metadata, but only mapped capabilities are
advertised. Controls are disabled by default and require a per-device command
allowlist, a unique writable property, single-target dispatch, explicit user
confirmation and the runtime idempotency ledger. Zigbee2MQTT defaults to
[optimistic updates and state caching](https://www.zigbee2mqtt.io/guide/configuration/all-settings.html).
A matching report after broker acknowledgement can therefore be an echo or a
cached value. Live writes return HTTP 202 with `ok: false`, `effect_state:
unknown` and `retryable: false` when physical confirmation is unavailable.
The response includes validated publication and matching report facts when
available. Do not resend an uncertain write.

Parent configuration and subscription intent are atomically persisted in the
private `/var/lib/piphi` volume and restored before polling resumes. Last-good
device state remains visible during dependency loss but is marked unavailable;
repeated transitions are deduplicated.

### Local forget and re-enrollment

`POST /deconfigure` accepts `config_id` directly or inside Core's `config`
object. The path variant and explicit `deleted_config_ids` in an accepted
snapshot also revoke local bindings. Snapshot omission alone is reversible.
Forget stops local control and subscriptions; it does **not** ask the bridge
to remove a device. `removed` refers only to local configuration.

Keep `zigbee/configs.retired.json` with `zigbee/configs.json` on backup and
restore. The runtime writes retired IDs first and skips them on startup.
On HTTP 503 repair storage and retry the same forget. If the retirement
write itself failed, denial is in memory only until retry; do not restart
before retrying. Discovery can still list the IEEE address. Re-enroll it
with a fresh `config_id` and explicitly authorized controls; reusing a
retired ID returns 409.

Future network removal needs a separate confirmed operation. Before forgetting,
capture the authorized bridge identity, canonical IEEE address and binding ID.
Hand these and a durable operation ID to a dedicated Zigbee2MQTT service route
alongside `routes/bridge.py:permit_join`. The service owns the transaction
via `zigbee2mqtt_mqtt.py:_request_response` on
`<base>/bridge/{request,response}/device/remove`. Recheck the binding before
retrying so a re-enrollment cannot be removed. Neither publish acceptance
nor disappearance from local inventory proves physical departure.

### Recovering a legacy state volume

Older volumes can contain a root-owned `zigbee/` directory. On
`zigbee.state_unwritable`, repair **the original mount**. Core preserves the
inspected predecessor mount even if the manifest names another volume.

1. Pause Core retries, stop both runtimes and keep the predecessor container.
   Run `docker inspect --format '{{json .Mounts}}' "$PREDECESSOR"` and record
   the entry for `/var/lib/piphi`: `Type`, `Name` for a volume or `Source` for
   a bind, and `RW`. Use the volume name, never Docker's internal data path.
2. With all writers stopped, take a private offline backup of the entire mount,
   including `zigbee/configs.json`, `automation-actions.sqlite3` and any SQLite
   side files. Preserve metadata and verify the backup against the source by
   checksum. Check the JSON and run SQLite `PRAGMA integrity_check` on a copy.
3. Have the storage administrator restore read/write access **in place**.
   UID/GID `10001:10001` needs traversal and file creation, rename and deletion
   in both the mount root and `zigbee/`, plus read/write access to the ledger
   and saved configs. Correct the original filesystem or mount policy if
   read-only. Limit permission repairs to these application paths. If damaged,
   restore verified data to these same paths while stopped.
4. With the original mount attached to an offline maintenance container as
   `10001:10001`, read the saved JSON and ledger and create, rename and delete
   a unique disposable file in each directory. Verify the saved file checksums.
   If a check fails, keep the runtime stopped and retain the backup.
5. Retry replacement through Core. Inspect the replacement for the same mount
   identity and `RW=true`. Confirm `/health`, authenticated `/config/sync`
   generation acknowledgement, expected `/entities` and subscriptions before
   resuming automatic retries.

### Sidecar transport

For HTTPS sidecar transport, mount a CA and optional client certificate/key and
set `PIPHI_ZIGBEE2MQTT_SIDECAR_CA_FILE`,
`PIPHI_ZIGBEE2MQTT_SIDECAR_CERT_FILE`, and
`PIPHI_ZIGBEE2MQTT_SIDECAR_KEY_FILE`. Certificate verification cannot be
disabled.

Set `MQTT_SERVER` and `MQTT_BASE_TOPIC` through Core service bindings or local
environment variables. Individual device configs may override `mqtt_server` and
`mqtt_base_topic`.

## Smoke Checks

With the integration running on `8730`, run:

```bash
pdm run python scripts/smoke.py --skip-sidecar
```

With the Zigbee2MQTT sidecar also running on `8720`, run:

```bash
pdm run python scripts/smoke.py
```

The smoke script configures a synthetic Zigbee2MQTT light, verifies discovery,
configuration, dry-run command publishing, state route shape, and optional
sidecar health/device endpoint compatibility. Pass `--live-mqtt` only when a
real broker is available and you want the command publish check to hit MQTT.

## Docker

```bash
docker build -t ghcr.io/piphi-io/zigbee-integration:0.1.14 .
docker run --rm --read-only -p 8730:8730 ghcr.io/piphi-io/zigbee-integration:0.1.14
```
