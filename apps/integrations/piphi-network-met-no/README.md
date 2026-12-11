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
- Marketplace offline support is **partial**: cached last-good data remains
  readable, but fresh forecasts still require MET Norway connectivity.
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

The manifest declares the same location entity template as the runtime.
Hourly and daily forecast arrays are read-only `sensor` capabilities; their
`forecast[]` payloads and runtime entity/configuration identities are unchanged.

Excluded from v1: alerts, radar/maps/nowcast, geocoding, historical data, arbitrary endpoint overrides, and fabricated values. See `capability-catalog.json`.

## Development

```bash
PDM_IGNORE_ACTIVE_VENV=1 pdm install -G dev
PDM_IGNORE_ACTIVE_VENV=1 pdm run pytest
npx --yes @piphi-network/cli@0.6.1 validate -C .
npx --yes @piphi-network/cli@0.6.1 inspect -C .
npx --yes @piphi-network/cli@0.6.1 publish-check -C .
```

Non-health endpoints fail closed unless Core provides `PIPHI_INTEGRATION_INTERNAL_TOKEN`. For local non-production tests only, set `PIPHI_ALLOW_UNAUTHENTICATED=true`.

## Native Windows state

Without `PIPHI_MET_NO_STATE_PATH`, Windows uses `./data/met-no/runtime.json`
in a dedicated owner-private directory (the SDK creates the surrounding `data`
directory). A configured path must name a file in an existing private directory,
or one new cache directory beneath an existing local base directory. The app
creates protected owner-only DACLs before writing and verifies directory/file
ownership and DACLs on every read and replacement. Reparse points, hard links,
alternate streams, network paths, and inherited/broader ACLs are rejected.

Existing unsafe state is never repaired, deleted, or adopted automatically.
The old default `./data/met-no-runtime.json`, if present, blocks use of the new
default until the operator explicitly migrates or archives it. For an existing
managed install, stop the app and have the owning account/operator preserve the
old cache and configure an appropriate private cache path before restarting.
Do not discard cached rate-limit deadlines simply to force an immediate refresh.
POSIX state paths and `0600` file checks remain unchanged.

## Container

The manifest requires a read-only, all-capabilities-dropped container and persistent `/var/lib/piphi/met-no` state:

The normal container command and health check use Core's `PORT` environment
variable (default `8090`). When selecting another port outside host networking,
map that same container port. Access logging remains disabled.

```bash
docker build --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" -t piphi-network-met-no:0.1.3 .
pdm run python scripts/qualify_release_image.py --image piphi-network-met-no:0.1.3 --version 0.1.3 --revision "$(git rev-parse HEAD)"
```

Qualification runs the exact image with networking disabled for deterministic fresh/stale/recovery transitions, restarts it over the same persistent volume on non-default `PORT=18091`, verifies the image health check and restored-last-good behavior through the authenticated runtime API, rejects unauthenticated state access, proves the root filesystem is read-only, and observes health throughout a 65-second soak. Networking remains disabled during restart and soak as well; this does not qualify a live provider or managed Core onboarding.

Scaffold and upstream reference provenance is recorded in `docs/provenance.md`.

## 0.1.3 release preparation

This candidate packages the selected-port and Core import metadata fixes.
`software-readiness.json` remains historical evidence for released 0.1.2 only;
its score, image digest and provenance do not qualify 0.1.3. New exact-artifact
qualification, publication approval and managed Core acceptance are still
required. Existing immutable 0.1.2 is not replaced.
