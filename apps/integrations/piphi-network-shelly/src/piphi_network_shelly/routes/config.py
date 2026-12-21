from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..runtime_auth import ScopedSnapshot, fetch_authorized_snapshot
from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])
_mutation_lock = asyncio.Lock()
_failed_generation: int | None = None


@router.post("/config")
async def configure(payload: DeviceConfig):
    async with _mutation_lock:
        await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"host": payload.host, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot):
    async with _mutation_lock:
        return await _reconcile(snapshot)


async def restore_config(client):
    async with _mutation_lock:
        snapshot = await fetch_authorized_snapshot(client)
        if snapshot is not None:
            await _reconcile(snapshot)


async def _reconcile(snapshot: ScopedSnapshot):
    global _failed_generation
    # Do not acknowledge a failed generation, but fence queued older deliveries.
    if _failed_generation is not None and (
        snapshot.generation is None or snapshot.generation < _failed_generation
    ):
        return config_sync.build_stale_response(snapshot=snapshot, active_config_ids=registry.ids())
    try:
        result = await config_sync.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=registry.ids(),
            apply_config=apply_config,
            remove_config=remove_config,
            get_active_config_ids=registry.ids,
        )
    except (Exception, asyncio.CancelledError) as exc:
        _failed_generation = snapshot.generation
        # The coordinator mutates incrementally. Retire both previous and newly
        # connected targets before any queued writer can observe a mixed batch.
        for config_id in list(registry.ids()):
            try:
                await remove_config(config_id)
            except Exception:
                registry.remove(config_id)
                logging.getLogger(__name__).warning("shelly_snapshot_cleanup_failed")
        if isinstance(exc, (asyncio.CancelledError, HTTPException)):
            raise
        raise HTTPException(503, "Configuration reconciliation failed") from None
    _failed_generation = None
    return result


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    config_id = payload.get("config_id") or payload.get("configId")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    return await deconfigure_by_path(str(config_id))


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    async with _mutation_lock:
        removed = await remove_config(config_id)
        return build_config_remove_response(
            config_id=config_id,
            removed=removed,
            metadata={"remaining_configs": registry.ids()},
        )
