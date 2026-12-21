# Official PiPhi Network GPS Integration

This integration connects USB and NMEA-compatible GPS receivers to PiPhi Network Core through a serial device path.

The runtime now uses the published Node SDK package:

- runtime SDK: `piphi-runtime-kit-node@^0.5.1`
- local test helper during development: `piphi-runtime-testkit-node`

## Supported devices

The integration is currently targeted first at:

- VK162 USB GPS
- VK172 USB GPS

## Likely-compatible devices

The integration is also designed to work with many similar GPS receivers if they expose standard NMEA data over a serial device such as `ttyUSB*`, `ttyACM*`, or similar macOS/Linux serial names.

This commonly includes:

- u-blox based USB GPS receivers
- GlobalSat and similar USB GPS dongles
- BU-353 style USB GPS receivers
- GPS devices connected through common USB-to-serial chipsets such as:
  - Prolific
  - CP210x
  - FTDI
  - CH340

Compatibility depends on the device actually outputting standard NMEA sentences that the integration can parse.

## How device detection works

The integration prefers known GPS VID/PID matches for supported hardware, but it also looks at:

- manufacturer and product strings
- serial metadata
- common GPS-related keywords
- common serial device path patterns

Because of that, devices that are not explicitly hardcoded may still appear in discovery and configuration UI as likely or possible GPS candidates.

## Configuration

You configure the integration by selecting the serial path for the GPS device.

Typical examples:

- `/dev/ttyUSB0`
- `/dev/ttyUSB1`
- `/dev/ttyACM0`

Useful endpoints:

- `GET /discovery`
- `GET /ui`
- `POST /config`
- `POST /deconfigure`
- `GET /state`
- `GET /diagnostics`

### Managed startup and upgrades

Upgrade Core first, then **recreate existing managed GPS containers through Core**.
A restart alone cannot add `PIPHI_INTEGRATION_ID`, the installed integration UUID
that Core supplies alongside `PIPHI_CONTAINER_ID`. The GPS startup pull opens
serial ports only for active configurations that match both IDs. Missing identity,
an unavailable Core, a denied request, or an empty response leaves ports closed.
Managed startup never replays the local snapshot. Standalone installations without
Core credentials or managed identity continue to restore locally saved receivers.

## Local development

Install dependencies:

```bash
npm install
```

Build the project:

```bash
npm run build
```

Run the test suite:

```bash
npm test
```

Start the runtime:

```bash
npm start
```

The local test flow uses the Node testkit through a repo-local dev dependency.
The production runtime dependency on `piphi-runtime-kit-node` now comes from npm
instead of a local workspace path.

## Indoor behavior and weak signal handling

GPS reception is always weaker indoors than near a window or outdoors.

This integration now keeps a best-known fix and exposes fix quality details so Core can distinguish between:

- current valid fix
- stale last-known fix
- active searching with no usable fix

When signal quality drops, the integration may continue surfacing the last good coordinates for a limited time while marking them as stale in runtime state and diagnostics.

## Runtime signals you should watch

Important fields exposed through state and diagnostics include:

- `fix_status`
- `fix_quality`
- `position_source`
- `fix_age_ms`
- `satellites`
- `hdop`

General interpretation:

- `fix_quality=excellent|strong|good|usable` means the receiver currently has a usable fix
- `fix_quality=weak` means the receiver has a low-confidence live fix
- `fix_quality=stale` means the integration is using the most recent last-known coordinates
- `fix_quality=searching` means the receiver does not currently have a usable position

## Deployment notes

The container runs without root or privileged mode. The orchestrator must grant only the selected host serial device (for example, `--device=/dev/ttyACM0`) and its owning group. Do not expose all of `/dev`.

Make sure:

- the GPS receiver is visible on the host
- the selected serial path exists
- the integration runtime has permission to access that path
- the container has an explicit grant for only the selected receiver

Operational routes require `X-PiPhi-Integration-Token` matching
`PIPHI_INTEGRATION_INTERNAL_TOKEN`; only `/health` is public. Configuration is
restored from Core at managed startup. Only standalone mode restores the
non-secret snapshot under `/var/lib/piphi`.

Diagnostics expose receiver health and fix quality but omit serial paths,
hardware serial numbers, coordinates, and telemetry payloads. Remove
`GPS_SIMULATION_MODE` (even if set to `false`) and replace legacy URI configurations
with serial device paths. Refresh waits up to 2.5 seconds for a newer valid
position. An open port or cached position alone cannot satisfy it.

Offline tests feed NMEA bytes through the serial parser using a test-only peer.
Artifact labs need an externally provisioned serial NMEA source or a receiver;
the in-process tests do not qualify hardware.

## Troubleshooting

### Device does not appear in discovery

Check:

- the receiver is connected and powered
- the serial path exists on the host
- the device exposes a serial interface
- the adapter is not being claimed by another process

If the device is NMEA-compatible but not explicitly recognized as a known GPS, it may still appear as a possible serial candidate.

### Coordinates are missing or unstable indoors

Try:

- moving the receiver near a window
- giving the receiver more time to acquire satellites
- using a receiver with a better antenna or external antenna
- checking `satellites`, `hdop`, `fix_quality`, and `fix_age_ms` in authenticated `/state`

### Coordinates look stale

If `position_source` is `last_known` or `fix_quality` is `stale`, the integration has temporarily lost a fresh live fix and is reporting the most recent valid location it saw.

### Permission problems opening the serial port

Check:

- user/group permissions on `/dev/ttyUSB*` or `/dev/ttyACM*`
- container device access
- whether another service already has the device open

### Unsupported device

A receiver may not work if it:

- does not expose a serial port
- does not output standard NMEA sentences
- requires proprietary initialization before it begins streaming location data

## Notes for integrators

Discovery returns richer device metadata, including confidence and detection reasons, to help diagnose why a device was recognized as a GPS candidate.

The test suite in this repo now exercises happy-path, negative-path, and
edge-case runtime behavior, including runtime-to-Core delivery paths through the
Node testkit.
