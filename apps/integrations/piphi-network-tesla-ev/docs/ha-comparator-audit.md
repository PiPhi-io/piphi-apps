# Immutable Home Assistant Tesla Fleet comparator audit

Audited comparator: `home-assistant/core@76823177f8d296dbbf017fe59627757b695e71d5`.
This is a behavioral comparison, not Home Assistant certification and not a reason
to promote PiPhi marketplace quality.

## Adopted behavior

- OAuth account subject is the uniqueness boundary; duplicate setup and reauth
  account mismatch fail closed.
- Setup validates account access before committing configuration.
- Sleeping/offline vehicles preserve last-good data and are not implicitly woken.
- 401 token expiry may rotate the refresh token and retry a safe read once;
  `login_required` starts reauthentication instead of looping.
- 429 preserves data and applies server backoff; diagnostics redact account,
  vehicle, token, VIN, and location data.
- Account unload removes entities, state, credentials, ledgers, and tasks.

## PiPhi adaptations and stronger evidence

- OAuth uses state plus PKCE and stores rotating credentials in an atomic private
  file, while PiPhi configuration stores only an opaque account reference.
- Reconfigure is transactional and stale vehicles are removed on successful
  inventory reconciliation. Both are recorded as open items in the comparator.
- HTTP-level fake OAuth/Fleet transports validate destinations, headers, query
  minimization, envelopes, and failure responses. Tests do not patch the methods
  under test with look-alike return values.
- A controlled clock proves state expiry, Retry-After, wake cooldown, bounded
  readiness, and durable budgets without sleeping or networking.
- Property tests cover opaque identity, recursive redaction, and budget ceilings.
- Release qualification runs the exact image with `--network none`, a read-only
  root filesystem, and a persistent state volume. It remains simulator-only;
  live Tesla account and vehicle qualification is explicitly unverified.

## Comparator items not inherited

Home Assistant's `quality_scale.yaml` marks config flow coverage, config-flow
simplification, test cleanup/coverage, examples/use cases, exception translations,
reconfiguration, and stale-device cleanup incomplete. PiPhi claims only its own
package-local executable evidence and preserves its existing Bronze marketplace
tier, stable lifecycle, 100% rollout, and unverified qualification.
