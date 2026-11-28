# Changelog

## 0.3.1 — 2026-11-28

- Corrected managed-release build arguments so immutable images carry the
  source revision and release version labels supplied by the workflow.
- Made exact-digest verification inspect each pulled platform image so Docker
  healthcheck metadata is verified without lossy OCI normalization.

## 0.3.0 — 2026-11-28

- Replace query-key access with supported SolarEdge V2 Site Access OAuth,
  rotating refresh tokens, and revocation.
- Add multi-site lifecycle, transactional reauth/reconfigure, stable identity,
  bounded tasks and pagination, restart deduplication, stale/recovery state, and
  partial endpoint failure handling.
- Add network-disabled fixtures, controlled clocks, failure injection, property
  tests, PiPhi security/release gates, IQS-inspired evidence, and exact-digest
  verification with an explicit simulator/live qualification boundary.
- Preserve Bronze, stable 100% rollout, active lifecycle, and unverified
  qualification.

## 0.2.2 — 2026-10-05

- Replace two embedded sandboxed widgets with one signed, integration-owned
  declarative experience containing Energy Flow and Production Summary.
- Add SolarEdge and Quiet themes, source-scoped bindings, freshness contracts,
  history/popout/details/refresh interactions, and Core card replacements.
- Record timestamped live power history and poll heartbeats while deduplicating
  slower production-summary samples.
- Preserve the last good measurements on SolarEdge read failures and expose
  poll, Core-delivery, and sample freshness through health and diagnostics.
- Add Runtime TestKit delivery coverage, current Core package-contract tests,
  deterministic signing tests, release invariants, and accessibility checks.
- Run the runtime image as a non-root user with a persistent SDK automation
  ledger and container health check.
- Prepare immutable runtime and experience release workflows. Runtime `v0.2.2`
  targets the existing Docker Hub repository authorized by the OIDC connection.
