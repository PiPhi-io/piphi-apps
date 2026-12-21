from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, command_entry, commands

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    for scope in (payload, payload.get("target")):
        if isinstance(scope, dict) and any(
            alias in scope and scope[alias] != scope.get(key)
            for key, alias in (("config_id", "configId"), ("device_id", "deviceId"),
                               ("entity_id", "entityId"))
        ):
            raise HTTPException(400, "Invalid command target")
    command_name = str(payload.get("command") or payload.get("capability_id") or "").strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    entry = command_entry(payload)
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
    result = await dispatch_automation_action_from_fastapi(
        automations,
        request,
        {
            **payload,
            "command": command_name,
            "args": payload.get("params") or payload.get("args") or {},
            "device_id": entry["device_id"],
            "entity_id": entry["device_id"],
            "config_id": entry["config_id"],
        },
    )
    response = result.model_dump(mode="json")
    response["command"] = command_name
    if result.ok:
        response.update(result.result)
    return response
