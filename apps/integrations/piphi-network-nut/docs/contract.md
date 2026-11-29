# Runtime Contract

- Integration: `piphi-network-nut` 0.1.2
- Kind/domain: Python integration / local device
- Deployment: container, Core-assigned `PORT`, manual onboarding
- Upstream: read-only TCP connection to an existing `upsd`

The runtime exposes health, diagnostics, manual discovery metadata, configuration/sync/removal, entities, state/refresh receipts, and event history. Runtime authentication protects every route except health; bootstrap is limited to configuration, discovery, UI schema, and contract routes.

`POST /command` exists for the common PiPhi endpoint contract but always fails closed with HTTP 405. There are no advertised commands or behavior actions.

Each configuration models one stable server identity and one stable child entity per UPS alias. Poll success publishes fresh normalized snapshots. Poll failures retain last-good readings until `stale_after_seconds`, then mark them unavailable/stale; recovery resets failure state and cadence. Transition baselines and last-good state persist atomically under `/data`.

Reconfiguration validates the candidate before replacing the active poller and serializes same-configuration races. Removed UPS aliases are purged from last-good and transition state, and establish a new baseline if they return. Corrupt persistence is ignored safely and deconfiguration removes the configuration's persisted state.
