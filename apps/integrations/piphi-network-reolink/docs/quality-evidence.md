# Reolink 0.3.1 executable quality evidence

This release adopts the testing philosophy of Home Assistant's Reolink config flow, coordinator,
entity, push-event, and IQS suites where those ideas map to PiPhi. It does **not** claim Home
Assistant certification, vendor certification, registry promotion, or physical camera/NVR
qualification.

The network-disabled suite uses deterministic transports, injected monotonic and wall clocks,
failure injection, Hypothesis properties, and frozen normalized model-class fixtures. Fixture
provenance and limitations are in `tests/fixtures/models/PROVENANCE.md`.

Executable coverage includes:

- verified setup, classified 401/403/429/5xx failures, transactional credential/host replacement,
  duplicate hardware/channel rejection, repair state, and stable host/channel identity;
- capability-scoped entities, baseline suppression, push reconnect/poll fallback, transition
  deduplication, bounded queues/backpressure, and battery-safe cadence;
- unavailable/stale/last-good retention, explicit removal, restart restoration, and unload cleanup;
- local-target/redirect/SSRF policy, default HTTPS verification semantics, recursive diagnostics
  redaction, fail-closed route auth, and secret-free persistence;
- immutable multi-architecture release metadata, OCI labels, SBOM/provenance/attestation presence,
  non-root/read-only execution, health, and denial of unauthenticated runtime routes.

No media streaming, firmware action, arbitrary upstream method, account administration, factory
reset, or new high-impact control is implemented. The only action remains bounded, read-only
`refresh`. Marketplace governance remains exactly beta, 1% rollout, active, Bronze, and
qualification unverified.
