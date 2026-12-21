# Runtime contract

The sidecar owns one local serial controller and emits redacted, schema-versioned
Z-Wave JS events. The parent `piphi-network-zwave` integration owns normalized
devices, capabilities, state, telemetry, widgets, and homeowner-facing commands.

## Configuration

Set `PIPHI_ZWAVE_STATE_DIR` to an absolute, private, durable directory before
startup. Configuration, backups, automation receipts and write intents share
that root. Without it the controller stays dormant and readiness is false.
Only a missing configuration file counts as an empty installation. A missing
serial device during restore is an error. Driver startup requires both the
start promise and the matching driver-ready event within 30 seconds.

`POST /config` requires `controller_path`. The production container maps one
host by-id adapter to `/dev/zwave-controller`.
Direct development may use `/dev/serial/by-id/` or `/dev/serial/by-path/`. Unstable tty paths
are rejected unless `PIPHI_ZWAVE_ALLOW_UNSTABLE_TTY=true`; other paths require an
exact entry in `PIPHI_ZWAVE_ALLOWED_CONTROLLER_PATHS`.

Security keys are read only from the `PIPHI_ZWAVE_*_KEY` environment variables.
They are never accepted in configuration payloads or returned by diagnostics.

## Event transport

`GET /v1/zwave/events?after=<sequence>&limit=<1..500>` replays the bounded
`piphi.zwave.event.v1` stream. Each record includes an increasing sequence,
timestamp, event type, node/endpoint/command-class identity when available, and
sanitized Z-Wave JS payload data. Buffer overflow drops the oldest record and
increments `dropped_event_count`.

`GET /v1/zwave/snapshot` returns `piphi.zwave.snapshot.v1`: a complete,
redacted controller and node/value view with the current stream ID and sequence.
The parent uses it as the resynchronization point after overflow or restart.

Every route except `GET /health` requires the bearer token from
`PIPHI_ZWAVE_SIDECAR_TOKEN`. Provision the same dedicated secret on both
processes. Use printable ASCII without spaces or commas. The example placeholder
and `PIPHI_INTEGRATION_INTERNAL_TOKEN` are invalid as parent credentials.
Core identity comes from the sidecar environment, never inbound request headers.
Without provisioning, operational requests
return 503 in every environment, health reports `ready: false`, and startup
skips persisted configuration. Restart after provisioning to restore it.
Missing, malformed, duplicate or incorrect bearer credentials return 401
when provisioned. Restoration does not start inclusion or exclusion.

## Commands

`POST /command` accepts only:

- `refresh_controller_information`
- `reconnect_driver`
- `ping_node` with `params.node_id`
- `request_node_interview` with `params.node_id`
- `refresh_node_values` with `params.node_id`

The parent alone uses the unadvertised internal `set_value` dispatch with
`params.node_id`, an exact metadata-declared `value_id`, and a
type/range/state-valid `value`. These are the only permitted parameter keys.
`value_id` allows only `command_class`, `endpoint`, `property` and `property_key`.
Extra fields and alternative spellings fail before reservation.
The parent sends `config_id`, `device_id:
zwave-js-service` and one `X-PiPhi-Idempotency-Key` (1–200 printable ASCII
characters excluding spaces and commas). Missing or invalid keys return 400.
The sidecar reserves the key before dispatch and binds it to the configuration,
device, controller, network, node, normalized value ID and typed value.
Keep `PIPHI_ZWAVE_STATE_DIR/write-intents` private and durable across restarts.
Only digests and outcomes are retained. Removing receipts loses replay protection.

- 200 `outcome: confirmed` means driver success. The parent still requires
  fresh device evidence. A replay has `replayed: true` and sends nothing.
- 409 `outcome: conflict` means the key belongs to another intent.
- 422 `outcome: rejected` means a known rejection.
- 409 `outcome: unknown`, `ok: false`, `retryable: false` covers Working,
  unsupervised success, interrupted reservations and uncertain delivery, including
  the eight-second deadline. The queue remains occupied until the driver settles.
  Never resend automatically or substitute a new key to retry an uncertain write.

Node, command-class and endpoint IDs are JSON integers. Boolean IDs and
conflicting snake-case/camel-case or nested target IDs are rejected before
reservation or driver dispatch.
Supply endpoint and value selectors only in the command parameters, never
on the body or `target`. If both `command` and `capability_id` are supplied,
they must match.

Commands are serialized through a bounded queue. Arbitrary API calls, raw serial
frames, unrestricted writes, factory reset, and network-key access fail closed.
Configuration changes and administration reject conflicting work with 409.
Inclusion, exclusion and failed-node replacement accept `timeout_seconds`
(15–300, default 60). Replacement uses inclusion stop. Wrong-mode cancellation
leaves the deadline intact. Ownership and the timer are installed before
dispatch. A thrown or timed-out start returns a nonretryable unknown outcome.
`stop_attempt_after_seconds` describes the scheduled attempt from dispatch,
not a guarantee that the controller stops. A stop issued before start settles
cannot by itself confirm cancellation. A late acceptance queues one cleanup
stop only for the same owner, after any earlier stop settles. A matching
terminal event suppresses that cleanup. Even then, an outstanding stop holds
the same generation fenced until the call settles. Old callbacks cannot
cancel or unlock a new operation.

If a stop hangs, check `GET /diagnostics` → `controller.administration` for
`phase: uncertain`, `stop_pending: true` and `manual_controller_verification_required`.
Do not retry or start another operation. Isolate the sidecar, verify the
controller's mode locally and follow its documented procedure to end pairing
or exclusion. Once the old process is fully stopped and the radio is verified
idle, restart with the same durable state and verify controller identity.
NVM backup remains available. The legacy restore route returns 501 without
touching the controller: cached identity cannot establish safe restoration.

## Health and shutdown

`GET /health` exposes only liveness/readiness. Authenticated `GET /diagnostics`
exposes redacted driver and queue state. The Fastify close hook destroys the
driver and drains tracked Core deliveries.
