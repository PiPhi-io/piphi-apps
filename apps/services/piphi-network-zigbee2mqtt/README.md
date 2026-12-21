# Zigbee2MQTT Sidecar

PiPhi sidecar service for Zigbee2MQTT bridge setup.

This repo is the bridge helper foundation, not the final user-facing Zigbee
integration. Its job is to give PiPhi a stable local API for:

- detecting Zigbee coordinator adapters
- rendering and writing Zigbee2MQTT `configuration.yaml`
- reporting bridge-side setup state
- supporting Linux container use and Windows/macOS proxy use

It never creates PiPhi Zigbee device entities; `piphi-network-zigbee` owns
device and endpoint identity. In production only `/health` is public. Core
uses the provider's `PIPHI_INTEGRATION_INTERNAL_TOKEN` for control-plane calls.
The separate `PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN` grants the Zigbee parent only
`GET /v1/snapshot`, `GET /v1/devices` and the two managed MQTT POST routes:
`/v1/mqtt/messages` (device state, availability and bridge state/info/health)
and `/v1/mqtt/publish` (single-level device names with `/get` or `/set`).

## Run locally

```bash
pdm install -G dev
pdm run uvicorn piphi_network_zigbee2mqtt.main:app --reload --port 8720
pdm run pytest
pdm run python scripts/validate.py
```

The runtime listens on port `8720` by default and exposes the common PiPhi runtime route contract:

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
- Legacy event and telemetry example POSTs return HTTP 410 (`ok: false`) without publishing data.
- `POST /command`

Bridge-specific routes:

- `GET /v1/snapshot`
- `GET /v1/adapters`
- `POST /v1/config/render`
- `POST /v1/config/write`
- `POST /v1/apply`
- `POST /v1/prerequisites`
- `POST /v1/supervisor/status`
- `POST /v1/supervisor/start`
- `POST /v1/supervisor/stop`
- `POST /v1/supervisor/restart`
- `POST /v1/supervisor/logs`
- `POST /v1/mqtt/check`
- `POST /v1/mqtt/messages`
- `POST /v1/mqtt/publish`
- `POST /v1/devices`
- `GET /v1/devices`
- `POST /v1/network-map`
- `GET /v1/network-map`
- `POST /v1/permit-join`
- `POST /v1/network-backup`
- `POST /v1/network-backup/export`
- `POST /v1/network-backup/import`
- `POST /v1/network-restore`
- `POST /v1/coordinator-migration/plan`
- `POST /v1/coordinator-migration/apply`
- `POST /v1/coordinator-claim/repair`

## Render a Zigbee2MQTT Config

```bash
curl -s http://127.0.0.1:8720/v1/config/render \
  -H 'content-type: application/json' \
  -d '{
    "config": {
      "mqtt": {
        "server": "mqtt://127.0.0.1:1883",
        "base_topic": "zigbee2mqtt"
      },
      "serial": {
        "port": "/dev/ttyZigbee",
        "adapter": "ember"
      },
      "runtime": "docker",
      "data_path": "/app/data"
    }
  }'
```

For Windows/macOS proxy mode, use the native coordinator path:

```json
{
  "serial": {
    "port": "COM4",
    "adapter": "zstack"
  },
  "runtime": "native"
}
```

## Supervise Zigbee2MQTT

Linux Docker mode is delegated to Core's authenticated managed-runtime helper.
The sidecar does not run Docker commands and receives neither the Docker socket
nor coordinator devices:

```bash
curl -s http://127.0.0.1:8720/v1/supervisor/start \
  -H 'content-type: application/json' \
  -d '{
    "mode": "docker"
  }'
```

Windows/macOS PM2 mode:

```bash
curl -s http://127.0.0.1:8720/v1/supervisor/start \
  -H 'content-type: application/json' \
  -d '{
    "mode": "pm2",
    "pm2": {
      "process_name": "piphi-zigbee2mqtt",
      "working_dir": "/opt/zigbee2mqtt",
      "script": "index.js"
    }
  }'
```

Set `"dry_run": true` on a PM2 supervisor request to see planned commands.
Docker requests only report Core ownership; Core performs the signed action.

Collect recent logs:

```bash
curl -s http://127.0.0.1:8720/v1/supervisor/logs \
  -H 'content-type: application/json' \
  -d '{
    "mode": "docker",
    "tail": 100
  }'
```

Check MQTT broker reachability:

