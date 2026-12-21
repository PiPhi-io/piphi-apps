from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import AutomationActionResult, SQLiteAutomationIdempotencyStore
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import automations, commands, registry

router = APIRouter(tags=["commands"])


def _target_id(payload: dict, target: dict, name: str) -> str | None:
    values = [source[name] for source in (payload, target) if name in source]
    if any(
        not isinstance(value, str) or not value or value.strip() != value or value != values[0]
        for value in values
    ):
        raise HTTPException(400, "Invalid or conflicting presence target")
    return values[0] if values else None


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = str(payload.get("command") or payload.get("capability_id") or "").strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    target = payload.get("target", {})
    if not isinstance(target, dict):
        raise HTTPException(400, "Invalid presence target")
    config_id = _target_id(payload, target, "config_id")
    if not config_id:
        raise HTTPException(400, "A presence configuration is required")
    requested = _target_id(payload, target, "device_id")
    device_id = (registry.get(config_id) or {}).get("device_id")
    if requested and requested != device_id:
        raise HTTPException(400, "Presence target mismatch")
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
    try:
        store = automations.idempotency_store
        if store is None or (
            isinstance(store, SQLiteAutomationIdempotencyStore) and not Path(store.path).is_file()
        ):
            raise OSError("Missing command ledger")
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
    except Exception:
        # A terminal write may have failed after the task was queued.
        result = AutomationActionResult.failure(
            "Command delivery uncertain", metadata={"delivery_status": "ambiguous"}
        )
    # Legacy refresh_queued=False did not distinguish missing from coalesced.
    saved = result.result
    queued = saved.get("refresh_queued")
    if result.ok and (
        not device_id or (registry.get(config_id) or {}).get("device_id") != device_id
        or saved.get("command") != command_name or saved.get("config_id") != config_id
        or saved.get("device_id") != device_id
        or not isinstance(saved.get("target"), dict)
        or saved["target"].get("config_id", config_id) != config_id
        or saved["target"].get("device_id", device_id) != device_id
        or not isinstance(queued, bool) or saved.get("refresh_coalesced", False) is not (not queued)
        or result.error or result.retryable or result.metadata
    ):
        result = AutomationActionResult(
            status="failed", error="Unverified presence refresh", replayed=result.replayed,
            metadata={"delivery_status": "ambiguous"},
        )
    response = result.model_dump(mode="json")
    if result.ok:
        for key in ("command", "config_id", "device_id", "target", "params", "event"):
            response[key] = saved.get(key)
        response.update(refresh_queued=queued, refresh_coalesced=not queued)
    response["ok"] = result.ok
    if result.metadata.get("delivery_status") == "ambiguous":
        response["delivery_status"] = "ambiguous"
    elif not result.ok:
        return JSONResponse(response, status_code=422)
    return response
