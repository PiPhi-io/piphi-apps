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

from piphi_network_thinqconnect.contract.config import routes
from piphi_network_thinqconnect.contract.config.routes import (
    reject_device_write,
    trigger_refresh,
)
from piphi_network_thinqconnect.lib.observation import current_state
from piphi_network_thinqconnect.lib.runtime_auth import authorize_runtime_request
from piphi_network_thinqconnect.lib.schemas import CommandRequest
from piphi_network_thinqconnect.lib.store import get_primary_device, registry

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


def _refresh_scope(device_id: str, container: str) -> dict[str, str]:
    # A physical ID can occur under multiple accounts, or collide with an
    # entry ID. Only a unique target can authorize a read or a replay.
    matches = [
        key for key in registry.ids()
        if key == device_id or registry.get(key).get("device_id") == device_id
    ]
    if not matches:
        raise HTTPException(status_code=404, detail="Device is not configured")
    if len(matches) != 1:
        raise HTTPException(status_code=409, detail="Ambiguous ThinQ device")
    entry_id = matches[0]
    entry = registry.get(entry_id)
    if not entry or entry.get("container_id") != container or not entry.get("refresh_generation"):
        raise HTTPException(status_code=409, detail="ThinQ configuration unavailable")
    return {
        "container": container,
        "entry": entry_id,
        "generation": entry["refresh_generation"],
        "device": entry["device_id"],
    }


def _confirmed(snapshot: dict[str, Any]) -> bool:
    state = current_state(snapshot["state"], routes.wall_time())
    return (
        state.get("acquisition_status") == "success"
        and state.get("observation_status") == "observed"
        and bool(state.get("observed_at"))
        and state.get("stale") is False
    )


async def _execute_registered_command(
    action_request: AutomationActionRequest,
) -> AutomationActionResult:
    device_id = str(action_request.device_id or "")
    scope = getattr(action_request, "refresh_scope", None)
    try:
        if action_request.command == "refresh":
            # Dispatch can wait on the ledger lock before invoking this handler.
            if not scope or _refresh_scope(device_id, scope["container"]) != scope:
                raise HTTPException(status_code=409, detail="ThinQ configuration changed")
            refreshed_state = await trigger_refresh(scope["entry"])
            if not _confirmed(refreshed_state):
                raise HTTPException(status_code=503, detail="ThinQ observation unconfirmed")
            return AutomationActionResult(
                status="success",
                metadata={"refresh_scope": scope},
                result={
                    "status": "ok",
                    "command": action_request.command,
                    "device_id": device_id,
                    "state": refreshed_state,
                }
            )
        reject_device_write(
            device_id=device_id,
            command=action_request.command,
            args=action_request.args,
        )
    except HTTPException as exc:
        return AutomationActionResult.failure(
            "ThinQ command failed",
            retryable=exc.status_code >= 500,
            metadata={"status_code": exc.status_code, "refresh_scope": scope},
        )
    except Exception:
        # The kit otherwise persists the provider exception text in the ledger.
        return AutomationActionResult.failure(
            "ThinQ command failed", retryable=True, metadata={"refresh_scope": scope},
        )


for _command_name in sorted(AUTOMATION_COMMANDS):
    automation_registry.action(_command_name)(_execute_registered_command)


@router.post("/command")
async def execute_command(
    payload: CommandRequest,
    request: Request,
) -> dict[str, Any]:
    container = authorize_runtime_request(request)
    command = (payload.command or "").strip()
    if not command:
        raise HTTPException(status_code=400, detail="Missing command")
    if command not in AUTOMATION_COMMANDS:
        raise HTTPException(status_code=400, detail="Unsupported command")

    device_id = payload.device_id
    if device_id is None:
        primary_device = get_primary_device()
        if primary_device is None:
            raise HTTPException(status_code=404, detail="No configured device found")
        device_id = primary_device["device_id"]

    # Reject before consulting the ledger: old simulated successes cannot replay.
    if command != "refresh":
        reject_device_write(device_id=device_id, command=command, args=payload.args)

    scope = _refresh_scope(device_id, container)
    result = await dispatch_automation_action_from_fastapi(
        automation_registry,
        request,
        {
            **payload.model_dump(mode="python"),
            "command": command,
            "device_id": device_id,
            "refresh_scope": scope,
        },
    )
    # The ledger keys by command and caller key only. Check both successful
    # and failed outcomes before using even the stored HTTP status.
    if result.metadata.get("refresh_scope") != scope or _refresh_scope(device_id, container) != scope:
        raise HTTPException(status_code=409, detail="ThinQ refresh scope changed")
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail="ThinQ refresh failed",
        )
    if not _confirmed(result.result["state"]):
        raise HTTPException(status_code=503, detail="ThinQ observation unconfirmed")
    return {**result.result, "replayed": result.replayed}
