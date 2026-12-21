# Piphi Network Huawei Solar

This runtime currently supports a narrow, read-only SUN2000 Modbus TCP view:
inverter active power (register 32080, signed I32 W) and daily generated
electricity (register 32114, unsigned U32 / 100 kWh). These addresses and
types come from Huawei's Solar Inverter Modbus Interface Definitions V3.0.
Only models exposing both registers are supported by this slice. Configure a
local `host` (optionally `:port`) and `unit_id` (default 1). The runtime never
assumes that configured means connected. After a successful baseline, outages
preserve the last values as stale, use bounded exponential retry backoff, and
emit one unavailable/recovered event per transition. Per-inverter reads are
serialized, and every resolved destination address must remain local.
Modbus TCP is unencrypted, so use a trusted local network. The bundled
declarative widget shows only those two values and offers details/history, not
write controls.

## Run locally

```bash
pdm install -G dev
pdm run uvicorn piphi_network_huawei_solar.main:app --reload --port 4213
pdm run pytest
pdm run python scripts/validate.py
```

The runtime listens on port `4213` by default and exposes the common PiPhi runtime route contract:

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
- `POST /events/device/{config_id}/example`
- `POST /telemetry/example`
- `POST /telemetry/device/{config_id}/example`
- `POST /command`

## Capability coverage

`capability-catalog.json` inventories inverter, PV string, meter, grid,
battery, optimizer, elevated control, and Modbus transport capabilities. Each
entry is implemented, planned, or excluded, and tests prevent planned register
features from leaking into the advertised runtime contract. Active inverter
power and daily generated energy are implemented; meter, battery, optimizer,
control, and model-specific diagnostics remain planned.

Capabilities will be negotiated by inverter model, firmware, unit ID,
installed subdevices, transport, and write permission. Raw register access and
unsafe protection changes are excluded.

## Manifest

`manifest.json` is a starter manifest. Before publishing, update:

- `image`
- `version`
- capabilities and commands
- config fields and identity fields
- entity metadata

## Docker

Fresh installs use the named volume `piphi-network-huawei-solar-data` so Docker
copies the private `/app/data` directory (10001:10001, mode 0700) into empty
storage. On replacement, retain the existing mount at `/app/data`, including
legacy binds such as `/var/lib/piphi/huawei-solar`. The worker needs write
access as UID 10001 to that directory and its `automation-actions.sqlite3`
ledger to preserve command replay.

```bash
docker build -t ghcr.io/piphi-io/piphi-network-huawei-solar:0.2.0 .
docker run --rm -p 4213:4213 -v piphi-network-huawei-solar-data:/app/data ghcr.io/piphi-io/piphi-network-huawei-solar:0.2.0
```
