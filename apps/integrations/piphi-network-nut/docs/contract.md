# Runtime Contract

- Integration: `piphi-network-nut` 0.1.2
- Kind/domain: Python integration / local device
- Deployment: container, Core-assigned `PORT`, manual onboarding
- Upstream: read-only TCP connection to an existing `upsd`

The runtime exposes health, diagnostics, manual discovery metadata, configuration/sync/removal, entities, state/refresh receipts, and event history. Except for health, requests require the container and token provisioned by Core through `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`. Requests cannot provision either value. Every `container_id` or `containerId` must match. Unscoped or mismatched UPS baselines are discarded; the next successful read establishes a new baseline.

`POST /command` exists for the common PiPhi endpoint contract but always fails closed with HTTP 405. There are no advertised commands or behavior actions.

Each configuration models one stable server identity and one stable child entity per UPS alias. Poll failures disconnect the server and all children immediately. Cached values retain their observation times and become unavailable/stale at `stale_after_seconds`. Only connection flags are published during failure. Recovery resets failure state and cadence. Transition baselines and last-good state persist atomically under `/data`. Restore requires the same container, config ID and normalized host/port identity; legacy or mismatched records establish a new baseline without emitting transitions.

Reconfiguration validates the candidate before replacing the active poller and serializes same-configuration races. Removed UPS aliases are purged from last-good and transition state, and establish a new baseline if they return. Corrupt persistence is ignored safely and deconfiguration removes the configuration's persisted state.
