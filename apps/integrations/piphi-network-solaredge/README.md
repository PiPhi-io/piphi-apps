# PiPhi SolarEdge

Read-only monitoring for owner-approved SolarEdge sites through the supported V2
Site Access OAuth contract. It exposes interval production/consumption/grid data,
energy totals, optional device inventory, stale/reauth state, diagnostics, and a
bounded manual refresh action.

## Setup

1. Configure a SolarEdge Site Access application with this runtime's public
   `/oauth/callback` URL and `SITE_DATA`; add `DEVICE_DATA` for inventory.
2. Provide `PIPHI_SOLAREDGE_CLIENT_ID`, `PIPHI_SOLAREDGE_CLIENT_SECRET`, and
   `PIPHI_SOLAREDGE_REDIRECT_URI` as runtime secrets.
3. Core calls authenticated `POST /oauth/start`. Open the returned SolarEdge URL,
   sign in as the site owner, explicitly choose one site, and approve.
4. SolarEdge returns to `/oauth/callback`; PiPhi validates one-time state,
   exchanges the code, verifies the selected site, and commits configuration.
5. Repeat for another site. The same site cannot be configured twice.

OAuth refresh tokens rotate and are owner-only persisted under `/var/lib/piphi`.
Reauthorization with the same config ID is transactional: the working session is
kept unless the replacement can authenticate and produce a first snapshot.

## Operations

- Default power and overview cadence: one hour. Minimum power cadence: 15 minutes.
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

## Testing and qualification

Tests are deterministic and network-disabled. Frozen fixtures record their
provider-document provenance. Failure injection covers token rotation, callback
replay, partial endpoints, auth/rate errors, stale/recovery state, transactional
replacement, persistence, identity, redaction, statistics, route auth, and
release contracts. See [the contract research](docs/solaredge-library-research.md)
and [quality evidence](quality-scale.yaml).

Simulator success is not live qualification. No credentials or live sites were
used; marketplace qualification remains `unverified`.
