# Scaffold and research provenance

- Scaffolded with pinned `@piphi-network/cli@0.6.0` on 2026-11-29.
- The required command was previewed first with `--dry-run --print-tree`, then run without those two flags. It generated scaffold version `0.4.0`; no nested workflow was requested or created.
- Home Assistant Core Shelly implementation and tests were inspected at immutable revision [`caed1d35c8939e89e5a4431cb4e0efb5429eefca`](https://github.com/home-assistant/core/tree/caed1d35c8939e89e5a4431cb4e0efb5429eefca/homeassistant/components/shelly).
- The maintained upstream Python client was inspected at immutable revision [`1491f38014676e1c09537e2ab8b91557e115ef6b`](https://github.com/home-assistant-libs/aioshelly/tree/1491f38014676e1c09537e2ab8b91557e115ef6b). HA Core at the frozen revision pins `aioshelly==14.6.1`, which this integration also pins.
- Official protocol sources: [RPC protocol](https://shelly-api-docs.shelly.cloud/gen2/General/RPCProtocol/), [RPC channels](https://shelly-api-docs.shelly.cloud/gen2/General/RPCChannels/), [authentication](https://shelly-api-docs.shelly.cloud/gen2/General/Authentication/), [component concept](https://shelly-api-docs.shelly.cloud/gen2/General/ComponentConcept/), and [Shelly service](https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Shelly/).

HA patterns adapted here include MAC-stable device identity, component-key entity identity, mDNS/manual setup, auth/no-auth paths, capability negotiation from actual components and method lists, retained last-known state while unavailable, reconnect reconciliation, config-change reload semantics, and strict diagnostics redaction. PiPhi-specific hardening adds local-address pinning, DNS-rebinding rejection, a bounded notification queue, gap-triggered HTTP reconciliation, explicit write allowlists, persistent idempotency, and read-after-write.

Physical model and firmware qualification is intentionally separate from simulator and fixture evidence. Governance remains draft, 0% rollout, active, unrated, and unverified.
