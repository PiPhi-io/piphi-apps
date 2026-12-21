# Piphi Network Dyson

**Device support is blocked.** The HTTP process can report health and remove
legacy configuration. It cannot discover, configure, monitor or control appliances.
Do not supply Dyson credentials. See [the runtime contract](docs/contract.md).

## Run locally

```bash
pdm install -G dev
pdm run uvicorn piphi_network_dyson.main:app --reload --port 4216
pdm run pytest
pdm run python scripts/validate.py
```

The image and its health check use `PORT` (default `4216`). Managed host networking binds HTTP to `127.0.0.1`; manual and bridge launches bind to `0.0.0.0`.

The runtime exposes the common PiPhi runtime route contract:

- `GET /health`
- `GET /diagnostics`
- `GET /ui-config`
- `POST /discover`
- `POST /config`
- `POST /config/sync`
- `POST /deconfigure`
- `POST /deconfigure/{config_id}`
- `GET /state`
- `GET /contract`
- `GET /entities`
- `GET /events`
- `POST /command`

## Capability coverage

`capability-catalog.json` inventories the reviewed Dyson identity, local MQTT
transport, air-quality sensing, fan and oscillation controls, heating,
humidification, filters, faults, and safety boundaries. Every entry is
classified as implemented, planned, or excluded, and contract tests ensure
that only implemented entries are advertised.

Appliance features remain planned until product-type discovery, local
credential bootstrap, sanitized MQTT transport, model fixtures, and bounded
command tests exist. No device capabilities or automation templates are active.

## Manifest

`manifest.json` is a starter manifest. Before publishing, update:

- `image`
- `version`
- capabilities and commands
- config fields and identity fields
- entity metadata

## Docker

```bash
docker build -t docker.io/piphinetwork/piphi-network-dyson:0.1.0 .
docker run --rm -p 4216:4216 -v piphi-network-dyson-data:/app/data docker.io/piphinetwork/piphi-network-dyson:0.1.0
```

Core scopes the `piphi-network-dyson-data` volume to the installation and integration.
It preserves any legacy `/app/data/automation-actions.sqlite3`. Rejected requests
cannot replay earlier successes. The image runs as `10001:10001` with a private `0700`
data directory. For an older installation without this mount, stop the runtime and
preserve its entire data directory before migrating to the new volume with that
ownership. Core blocks automatic replacement when the original mount is missing.
