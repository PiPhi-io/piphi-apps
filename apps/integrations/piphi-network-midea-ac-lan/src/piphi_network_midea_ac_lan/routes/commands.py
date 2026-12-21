from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import AutomationActionResult
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, command_target, commands, write_binding

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = str(payload.get("command") or payload.get("capability_id") or "").strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    raw_target = payload.get("target")
    target: dict[str, Any] = raw_target if isinstance(raw_target, dict) else {}
    device_id = str(payload.get("device_id") or target.get("device_id") or "").strip()
    config_id = str(payload.get("config_id") or target.get("config_id") or "").strip()
    if not config_id:
        raise HTTPException(status_code=400, detail="Missing configured device target")
    requirements = payload.get("capability_requirements")
    requested_capabilities = [
        str(item).strip()
        for item in (
            [payload.get("capability")] + (requirements if isinstance(requirements, list) else [])
        )
        if str(item or "").strip()
    ]
    unsupported_capability = next(
        (
            capability
            for capability in requested_capabilities
            if capability not in {"device.refresh", f"action.{command_name}"}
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
    args = payload.get("params") or payload.get("args") or {}
    result = await dispatch_automation_action_from_fastapi(
        automations,
        request,
        {
            **payload,
            "command": command_name,
            "args": args,
            "device_id": device_id,
            "config_id": config_id,
            "target": target,
        },
    )
    # The shared ledger keys by command and idempotency key, bypassing the handler.
    if (
        result.replayed
        and command_name != "refresh"
        and (result.ok or result.metadata.get("outcome") == "unknown")
    ):
        try:
            entry = command_target(config_id, device_id, target)
            if result.metadata.get("write_binding") != write_binding(entry, command_name, args):
                raise ValueError("Different target or setting")
        except ValueError:
            result = AutomationActionResult.failure(
                "Idempotency key does not match the requested Midea target and setting"
            )
    response = result.model_dump(mode="json")
    if result.ok:
        response.update(result.result)
    return response
