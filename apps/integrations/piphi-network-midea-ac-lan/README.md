# PiPhi Network Midea AC LAN

Production runtime for monitoring and optionally controlling supported Midea air
conditioners over the local network.

## Run locally

```bash
pdm install -G dev
PIPHI_INTEGRATION_INTERNAL_TOKEN=development-token pdm run uvicorn piphi_network_midea_ac_lan.main:app --reload --port 4208
pdm run pytest --cov=piphi_network_midea_ac_lan --cov-branch
pdm run python scripts/validate.py
```

The image and its health check use `PORT` (default `4208`). Managed host networking binds HTTP to `127.0.0.1`; manual and bridge launches bind to `0.0.0.0`. This setting does not change the AC's LAN port.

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
- `POST /command`

Only `/health` is public. All other routes require the token from
`PIPHI_INTEGRATION_INTERNAL_TOKEN` in the `X-PiPhi-Integration-Token` header.
Remove `MIDEA_SIMULATION_MODE` entirely (even `false` or an empty value blocks
device access). Configuration and discovery reject `simulation://` hosts.
For hardware-free checks, run the tests with their local device peers.

Controls are disabled by default. With `controls_enabled` set, a write succeeds
only after a separate GetState query to the configured AC returns a single
matching state response. The adapter limits the control send to one attempt;
the vendor's online flag and locally assigned settings cannot confirm a write.
If the write may have reached the AC but cannot be confirmed, `/command` returns
`status: failed`, `metadata.outcome: unknown` and `retryable: false`. Refresh
the device and check its state before issuing another command. Reusing an
idempotency key for another target or setting is rejected.

## Capability coverage

`capability-catalog.json` inventories the reviewed climate state, optional
features, energy and diagnostic telemetry, compatible appliance profiles,
events, conditions, actions, and protocol variants. Every entry is classified
as implemented, planned, or excluded. Contract tests enforce that only
implemented entries are advertised.

The common 0xAC climate profile now includes local power, HVAC mode, target
temperature, device-reported fan and swing modes, and comfort presets. Fan and
swing commands fail closed when the appliance does not advertise the selected
option. The dashboard's HVAC action is an estimate derived from power, mode,
room temperature, target temperature, and a 0.5 °C deadband; it is not direct
compressor telemetry. Tokens, keys, arbitrary attributes, and raw protocol
commands are never exposed through the runtime contract.

## Docker

```bash
docker build -t piphi-network-midea-ac-lan:0.3.1 .
docker run --rm --read-only --user 10001:10001 \
  --tmpfs /tmp --tmpfs /var/lib/piphi:uid=10001,gid=10001 \
  -e PIPHI_INTEGRATION_INTERNAL_TOKEN=replace-me \
  -p 4208:4208 piphi-network-midea-ac-lan:0.3.1
```
