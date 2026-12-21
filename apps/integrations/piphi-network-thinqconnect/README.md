# PiPhi LG ThinQ Connect Integration

PiPhi integration for LG ThinQ appliances using the official ThinQ Connect
Python SDK.

## What this integration does

- discovers devices from a user's LG ThinQ account using a PAT, country code,
  and optional client id
- supports configuration, rehydration, and config sync through the PiPhi Python
  runtime kit
- normalizes status from many ThinQ device families into a common PiPhi entity
  model
- exposes entities, state, events, commands, and UI config endpoints
- delivers telemetry and runtime events back to PiPhi Core
- keeps unsupported appliances visible as read-only entities instead of dropping
  them

## Runtime SDK and testkit

- runtime SDK: `piphi-runtime-kit-python==0.8.1`
- ThinQ SDK: `thinqconnect`
- local test helper: `piphi-runtime-testkit-python`

The ThinQ SDK is imported lazily so tests can run with mocked client calls even
before the external dependency is installed locally.

## Local development

Install dependencies:

```bash
pdm install -G dev
```

Run the runtime:

```bash
pdm run python -m piphi_network_thinqconnect.app
```

Run tests:

```bash
pdm run pytest -q
```

The integration API defaults to `http://127.0.0.1:3667`.

## Important routes

- `GET /health`
- `POST /discover`
- `GET /entities`
- `GET /state`
- `POST /command`
- `POST /config`
- `POST /configs/sync`
- `POST /config/sync`
- `POST /deconfigure`
- `GET /ui-config`
- `GET /events`
- `GET /manifest.json`

## Discovery and onboarding

ThinQ onboarding is account-based. Discovery requires:

- `access_token`
- `country_code`
- optional `client_id`

Users discover devices from their ThinQ account first, then save one PiPhi
runtime config per selected device.

Discovery returns an account identity derived from the PAT and selected country.
The account and country must be selected explicitly before a device. PiPhi
rejects duplicate enrollment of the same account/device pair while allowing
multiple distinct devices from one account.

Discovery and configuration use an LG token. Remove the legacy `simulation_mode`
key (even when false) from saved configurations before restoring them. Enroll
real devices through discovery rather than reusing synthetic device IDs.
Offline tests inject washer, refrigerator, and air conditioner peers from `tests/`.

## Dashboard experience scope

The first dashboard phase intentionally ships one reusable **LG ThinQ
overview** experience instead of separate cards for every appliance model. It
adapts to negotiated entity capabilities and relies on Core's semantic theme
surface for light and dark appearance. A dedicated experience should only be
added when an appliance workflow cannot be expressed cleanly by the overview
or Core's canonical controls.

## Refrigerator capability model

Standard refrigerators are negotiated from each appliance's current ThinQ profile and
state rather than from a global model superset. The runtime preserves distinct
fridge, freezer, and convertible target temperatures; main-door state; power
save, eco, Sabbath, rapid-freeze, express-mode, and express-fridge state; and
fresh-air plus multiple water-filter instances when the appliance reports them.

Only controls present in the device's negotiated control surface are exposed.
Known commands retain the provider's exact parameter names and validate
profile-provided enum/range constraints. Unknown readable scalar properties are
available in the bounded `refrigerator.additional_capabilities` detail surface;
unknown writes are denied. See `src/refrigerator-capability-catalog.json` for
implemented, planned, and deliberately excluded upstream capabilities.
Kimchi refrigerators and wine cellars retain their separate device-family
contracts; their model-specific compartment/program semantics are not flattened
into this standard refrigerator representation.

## Polling behavior

Configured devices are polled on a background loop. The default polling
interval is 60 seconds and can be overridden per config.

MQTT is optional and polling remains authoritative. Disconnects, malformed or
excess messages, and queue saturation degrade to polling. Rate limits use bounded
backoff; the last good state remains available with `freshness.stale=true`.

`acquisition_status` describes the cloud read, not measurement freshness.
`acquired_at` is local receipt time. Only a new, non-cached status observation
sets `observed_at`, `last_updated` and the Core telemetry timestamp. Accepted
top-level status times are offset-aware ISO 8601 or Unix seconds/milliseconds
(10/13 integer digits); explicit units and simultaneous time fields must agree.
Future, regressed, conflicting or more than five-minute-old samples are rejected.
Repeated, offline, cached or undated reads do not publish measurements or confirm
a new observation. They retain the last dated reading when available; otherwise
the local view is stale with no observation date. A successful cloud read alone
does not establish when the appliance was sampled.

Request-ID refreshes report each config's outcome in `entries` or `failures`.
Only newly observed entries have a refresh timestamp. A partial batch has no
aggregate observation time; a fully confirmed batch reports its oldest sample.
Retries with the same request ID share the original result (up to 64 requests
in memory, scoped to the current runtime and configuration). Use a new ID for
a new read. Missing switch evidence leaves power state unknown.

## Control safety and qualification

Readable capabilities and controls are negotiated from the official SDK device
profile. Controls are labeled by risk. All appliance writes are **blocked and
unverified**. Only `refresh` can reach the provider through the command route.

## Removal, reauthentication, and privacy

Use `POST /deconfigure` to unload polling/MQTT work and remove the in-memory PAT.
Revoke the PAT separately in the LG ThinQ Developer portal when retiring an
account. Expired or revoked PATs return a guided `replace_pat` repair response;
replacement is validated before the existing identity is replaced.

State, events, logs, and diagnostics recursively redact tokens, authorization
headers, account labels, device names, email/IP values, and raw provider bodies.
The runtime retains only the bounded last-good state, recent bounded events, and
the durable automation idempotency ledger. Core remains the source of truth for
configuration restoration after restart.

## Compatibility notes

This runtime aims for broad device compatibility for discovery and status. Some
devices will be fully controllable, while others will remain read-only until
their ThinQ profile exposes a control surface the runtime can map safely.
