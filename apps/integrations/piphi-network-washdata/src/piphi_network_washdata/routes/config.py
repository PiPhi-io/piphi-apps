from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    RuntimeConfig,
    build_config_apply_response,
    build_config_remove_response,
)

from .. import state
from ..runtime_auth import ScopedSnapshot
from ..schemas import DeviceConfig
from ..state import apply_config, check_removal, config_sync, registry, remove_config, require_owner

router = APIRouter(tags=["config"])


@asynccontextmanager
async def _configuration_write():
    # Cover the SDK's entire read/reconcile/apply/ack, including source awaits.
    session = state.runtime_data
    owner = require_owner()
    async with session.write_lock:
        if session is not state.runtime_data:
            raise HTTPException(409, "Runtime session changed")
        require_owner(owner)
        yield


async def _apply_typed_config(config: RuntimeConfig) -> None:
    await apply_config(DeviceConfig.model_validate(config.model_dump()))


@router.post("/config")
async def configure(payload: DeviceConfig):
    async with _configuration_write():
        await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=require_owner().container,
        metadata={"status": "monitoring", "source": "core_binding"},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot):
    async with _configuration_write():
        return await _apply_snapshot(snapshot)


async def _apply_snapshot(snapshot: ScopedSnapshot):
    active = registry.ids()
    if not config_sync.is_stale(snapshot):
        # Cold deletes are explicit: absence from startup's active list alone
        # does not authorize erasing a durable cycle history.
        for key in set(snapshot.deleted_config_ids).difference(active):
            if check_removal(key):
                active.append(key)
    return await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=active,
        apply_config=_apply_typed_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    config_id = payload.get("config_id") or payload.get("configId")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    async with _configuration_write():
        removed = await remove_config(str(config_id))
    return build_config_remove_response(
        config_id=str(config_id), removed=removed, metadata={"remaining_configs": registry.ids()}
    )


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    async with _configuration_write():
        removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id, removed=removed, metadata={"remaining_configs": registry.ids()}
    )
