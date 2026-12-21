from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
)

from com_piphi_await_element.contract.config.routes import require_current_entry, trigger_refresh
from com_piphi_await_element.lib.schemas import CommandRequest
from com_piphi_await_element.lib.scope import provisioned_integration, require_scope
from com_piphi_await_element.lib.store import registry

router = APIRouter(tags=["command"])
automation_registry = AutomationRegistry()
ALIASES = {"refresh_readings": "refresh", "device.refresh": "refresh"}
# SDK keys start with the command. No legacy refresh:<caller-key> can collide.
RECEIPT_COMMAND = "awair.refresh.v2"


def _target(payload: CommandRequest) -> tuple[str, dict]:
    target = payload.target if isinstance(payload.target, dict) else {}
    config_id = str(payload.config_id or target.get("config_id") or "").strip()
    requested_device_id = str(payload.device_id or target.get("device_id") or "").strip()
    if not config_id and requested_device_id:
        config_id = next(
            (key for key, entry in registry.entries.items() if entry.get("device_id") == requested_device_id),
            "",
        )
    if not config_id:
        raise HTTPException(status_code=400, detail={"error": "missing_target"})
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail={"error": "unknown_target"})
    if requested_device_id and requested_device_id != entry.get("device_id"):
        raise HTTPException(status_code=409, detail={"error": "target_mismatch"})
    return config_id, entry


async def _refresh(request: AutomationActionRequest) -> AutomationActionResult:
    config_id = str(request.config_id or "")
    entry = registry.get(config_id)
    if entry is None or entry.get("_refresh_owner") != request.refresh_owner:
        return AutomationActionResult.failure("Configuration changed", metadata={"status_code": 409})
    try:
        result = await trigger_refresh(config_id)
        require_current_entry(config_id, entry)
    except HTTPException as exc:
        return AutomationActionResult.failure(
            "Awair refresh failed",
            retryable=exc.status_code >= 500,
            metadata={"status_code": exc.status_code},
        )
    return AutomationActionResult.success(result)


automation_registry.action(RECEIPT_COMMAND, label="Refresh Awair readings")(_refresh)


async def _receipt_key(
    request: Request, container: str, config_id: str, device_id: str, owner: str,
) -> str | None:
    body = await request.json()
    for selector in (body, body.get("target", {})):
        for key, value in selector.items():
            alias = key.lower().replace("_", "").replace("-", "")
            if alias in ("configid", "deviceid", "entityid") and value is not None:
                if value != (config_id if alias == "configid" else device_id):
                    raise HTTPException(409, detail={"error": "target_mismatch"})
    headers = request.headers.getlist("X-PiPhi-Idempotency-Key")
    keys = headers + [body[k] for k in ("idempotency_key", "idempotencyKey") if body.get(k) is not None]
    if not keys:
        return None
    if len(headers) > 1 or any(not isinstance(k, str) or not k.strip() or k != keys[0] for k in keys):
        raise HTTPException(400, detail={"error": "invalid_idempotency_key"})
    intent = [provisioned_integration(), container, config_id, device_id, owner, keys[0], body]
    return hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@router.post("/command")
async def execute_command(payload: CommandRequest, request: Request):
    command = ALIASES.get(payload.command.strip(), payload.command.strip())
    if command != "refresh":
        raise HTTPException(status_code=400, detail={"error": "unsupported_command"})
    requested = {item for item in [payload.capability, *payload.capability_requirements] if item}
    if requested - {"refresh", "device.refresh", "air_quality.readings"}:
        raise HTTPException(status_code=400, detail={"error": "unsupported_capability"})
    config_id, entry = _target(payload)
    container = require_scope(entry)
    # Keep receipts local to this installation, even across same-ID replacement.
    owner = entry.setdefault("_refresh_owner", uuid4().hex)
    receipt = await _receipt_key(request, container, config_id, entry["device_id"], owner)
    require_current_entry(config_id, entry)
    if automation_registry.idempotency_store is None:
        automation_registry.idempotency_store = SQLiteAutomationIdempotencyStore(
            Path(os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "/var/lib/piphi/automation-actions.sqlite3"))
        )
    result = await automation_registry.dispatch(
        {
            **payload.model_dump(mode="python"),
            "command": RECEIPT_COMMAND,
            "config_id": config_id,
            "device_id": entry["device_id"],
            "refresh_owner": owner,
            "args": {},
        },
        idempotency_key=receipt,
    )
    require_current_entry(config_id, entry)
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail={"error": "refresh_failed", "retryable": result.retryable},
        )
    if result.result.get("config_id") != config_id or result.result.get("device_id") != entry["device_id"]:
        raise HTTPException(409, detail={"error": "target_mismatch"})
    return {"ok": True, "status": "ok", "command": "refresh", **result.result, "replayed": result.replayed}
