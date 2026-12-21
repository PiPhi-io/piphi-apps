from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    build_config_apply_response,
    build_config_remove_response,
)
from piphi_runtime_kit_python.fastapi import sync_runtime_auth_from_fastapi_payload

from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    apply_snapshot,
    config_sync,
    registry,
    remove_config,
    runtime,
)
from ..transport import AdbTransportError

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    sync_runtime_auth_from_fastapi_payload(runtime, request, payload)
    try:
        await apply_config(payload)
    except (ValueError, AdbTransportError, OSError) as exc:
        raise HTTPException(status_code=503, detail="ADB target is not ready") from exc
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: RuntimeConfigSnapshot, request: Request):
    runtime.auth.sync_from_headers(request.headers, payload_container_id=snapshot.container_id)
    try:
        return await apply_snapshot(snapshot, config_sync)
    except (AdbTransportError, OSError) as exc:
        raise HTTPException(status_code=503, detail="adb_cleanup_pending") from exc
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="ADB target is not ready") from exc


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    config_id = payload.get("config_id") or payload.get("configId")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    return await deconfigure_by_path(str(config_id))


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    try:
        removed = await remove_config(config_id)
    except (AdbTransportError, OSError) as exc:
        raise HTTPException(status_code=503, detail="adb_cleanup_pending") from exc
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
