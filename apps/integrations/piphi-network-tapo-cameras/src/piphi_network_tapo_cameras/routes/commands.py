from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, command_entry

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = str(payload.get("command") or "").strip()
    if command_name != "refresh":
        raise HTTPException(status_code=400, detail={"error": "unsupported_command"})
    entry = command_entry(payload)
    result = await dispatch_automation_action_from_fastapi(
        automations,
        request,
        {
            **payload,
            "command": "refresh",
            "args": {},
            "config_id": entry["config_id"],
            "device_id": entry["device_id"],
            "entity_id": entry["device_id"],
        },
    )
    response = result.model_dump(mode="json")
    if result.ok:
        response.update(result.result)
    return response
