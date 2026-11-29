# MET Norway Locationforecast

PiPhi cloud-polling integration for configured latitude, longitude, ground elevation, and IANA timezone. It exposes current conditions plus canonical UTC hourly intervals and local-date daily forecasts from the supported MET Norway Locationforecast 2.0 `complete` endpoint.

> Data from MET Norway. Forecast data is available under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This project is not endorsed by MET Norway or Yr.

## Provider compliance

- Identifying `User-Agent`: `piphi-network-met-no/<version> https://github.com/PiPhi-io/piphi-apps`
- Coordinates are limited to four decimal places; elevation is whole metres.
- Identical requests wait at least three hours and honor later `Expires` and `Retry-After` deadlines.
- `ETag`/`If-None-Match`, `Last-Modified`/`If-Modified-Since`, and `304` reuse are supported.
- Retry uses bounded exponential backoff with positive jitter; concurrent refreshes and background deliveries are bounded.
- Valid last-good data survives provider failures and restarts as explicitly stale data.

No live-provider qualification is claimed. Tests use deterministic, network-disabled fixtures with provenance in `tests/fixtures/locationforecast-complete.json`.

## Scope

Implemented: configured location identity, current conditions, up to 49 source hourly intervals, daily aggregation over the complete returned horizon, source timestamps, attribution, stale/recovery diagnostics, and cache-aware refresh.

Excluded from v1: alerts, radar/maps/nowcast, geocoding, historical data, arbitrary endpoint overrides, and fabricated values. See `capability-catalog.json`.

## Development

```bash
PDM_IGNORE_ACTIVE_VENV=1 pdm install -G dev
PDM_IGNORE_ACTIVE_VENV=1 pdm run pytest
npx --yes @piphi-network/cli@0.6.0 validate -C .
npx --yes @piphi-network/cli@0.6.0 inspect -C .
```

Non-health endpoints fail closed unless Core provides `PIPHI_INTEGRATION_INTERNAL_TOKEN`. For local non-production tests only, set `PIPHI_ALLOW_UNAUTHENTICATED=true`.

## Container

The manifest requires a read-only, all-capabilities-dropped container and persistent `/var/lib/piphi/met-no` state:

```bash
docker build -t piphi-network-met-no:0.1.0 .
pdm run python scripts/qualify_release_image.py --image piphi-network-met-no:0.1.0 --version 0.1.0 --revision "$(git rev-parse HEAD)"
```

Scaffold and upstream reference provenance is recorded in `docs/provenance.md`.
