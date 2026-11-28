# PiPhi Network Tesla EV

This PiPhi runtime connects a Tesla account through Tesla's supported Fleet API.
It discovers account vehicles, reads non-waking cached state, can make an explicit
budgeted live read while a vehicle is online, and optionally performs a confirmed,
bounded wake. It does not implement signed vehicle commands.

The package's existing PiPhi marketplace state remains **stable**, **100% rollout**,
**active**, **Bronze**, and **qualification unverified**. The package-local Home
Assistant IQS mapping is behavioral evidence only; it is not Home Assistant
certification and does not promote marketplace quality.

## Supported behavior

- Tesla authorization-code OAuth with state, PKCE, rotating refresh tokens,
  account-subject uniqueness, and explicit reauthentication.
- Dynamic account vehicle inventory with opaque stable PiPhi account and vehicle
  IDs. VINs and Tesla account subjects remain private runtime data.
- Sleep-preserving `vehicle_data_cached` reads and last-good state. A normal
  refresh never wakes a vehicle.
- Optional live `vehicle_data` only when explicitly requested, online, and within
  durable account/vehicle budgets.
- Optional `wake_up`, disabled by default, requiring write opt-in, explicit
  confirmation, durable idempotency, daily budget, cooldown, and at most 60 seconds
  of readiness checks. Wake is never blindly retried.
- Typed handling for 401, 403, 408, 421, 429/`Retry-After`, billing suspension,
  vendor failure, stale state, and recovery.

See `capability-catalog.json` for implemented, planned, and deliberately excluded
Tesla Fleet surfaces.

## Installation and removal

PiPhi deploys the Linux image as an unprivileged `piphi` user with all capabilities
dropped, a read-only root filesystem, and one writable persistent volume at
`/var/lib/piphi/tesla-ev`. Only `GET /health` and the state-protected OAuth callback
are public; every operational route requires PiPhi runtime authentication.

Removing an account through `/deconfigure` unloads its entities and deletes local
tokens, VIN mappings, budget/backoff state, and snapshots. `/oauth/revoke` also
returns Tesla's official consent-management URL so the user can revoke provider
consent. Tesla does not document a third-party programmatic revocation endpoint.

## Provider application configuration

The operator must provision an authorized Tesla developer application and set:

- `PIPHI_TESLA_CLIENT_ID`
- `PIPHI_TESLA_CLIENT_SECRET`
- `PIPHI_TESLA_REDIRECT_URI` (an HTTPS callback registered with Tesla)
- `PIPHI_INTEGRATION_INTERNAL_TOKEN` (injected by PiPhi Core)

This repository and its release qualification require no live credentials. Do not
paste access or refresh tokens into PiPhi configuration. The runtime sends tokens
only to Tesla's fixed regional Fleet API hosts and sends OAuth exchanges only to
`fleet-auth.prd.vn.cloud.tesla.com`; endpoint overrides are rejected.

Start setup with authenticated `POST /oauth/start`, complete Tesla consent at the
returned URL, then submit the opaque callback `oauth_session` to `POST /config`.
The account inventory is validated before any active configuration is replaced.
A duplicate account or a reauthentication account-subject mismatch fails closed.

## Configuration parameters

- `region`: `na`, `eu`, or `cn`; OAuth token identity remains authoritative.
- `include_location`: defaults to `false`; requires separate `vehicle_location`
  consent. Shared vehicles with `hide_private` never expose location.
- `read_only`: defaults to `true`.
- `enable_wake`: defaults to `false` and requires `read_only=false` plus
  `vehicle_cmds` consent.
- `request_budget_per_day`, `cached_data_budget_per_day`,
  `live_data_budget_per_day`, `wake_budget_per_day`, and
  `wake_cooldown_minutes`: conservative durable ceilings below vendor limits.

Configuration and reconfiguration are transactional. Failed validation leaves the
active session and settings untouched. Core re-submits configuration after restart;
the runtime restores the same opaque identities and local rotating credential state.

## Automation and actions

`refresh` performs summary plus cached data by default. `force_live=true` requests
live data only when the caller deliberately accepts the cost and budget.

`wake_up` requires `confirm_wake=true`. Completed results are durably idempotent.
An action running during process loss is restored as `interrupted`, never silently
replayed. The behavior contract declares one target only and no automatic retry.

State-based conditions and triggers may consume last-good values, but should inspect
`stale`, `dataQuality`, `vehicleState`, and `errorCategory` before consequential use.

## Privacy and data lifecycle

Location is off by default. Without opt-in the live request omits both `drive_state`
and `location_data`. Tokens, authorization codes, state/PKCE values, account IDs,
VINs, location, route, heading, and speed are recursively scrubbed from logs,
errors, state, events, diagnostics, and action results. Precise opted-in location may
be sent as current PiPhi telemetry; this integration does not maintain location
history. Deconfiguration removes local private data.

## Failure and troubleshooting

- `provider_credentials_not_configured`: configure the three Tesla application
  environment variables; do not substitute user tokens.
- `login_required` / `auth_failed`: run reauthentication. Password reset, refresh
  rotation, consent change, or revocation can require user login.
- `scope_or_consent_denied`: reauthorize only the required scope; location and wake
  remain disabled until separately granted.
- `wrong_region`: restart setup with the OAuth token's supported region.
- `rate_limited` / `retry_after_active`: last-good data remains available and the
  runtime waits for the server's bounded backoff.
- `billing_suspended`: resolve the Tesla developer application's billing status.
- `asleep` / `offline`: cached values remain marked stale; PiPhi does not wake to
  satisfy freshness.

## Testing and qualification boundary

```bash
pdm install --check
pdm run pytest
pdm run python scripts/validate.py
pdm run python scripts/check_release.py v0.3.0
```

Tests use an HTTP-level deterministic Fleet/OAuth simulator, controlled clock,
failure injection, and property checks. The release image is qualified with Docker
networking disabled and a read-only root filesystem across restart. Fixture sources
are recorded in `tests/fixtures/provenance.json`.

Simulator success is **not** live Tesla qualification. No Tesla credentials,
provider authorization, legal approval, account, vehicle, firmware, shared-driver
cohort, region, billing behavior, or long-running field soak is claimed. Marketplace
qualification therefore remains `unverified`.

## Development

```bash
pdm run piphi-network-tesla-ev
```

The runtime listens on port `3090`. Contract routes include `/health`, `/oauth/start`,
`/oauth/callback`, `/oauth/revoke`, `/config`, `/configs/sync`, `/deconfigure`,
`/entities`, `/state`, `/events`, `/diagnostics`, and `/command`.
