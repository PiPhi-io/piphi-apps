from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..restore import parse_snapshot, restore_identity
from ..schemas import DeviceConfig
from ..security import safe_error_code
from ..state import (
    apply_config,
    apply_snapshot,
    registry,
    remove_config,
    runtime,
    snapshot_fence,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig):
    # The parent's container ID is not the sidecar's Core identity.
    try:
        await apply_config(payload)
    except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "configuration_probe_failed",
                "reason": safe_error_code(exc),
            },
        ) from exc
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"host": payload.host, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(request: Request):
    revision = snapshot_fence.revision
    raw = await request.body()
    identity = restore_identity(runtime)
    if identity is None:
        raise HTTPException(503, "Sidecar restore is not configured")
    try:
        snapshot = parse_snapshot(raw, identity[0])
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid sidecar snapshot") from None
    return await apply_snapshot(snapshot, revision=revision)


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
