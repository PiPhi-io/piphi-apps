# Piphi Network Octopus Energy

Generated PiPhi integration runtime.

## Run locally

Provision `PIPHI_INTEGRATION_ID` with Core's installed integration UUID before
startup. Restart to change runtime identity. Provision `PIPHI_INTEGRATION_INTERNAL_TOKEN` and `PIPHI_CONTAINER_ID`. Send
their values as `X-PiPhi-Integration-Token` and `X-Container-Id` on every route
except `/health`. Supplied config and command scopes must agree with this identity.
Refresh receipts use a v3 namespace scoped to the installed integration UUID
and container in the existing SQLite ledger. Legacy and container-only v2
receipts remain on disk but cannot satisfy a refresh.
Unset `PIPHI_OCTOPUS_FAKE_API` before startup;
any presence is rejected. On upgrade, version 1 snapshots retain configuration
only because their rates have no source marker. Rates return after a successful
provider refresh. Version 2 snapshots restore last-good rates as stale.

```bash
pdm install -G dev
pdm run uvicorn piphi_network_octopus_energy.main:app --reload --port 4212
pdm run pytest
pdm run python scripts/validate.py
```

The runtime listens on port `4212` by default and exposes the common PiPhi runtime route contract:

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

The first live capability slice reads the public Octopus electricity tariff
`standard-unit-rates` endpoint. Configure the electricity `product_code` and
`tariff_code` from your Octopus tariff; no host or API key is needed. The
native Rates widget shows the current VAT-inclusive price in p/kWh and the
next published price when available. The runtime fetches on configuration,
refresh, and a bounded poll cadence. Without valid codes or a successful
response it retains the last good price, marks it explicitly stale, and reports
its stale age. State includes fetch time and source validity intervals. This
slice rejects account credentials and endpoint overrides. See the
[Octopus API endpoint guide](https://developer.octopus.energy/guides/rest/api-endpoints/).

This is a public-price integration, not an account integration. Its supported
scope is one VAT-inclusive standard unit-rate stream for an explicitly supplied
GB single-register electricity product/tariff/region code. It does not show or
infer the user's agreement, account, consumption, billing, smart-meter data,
standing charge, gas, export, multi-register rates, or tariff-switching controls.

`capability-catalog.json` inventories accounts, properties, meters,
consumption, export, costs, products, tariffs, rates, Intelligent dispatches,
optional programmes, polling health, events, conditions, and safe operations.
Contract tests enforce that only implemented entries are advertised.

Those unsupported product areas are excluded rather than planned release
capabilities. API keys, billing details, tariff switching, and arbitrary API
requests are rejected at the configuration boundary.

## Manifest

`manifest.json` is a starter manifest. Before publishing, update:

- `image`
- `version`
- capabilities and commands
- config fields and identity fields
- entity metadata

## Docker

```bash
docker build -t ghcr.io/piphi-io/piphi-network-octopus-energy:0.2.0 .
docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges \
  -e PIPHI_INTEGRATION_INTERNAL_TOKEN -e PIPHI_CONTAINER_ID -e PIPHI_INTEGRATION_ID \
  --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  -v piphi-octopus-energy-data:/var/lib/piphi/octopus -p 4212:4212 \
  ghcr.io/piphi-io/piphi-network-octopus-energy:0.2.0
```
