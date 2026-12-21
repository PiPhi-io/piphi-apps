# MET Norway Locationforecast

PiPhi cloud-polling integration for configured latitude, longitude, ground elevation, and IANA timezone. It exposes current conditions plus canonical UTC hourly intervals and local-date daily forecasts from the supported MET Norway Locationforecast 2.0 `complete` endpoint.

> Data from MET Norway. Forecast data is available under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This project is not endorsed by MET Norway or Yr.

## Provider compliance

- Identifying `User-Agent`: `piphi-network-met-no/<version> https://github.com/PiPhi-io/piphi-apps`
- Coordinates are limited to four decimal places; elevation is whole metres.
- Identical requests wait at least three hours and honor later `Expires` and `Retry-After` deadlines.
- `ETag`/`If-None-Match`, `Last-Modified`/`If-Modified-Since`, and `304` reuse are supported.
- Failed identical requests retain the three-hour floor, add bounded exponential backoff with positive jitter, and honor later quota/expiry deadlines; concurrent refreshes and background deliveries are bounded.
- Valid last-good data survives provider failures and restarts as explicitly stale data.
- A corrupt cached body followed by `304` is recovered with one unconditional request; another `304` fails closed as `cold_304`.

No live-provider qualification is claimed. Tests use deterministic, network-disabled fixtures. The compatibility matrices in `tests/fixtures/` cover schema drift, unknown fields, partial series, DST transitions, non-hour timezone offsets, cache revalidation, quota/error transitions, and recovery.

Provider status handling preserves last-good state as stale:

| Status | Runtime state | Next identical request |
| --- | --- | --- |
| `400` | `bad_request` | Three-hour floor plus bounded backoff |
| `403` | `forbidden` | Three-hour floor plus bounded backoff |
| `429` | `rate_limited` | Later of the floor/backoff and `Retry-After`/`Expires` |
| `5xx` | `server_error` | Later of the floor/backoff and `Retry-After`/`Expires` |

## Scope

Implemented: configured location identity, current conditions, up to 49 source hourly intervals, daily aggregation over the complete returned horizon, source timestamps, attribution, stale/recovery diagnostics, and cache-aware refresh.

Excluded from v1: alerts, radar/maps/nowcast, geocoding, historical data, arbitrary endpoint overrides, and fabricated values. See `capability-catalog.json`.

## Development

```bash
PDM_IGNORE_ACTIVE_VENV=1 pdm install -G dev
PDM_IGNORE_ACTIVE_VENV=1 pdm run pytest
npx --yes @piphi-network/cli@0.6.1 validate -C .
npx --yes @piphi-network/cli@0.6.1 inspect -C .
npx --yes @piphi-network/cli@0.6.1 publish-check -C .
```

Provision `PIPHI_INTEGRATION_INTERNAL_TOKEN` and `PIPHI_CONTAINER_ID` before
startup. All routes except `/health` require matching `X-PiPhi-Integration-Token`
and `X-Container-Id` headers. The unauthenticated test flag has no effect.
Missing provisioning disables restore and polling. When Core sets
`PIPHI_INTEGRATION_ID`, requests and saved locations are scoped to that installed
UUID and the current container ID. The manifest ID is a fallback only when the
variable is absent. Reapply older unscoped locations via Core.

## Container

The manifest requires a read-only, all-capabilities-dropped container and persistent `/var/lib/piphi/met-no` state:

```bash
docker build -t piphi-network-met-no:0.1.2 .
pdm run python scripts/qualify_release_image.py --image piphi-network-met-no:0.1.2 --version 0.1.2 --revision "$(git rev-parse HEAD)"
```

Fresh installs use the volume key `piphi-network-met-no-data`. Core scopes the Docker volume name to the installation and integration and mounts it read-write at `/var/lib/piphi/met-no` for both `runtime.json` and `automation-actions.sqlite3`. Keep Docker copy-up enabled for private ownership (UID/GID `10001`, mode `0700`).

For replacement use the inspected volume name (including an older anonymous volume) or bind source at that destination. Do not remove the predecessor volume or start with an empty ledger. Stop for migration if the mount is missing or unwritable.

Qualification runs the exact image with networking disabled for deterministic fresh/stale/recovery transitions, restarts it over the same persistent volume, verifies restored-last-good behavior through the authenticated runtime API, rejects unauthenticated state access, proves the root filesystem is read-only, and observes health throughout a 65-second soak.

Scaffold and upstream reference provenance is recorded in `docs/provenance.md`.
