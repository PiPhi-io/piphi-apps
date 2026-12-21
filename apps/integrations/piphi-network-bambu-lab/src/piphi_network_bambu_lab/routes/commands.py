from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import AutomationActionResult, SQLiteAutomationIdempotencyStore
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from ..state import REFRESH_REFUSED, automations, commands, registry

router = APIRouter(tags=["commands"])


def _target_id(payload: dict[str, Any], target: dict[str, Any], name: str) -> str:
    values = [source[name] for source in (payload, target) if name in source]
    if not values:
        return ""
    if any(
        not isinstance(value, str) or not value or value.strip() != value or value != values[0]
        for value in values
    ):
        raise HTTPException(status_code=400, detail="Invalid or conflicting printer target")
    return values[0]


def _checked_replay(
    result: AutomationActionResult, command_name: str, config_id: str, device_id: str
) -> AutomationActionResult:
    # The Kit replays before invoking the handler. A live binding must agree
    # with the receipt, but a restart may leave the printer unregistered.
    current = registry.get(config_id)
    saved = result.result
    saved_device = saved.get("device_id")
    requested = saved.get("requested")
    if (
        not result.metadata
        and not result.retryable
        and saved.keys() == {"command", "config_id", "device_id", "requested", "reason"}
        and saved.get("command") == command_name
        and saved.get("config_id") == config_id
        and isinstance(saved_device, str)
        and saved_device
        and not any(char.isspace() for char in saved_device)
        and (not device_id or saved_device == device_id)
        and (current is None or current.get("device_id") == saved_device)
        and (
            (result.ok and result.error is None and requested is True and saved["reason"] is None)
            or (
                not result.ok and result.error == REFRESH_REFUSED
                and requested is False and saved["reason"] == REFRESH_REFUSED
            )
        )
    ):
        return result
    # Failed handlers may include the previous target in their exception text.
    # A legacy false success could also mean a publish failed after dispatch.
    ambiguous = result.metadata.get("delivery_status") == "ambiguous" or (
        result.ok and requested is False
    )
    return AutomationActionResult(
        status="failed",
        error=(
            "Earlier command delivery is uncertain" if ambiguous else "Cannot verify command replay"
        ),
        metadata={"delivery_status": "ambiguous"} if ambiguous else {},
        replayed=True,
    )


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = str(payload.get("command") or payload.get("capability_id") or "").strip()
    if not command_name:
        raise HTTPException(status_code=400, detail="Missing command")
    if command_name not in commands:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command_name}")

    target = payload.get("target", {})
    if not isinstance(target, dict):
        raise HTTPException(status_code=400, detail="Invalid printer target")
    device_id = _target_id(payload, target, "device_id")
    config_id = _target_id(payload, target, "config_id")
    if not config_id:
        raise HTTPException(status_code=400, detail="A configured printer target is required")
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
    store = automations.idempotency_store
    try:
        if store is None or (
            isinstance(store, SQLiteAutomationIdempotencyStore) and not Path(store.path).is_file()
        ):
            raise sqlite3.OperationalError("Missing command ledger")
        if not request.headers.get("X-PiPhi-Idempotency-Key", "").strip() and not payload.get(
            "idempotency_key"
        ):
            # Unkeyed refreshes skip the Kit's ledger read. Check readability
            # without claiming a key or converting them to replayable actions.
            await store.get("")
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
        # Dispatch includes the terminal ledger write, potentially after publish.
        result = AutomationActionResult.failure(
            "Command ledger unavailable", metadata={"delivery_status": "ambiguous"}
        )
    if result.replayed:
        result = _checked_replay(result, command_name, config_id, device_id)
    response = result.model_dump(mode="json")
    if result.ok or result.error == REFRESH_REFUSED:
        response.update(result.result)
    response["ok"] = result.ok
    if result.metadata.get("delivery_status") == "ambiguous":
        # Core fences ambiguous 2xx acknowledgements; a 5xx could be retried.
        response["delivery_status"] = "ambiguous"
    elif not result.ok:
        return JSONResponse(response, status_code=422)
    return response
