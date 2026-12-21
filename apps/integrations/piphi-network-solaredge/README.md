# PiPhi SolarEdge

Read-only monitoring for owner-approved SolarEdge sites using a V2 Site Access
OAuth implementation tested with synthetic responses. It exposes interval production/consumption/grid data,
energy totals, optional device inventory, stale/reauth state, diagnostics, and a
bounded manual refresh action.

## Setup status

**Managed Core OAuth is not established.** The runtime exposes authenticated
`POST /oauth/start` and a one-time-state `/oauth/callback` handler. These routes
alone do not establish Core orchestration, public callback routing, site selection,
or a working owner authorization flow. Managed onboarding and provider
qualification remain on hold.

Core must provision `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`
before startup. Operational requests cannot set them. Both `container_id` and
`containerId` must match when supplied. The public OAuth callback requires
one-time state bound to the provisioned container. If saved configurations lack
explicit matching scope or have ambiguous ownership, restore is blocked. Inspect
the private store and provisioning before attempting recovery.

The runtime expects `PIPHI_SOLAREDGE_CLIENT_ID`, `PIPHI_SOLAREDGE_CLIENT_SECRET`
and `PIPHI_SOLAREDGE_REDIRECT_URI` for the provider OAuth handlers. The API,
token and authorization destinations are fixed. Tests inject an in-process HTTP
transport; production does not accept fixture URL overrides.

OAuth refresh tokens rotate and are owner-only persisted under `/var/lib/piphi`.
Reauthorization with the same config ID is transactional: the working session is
kept unless the replacement can authenticate and produce a first snapshot.
The single runtime writer persists a refresh-token digest before exchange and
updates an existing grant before the next read, including during startup restore.
An uncertain exchange, failed successor write or rejected replacement must not
retry the consumed grant. A new authorization is required if no valid successor
was committed. Do not roll the private store back to an older token pair.

If a new or replacement grant rotates and either its first power read or the
final configuration save fails, the runtime discards the candidate. Any previously
working grant stays active and persisted. Configuration returns HTTP 409 with
`detail.reauth_required=true`; obtain a fresh authorization rather than retrying
the submitted grant. The spent-token check survives restart. During restore,
an already saved grant's verified rotation is written before the power read,
so a subsequent read failure does not discard that successor.

## Operations

- Default power and overview cadence: one hour to conserve provider credits.
  Minimum power cadence: 15 minutes. Poll frequency does not extend freshness.
- Live readings require finite power and an offset-aware observation within the
  last 20 minutes. A measured zero is valid. Overview and request-window times
  cannot establish power freshness. Failed reads keep prior values marked stale.
  Between hourly polls, `/state` marks samples older than 1,200 seconds stale and
  unavailable; `/health` and `/diagnostics` count them as stale. Cached reads do
  not poll, advance observation times or count expiration as a read failure.
- `POST /command` with `refresh` is bounded and idempotent through the PiPhi action
  ledger.
- `POST /oauth/revoke/{config_id}` revokes provider access before local removal.
- Removing a config cancels its poll task, closes its transport, and removes its
  persisted token pair.
- 401 requests one refresh and then requires reauthorization; 403 fails closed;
  429 honors `Retry-After`; partial overview/inventory failures do not erase a
  valid site snapshot.
- All operational, configuration, discovery, diagnostic, entity, state, event,
  command, and OAuth-start/revoke routes require PiPhi runtime authentication.
  Only `/health` and the one-time-state-protected callback are public.

## Security and runtime

The image runs as `piphi`, supports a read-only root filesystem with only
`/var/lib/piphi` writable, has a healthcheck, and does not expose OpenAPI/docs.
Tokens, authorization codes, state, and client secrets are excluded from state,
telemetry, events, diagnostics, and translated provider errors.
The module listener disables access logging. The Windows native ASGI entrypoint
also filters query-bearing Uvicorn access records, since it bypasses the module
listener. Any upstream listener must also omit OAuth query strings.

## Testing and qualification

Tests are deterministic and network-disabled. Frozen fixtures record their
provider-document provenance. Failure injection covers token rotation, callback
replay, partial endpoints, auth/rate errors, stale/recovery state, transactional
replacement, persistence, identity, redaction, statistics, route auth, and
release contracts. See [the contract research](docs/solaredge-library-research.md)
and [quality evidence](quality-scale.yaml).

Simulator success is not live qualification. No credentials or live sites were
used; marketplace qualification remains `unverified`.
