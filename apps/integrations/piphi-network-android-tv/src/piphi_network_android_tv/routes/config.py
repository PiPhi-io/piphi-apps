from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    RuntimeConfig,
    build_config_apply_response,
    build_config_remove_response,
)

from .. import state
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
        metadata={"alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot):
    async with _mutation_lock:
        return await _reconcile(snapshot)


async def restore_config(client):
    async with _mutation_lock:
        snapshot = await fetch_authorized_snapshot(client)
        if snapshot is None:
            return
        if not snapshot.configs and _failed_generation is not None:
            # Empty Core reads have no generation. Retry cleanup without
            # accepting an unversioned delivery over a failed generation.
            await state.android_tv_service.reconcile_cleanup(set())
            return
        await _reconcile(snapshot)


async def _reconcile(snapshot: ScopedSnapshot):
    global _failed_generation
    # Do not acknowledge a failed generation, but fence queued older deliveries.
    if config_sync.is_stale(snapshot) or (
        _failed_generation is not None
        and (snapshot.generation is None or snapshot.generation < _failed_generation)
    ):
        return config_sync.build_stale_response(snapshot=snapshot, active_config_ids=registry.ids())
    applying = False

    async def apply_device(item: RuntimeConfig) -> None:
        nonlocal applying
        if not isinstance(item, DeviceConfig):
            raise TypeError("Expected an Android TV configuration")
        applying = True
        await apply_config(item)

    try:
        await state.android_tv_service.reconcile_cleanup({
            item.config_id or item.id for item in snapshot.configs
        })
        result = await config_sync.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=registry.ids(),
            apply_config=apply_device,
            remove_config=remove_config,
            get_active_config_ids=registry.ids,
        )
    except (Exception, asyncio.CancelledError) as exc:
        _failed_generation = snapshot.generation
        # The coordinator removes before applying. Only a partial apply can
        # expose a mixed batch; a cleanup failure must not retire siblings.
        if applying:
            for config_id in list(registry.ids()):
                try:
                    await remove_config(config_id)
                except Exception:  # noqa: BLE001 - continue revoking the rest of the batch
                    registry.remove(config_id)
                    logging.getLogger(__name__).warning("android_tv_snapshot_cleanup_failed")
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
