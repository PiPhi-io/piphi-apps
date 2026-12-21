import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .. import state
from ..runtime_auth import check_scope, digest
from ..state import get_entry_or_404, require_owner, scoped_actions

router = APIRouter(tags=["commands"])


def _command_intent(payload: dict, request: Request) -> dict:
    intent = {k: v for k, v in payload.items() if k not in ("idempotency_key", "idempotencyKey")}
    headers = {
        "command_id": request.headers.getlist("X-PiPhi-Command-Id"),
        "correlation_id": request.headers.getlist("X-PiPhi-Correlation-Id"),
    }
    for key, values in headers.items():
        if values and (values != [payload.get(key)] or not values[0].strip() or "," in values[0]):
            raise HTTPException(400, "Conflicting command identity")
    # Core dashboard generates one per-attempt ID and mirrors it in both
    # headers. Automation dispatch metadata and unverified IDs remain intent.
    if (
        all(headers.values())
        and payload["command_id"] == payload["correlation_id"]
        and "automation_action" not in payload
        and "contract_version" not in payload
        and request.headers.get("X-PiPhi-Idempotency-Key") == payload.get("idempotency_key")
        and "idempotency_key" in payload
    ):
        del intent["command_id"], intent["correlation_id"]
    return intent


def _check_selectors(payload: dict, devices: set[str]) -> None:
    pending: list[Any] = [payload]
    selected = set()
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        if not isinstance(item, dict):
            continue
        for name, value in item.items():
            key = name.lower().replace("_", "").replace("-", "")
            if key in ("deviceid", "entityid") and value is not None:
                if not isinstance(value, str) or value not in devices:
                    raise HTTPException(404, "Unknown target")
                selected.add(value)
            if key in ("command", "commandname") and value != "refresh":
                raise HTTPException(400, "Ambiguous command")
            if key in ("capability", "capabilityid", "capabilityrequirements"):
                values = value if key == "capabilityrequirements" else [value]
                if not isinstance(values, list) or any(
                    v not in (None, "refresh", "action.refresh", "device.refresh") for v in values
                ):
                    raise HTTPException(400, "Unsupported capability")
            pending.append(value)
    if len(selected) > 1:
        raise HTTPException(400, "Conflicting target")


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    if str(payload.get("command") or "") != "refresh":
        raise HTTPException(
            status_code=400, detail={"error": "unsupported_command", "monitoring_only": True}
        )
    owner = require_owner()
    target = payload.get("target", {})
    if not isinstance(target, dict):
        raise HTTPException(400, "Invalid target")
    selectors = (payload, target)
    config_id = next((s[k] for s in selectors for k in ("config_id", "configId") if k in s), None)
    if not isinstance(config_id, str) or not config_id:
        raise HTTPException(400, "Missing configuration")
    entry = get_entry_or_404(config_id)
    try:
        check_scope(payload, owner, config_id)
        check_scope(dict(request.query_params), owner, config_id)
    except ValueError:
        raise HTTPException(400, "Conflicting target") from None
    config = state.runtime_data.configs[config_id]
    devices = {entry["device_id"]}
    if config.device_id:
        devices.add(config.device_id)
    _check_selectors(payload, devices)
    if any(payload.get(name, {}) != {} for name in ("args", "params")):
        raise HTTPException(400, "Unsupported refresh intent")
    intent = _command_intent(payload, request)
    keys = request.headers.getlist("X-PiPhi-Idempotency-Key")
    if len(keys) > 1:
        raise HTTPException(400, "Duplicate idempotency key")
    keys.extend(payload[k] for k in ("idempotency_key", "idempotencyKey") if k in payload)
    scoped_key = None
    intent_digest = None
    if keys:
        key = keys[0]
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[\x21-\x2b\x2d-\x7e]{1,200}", key)
            or owner.token in key
            or any(k != key for k in keys)
        ):
            raise HTTPException(400, "Invalid idempotency key")
        intent_digest = digest([config.model_dump(mode="json"), intent])
        scoped_key = digest(
            [
                "washdata-refresh-v2",
                owner.fingerprint,
                config_id,
                entry["binding_id"],
                entry["canonical_device_id"],
                entry["replay_scope"],
                key,
            ]
        )
    result = await scoped_actions().dispatch(
        {
            "command": "refresh",
            "config_id": config_id,
            "target": target,
            "replay_scope": entry["replay_scope"],
            "intent": intent_digest,
        },
        idempotency_key=scoped_key,
    )
    require_owner(owner)
    if get_entry_or_404(config_id) is not entry:
        raise HTTPException(409, "Configuration changed")
    if result.replayed and result.metadata.get("intent") != intent_digest:
        raise HTTPException(409, "Idempotency key already in use")
    response = result.model_dump(mode="json")
    response["metadata"].pop("intent", None)
    response["ok"] = result.ok
    if result.ok:
        response.update(result.result)
    return response
