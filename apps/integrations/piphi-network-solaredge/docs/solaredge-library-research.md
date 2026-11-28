# SolarEdge V2 Site Access contract

Verified from SolarEdge's public provider documentation on 2026-11-28. No account,
credential, developer application, or live site was used.

## Supported contract

- Site Access uses OAuth 2.0 authorization code and a Bearer token.
- Authorization starts at `https://connect.solaredge.com/authorize` with the
  registered `client_id`, `redirect_uri`, requested scopes, and an opaque `state`.
- The owner explicitly picks one site. The callback includes a one-use `code`,
  that site's `site_id`, and the echoed `state`. Connecting another site requires
  another approval.
- Code exchange and refresh are JSON POST requests to
  `https://monitoringapi.solaredge.com/v2/oauth2/token`.
- Access tokens last two hours. Every refresh returns a new access/refresh pair;
  the old refresh token stops working. A refresh token expires after 14 days of
  inactivity.
- Revocation is a JSON POST to
  `https://monitoringapi.solaredge.com/v2/oauth2/revoke-token`.
- `SITE_DATA` covers site metadata and aggregated site measurements;
  `DEVICE_DATA` covers device metadata and measurements.
- API calls use `/v2` routes and `Authorization: Bearer ...`. 401 means missing,
  expired, revoked, or malformed authorization. 403 includes site/scope/tier
  denial. 429 with `Retry-After` is a minute rate limit; 429 without it may be a
  monthly credit limit and must not be tight-loop retried.

The implementation uses `httpx` directly so its supported URL, auth header,
timeouts, refresh rotation, and error translation remain explicit and testable.
It has no query-key authentication path and rejects non-V2 production bases.

## Polling and product boundary

The Free tier documentation describes 2,000 monthly credits and 10 calls/minute.
The default one-hour interval is conservative. PiPhi requests a recent 15-minute
power interval and a slower overview. It honors source timestamps and site time
zones, preserves last-good values on partial/outage failures, bounds inventories,
and deduplicates historical totals by source timestamp and values.

The basic Monitoring API provides interval power, not the approximately
three-second Advanced Monitoring live power-flow service. PiPhi does not label
interval data as real-time. Optional device inventory is omitted when
`DEVICE_DATA` is not granted; site data continues with a scoped partial-failure
diagnostic.

## Qualification boundary

CI uses frozen provider-shaped fixtures, an in-process OAuth/API simulator,
controlled clocks, and disabled external networking. This proves request shape,
state/rotation/revocation behavior, parsing, retries, persistence, and PiPhi
runtime contracts. It does **not** prove a real SolarEdge consent screen, live
site payload variants, paid-tier behavior, hardware accuracy, or provider
availability. Marketplace qualification therefore remains `unverified`.

## Authoritative sources

- [Authentication](https://api-docs.solaredge.com/docs/developer-platform/g09jmvp5t2cok-authentication)
- [Applications](https://api-docs.solaredge.com/docs/developer-platform/z3lbt82nwzxe4-applications)
- [Homeowner and Self-Access Guide](https://api-docs.solaredge.com/docs/developer-platform/df8kx5j4z9vi0-homeowner-and-self-access-guide)
- [Aggregation and Polling Strategy](https://api-docs.solaredge.com/docs/developer-platform/pif9q8f76oz2d-aggregation-and-polling-strategy)
- [Tiers and Rate Limits](https://api-docs.solaredge.com/docs/developer-platform/pwh8p4k2wtajh-tiers-and-rate-limits)
- [Support and FAQ](https://api-docs.solaredge.com/docs/developer-platform/uvpdtwvzb3wj4-support-and-faq)
