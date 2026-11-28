# Tuya HA philosophy parity ledger

Home Assistant's official Tuya integration is cloud-based. PiPhi is a configured-device, local-LAN runtime with optional cloud discovery/local-key assistance. These rows map lifecycle philosophy, **not cloud feature parity or HA certification**.

| Area | PiPhi evidence | Boundary |
|---|---|---|
| Validate before setup | `state.apply_config`, `tests/test_hardening.py` | LAN status handshake only |
| Duplicate prevention and explicit target | `ensure_unique_device_identity`, command target tests | Device ID is stable; address is mutable |
| Reauth/reconfigure/key rotation | candidate session is verified before atomic swap | Cloud account reauth is not runtime control |
| Stable entity identity | config/device ID survives address and key changes | No HA entity-registry claim |
| Unload/removal | tracked task/session cancellation and deconfigure tests | Core owns config resync |
| LAN loss/reconnect/sleep | bounded stale/last-good/sleep states and deduplicated errors | Synthetic transport qualification |
| Diagnostics | normalized operational summary, no config/raw DPS | Raw DPS is transport-internal |
| Actions | exact model mapping allowlist, post-write verification and rollback | No physical model mapping ships |
| Runtime security | fail-closed route token, persistent idempotency ledger, bounded I/O | `/health` alone is unauthenticated |
| Supply chain | namespaced release workflow, multi-arch OCI, SBOM/provenance/attestation | Exact digest verified after publish |
