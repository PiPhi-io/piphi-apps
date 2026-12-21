from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_event_ingest_response,
)
from piphi_runtime_kit_python.fastapi import (
    dispatch_automation_action_from_fastapi,
)

from ..state import (
    append_runtime_event,
    commands,
    refresh_all_entries,
    refresh_entry,
    registry,
    resolve_target,
)

router = APIRouter(tags=["commands"])
_ledger_path = Path(
    os.getenv(
        "PIPHI_AUTOMATION_LEDGER_PATH",
        "/.piphinetwork/automation-actions.sqlite3",
    )
)
automation_registry = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(_ledger_path)
)

COMMAND_ALIASES = {
    "refresh_readings": "refresh",
    "device.refresh": "refresh",
}
SUPPORTED_CAPABILITIES = {
    "action.refresh",
    "action.sync_cloud",
    "device.refresh",
    "air_quality.readings",
    "air_quality.refresh",
}


def _structured_error(status_code: int, code: str, message: str) -> None:
    raise HTTPException(
        status_code=status_code,
        detail={"ok": False, "error": code, "message": message},
    )


def _resolve_command_name(payload: dict[str, Any]) -> str:
    raw_command = str(payload.get("command") or payload.get("capability_id") or "").strip()
    return COMMAND_ALIASES.get(raw_command, raw_command)


def _validate_capabilities(payload: dict[str, Any]) -> None:
    requirements = payload.get("capability_requirements")
    requested = [
        str(item).strip()
        for item in ([payload.get("capability")] + (requirements if isinstance(requirements, list) else []))
        if str(item or "").strip()
    ]
    unsupported = [capability for capability in requested if capability not in SUPPORTED_CAPABILITIES]
    if unsupported:
        _structured_error(
            400,
            "unsupported_capability",
            f"Kaiterra does not support capability '{unsupported[0]}'",
        )


async def _execute_registered_command(
    action_request: AutomationActionRequest,
) -> AutomationActionResult:
    extras = action_request.model_extra or {}
    device_id = str(action_request.device_id or "").strip()
    config_id = str(action_request.config_id or "").strip()
    entry = registry.get(config_id) if config_id else None
    if entry is None and (
        action_request.command != "sync_cloud" or config_id or device_id
        or action_request.entity_id or extras.get("target")
    ):
        return AutomationActionResult.failure(
            "Target is not configured",
            retryable=False,
            metadata={"status_code": 404},
        )
    try:
        results = [await refresh_entry(entry)] if entry is not None else await refresh_all_entries()
    except Exception:
        return AutomationActionResult.failure(
            "Kaiterra refresh failed",
            retryable=True,
            metadata={"status_code": 503},
        )
    if not results:
        return AutomationActionResult.failure(
            "No configured devices", retryable=False, metadata={"status_code": 404}
        )
    failed = [
        result for result in results
        if result.get("stale") or result.get("available") is False or result.get("error_class")
    ]
    if failed:
        return AutomationActionResult.failure(
            "Kaiterra refresh did not return fresh readings for all selected devices",
            retryable=not any(result.get("reauth_required") for result in failed),
            metadata={"status_code": 503},
        )
    event_device = entry or {
        "device_id": "all-configured-kaiterra-devices",
        "config_id": "all-configured-kaiterra-devices",
    }
    event = append_runtime_event(
        "runtime.command.received",
        event_device,
        {
            "command": action_request.command,
            "target_scope": "one" if entry is not None else "all",
        },
    )
    response = build_event_ingest_response(event)
    response_payload = response.model_dump() if hasattr(response, "model_dump") else dict(response)
    return AutomationActionResult.success(
        {
            **response_payload,
            "ok": True,
            "command": action_request.command,
            "contract_version": extras.get("contract_version"),
            "device_id": device_id,
            "config_id": config_id,
            "target": {"config_id": config_id} if config_id else {},
            "state": results[0] if entry is not None else results,
        }
    )


for _command_name in sorted(commands):
    automation_registry.action(_command_name)(_execute_registered_command)
automation_registry.event(
    "device.state_changed",
    label="Kaiterra reading changed",
    data_schema={
        "type": "object",
        "properties": {
            "device_ref": {"type": "string"},
            "changed_metrics": {"type": "array", "items": {"type": "string"}},
            "source_observed_at": {"type": "string"},
        },
        "additionalProperties": False,
    },
)


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = _resolve_command_name(payload)
    if not command_name:
        _structured_error(400, "missing_command", "Missing command")
    if command_name not in commands:
        _structured_error(400, "unsupported_command", f"Unsupported command: {command_name}")
    _validate_capabilities(payload)

    if any(payload.get(key, {}) != {} for key in ("params", "args")):
        _structured_error(400, "invalid_params", "Read-only refresh commands accept no parameters")
    target = payload.get("target", {})
    if not isinstance(target, dict):
        _structured_error(400, "invalid_target", "Target must be an object")
    entry = resolve_target(payload, target)
    if entry is None and (
        command_name != "sync_cloud" or "target" in payload
        or any(key in payload for key in ("config_id", "device_id", "entity_id"))
    ):
        _structured_error(400, "missing_target", "Expected an exact configured target")
    config_id = entry["config_id"] if entry else ""
    device_id = entry["device_id"] if entry else ""
    result = await dispatch_automation_action_from_fastapi(
        automation_registry,
        request,
        {
            **payload,
            "command": command_name,
            "config_id": config_id,
            "device_id": device_id,
            "args": {},
        },
    )
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail=result.error,
        )
    return {**result.result, "replayed": result.replayed}
