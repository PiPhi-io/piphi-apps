# Provenance

The implementation was derived from public interfaces at immutable revisions on 2026-11-29. No source code was copied into the runtime.

| Source | Immutable revision | Material reviewed |
|---|---|---|
| Home Assistant Core | [`caed1d35c8939e89e5a4431cb4e0efb5429eefca`](https://github.com/home-assistant/core/tree/caed1d35c8939e89e5a4431cb4e0efb5429eefca/homeassistant/components/wled) | `homeassistant/components/wled` and `tests/components/wled`: mDNS/manual lifecycle, MAC identity, dynamic segment entities, capability changes, WebSocket fallback, color normalization, presets, diagnostics, fixtures, snapshots, errors, and unload cleanup |
| Official WLED documentation | [`9e285e7be87dae5cd78daff9e3426744c2f647c8`](https://github.com/wled/WLED-Docs/tree/9e285e7be87dae5cd78daff9e3426744c2f647c8/docs/interfaces) | JSON API and WebSocket protocol, ranges, segment capability bits, effect metadata, reserved effects, frame limits, and custom-build fallback |
| WLED firmware | [`5e852a84e612b9a230c6d081b77f66d990783afc`](https://github.com/wled/WLED/tree/5e852a84e612b9a230c6d081b77f66d990783afc) | Current upstream implementation context and security guidance |
| python-wled | [`05bbb0f72e3e059dbac80f971713e300fb9cd154`](https://github.com/frenck/python-wled/tree/05bbb0f72e3e059dbac80f971713e300fb9cd154) | Maintained async client, models, fixture corpus, retry behavior, complete effect/palette fetching, preset caching, and WebSocket behavior |

The runtime pins the latest released client used by Home Assistant at review time, `wled==1.1.1`. Scaffold provenance remains in `manifest.json`: `@piphi-network/cli@0.6.0`, template scaffold `0.4.0`, `actuator-device`, `local-device`, Python/PDM, discovery onboarding. The dry run and printed tree were completed before creation. No app-local workflow was generated.

Home Assistant behavior is adapted rather than mirrored. PiPhi keeps a master entity even for one segment, maintains bounded reconciliation while WebSocket is active, rejects public/metadata endpoints, persists only normalized last-good state and stable MAC identity, and gates commands from the current segment and effect metadata.
