from __future__ import annotations

import hashlib
import json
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

from ..state import (
    append_runtime_event,
    commands,
    refresh_all_entries,
    refresh_entry,
    registry,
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
    "weather.refresh",
    "weather.current",
    "weather.forecast",
}


def _structured_error(status_code: int, code: str, message: str) -> None:
    raise HTTPException(
        status_code=status_code,
        detail={"ok": False, "error": code, "message": message},
    )


def _resolve_target(payload: dict[str, Any], command: str) -> dict[str, Any] | None:
    target = payload.get("target", {})
    if not isinstance(target, dict):
        _structured_error(400, "invalid_target", "Expected a target object")
    fields = {
        "config_id": "config_id", "configId": "config_id",
        "device_id": "device_id", "deviceId": "device_id",
        "entity_id": "device_id", "entityId": "device_id",
        "station_id": "station_id", "stationId": "station_id",
    }
    selectors = [
        (field, source[key])
        for source in (payload, target)
        for key, field in fields.items() if source.get(key) is not None
    ]
    if command == "sync_cloud":
        if "target" not in payload and not fields.keys() & payload.keys():
            if not registry.entries:
                _structured_error(404, "no_stations", "No configured stations")
            return None
        # Core sends a paired target. Never broaden a partial target into a bulk read.
        if not (target.get("config_id") or target.get("configId")) or not (
            target.get("device_id") or target.get("deviceId")
        ):
            _structured_error(400, "invalid_target", "Cloud sync requires a config and device pair")
    if not selectors:
        _structured_error(400, "missing_target", "Specify one configured station")
    matches = [
        entry for entry in registry.entries.values()
        if all(entry[field] == value for field, value in selectors)
    ]
    if len(matches) != 1:
        _structured_error(404, "unknown_target", "Unknown or ambiguous WeatherXM station")
    return matches[0]


def _resolve_command_name(payload: dict[str, Any]) -> str:
    raw_command = str(payload.get("command") or payload.get("capability_id") or "").strip()
    return COMMAND_ALIASES.get(raw_command, raw_command)


def _scoped_key(request: Request, payload: dict[str, Any], entry: dict[str, Any] | None) -> str | None:
    # The kit scopes a ledger key by command only. A replay must never return
    # another station's result, including after the sync membership changes.
    key = request.headers.get("X-PiPhi-Idempotency-Key", "").strip() or str(
        payload.get("idempotency_key") or ""
    ).strip()
    if not key:
        return None
    entries = [entry] if entry else registry.entries.values()
    stations = sorted((item["config_id"], item["device_id"], item["station_id"]) for item in entries)
    scope = json.dumps([request.state.container_id, "single" if entry else "all", stations, key])
    return hashlib.sha256(scope.encode()).hexdigest()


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
            f"WeatherXM does not support capability '{unsupported[0]}'",
        )


async def _execute_registered_command(
    action_request: AutomationActionRequest,
) -> AutomationActionResult:
    extras = action_request.model_extra or {}
    device_id = action_request.device_id
    config_id = action_request.config_id
    entry = registry.get(config_id) if config_id else None
    try:
        if action_request.command == "sync_cloud" and config_id is None:
            refreshed_state = await refresh_all_entries()
            results = refreshed_state
        elif entry and entry["device_id"] == device_id and entry["station_id"] == extras.get("station_id"):
            refreshed_state = await refresh_entry(entry)
            results = [refreshed_state]
        else:
            return AutomationActionResult.failure("Station changed", metadata={"status_code": 404})
    except Exception:
        return AutomationActionResult.failure(
            "WeatherXM refresh failed",
            retryable=True,
            metadata={"status_code": 503},
        )
    if not results or any(result.get("available") is not True for result in results):
        return AutomationActionResult.failure(
            "WeatherXM readings unavailable or stale", retryable=True, metadata={"status_code": 503}
        )
    if entry is None:
        return AutomationActionResult.success(
            {"ok": True, "command": action_request.command, "state": refreshed_state,
             "contract_version": extras.get("contract_version")}
        )
    target = extras.get("target") if isinstance(extras.get("target"), dict) else {}
    event = append_runtime_event(
        "runtime.command.received",
        entry,
        {
            "command": action_request.command,
            "device_id": device_id,
            "entity_id": action_request.entity_id,
            "args": action_request.args,
            "target": target,
            "refreshed": True,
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
            "target": target,
            "params": action_request.args,
            "state": refreshed_state,
        }
    )


for _command_name in sorted(commands):
    automation_registry.action(_command_name)(_execute_registered_command)


@router.post("/command")
async def command(payload: dict[str, Any], request: Request):
    command_name = _resolve_command_name(payload)
    if not command_name:
        _structured_error(400, "missing_command", "Missing command")
    if command_name not in commands:
        _structured_error(400, "unsupported_command", f"Unsupported command: {command_name}")
    _validate_capabilities(payload)

    entry = _resolve_target(payload, command_name)
    params = payload.get("params") or payload.get("args") or {}
    if not isinstance(params, dict):
        _structured_error(400, "invalid_params", "Command params must be an object")
    result = await automation_registry.dispatch(
        {
            **payload,
            "idempotency_key": _scoped_key(request, payload, entry),
            "command": command_name,
            "container_id": request.state.container_id,
            "config_id": entry["config_id"] if entry else None,
            "device_id": entry["device_id"] if entry else None,
            "station_id": entry["station_id"] if entry else None,
            "args": params,
        },
    )
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail=result.error,
        )
    return {**result.result, "replayed": result.replayed}
