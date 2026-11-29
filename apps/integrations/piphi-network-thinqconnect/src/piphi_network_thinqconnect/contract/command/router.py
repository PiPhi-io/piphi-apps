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
)
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi

from piphi_network_thinqconnect.contract.config.routes import (
    run_command_for_device,
    trigger_refresh,
)
from piphi_network_thinqconnect.lib.runtime_auth import authorize_runtime_request
from piphi_network_thinqconnect.lib.schemas import CommandRequest
from piphi_network_thinqconnect.lib.store import get_primary_device

router = APIRouter(tags=["command"])
AUTOMATION_COMMANDS = frozenset(
    {
        "disable_eco_friendly",
        "disable_express_mode",
        "disable_express_fridge",
        "disable_power_save",
        "disable_rapid_freeze",
        "disable_remote_control",
        "disable_sabbath_mode",
        "enable_eco_friendly",
        "enable_express_mode",
        "enable_express_fridge",
        "enable_power_save",
        "enable_rapid_freeze",
        "enable_remote_control",
        "enable_sabbath_mode",
        "pause",
        "refresh",
        "set_brightness",
        "set_cook_mode",
        "set_course",
        "set_fan_speed",
        "set_mode",
        "set_target_humidity",
        "set_target_temperature",
        "start",
        "stop",
        "toggle",
        "turn_off",
        "turn_on",
    }
)
_ledger_path = Path(
    os.getenv(
        "PIPHI_AUTOMATION_LEDGER_PATH",
        "/.piphinetwork/automation-actions.sqlite3",
    )
)
automation_registry = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(_ledger_path)
)


def _assert_verified_postcondition(
    command: str,
    args: dict[str, Any],
    result: dict[str, Any],
    state: dict[str, Any],
) -> None:
    """Fail closed unless the simulator readback confirms the requested write."""
    if command == "refresh":
        return
    if result.get("simulated") is not True:
        raise HTTPException(
            status_code=409,
            detail={"code": "postcondition_unverified", "command": command},
        )
    projected = state.get("state") if isinstance(state.get("state"), dict) else state
    metrics = projected.get("metrics") if isinstance(projected.get("metrics"), dict) else {}
    summary = projected.get("summary") if isinstance(projected.get("summary"), dict) else {}
    expectations: list[tuple[Any, Any]] = []
    if "temperature" in args:
        expectations.append((metrics.get("target_temperature_c", metrics.get("target_temperature")), args["temperature"]))
    if "mode" in args:
        expectations.append((summary.get("mode", metrics.get("mode")), args["mode"]))
    if "speed" in args:
        expectations.append((metrics.get("wind_strength", metrics.get("fan_speed")), args["speed"]))
    if "brightness" in args:
        expectations.append((metrics.get("light_brightness", metrics.get("brightness")), args["brightness"]))
    if command in {"start", "pause", "stop"}:
        expectations.append(
            (
                summary.get("job_state", metrics.get("appliance_state")),
                {"start": "RUNNING", "pause": "PAUSED", "stop": "STOPPED"}[command],
            )
        )
    if command.startswith(("enable_", "disable_")):
        stem = command.removeprefix("enable_").removeprefix("disable_")
        expectations.append((metrics.get(f"{stem}_enabled"), command.startswith("enable_")))
    if not expectations or any(observed != expected for observed, expected in expectations):
        raise HTTPException(
            status_code=409,
            detail={"code": "postcondition_failed", "command": command},
        )


async def _execute_registered_command(
    action_request: AutomationActionRequest,
) -> AutomationActionResult:
    device_id = str(action_request.device_id or "")
    try:
        if action_request.command == "refresh":
            refreshed_state = await trigger_refresh(device_id)
            return AutomationActionResult.success(
                {
                    "status": "ok",
                    "command": action_request.command,
                    "device_id": device_id,
                    "state": refreshed_state,
                }
            )
        command_result = await run_command_for_device(
            device_id=device_id,
            command=action_request.command,
            args=action_request.args,
        )
        refreshed_state = await trigger_refresh(device_id)
        _assert_verified_postcondition(
            action_request.command,
            action_request.args,
            command_result,
            refreshed_state,
        )
    except HTTPException as exc:
        return AutomationActionResult.failure(
            str(exc.detail),
            retryable=exc.status_code >= 500,
            metadata={"status_code": exc.status_code, "detail": exc.detail},
        )
    return AutomationActionResult.success(
        {
            "status": "ok",
            "command": action_request.command,
            "device_id": device_id,
            "result": command_result,
            "state": refreshed_state,
        }
    )


for _command_name in sorted(AUTOMATION_COMMANDS):
    automation_registry.action(_command_name)(_execute_registered_command)


@router.post("/command")
async def execute_command(
    payload: CommandRequest,
    request: Request,
) -> dict[str, Any]:
    authorize_runtime_request(request)
    command = (payload.command or "").strip()
    if not command:
        raise HTTPException(status_code=400, detail="Missing command")
    if command not in AUTOMATION_COMMANDS:
        raise HTTPException(status_code=400, detail=f"Unsupported command: {command}")

    device_id = payload.device_id
    if device_id is None:
        primary_device = get_primary_device()
        if primary_device is None:
            raise HTTPException(status_code=404, detail="No configured device found")
        device_id = primary_device["device_id"]

    result = await dispatch_automation_action_from_fastapi(
        automation_registry,
        request,
        {
            **payload.model_dump(mode="python"),
            "command": command,
            "device_id": device_id,
        },
    )
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail=result.metadata.get("detail") or result.error,
        )
    return {**result.result, "replayed": result.replayed}
