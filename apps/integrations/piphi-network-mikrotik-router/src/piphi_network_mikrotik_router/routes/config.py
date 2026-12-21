from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..routeros import RouterOSError
from ..runtime_auth import ScopedConfig, ScopedSnapshot
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: ScopedConfig, request: Request):
    payload.container_id = request.state.container_id
    try:
        await apply_config(payload)
    except RouterOSError as exc:
        status = {
            "authentication_failed": 401,
            "permission_denied": 403,
            "rate_limited": 429,
        }.get(exc.reason, 503 if exc.retryable else 422)
        raise HTTPException(status_code=status, detail=exc.reason) from exc
    except ValueError as exc:
        if "already configured" in str(exc) or "different RouterOS appliance" in str(
            exc
        ):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"host": payload.host, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot, request: Request):
    for config in snapshot.configs:
        config.container_id = request.state.container_id
    return await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=registry.ids(),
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
