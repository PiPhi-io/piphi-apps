# piphi-network-433mhz

This parent may eventually use native or Docker execution while its rtl_433
bridge remains Docker-preferred. Windows paths are **candidates**, not supported
installations. See [deployment options](../../../docs/deployment-options.md).

Experimental, receive-only PiPhi integration for a bounded slice of `rtl_433`
weather, contact, battery, and signal observations.

This runtime is built on the published Python SDK, `piphi-runtime-kit-python`,
and is designed to work alongside the shared `rtl_433 Radio Bridge` platform
service that listens for radio packets and forwards decoded JSON into the runtime.

## What this integration does

- accepts passive `rtl_433` packets through `POST /ingest/rtl433`
- keeps a cache of recently seen devices for discovery and configuration
- lets users configure discovered devices by profile and identity fields
- exposes PiPhi routes for health, discovery, config, state, events, and commands
- publishes normalized telemetry back to PiPhi Core
- optionally subscribes to the shared MQTT packet topic instead of HTTP ingest
- rejects unstable identities, oversized/deep payloads, and out-of-range known fields
- suppresses cross-transport/RF-repeat duplicates and marks stale devices unavailable

## Runtime SDK and testkit

This integration now installs the published runtime kit directly from PyPI:

- runtime SDK: `piphi-runtime-kit-python[fastapi,mqtt]>=0.11.1,<1.0.0`
- local test helper during development: `piphi-runtime-testkit-python`

You do not need a sibling checkout of the runtime SDK just to run the
integration. The local testkit path dependency is only used for the repo's
dev/test workflow.

## Supported starter profiles

Profiles classify the supported field slice; they do not imply that every decoder
or model understood by upstream `rtl_433` is qualified by PiPhi.

- `weather_basic`
- `contact_sensor`
- `leak_sensor`
- `generic_sensor`

Unknown scalar fields remain diagnostic and do not become entities. Generic leak
fields may be shown as state but never emit canonical safety events. See
`capability-catalog.json` for the machine-readable contract.

## Project layout

- `src/manifest.json` PiPhi integration manifest
- `src/behaviors.json` optional behavior metadata for PiPhi UI
- `src/piphi_network_433mhz/app.py` FastAPI runtime
- `src/piphi_network_433mhz/profiles.py` profile inference and metric mapping
- `tests/` runtime and profile tests

## Local development

Install dependencies:

```bash
pdm install -G dev
```

Run the runtime locally:

```bash
pdm run dev
```

The runtime starts on `http://127.0.0.1:8090`.

Run tests:

```bash
pdm run pytest -q
```

## Important routes

- `GET /health`
- `GET /diagnostics`
- `POST /discover`
- `POST /config`
- `POST /config/sync`
  Once a generation is active, changed snapshots require a newer generation.
  Identical retries preserve live readings. Replays that would restore a removed
  sensor return `stale_ignored` with the actual active IDs.
- `POST /deconfigure` accepts Core's `config_id` and nested `config` envelope.
  `POST /deconfigure/{config_id}` remains available. Supplied identities must
  agree; retrying an absent configuration returns `removed: false`.
- `GET /entities`
- `GET /state`
- `GET /events`
- `POST /command`
- `POST /ingest/rtl433`

The integration manifest declares optional discovery fields for the receive
frequency and USB receiver selector. When supplied, `/discover` applies them to
the required `piphi.service.rtl433-bridge` through its Core-provided service
binding before it waits for packets.

## Packet sources

Core provisions `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`.
When supplied, `PIPHI_INTEGRATION_ID` binds configuration and removal to that
installation. Older installations can supply their UUID through authenticated
configuration. A removal request cannot establish that binding.
Runtime requests require both `X-Container-Id` and `X-PiPhi-Integration-Token`.
`GET /health` returns only liveness. External HTTP senders use only
`X-PiPhi-Bridge-Token` on `/ingest/rtl433`, with a distinct `RTL433_INGEST_TOKEN`.
The runtime loads device configurations from authenticated Core responses.

Core receives measurements only when the raw decoder packet has a valid
`time` after the Unix epoch and no later than the runtime clock. Supported
representations are numeric Unix seconds (including fractions) or an ISO
date and time with seconds and an explicit zone, for example
`2025-01-01T00:00:00.500Z` or `2025-01-01 01:00:00+01:00` (`+0100` also works).
The runtime normalizes this value to UTC as `captured_at`.

Check the actual decoder output; default `rtl_433` output may lack an
absolute timestamp. The runtime never infers a timezone. Missing, invalid,
timezone-free or future times leave readings available for local discovery
and state only. Neither the MQTT bridge's `received_at` nor the runtime's
receipt or delivery time qualifies as capture time.

The runtime can consume packets in two ways:

- direct HTTP posts to `/ingest/rtl433`
- optional MQTT subscription to the shared source topic

Shared packet topic:

```text
piphi/sources/rtl433/packets
```

Useful environment variables:

- `RTL433_MQTT_ENABLED=true`
- `MQTT_HOSTNAME=127.0.0.1`
- `MQTT_PORT=1883`
- `MQTT_TOPIC_ROOT=piphi/sources/rtl433`
- `RTL433_INGEST_TOKEN=<Core-generated shared secret>`
- `RTL433_MAX_PACKET_BYTES=65536`
- `RTL433_DEDUP_WINDOW_SECONDS=2`
- `RTL433_DEVICE_EXPIRY_SECONDS=610`

When MQTT is enabled, the runtime reads the packet envelope's `packet` field
and then runs the same normalization path used by the HTTP ingest route.

## Example packet ingest

```bash
curl -X POST http://127.0.0.1:8090/ingest/rtl433 \
  -H 'Content-Type: application/json' \
  -H 'X-PiPhi-Bridge-Token: development-secret' \
  -d '{
    "model": "Nexus-TH",
    "id": 42,
    "channel": 1,
    "temperature_C": 22.8,
    "humidity": 49,
    "battery_ok": 1
  }'
```

## Notes

- The main runtime does not talk to SDR hardware directly.
- The manifest requires the shared `piphi.service.rtl433-bridge` platform service so Core can install or reuse the radio bridge.
- Linux is the initial target because the helper/container story is strongest there.

## Hardware access notes

For real RTL-SDR use on Linux, the helper needs:

- the image-pinned `rtl_433` build included by the helper
- read/write USB node access through `/dev/bus/usb`
- host udev/group permissions for the non-root `rtl433` user
- a receiver serial selector when several adapters are attached

The helper drops all capabilities, uses a read-only filesystem, does not use host
networking, and does not run as a privileged container. The USB bus mapping remains
broader than a single dynamic node because libusb discovers RTL-SDR devices by their
bus path; select one receiver by serial and restrict host udev permissions.