```bash
curl -s http://127.0.0.1:8720/v1/mqtt/check \
  -H 'content-type: application/json' \
  -d '{"server": "mqtt://127.0.0.1:1883"}'
```

Read the retained Zigbee2MQTT device inventory:

```bash
curl -s http://127.0.0.1:8720/v1/devices \
  -H 'content-type: application/json' \
  -d '{
    "server": "mqtt://127.0.0.1:1883",
    "base_topic": "zigbee2mqtt"
  }'
```

Scan the Zigbee mesh manually (the scan can make the network less responsive
for up to two minutes, so it is never scheduled automatically):

```bash
curl -s http://127.0.0.1:8720/v1/network-map \
  -H 'content-type: application/json' \
  -d '{"routes": false}'
```

Open pairing for 60 seconds:

```bash
curl -s http://127.0.0.1:8720/v1/permit-join \
  -H 'content-type: application/json' \
  -d '{
    "server": "mqtt://127.0.0.1:1883",
    "base_topic": "zigbee2mqtt",
    "time": 60,
    "device": "coordinator",
    "operation_id": "commission-kitchen-001",
    "confirmation": "open-zigbee-network"
  }'
```

Commissioning targets are allowlisted with
`PIPHI_PERMIT_JOIN_DEVICE_ALLOWLIST`. The operation ID is idempotent. The
sidecar records active commissioning in its private volume and sends an
explicit close on timeout, failure, replacement, shutdown, and restart
recovery. Install-code commissioning is not implemented or advertised.

### Device removal: offline transaction checks only

