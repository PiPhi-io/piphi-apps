# PiPhi Network KNX

A monitoring-first KNX/IP integration built on the pinned `xknx==4.1.1` protocol stack.

Version 0.2.5 deliberately supports a smaller surface than Home Assistant KNX, but applies production safety and lifecycle rules to that surface. It owns one exclusive KNX/IP tunnel per configuration, exposes only explicitly reviewed group addresses, and never accepts a caller-supplied address or raw telegram.

## Supported

- KNXnet/IP automatic selection, UDP tunnelling, and TCP tunnelling
- Active KNX/IP interface discovery
- DPT `1.001` switch/binary state, `5.001` scaling, and `9.001` temperature
- Binary sensor, numeric sensor, switch, and light datapoint entities
- Separate command and feedback group addresses
- Initialization reads, push feedback, connection-derived availability, and stale/uninitialized quality
- Deduplicated `datapoint.stale` and `datapoint.recovered` transitions, stale/range automation conditions, and degraded diagnostics
- Typed reads and opt-in writes with explicit per-datapoint allowlisting
- Bounded xknx rate, bounded outgoing queue, write timeout with unknown-outcome reporting, and no automatic write retry
- Atomic reconfiguration, duplicate endpoint rejection, orderly shutdown, and durable configuration replay
- Standalone persistence followed by authoritative PiPhi Core snapshot rehydration on restart
- Private/link-local unicast tunnel trust boundaries; public, loopback, unspecified, reserved, and multicast endpoints are rejected
- Stable topology-redacted entity identities derived from configuration, group address, and DPT
- Runtime-token authentication for every operational endpoint; only `/health` and `/ready` are public

## Intentionally unsupported in 0.2.5

- KNX IP Secure, KNX Data Secure, routing, or secure routing
- ETS `.knxproj` or `.knxkeys` import
- Arbitrary telegram send, unknown-DPT decode/write, group-address scanning, commissioning, or topology mutation
- Entity families or DPTs not listed above

These are unavailable rather than silently downgraded or guessed.

## Configuration

```json
{
  "id": "main-building",
  "host": "192.168.1.50",
  "port": 3671,
  "alias": "Main building",
  "transport": "tunneling_udp",
  "rate_limit": 10,
  "queue_size": 64,
  "allow_writes": true,
  "datapoints": [
    {
      "id": "office_light",
      "name": "Office light",
      "entity_type": "light",
      "dpt": "1.001",
      "state_address": "1/2/3",
      "command_address": "1/2/4",
      "writable": true,
      "read_on_init": true
    },
    {
      "id": "office_temperature",
      "name": "Office temperature",
      "entity_type": "sensor",
      "dpt": "9.001",
      "state_address": "1/3/1"
    }
  ]
}
```

Use a dedicated tunnel endpoint. Verify every group address, DPT, and read/write flag against the ETS project before enabling writes. Project metadata is evidence, not authorization.

## Safety and availability semantics

- `connected` reflects the xknx session, not configuration presence.
- `uninitialized` means no feedback has been observed; `stale` means feedback exceeded the configured age.
- Staleness is checked continuously and on entity/diagnostic reads. A stale transition is emitted once; only fresh feedback clears it and emits recovery.
- A successful write response means xknx completed its transport send path. It does **not** claim actuator feedback. The entity remains feedback-driven.
- Queue saturation or expiry before transmission is reported as `not_sent`. A timeout after transmission starts is reported as an unknown outcome. Neither case is retried automatically.
- `allow_writes` and each datapoint's `writable` field must both be true.
- A physical `host:port` endpoint can belong to only one active configuration.
- Replaying an identical configuration retains its existing tunnel and feedback.
  Non-identical reconfiguration still opens the replacement before closing the old
  tunnel, including application-only changes: the client has no in-place update
  contract. A same-endpoint change therefore requires a spare gateway tunnel slot.
  Without one, the change is rejected and the original session remains active;
  serialized same-endpoint handover/rollback is not implemented.

## Operations

PiPhi Core must inject `PIPHI_INTEGRATION_INTERNAL_TOKEN`. Without it, operational routes fail closed with 503. `PIPHI_ALLOW_UNAUTHENTICATED=true` exists only for isolated tests and local development. `/health` reports process liveness and `/ready` reports completion of restart rehydration without exposing configuration or topology.

Persistent state is stored under `/app/data`, mounted from `/var/lib/piphi/knx`. Back up this directory before replacement. Removal stops the tunnel and removes the persisted config.

Troubleshooting:

1. Confirm the interface has a free tunnel slot and no other client shares it.
2. Confirm UDP/TCP port 3671 is reachable from the runtime network.
3. Confirm ETS filter tables permit each mapped group address.
4. Check `/diagnostics` with the runtime token; host and group-address topology are not returned.
5. If a write outcome is unknown, inspect bus/actuator feedback before manually retrying.

## Development and release gates

```bash
pdm lock --check
pdm run ruff check src tests
pdm run mypy src
pdm run pytest
pdm run python scripts/validate.py
docker build -t piphi-network-knx:test .
```

The test suite covers strict config and endpoint-trust validation, frozen xknx-provenance fixtures, property-tested DPT codecs, network-disabled tunnel sequence/session fakes, adapter lifecycle, discovery normalization, initialization reads, feedback, allowlisted writes, unknown outcomes, authentication, persistence, Core restart restoration, concurrency/backpressure, and contract/catalog synchronization. Physical gateway qualification remains separately tracked; this package does not claim KNX product certification.

An opt-in [virtual qualification](docs/virtual-qualification.md) connects the production client through a pinned `knxd` dummy bus over UDP and TCP. It verifies real KNXnet/IP transport and feedback behavior without changing the honest physical-hardware boundary. Community or lab testers can report reproducible physical evidence using the [hardware qualification template](docs/hardware-qualification-template.md).
