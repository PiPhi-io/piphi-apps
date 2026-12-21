from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..schemas import DeviceConfig, ForecastSnapshot, canonical_config
from ..scope import provisioned_container
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
    runtime,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig):
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=provisioned_container(runtime.auth),
        metadata={"location_id": f"{payload.latitude:.4f},{payload.longitude:.4f}", "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ForecastSnapshot):
    return await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    payload = canonical_config(payload)
    config = canonical_config(payload.get("config", payload))
    if not isinstance(config, dict):
        raise HTTPException(400, "invalid config")
    config_id = config.get("config_id") or config.get("id")
    if any(payload[key] != config_id for key in ("id", "config_id") if key in payload):
        raise HTTPException(403, "conflicting config ids")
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