The `settings.py` image digest matches `ghcr.io/koenkk/zigbee2mqtt:2.14.3`.
The [tagged bridge implementation](https://github.com/Koenkk/zigbee2mqtt/blob/3c841fdfd66c92239921ef84fde8f039c64e1662/lib/extension/bridge.ts)
uses `deviceRemove` → `removeEntity`; `force` selects database removal instead
of `removeFromNetwork`. [getResponse](https://github.com/Koenkk/zigbee2mqtt/blob/3c841fdfd66c92239921ef84fde8f039c64e1662/lib/util/utils.ts)
echoes a top-level `transaction`. Errors carry empty `data`, including errors
after a network operation may already have run.

`tests/mqtt_peer.py::simulate_device_remove` exercises the reservation ledger
with a test-only in-memory peer. It does not use the runtime MQTT client:
that client rejects removal even with an injected peer. The test request contains the canonical IEEE `id`
and transaction. A non-retained `bridge/response/device/remove` reply must
match that transaction. `bridge_ok` additionally requires the same IEEE and
`block`, `force`, `keep_config`, `clear_cache` all false. It records what the
bridge reported, not independent evidence of physical departure. Neither
publish acceptance nor missing inventory qualifies. The generic MQTT gateway
reserves these request and response topics.

The SQLite reservation commits before dispatch. A crash, missing response,
or lost receipt can leave `pending`; reopening the ledger never resends.
`bridge_error` also blocks a replacement attempt. A binding change prevents
dispatch or acceptance of a late success. Run `pytest tests/test_bridge_transactions.py`
to exercise these boundaries without hardware.

**Live handoff remains blocked.** Core must provide a trusted original
bridge/network identity, binding ID, IEEE and monotonic enrollment generation
captured before local forget, plus an authorized operation ID. The service
needs an authoritative check serialized against re-enrollment, reviewed
resolution of ambiguous outcomes and review of broker permissions. A
coordinator lease generation, current friendly name or retained device list
cannot supply that enrollment history. The simulation callback is not that
authority. There is no removal route or startup retry.

## Production Apply Flow

Use `/v1/apply` once PiPhi has selected the coordinator and MQTT settings. It
renders config, writes `configuration.yaml` atomically, compares hashes, and
restarts Zigbee2MQTT only when the restart policy says to.

```bash
curl -s http://127.0.0.1:8720/v1/apply \
  -H 'content-type: application/json' \
  -d '{
    "config_path": "/app/data/configuration.yaml",
    "restart_policy": "changed",
    "coordinator_identity": "usb-coordinator-serial-1234",
    "network_formation": "reuse_existing",
    "config": {
      "mqtt": {
        "server": "mqtt://127.0.0.1:1883",
        "base_topic": "zigbee2mqtt"
      },
      "serial": {
        "port": "/dev/serial/by-id/usb-coordinator",
        "adapter": "ember"
      },
      "runtime": "docker",
      "data_path": "/app/data"
    },
    "supervisor": {
      "mode": "docker"
    },
    "mqtt_check": {
      "server": "mqtt://127.0.0.1:1883",
      "timeout_seconds": 3
    }
  }'
```

Restart policies:

- `changed`: restart only when `configuration.yaml` changed
- `always`: restart after every apply
- `never`: write config but leave process state alone

Failed supervisor or MQTT postconditions roll back changed configuration.
An existing claim stays fenced. Only an unused provisional reservation can
be discarded on failure; an attempted restart may already have taken effect.
Deconfiguration revokes the matching provider binding, including its MQTT
journal and commissioning window. Deconfiguration, provider shutdown, and
planned or Core-delegated stops do not prove that the coordinator stopped.
The persistent claim remains until a confirmed matching stop or fenced stale repair.

For `mqtts://`, system trust remains the default. Custom CA and mTLS use mounted
absolute paths (`mqtt.ca`, `mqtt.cert`, `mqtt.key` or the corresponding
`MQTT_CA_FILE`, `MQTT_CERT_FILE`, `MQTT_KEY_FILE` runtime bindings).
Hostname/certificate verification is mandatory.

PiPhi persists an exclusive, leased claim for `coordinator_identity`, renews it
with the stable Core runtime identity, and fences changes with a generation.
Stale repair is authenticated, explicitly confirmed, generation-checked, and
requires stopped-workload evidence. Forming a new
network requires `network_formation: "form_new"` and
`confirm_form_new: true`. Changing an existing channel, PAN, extended PAN, or
network key also requires warning acknowledgement, explicit confirmation,
stopped-workload evidence, and `backup_path`/`backup_sha256` returned by
`POST /v1/network-backup`; the sidecar verifies the archive and checksum before
writing the change. Recoverable backups require `configuration.yaml`,
`database.db`, and fresh `coordinator_backup.json` for governed Ember/Z-Stack
families, plus adapter/version/timestamp metadata. `POST /v1/network-restore`
requires a stopped coordinator, a matching adapter family, explicit
confirmation, creates a rollback backup before replacing data, and runs the
configured post-restore verification hook.

Encrypted export uses passphrase-derived AES-256-GCM with authenticated format
metadata. Export a verified backup with `POST /v1/network-backup/export`, retain
the returned checksum, and import it with `POST /v1/network-backup/import`.
Passphrases are never returned in responses.

Guided coordinator migration is a two-step flow. First call
`POST /v1/coordinator-migration/plan`; the sidecar verifies backup metadata,
adapter-family compatibility, and exclusive target availability. Then submit
the unchanged request, returned `plan_id`, and `confirm_migration: true` to
`POST /v1/coordinator-migration/apply`. The apply creates rollback evidence,
restores, rewrites the selected target, and automatically restores the rollback
backup if a post-restore step fails. The request must name a governed
same-family compatibility record whose family and backup format match; free-form
and cross-family compatibility evidence is rejected.

Before applying, check host prerequisites:

```bash
curl -s http://127.0.0.1:8720/v1/prerequisites \
  -H 'content-type: application/json' \
  -d '{
    "mode": "docker"
  }'
```

## Runtime Model

Linux:

- sidecar runs non-root as UID/GID `1000:1000`
- root filesystem is read-only with all Linux capabilities dropped and only
  `/app/data` plus `/tmp` writable
- sidecar has no Docker socket, broad USB mapping, privileged mode, or devices
- sidecar and Zigbee2MQTT share `piphi-helper-zigbee2mqtt-data`
- Core discovers stable `/dev/serial` links and maps only the selected device
  into the digest-pinned Zigbee2MQTT helper as `/dev/ttyZigbee`

Windows/macOS:

- sidecar runs as a PiPhi proxy process
- Zigbee2MQTT itself should be supervised natively, for example by PM2
- serial ports are native paths like `COM4` or `/dev/cu.usbmodem1101`

## Docker Build

```bash
docker build -t ghcr.io/piphi-io/zigbee2mqtt-sidecar:0.1.28 .
docker run --rm -p 8720:8720 ghcr.io/piphi-io/zigbee2mqtt-sidecar:0.1.28
```

For Linux, deploy through Core's managed-runtime helper contract. Running the
sidecar image alone does not grant coordinator or Docker authority.
