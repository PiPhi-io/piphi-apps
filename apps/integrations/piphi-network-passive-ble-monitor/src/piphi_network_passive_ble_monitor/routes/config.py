from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    build_config_apply_response,
    build_config_remove_response,
    validate_typed_configs,
)

from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    apply_config_snapshot,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    payload.container_id = request.headers["X-Container-Id"]
    await apply_config(payload)
    if ready := getattr(request.app.state, "polling_ready", None):
        ready.set()
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"device_handle": payload.device_handle, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: RuntimeConfigSnapshot, request: Request):
    try:
        typed_configs = validate_typed_configs(snapshot.configs, DeviceConfig)
    except ValueError:
        raise HTTPException(422, "invalid configuration") from None
    for config in typed_configs:
        config.container_id = snapshot.container_id
    result = await apply_config_snapshot(snapshot.model_copy(update={"configs": typed_configs, "internal_token": None}))
    ready = getattr(request.app.state, "polling_ready", None)
    if ready is not None and result.status == "synced" and result.applied:
        ready.set()
    return result


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    config_id = payload.get("config_id") or payload.get("configId")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    removed = await remove_config(str(config_id))
    return build_config_remove_response(
        config_id=str(config_id),
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
