from __future__ import annotations

import os
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import AutomationActionResult
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, commands
from ..write_receipt import bind_intent, intent_digest, uncertain
from ..zwave_model import CAPABILITY_COMMANDS

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    if "command" in payload and "capability_id" in payload:
        raise HTTPException(400, "Ambiguous command")
    command_name = payload.get("command", payload.get("capability_id"))
    if not isinstance(command_name, str) or not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    target = payload.get("target", {})
    if (
        not isinstance(target, dict)
        or set(target) - {"config_id", "device_id", "entity_id", "container_id"}
        or set(payload) & {"configId", "deviceId", "entityId", "capabilityId", "node_id", "nodeId",
                           "endpoint", "value_id", "valueId", "value", "command_name", "commandName"}
        or any(name in target and name in payload for name in ("config_id", "device_id", "entity_id"))
        or any(source.get("entity_id") is not None for source in (target, payload))
    ):
        raise HTTPException(400, "Ambiguous command target")
    device_id = payload.get("device_id", target.get("device_id"))
    config_id = payload.get("config_id", target.get("config_id"))
    if any(not isinstance(item, str) or not item or item.strip() != item for item in (device_id, config_id)):
        raise HTTPException(400, "Invalid command target")
    requirements = payload.get("capability_requirements")
    requested_capabilities = [
        str(item).strip()
        for item in ([payload.get("capability")] + (requirements if isinstance(requirements, list) else []))
        if str(item or "").strip()
    ]
    unsupported_capability = next(
        (
            capability
            for capability in requested_capabilities
            if capability not in {f"action.{command_name}", command_name}
        ),
        None,
    )
    if unsupported_capability:
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "error": "unsupported_capability",
                "message": f"This runtime does not support capability {unsupported_capability}",
            },
        )
    write = command_name in CAPABILITY_COMMANDS.values()
    keys = request.headers.getlist("X-PiPhi-Idempotency-Key")
    if write or keys:
        if (
            len(keys) != 1 or not re.fullmatch(r"[\x21-\x2b\x2d-\x7e]{1,200}", keys[0])
            or keys[0] == request.headers.get("X-PiPhi-Integration-Token")
            or keys[0] == os.getenv("PIPHI_ZWAVE_SIDECAR_TOKEN")
            or any(payload.get(name, keys[0]) != keys[0] for name in ("idempotency_key", "idempotencyKey"))
        ):
            raise HTTPException(400, "Invalid or missing idempotency key")
    args = payload.get("params", payload.get("args", {}))
    if (not isinstance(args, dict) or ("args" in payload and "params" in payload)
            or set(args) - ({"value"} if write else set())):
        raise HTTPException(400, "Invalid command arguments")
    digest = None
    if write:
        try:
            digest = intent_digest(
                request.state.container_id, command_name, config_id, device_id,
                [target, payload.get("entity_id")], args,
            )
        except ValueError:
            raise HTTPException(400, "Invalid command intent") from None
    try:
        if write and not await bind_intent(automations.idempotency_store, keys[0], digest):
            result = AutomationActionResult.failure("idempotency_key_conflict")
        else:
            result = await dispatch_automation_action_from_fastapi(
                automations, request,
                {
                    "command": command_name, "args": args, "device_id": device_id,
                    "config_id": config_id, "target": target, "write_intent": digest,
                },
            )
            if write and (result.metadata.get("write_intent") != digest or result.ok
                          or result.metadata.get("outcome") == "confirmed"):
                # Legacy successes lacked command-correlated evidence.
                result = uncertain().model_copy(update={"replayed": result.replayed})
    except Exception:
        if not write:
            raise
        # A ledger completion failure can follow a real radio submission.
        result = uncertain()
    response = result.model_dump(mode="json")
    response["ok"] = result.ok
    response["metadata"].pop("write_intent", None)
    if write:
        outcome = result.metadata.get("outcome", "rejected")
        response.update(outcome=outcome, confirmed=outcome == "confirmed")
        if outcome in {"unknown", "pending"}:
            response.update(delivery_status="ambiguous", confirmation_pending=outcome == "pending")
    if result.ok:
        response.update(result.result)
    return response
