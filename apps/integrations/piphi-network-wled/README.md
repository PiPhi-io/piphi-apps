# PiPhi WLED

Local PiPhi integration for WLED firmware 0.14 and later. It discovers `_wled._tcp.local.` devices or accepts a manual private-network host, verifies stable hardware MAC identity, and exposes the master light plus every existing segment.

## Supported v1 surface

- Master and segment power and brightness.
- RGB, RGBW, and relative CCT control only when the segment capability bits permit it.
- Device-advertised effects and palettes. Reserved effects are filtered by `python-wled`; palette, speed, and intensity controls follow current effect metadata.
- Existing preset activation. Preset and playlist editing are not supported.
- WebSocket state updates with bounded HTTP reconciliation and polling fallback for custom builds without WebSockets.
- Dynamic segment topology, stale/offline/recovery state, stable MAC identity, redacted diagnostics, and restart restoration of last-good normalized state.

Firmware updates, segment creation/deletion, playlist editing, usermods, 2D/audio configuration, realtime UDP or binary pixel streams, arbitrary JSON, and OTA are deliberately excluded. See [`capability-catalog.json`](capability-catalog.json).

## Configuration and security

The `host` must be an RFC1918, ULA, or link-local IP address, or a `.local`/`.lan` name resolving only to those ranges. URLs, ports, redirects, loopback, multicast, public addresses, and cloud metadata addresses are rejected. A changed address is accepted only after the WLED API reports the configured MAC. WLED itself uses unencrypted local HTTP and `ws://`; do not expose a device or this runtime to the internet.

All routes except `/health` require `X-PiPhi-Integration-Token` matching `PIPHI_INTEGRATION_INTERNAL_TOKEN`. Missing server authentication fails closed. The container runs as UID/GID 10001 with a read-only root filesystem; `/var/lib/piphi` is the only writable state volume.

## Development

```bash
pdm install -G dev
pdm run pytest
pdm run ruff check src tests
pdm run mypy src/piphi_network_wled
pdm run python scripts/validate.py
npx --yes @piphi-network/cli@0.6.1 validate -C .
npx --yes @piphi-network/cli@0.6.1 inspect -C .
npx --yes @piphi-network/cli@0.6.1 publish-check -C .
```

Root CI additionally validates `piphi-app.json`, builds the non-root container for `linux/amd64` and `linux/arm64`, and checks the exact version/image release contract. There are intentionally no nested workflows.

The tests use captured protocol fixtures and deterministic fake transports. They do not claim physical firmware, LED electrical behavior, Wi-Fi, mDNS interoperability, or hardware qualification. Governance remains draft, 0% rollout, active, unrated, and unverified until that separate qualification is complete.

See [`docs/provenance.md`](docs/provenance.md) for immutable sources and adaptation notes.
Release-candidate and immutable-image gates are recorded in
[`docs/0.1.1-hardening-evidence.md`](docs/0.1.1-hardening-evidence.md).
