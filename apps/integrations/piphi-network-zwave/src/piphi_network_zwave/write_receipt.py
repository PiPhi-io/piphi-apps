"""Write evidence is separate from driver acceptance and cached target values."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from piphi_runtime_kit_python import AutomationActionResult

from .zwave_model import is_identity


def intent_digest(container, command, config_id, device_id, target, args) -> str:
    encoded = json.dumps(
        [container, command, config_id, device_id, target, args],
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


async def bind_intent(store, key: str, digest: str) -> bool:
    # The SDK indexes results by command:key. Reserve a separate cross-command
    # binding before that lookup so another intent can neither replay nor execute.
    slot = "zwave.write.intent:" + hashlib.sha256(key.encode()).hexdigest()
    if await store.claim(slot):
        await store.put(slot, AutomationActionResult.success(intent=digest))
        return True
    saved = await store.get(slot)
    return bool(saved and saved.ok and saved.result.get("intent") == digest)


def uncertain(outcome: str = "unknown", *, observed: bool = False) -> AutomationActionResult:
    return AutomationActionResult.failure(
        "write_confirmation_pending" if outcome == "pending" else "write_outcome_unknown",
        retryable=False, metadata={"delivery_status": "ambiguous", "outcome": outcome,
                                   "state_observed": observed},
    )


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None


def _same_value(actual: Any, expected: Any) -> bool:
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


def _value_key(value_id: dict[str, Any]) -> tuple:
    return (value_id.get("command_class"), value_id.get("endpoint", 0),
            value_id.get("property"), value_id.get("property_key"))


def report_key(value_id: dict) -> tuple:
    cc, endpoint, prop, key = _value_key(value_id)
    prop = {"targetValue": "currentValue", "targetMode": "currentMode"}.get(prop, prop)
    return cc, endpoint, prop, key


def binding(model: dict, capability: str) -> tuple:
    target = model["writable_values"][capability]
    report = report_key(target["id"])
    readable = [v for v in model["metadata"]["values"]
                if _value_key(v["id"]) == report and v["metadata"].get("readable") is True]
    if len(readable) != 1 or str(report[2]).lower().startswith("target"):
        raise ValueError("missing_readback_descriptor")
    return (model["metadata"]["network_identity_hash"], model["metadata"]["controller_identity_hash"],
            model["node_id"], model["metadata"]["node_identity_hash"],
            target["identity_hash"], readable[0]["identity_hash"])


def matches_submission(ack: dict, params: dict) -> bool:
    return (
        ack.get("ok") is True and not ack.get("error")
        and ack.get("outcome") == "confirmed" and ack.get("replayed") is False
        and ack.get("node_id") == params["node_id"]
        and _value_key(ack.get("value_id", {})) == _value_key(params["value_id"])
        and _same_value(ack.get("accepted_value"), params["value"])
    )


def contiguous_replay(replay: dict, start: int) -> bool:
    events = replay.get("events")
    cursor = replay.get("next_cursor")
    latest = replay.get("latest_sequence")
    first = replay.get("first_sequence")
    return (
        replay.get("gap") is False and isinstance(events, list)
        and type(first) is int and 0 <= first <= start + 1
        and type(cursor) is int and type(latest) is int
        and cursor == start + len(events) and cursor <= latest
        and all(isinstance(event, dict) and type(event.get("sequence")) is int
                and event["sequence"] == seq for seq, event in enumerate(events, start + 1))
    )


def fresh_node_report(
    before: dict, after: dict, replay: dict, model: dict, params: dict, submitted: datetime,
) -> bool:
    """Require a post-submission node update and the same readable snapshot value."""
    stream = before.get("stream_id")
    start = before.get("latest_sequence")
    end = after.get("latest_sequence")
    if (
        not stream or stream != after.get("stream_id") or stream != replay.get("stream_id")
        or before.get("config_id") != after.get("config_id")
        or type(start) is not int or type(end) is not int or not 0 <= start < end
        or not contiguous_replay(replay, start)
        or replay["next_cursor"] != end or replay["latest_sequence"] != end
    ):
        return False
    for snapshot in (before, after):
        controller = snapshot["controller"]
        count = controller.get("reconnectCount")
        if (
            controller.get("lifecycle") != "ready" or controller.get("driverReady") is not True
            or type(count) is not int or count < 0 or count != before["controller"].get("reconnectCount")
            or not is_identity(controller.get("controllerIdentityHash"))
            or not is_identity(controller.get("networkIdentityHash"))
            or controller["controllerIdentityHash"] != model["metadata"]["controller_identity_hash"]
            or controller["networkIdentityHash"] != model["metadata"]["network_identity_hash"]
        ):
            return False
    generated = _timestamp(after.get("generated_at"))
    baseline = _timestamp(before.get("generated_at"))
    if not generated or not baseline:
        return False
    floor = max(baseline, submitted)
    node_id = params["node_id"]
    report_id = report_key(params["value_id"])
    cc, endpoint, report_prop, _ = report_id
    if str(report_prop).lower().startswith("target"):
        return False
    target_id = _value_key(params["value_id"])
    expected_targets = [v for v in model["writable_values"].values() if _value_key(v["id"]) == target_id]
    if len(expected_targets) != 1:
        return False

    def readable_report(snapshot):
        nodes = [node for node in snapshot["nodes"] if node.get("node_id") == node_id]
        if (len(nodes) != 1 or nodes[0].get("ready") is not True
                or not is_identity(nodes[0].get("identity_hash"))
                or nodes[0]["identity_hash"] != model["metadata"]["node_identity_hash"]):
            return None
        targets = [v for v in nodes[0]["values"] if _value_key(v["id"]) == target_id]
        if (len(targets) != 1 or not is_identity(targets[0].get("identity_hash"))
                or targets[0]["identity_hash"] != expected_targets[0]["identity_hash"]
                or targets[0]["metadata"].get("writeable") is not True):
            return None
        reports = [v for v in nodes[0]["values"] if _value_key(v["id"]) == report_id]
        if len(reports) == 1 and reports[0]["metadata"].get("readable") is True:
            return reports[0]
        return None

    previous, current = readable_report(before), readable_report(after)
    if (not previous or not current or not is_identity(previous.get("identity_hash"))
            or previous["identity_hash"] != current.get("identity_hash")):
        return False
    if "updated_at" in previous:
        prior = _timestamp(previous["updated_at"])
        if not prior:
            return False
        floor = max(floor, prior)
    updated = _timestamp(current.get("updated_at"))
    if not updated or not floor < updated <= generated or not _same_value(current.get("value"), params["value"]):
        return False
    for event in reversed(replay["events"]):
        if (
            event.get("event_type") != "node.value_updated"
            or event.get("node_id") != node_id
            or _value_key(event.get("value_id", {})) != report_id
        ):
            continue
        payload = event.get("payload", {})
        occurred = _timestamp(event.get("occurred_at"))
        return bool(
            event.get("source") == "zwave-js" and payload.get("source") == "node"
            and event.get("endpoint") == endpoint and event.get("command_class") == cc
            and type(event.get("sequence")) is int and start < event["sequence"] <= end
            and occurred and floor < occurred <= generated
            and _same_value(payload.get("newValue"), params["value"])
        )
    return False
