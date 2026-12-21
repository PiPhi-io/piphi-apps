# Runtime Contract

The runtime consumes only Core-authorized source telemetry through
`SourceTelemetryClient`.

- Integration ID: `piphi-network-washdata`
- Kind: `integration`
- Preset: `sensor-device`
- Domain: `sensor`
- Port: `4211`

## Required Endpoints

- `GET /health`
- `GET /entities`
- `POST /command`
- `POST /config`
- `GET /ui-config`

## Automation Command Payload

Only `GET /health` is public. Send exactly one `X-Container-Id` and one
`X-PiPhi-Integration-Token` matching `PIPHI_CONTAINER_ID` and
`PIPHI_INTEGRATION_INTERNAL_TOKEN`. Where configured, `PIPHI_INTEGRATION_ID`
is the installation ID, not the package slug. Credentials are never learned
from requests or mounted snapshots. Startup pulls active rows from Core's
authenticated internal endpoint and otherwise awaits an authenticated push.
Restart after rotating provisioning. The runtime rejects conflicting nested
scope, duplicate JSON fields and conflicting selectors before dispatch.
`/deconfigure` validates the saved `config.id` against the requested config;
provider children may have independent IDs. Snapshot reconciliation holds the
same process-local write lock as individual configuration changes, from the
generation check through binding reads and generation acknowledgement.

`POST /command` accepts the Core automation runtime contract:

```json
{
  "contract_version": "automation.runtime.command.v1",
  "command": "refresh",
  "target": {
    "config_id": "demo-device",
    "device_id": "piphi-network-washdata:demo-device",
    "entity_id": null
  },
  "params": {},
  "capability": "device.refresh",
  "capability_requirements": ["device.refresh"]
}
```

`refresh` reads exactly one bounded source page. Any other command returns a 4xx
monitoring-only error. In particular, no command can switch or start an
appliance.

An optional `X-PiPhi-Idempotency-Key` (or matching payload key) replays the
original successful receipt only for the same provisioned owner, configuration
lifetime, binding and command intent. Changed intent returns 409. A replay is
historical evidence, not another observation. Deconfiguration ends that scope.
Core dashboard retries can regenerate their paired `command_id` and
`correlation_id`. Only matching top-level pairs mirrored in their respective
headers with the same header/body idempotency key are treated as trace data
on dashboard requests. Automation envelopes, nested IDs, targets and other
intent fields remain part of replay matching.

## Source replay

Core owns canonical identity, binding authorization, source isolation, durable
ordering, pagination, and stale decisions. WashData atomically commits derived
cycle state, processed source `event_id` values, and the opaque `next_cursor`.
The prior cursor is reused after an interrupted transaction.

Core's `latest_collected_at` covers all device metrics, including metrics beyond
this page. Only new, finite power samples whose `collected_at` is within the
binding's freshness window can advance detection. Stale and duplicate rows are
consumed without replaying them as observations. The feed is sequenced by
receipt, not source time. Across `has_more` pages the detector stages relevant
rows with the cursor and deduplication IDs, then sorts by collection time at
end-of-feed, applying status before power at equal times. At most 2,000 source
rows per batch are considered. Interrupted, incomplete, stale or overflowing
batches are discarded through their terminal page; negative statuses still
inhibit detection. The next complete batch can supply fresh evidence.
`has_more=false` is not a time watermark. A later write with an earlier
timestamp cannot retroactively retract an already emitted cycle; older points
cannot move the saved sample time backwards. Explicit
`connected`, `online`, `available` or `stale` faults, including malformed status
values, inhibit detection independently. Each needs a fresh, explicitly healthy
value newer than its fault. Power alone cannot clear any flag. A delayed
disconnect still breaks continuity after a newer power sample, unless a
strictly newer healthy report for the same flag is already recorded. That
ordering survives restart and applies to faults in discarded batches too.
Discarded batches cannot establish recovery. Gaps break
debounce and energy integration, retaining the
last reading, active cycle and completed count.

Each manual refresh reads one page per requested configuration. `/command`
requires new power; `/state?refresh=true` requires it for
every configured monitor. A successful receipt uses the oldest new source
time. An empty or replay-only read cannot recover a degraded monitor. Cached
state keeps its source timestamp; status updates do not resend old power.

Background polling checks the oldest due monitors every 250 ms, with at most
four reads in flight and one per monitor. `has_more` with a changed cursor and
new IDs schedules another turn after 250 ms. After eight pages the monitor
waits its normal interval. Failures and non-progressing pages wait at least
the normal interval, doubling on repeated failures up to 300 seconds.

### SQLite staging and retention

`cycle_states.payload` temporarily stores relevant power and status rows
(including event IDs, values, collection and receipt times; units omitted)
and the count of **all** rows seen in the batch. Staged rows survive restart
and are cleared on completion or abort. The discard-through-end marker,
fault flags and timestamps survive intervening restarts. A legacy single
`pending_power` is discarded rather than interpreted as a complete batch.
`processed_events` retains IDs even for discarded pages for the lifetime of
the configuration. Owned deconfiguration deletes the state and its event IDs;
stored automation receipts use a separate ledger and become unreachable by a
new configuration lifetime. No automatic ledger expiration, legacy-row purge
or secure erasure of SQLite files, journals or backups is performed.

Populated v1 rows without a binding key or canonical device ID are preserved
but fail closed with `source_ownership_unknown`. They require independent
ownership verification before recovery. A different stored container,
installation, binding or device is never silently adopted or deleted.

## Recommended Endpoints

- `GET /diagnostics`
- `POST /discover`
- `POST /config/sync`
- `POST /deconfigure`
- `GET /state`
- `GET /contract`
- `GET /events`
Keep `manifest.json`, the capability catalog, the contract source, and route
handlers in sync.
