from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..runtime_auth import ScopedSnapshot, managed_credentials, scoped_config
from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
    saved_config_ids,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig):
    payload = scoped_config(payload)
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"site_configured": True},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot):
    if snapshot.container_id != managed_credentials()[0]:
        raise HTTPException(401, "Invalid runtime snapshot scope")
    typed_configs = [scoped_config(config) for config in snapshot.configs]
    return await config_sync.apply_snapshot(
        snapshot=snapshot.model_copy(update={"configs": typed_configs}),
        active_config_ids=sorted(set(registry.ids()) | set(saved_config_ids())),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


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
