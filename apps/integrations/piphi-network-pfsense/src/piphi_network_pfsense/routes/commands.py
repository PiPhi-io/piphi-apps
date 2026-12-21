from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, commands

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    command_name = str(
        payload.get("command") or payload.get("capability_id") or ""
    ).strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(
            status_code=400, detail=f"Unsupported command: {command_name}"
        )

    target_value = payload.get("target")
    target: dict[str, Any] = target_value if isinstance(target_value, dict) else {}
    device_id = str(
        payload.get("device_id") or target.get("device_id") or "pfsense-firewall"
    )
    config_id = str(payload.get("config_id") or target.get("config_id") or device_id)
    requirements = payload.get("capability_requirements", [])
    expected = "device.refresh" if command_name == "refresh" else f"action.{command_name}"
    claims = [payload["capability"]] if "capability" in payload else []
    if "capability_id" in payload and payload["capability_id"] != command_name:
        claims.append(payload["capability_id"])
    if (
        not isinstance(requirements, list)
        or (command_name != "refresh" and not claims and not requirements)
        or any(item != expected for item in [*claims, *requirements])
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "ok": False,
                "error": "unsupported_capability",
                "message": f"{command_name} requires {expected}",
            },
        )
    result = await dispatch_automation_action_from_fastapi(
        automations,
        request,
        {
            **payload,
            "command": command_name,
            "args": payload.get("params") or payload.get("args") or {},
            "device_id": device_id,
            "config_id": config_id,
            "target": target,
        },
    )
    response = result.model_dump(mode="json")
    if result.ok:
        response.update(result.result)
    return response
