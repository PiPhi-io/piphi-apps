from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..state import automations, commands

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
    device_id = str(payload.get("device_id") or target.get("device_id") or "demo-device")
    config_id = str(payload.get("config_id") or target.get("config_id") or device_id)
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
    # The SDK indexes receipts by command and key; refresh receipts include state.
    owner = request.state.container_id
    key = (request.headers.get("X-PiPhi-Idempotency-Key") or "").strip()
    key = key or str(payload.get("idempotency_key") or "").strip()
    result = await automations.dispatch(
        {
            **payload,
            "idempotency_key": f"{len(owner)}:{owner}:{key}" if key else None,
            "container_id": owner,
            "command": command_name,
            "args": payload.get("params") or payload.get("args") or {},
            "device_id": device_id,
            "config_id": config_id,
            "target": target,
        },
    )
    response = result.model_dump(mode="json")
    response["command"] = command_name
    if result.ok:
        response.update(result.result)
    return response
