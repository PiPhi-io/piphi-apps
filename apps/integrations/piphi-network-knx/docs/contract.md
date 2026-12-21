# Runtime contract

- Integration: `piphi-network-knx`
- Version: `0.2.5`
- Kind/preset/domain: `integration` / `protocol-bridge` / `bridge`
- Port: `4223`

`GET /health` and `GET /ready` are public. Startup requires `PIPHI_CONTAINER_ID` and `PIPHI_INTEGRATION_INTERNAL_TOKEN`. Every operational request requires exactly one matching `X-Container-Id` and `X-PiPhi-Integration-Token`. Conflicting container scope is rejected before dispatch.

Required endpoints are `/health`, `/entities`, `/command`, `/config`, and `/ui-config`. Discovery, snapshot sync, removal, state, diagnostics, contract metadata, and events are also exposed.

## Commands

For commands with an idempotency key, only the original container can replay its terminal result. An unfinished claim, a receipt from an earlier version without owner information, or a key already used by another container returns HTTP 409 (`manual_review_required`). The reservation stays in place. Check device feedback before taking any further action.

`read_datapoint` accepts `params.datapoint_id`. The ID is resolved only inside the selected configuration and cannot be a group address.

`write_datapoint` accepts `params.datapoint_id` and `params.value`. Dispatch succeeds only if global writes and that exact datapoint are enabled. The entity/DPT matrix validates the value before xknx receives it. Queue saturation or pre-send expiry is reported as `not_sent`; a timeout after transport processing begins is an unknown outcome. Accepted transmission remains feedback-pending, and no failure is retried automatically.

```json
{
  "contract_version": "automation.runtime.command.v1",
  "command": "write_datapoint",
  "target": {"config_id": "main-building"},
  "params": {"datapoint_id": "office_light", "value": true},
  "capability": "write_datapoint",
  "capability_requirements": ["write_datapoint"]
}
```

Keep `manifest.json`, `capability-catalog.json`, `src/behaviors.json`, and executable contract tests synchronized.
