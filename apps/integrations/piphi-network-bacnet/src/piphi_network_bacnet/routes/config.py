from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
    build_sync_response,
)

from .. import state
from ..bacnet_client import BacnetReadError
from ..runtime_auth import ScopedSnapshot, managed_auth, scope
from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    payload = payload.model_copy(update={"container_id": request.state.container_id})
    try:
        async with state.config_lock:
            await apply_config(payload)
    except BacnetReadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"profile": payload.profile, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot):
    async with state.config_lock:
        return await _reconcile(snapshot.bound())


async def _reconcile(snapshot: ScopedSnapshot):
    auth = managed_auth()
    if auth is None or auth.container_id != snapshot.container_id or not scope.owns(registry):
        raise HTTPException(503, "Runtime scope unavailable")
    generation = snapshot.generation
    # A partial replacement fences older work without acknowledging its generation.
    if config_sync.is_stale(snapshot) or (
        state.pending_generation is not None
        and (generation is None or generation < state.pending_generation)
    ):
        return config_sync.build_stale_response(snapshot=snapshot, active_config_ids=registry.ids())

    incoming = {config.config_id or config.id: config for config in snapshot.configs}
    if len(incoming) != len(snapshot.configs) or any(not key.strip() for key in incoming):
        raise HTTPException(422, "Invalid or duplicate configuration ID")
    if generation is not None:
        state.pending_generation = generation
    removed, applied, failed = [], [], []
    for key in registry.ids():
        if key not in incoming and await remove_config(key):
            removed.append(key)
    for key, config in incoming.items():
        if managed_auth() is not auth:
            raise HTTPException(503, "Runtime scope changed")
        try:
            await apply_config(config)
        except BacnetReadError:
            failed.append(key)
        else:
            applied.append(key)

    if managed_auth() is not auth:
        raise HTTPException(503, "Runtime scope changed")
    if not failed:
        config_sync.mark_generation(generation)
        state.pending_generation = None
    current = config_sync.get_current_generation()
    result = build_sync_response(
        status="partial" if failed else "synced",
        container_id=snapshot.container_id,
        reason=snapshot.reason,
        generation=current,
        applied=applied,
        removed=removed,
        active_config_ids=registry.ids(),
        metadata={"applied_count": len(applied), "removed_count": len(removed),
                  "failed_count": len(failed), "current_generation": current},
    )
    if failed:
        return JSONResponse(status_code=503, content={
            **result.model_dump(mode="json"), "failed": failed, "retryable": True,
            "incoming_generation": generation,
        })
    return result


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    config_id = payload.get("config_id") or payload.get("configId")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    async with state.config_lock:
        removed = await remove_config(str(config_id))
    return build_config_remove_response(
        config_id=str(config_id),
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    async with state.config_lock:
        removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
