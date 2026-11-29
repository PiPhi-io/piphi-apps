# Aqara HA philosophy parity ledger

Home Assistant's testing and Integration Quality Scale inform this package's lifecycle and evidence practices. These rows map engineering philosophy to PiPhi and Aqara's documented Open API; they do **not** claim Home Assistant certification, feature parity, or live Aqara qualification.

| Area | PiPhi evidence | Boundary |
|---|---|---|
| Account setup | delegated OAuth state, callback, and bounded session tests in `tests/test_hardening.py` | Official regional OAuth endpoints only |
| Validate before setup | candidate credentials and selected device are resolved before config replacement | Deterministic simulator; live tenants remain unverified |
| Duplicate prevention and stable identity | account/region/device-scoped `stable_entity_id` and duplicate-config tests | No Home Assistant entity-registry claim |
| Reauthentication | refresh-token compatibility and transactional config replacement tests | No undocumented provider revocation endpoint |
| Unload and removal | subscription cleanup, task cancellation, local credential deletion, and restart tests | Provider-side removal uses Aqara account controls |
| Availability and recovery | stale/last-good state, bounded retries, pagination, concurrency, and controlled-clock tests | Synthetic failures do not qualify regional uptime |
| Push updates | authenticated resource/trait push parsing, deduplication, and event tests | Real provider webhook delivery remains unverified |
| Diagnostics and privacy | recursive redaction, canary tests, private atomic persistence, and fail-closed routes | Production credentials are never fixture inputs |
| Consequential controls | manifest, behavior contract, capability catalog, and runtime expose only `refresh` | Device and scene writes require a future authoritative per-model/resource allowlist |
| Runtime security | non-root image, read-only rootfs, dropped capabilities, network-disabled qualification, durable idempotency | `/health`, OAuth callback, and provider-authenticated push are the only public routes |
| Supply chain | `apps/aqara-open-api/v0.2.0`, multi-arch OCI digest, labels, SBOM, provenance, and GitHub attestation | Simulator evidence keeps qualification `unverified` |
| Governance parity | source and registry tests pin Bronze, stable, 100% rollout, active lifecycle, and `unverified` | No tier or qualification promotion is implied |

Frozen source provenance and the simulator/live boundary are recorded in `tests/fixtures/provenance.json` and `docs/ha-testing-audit.md`.
