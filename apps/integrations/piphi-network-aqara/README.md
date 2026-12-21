# piphi-network-aqara

PiPhi runtime integration for Aqara cloud devices through the Aqara Open API.

## Current scope

- Discovers devices from an Aqara account using the Open API
- Configures one PiPhi runtime entity per Aqara `did`
- Queries device resources dynamically from the device model
- Polls current resource values on a configurable interval
- Accepts Aqara HTTP push updates at `/push/aqara`
- Subscribes mapped Aqara resources and negotiated reportable traits automatically
- Maps common Aqara resources into PiPhi capabilities such as temperature, humidity, battery, motion, contact, leak, smoke, gas, carbon monoxide, particulate matter, switch state, lighting, thermostat setpoints, fan speed, filter life, cover position, and lock state
- Supports read-only monitoring and an explicit refresh action; all device and scene writes are disabled pending an authoritative per-model allowlist
- Emits metadata-decoded button, rotation, cube, and vibration events from real-time trait reports
- Supports config sync, diagnostics, health, and event delivery through the PiPhi Python runtime SDK

## Authentication

The preferred setup uses Aqara's documented delegated OAuth2 flow through `/oauth/start` and `/oauth/callback`. Provider-owned `AppID`, `AppKey`, `KeyID`, and the registered HTTPS redirect URI are supplied as runtime environment variables and never returned by diagnostics.

The compatibility flow also accepts Aqara Open API access in two ways:

- supply an existing `access_token` and `open_id`
- supply `account` plus `auth_code` so the runtime can exchange it for tokens

When Aqara rejects an expired access token, the runtime records a nonsecret refresh-token fingerprint in private storage before submitting the refresh. A successful rotation updates all devices sharing that grant and clears the pending marker atomically. If the response is lost or the new credentials cannot be saved, the marker blocks reuse across polls, discovery and restarts. Reauthorize the same account and device through OAuth or supply a fresh access and refresh token pair on the existing config. Replaying an old snapshot or changing only the access token cannot recover an uncertain grant.

The configured region is part of the account identity boundary. An existing config cannot be moved to another region or `did` in place, and duplicate account/region/device tuples are rejected. Runtime configuration cannot override the API domain: each region is pinned to Aqara's official endpoint allowlist.

## Capability negotiation

The runtime queries Aqara resource and trait metadata for each model and advertises only observed capabilities backed by that device. Generic writable metadata and inferred resource names are not authorization to control a device. Switch, lighting, climate, fan, cover, scene, lock, camera, and other consequential writes are not advertised or dispatched. Reintroducing a control requires an authoritative model/resource/trait allowlist, exact bounds or enums, and postcondition tests. See `capability-catalog.json` for implemented, planned, and excluded families.

## Removal and revocation

`POST /deconfigure` and `POST /oauth/revoke` remove local credentials, persistent config, tasks, and subscriptions. Aqara's supported OAuth documentation does not define a token-revocation endpoint, so PiPhi makes no undocumented revocation request. Complete provider-side revocation through Aqara account controls after local removal.

## Aqara Console HTTP Push

The runtime supports Aqara HTTP Push for near-real-time updates.

1. Start the runtime and configure at least one device successfully.
2. Open `GET /ui-config` or `GET /diagnostics` on the runtime.
3. Copy the reported webhook URL, which points to `/push/aqara`.
4. In Aqara Developer Console, enable `HTTP Push` and set the push address to that webhook URL.
5. Aqara will send the authorized account `accessToken` in the `token` request header.

Notes:

- PiPhi subscribes mapped resources with `config.resource.subscribe` and negotiated reportable traits with `spec.config.trait.subscribe` after a config succeeds.
- The webhook handles `resource_report`, `spec_report`, online/offline, name-change, and `control_fail` messages.
- Repeated push messages with the same `msgId` are ignored to avoid replaying state and events.
- Older resource and trait reports are ignored when Aqara delivers them out of order for a path that already has a newer timestamp.
- Push authentication is possession-based: Aqara's `token` header must match a configured access token. PiPhi compares it in constant time and, when `openId` is present, also requires the configured account identity to match.
- Replay keys are scoped to the token/account and reserved atomically before processing. They are retained in a bounded in-memory window, so polling remains the authoritative recovery path across process restarts. TLS termination and request-size/rate limits must be enforced by the deployment ingress; Aqara does not provide a separate request signature in this HTTP Push flow.

## Diagnostics

`GET /diagnostics` includes:

- active configuration, poll-task, subscription, connectivity, error, and reauthentication counts
- last push received, processed, duplicate, and error information
- tracked push `msgId` count for dedupe visibility

Diagnostics and public state are recursively scrubbed for configured credentials. Diagnostics additionally redact account/device PII and raw error text is scrubbed before it is exposed or emitted as an event.

`GET /ui-config` includes the same webhook path/header details in a setup-friendly format.

## Local development

```bash
pdm install -G dev
pdm run uvicorn piphi_network_aqara.app:app --reload --port 3671
```

## Container build

Core allocates `PORT` (manual default `3671`). Managed host networking binds
loopback; bridge and manual launches bind all interfaces. The managed health
probe checks the package and Core-issued runtime ID. `piphi-aqara-open-api-data`
is the logical storage key for private credentials and the action ledger at
`/var/lib/piphi/aqara`. Core must scope fresh volumes to the installation and
integration, verify ownership, and retain the actual predecessor mount on
replacement. The manual example below is for a separate, single local install.

Core snapshots update device settings while retaining the locally rotated grant
for the same account and device. Use explicit `/config` reauthorization to
replace credentials. An unavailable device stays on disk for retry until removed.

```bash
docker build -t ghcr.io/piphi-io/aqara-open-api:0.2.0 .
docker run --rm --read-only --cap-drop ALL --tmpfs /tmp:rw,noexec,nosuid,size=16m -v piphi-aqara-open-api-manual:/var/lib/piphi/aqara -p 127.0.0.1:3671:3671 ghcr.io/piphi-io/aqara-open-api:0.2.0
```

## Testing

```bash
pdm run pytest
```

Tests and release qualification use synthetic frozen fixtures and a network-disabled simulator. They are not live account/device qualification; marketplace qualification remains `unverified`.
