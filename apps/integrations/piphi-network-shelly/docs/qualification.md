# Qualification boundary

The automated release gate qualifies protocol normalization, authentication handling, TLS policy, SSRF/DNS-rebinding defenses, reconnect and notification reconciliation, bounded queue backpressure, lifecycle serialization, runtime contracts, and the non-root/read-only image. `tests/fixtures/device-matrix.json` is a deterministic protocol matrix spanning the declared Gen2, Gen3, and Gen4 component shapes. Model and firmware strings identify the protocol fixtures; they are not observations from a physical lab.

`software-readiness.json` records the shared six-category package-local rubric from `docs/software-readiness-rubric.json`. Its score is supporting engineering evidence only. Coverage is branch-aware, and `scripts/validate_coverage.py` applies separate package and critical-path gates to `state.py` and `shelly_client.py`. `scripts/verify_exact_image.py` verifies an exact image reference as UID/GID 10001, with a read-only root, runtime authentication, restart recovery, and fail-closed corrupt persistence followed by explicit quarantine recovery.

This evidence does **not** claim physical Shelly model or firmware qualification, Home Assistant certification, marketplace quality promotion, or runtime qualification. Governance remains draft, zero rollout, unrated, and unverified.

A later hardware record must identify exact model, hardware revision, firmware, auth mode, transport, component set, command results, reconnection behavior, and image digest. Gen1/CoIoT, battery sleepers, covers, climate, cameras, scripts, virtual components, BLE proxy/range extender, OTA, and arbitrary RPC remain excluded regardless of hardware evidence.
