# PiPhi Network WeatherXM

Experimental PiPhi integration runtime for WeatherXM stations using WeatherXM's
**unofficial and unsupported mobile-account API** (`/api/v1/me/devices`). This is
not the documented WeatherXM Pro API, has no provider compatibility guarantee,
and must not be described or published as a production/official integration.

The runtime maps WeatherXM station readings into PiPhi telemetry capabilities
such as temperature, humidity, wind, precipitation, pressure, UV index, solar
irradiance. Configure either an existing
WeatherXM mobile-account bearer token or username/password credentials. An
explicit station ID is always required; the runtime never silently chooses the
first station in an account. Credentials remain in the private client and are
never copied into registry state, discovery results, diagnostics, or events.

Source timestamps must include a timezone and cannot be later than receipt.
Future, older-than-30-minute, regressed, or conflicting same-time readings
cannot replace the last good observation or advance `last_success_at`.
Fresh readings queue two separate deliveries to local PiPhi Core: weather
measurements at the station timestamp, and connectivity and API latency at
receipt. The device quality score has no verified timestamp and stays in
local state only. The publication hold applies to releasing the integration
as a production integration, not to local Core delivery.
Provider requests are pinned to `https://api.weatherxm.com/api/v1`, with
environment proxies and redirects disabled. Setup, snapshot restore and
discovery reject legacy endpoint overrides, including loopback URLs.
Tests substitute in-process HTTPX transports without changing the endpoint.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .[dev]
uvicorn piphi_network_weatherxm.main:app --reload --port 8090
pytest
python scripts/validate.py
```

Core must provision `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`
before startup. Except for `GET /health`, requests must supply matching
`X-Container-Id` and `X-PiPhi-Integration-Token` headers. Missing provisioning
returns 503; requests cannot bootstrap authentication.

The runtime listens on port `8090` by default and exposes the common PiPhi runtime route contract:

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
- `GET /ui-config`
- `POST /command`

## Manifest

`manifest.json` is configured for the WeatherXM cloud API and the generated
release workflow publishes `docker.io/piphi/piphi-network-weatherxm`.

## Docker

```bash
docker build -t docker.io/piphi/piphi-network-weatherxm:0.1.0 .
docker run --rm -p 8090:8090 docker.io/piphi/piphi-network-weatherxm:0.1.0
```
