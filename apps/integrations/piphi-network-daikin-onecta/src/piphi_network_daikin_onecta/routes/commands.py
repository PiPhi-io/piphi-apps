from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import AutomationActionResult

from ..state import automations, temperature_binding

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = str(payload.get("command") or "").strip()
    if command_name not in {"refresh", "set_target_temperature"}:
        raise HTTPException(status_code=400, detail={"error": "unsupported_command"})
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    args = payload.get("params") or payload.get("args") or {}
    if not isinstance(args, dict):
        raise HTTPException(status_code=422, detail={"error": "invalid_params"})
    config_id = payload.get("config_id") or target.get("config_id")
    device_id = payload.get("device_id") or target.get("device_id")
    owner = request.state.container_id
    key = (request.headers.get("X-PiPhi-Idempotency-Key") or "").strip()
    key = key or str(payload.get("idempotency_key") or "").strip()
    # Refresh receipts contain private state. Keep the durable write key intact
    # so an existing write can never be reissued after a container change.
    if key and command_name == "refresh":
        key = f"{len(owner)}:{owner}:{key}"
    result = await automations.dispatch(
        {
            **payload,
            "idempotency_key": key or None,
            "container_id": owner,
            "command": command_name,
            "args": args,
            "config_id": config_id,
            "device_id": device_id,
            "target": target,
        },
    )
    # The shared ledger indexes by command and key, before target validation.
    if result.replayed and command_name == "set_target_temperature":
        binding = temperature_binding(
            owner, str(config_id or ""), str(device_id or ""), target, args.get("target_temperature_c")
        )
        if result.metadata.get("write_binding") != binding:
            result = AutomationActionResult.failure("idempotency_key_conflict")
    response = result.model_dump(mode="json")
    if result.ok:
        response.update(result.result)
    return response
