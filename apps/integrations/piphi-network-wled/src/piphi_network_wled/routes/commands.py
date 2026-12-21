from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, commands

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request, response: Response) -> dict[str, Any]:
    command_name = str(payload.get("command") or payload.get("capability_id") or "").strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    target = payload.get("target", {})
    if not isinstance(target, dict):
        raise HTTPException(status_code=400, detail="Expected one WLED target")
    if "segment_id" in payload or "segment_id" in target:
        raise HTTPException(status_code=400, detail="Select a WLED segment by entity_id")
    for key in ("config_id", "device_id", "entity_id"):
        if key in payload and key in target and payload[key] != target[key]:
            raise HTTPException(status_code=400, detail=f"Conflicting WLED {key}")
    device_id = payload.get("device_id", target.get("device_id", ""))
    config_id = payload.get("config_id", target.get("config_id"))
    entity_id = payload.get("entity_id", target.get("entity_id"))
    if command_name == "refresh" and not entity_id:
        entity_id = device_id
    if not all(isinstance(value, str) and value.strip() for value in (config_id, device_id, entity_id)):
        raise HTTPException(status_code=400, detail="A configured WLED entity target is required")
    # Keep both representations intact so HTTP and direct SDK dispatch use the same check.
    args = payload.get("args", payload.get("params", {}))
    if not isinstance(args, dict):
        raise HTTPException(status_code=400, detail="Expected one WLED command argument object")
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
            if capability != f"action.{command_name}"
            and not (command_name == "refresh" and capability == "device.refresh")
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
            "args": args,
            "device_id": device_id,
            "entity_id": entity_id,
            "config_id": config_id,
            "target": target,
        },
    )
    body = result.model_dump(mode="json")
    body["ok"] = result.ok
    if result.ok:
        body.update(result.result)
    elif result.metadata.get("effect_state") == "unknown":
        response.status_code = 202
        body.update(result.metadata)
    else:
        response.status_code = 400
        body.update(outcome="rejected", effect_state="not_sent", device_confirmed=False)
    return body
