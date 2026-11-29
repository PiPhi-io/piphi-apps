# Runtime contract

The runtime owns configuration, polling, entities, telemetry, transitions, diagnostics, and the read-only refresh action. It is not a sidecar or platform service.

Configuration is validated by resolving the local target and completing `Get-Printer-Attributes` before a live entry is replaced. Reconfiguration must return the existing UUID; persistence is committed before the new client replaces the old one. Sync/removal use the standard Runtime SDK lifecycle.

Counter and marker capabilities are advertised only when present in the printer response. Unknown optional attributes do not fabricate entities. A failed poll retains last-good values, marks them stale/unavailable, and records freshness. Recovery and state transitions are emitted only after a baseline.

The full public endpoints are `/health`, `/diagnostics`, `/discover`, `/config`, `/config/sync`, `/deconfigure`, `/ui-config`, `/entities`, `/state`, `/contract`, `/events`, and `/command`.
