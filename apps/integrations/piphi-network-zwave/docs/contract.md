# Runtime contract

The managed sidecar owns one serial controller, Z-Wave JS driver lifecycle,
bounded replay, and secret redaction. This parent owns normalized entities,
state, events, and homeowner-facing controls.

## Sidecar transport

The parent reads a complete `piphi.zwave.snapshot.v1` document from
`GET /v1/zwave/snapshot`, then polls
`GET /v1/zwave/events?after=<sequence>&limit=<1..500>`. A changed stream ID,
replay gap, or reset dropped-event counter triggers snapshot resynchronization.
Both routes and `POST /command` use the bearer token from
`PIPHI_ZWAVE_SIDECAR_TOKEN`. Provision this dedicated credential on both
processes, distinct from the Core token. The parent sends it only to the
manifest endpoint `http://127.0.0.1:4211`, ignores environment proxies,
and rejects redirects and alternate origins.

Explicit configuration saves both `expected_controller_identity_hash` and
`expected_network_identity_hash`. Automatic restore requires the same valid
pair on every record before contacting the sidecar. Missing or conflicting
pins require explicit reconfiguration; startup leaves the entire file intact.
Every snapshot is checked against both pins. Polling, commands and configuration changes share one managed
controller lock. A cursor may reset only on a new stream.

## Entity identity

Each entity has the stable ID
`zwave-<controller-hash>-node-<node-hash>-endpoint-<endpoint>`. The complete
SHA-256 network, controller, node, and value identities flow from the sidecar
snapshot. State and controls derive from command-class value metadata.
Unknown values may remain visible in redacted metadata but never receive an
unrestricted write action.

## Automation command payload

```json
{
  "contract_version": "automation.runtime.command.v1",
  "command": "set_switch",
  "target": {
    "config_id": "home-network",
    "device_id": "zwave-<controller-hash>-node-<node-hash>-endpoint-0",
    "entity_id": null
  },
  "params": {"value": true},
  "capability": "action.set_switch",
  "capability_requirements": ["action.set_switch"]
}
```

The parent resolves the command to the exact writable value ID advertised by
the current snapshot. Unsupported entities, types, ranges, or enumerated states
fail closed before reaching the sidecar.
The generic thermostat setpoint requires a single explicitly Celsius channel.
Multiple heating/cooling channels and Fahrenheit setpoints are not exposed as
`thermostat_setpoint_c`. Use one command and target representation; duplicate
JSON fields are rejected.

Writes require one `X-PiPhi-Idempotency-Key` header (1–200 printable ASCII
characters excluding spaces and commas). The parent binds it to the container,
command, target and arguments before dispatch and forwards it unchanged to
`set_value`. Reusing a key for different intent fails. Repeating the original
request returns its stored receipt without another submission.

The parent pins both network and controller hashes and verifies supplied node
and descriptor hashes against the sidecar's identity inputs. Missing, duplicate
or inconsistent identities block dispatch. The parent never invents a hash.

Node reports carry no command correlation. Even a fresh match only sets
`metadata.state_observed`; it cannot prove causation or emit a write completion.
Writes remain `pending` or, on ambiguous delivery or failed observation,
`unknown`. Both return `ok: false`, `confirmed: false`, `delivery_status:
ambiguous` and `retryable: false`.

Before submission the automation SQLite ledger reserves the network, node,
endpoint, capability and normalized desired value across config aliases and
request keys. To reconcile, explicitly `refresh` the same endpoint. A fresh
node-sourced update and matching readable snapshot must agree across a
contiguous replay with stable identities and reconnect count. A cached value,
background poll or elapsed time cannot release the reservation. Interrupted
submissions require manual review. Reconciliation never resends a command or
changes its original receipt. Preserve the ledger across restarts.

## Required parent routes

- `GET /health`
- `GET /entities`
- `POST /command`
- `POST /config`
- `GET /ui-config`

Diagnostics, discovery, configuration sync/removal, state, contract, events,
and telemetry use the standard PiPhi runtime routes.
