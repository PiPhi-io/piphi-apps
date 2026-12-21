from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan, shutdown_background_tasks

from .runtime_auth import fetch_authorized_snapshot, managed_credentials
from .state import (
    apply_config,
    close_clients,
    config_sync,
    poll_devices,
    registry,
    remove_config,
    runtime,
    runtime_data,
)


async def _finish_cleanup() -> None:
    # The SDK grace period can itself be interrupted during shutdown.
    await shutdown_background_tasks(runtime.process_state, grace_period_seconds=0)
    runtime.process_state.background_tasks.clear()
    await close_clients()


async def _reset_owner() -> None:
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    runtime.set_current_generation(None)
    runtime.auth.container_id = runtime.auth.internal_token = ""
    runtime_data.configs.clear()
    runtime_data.locks.clear()
    runtime_data.config_lock = asyncio.Lock()
    if runtime_data.clients or runtime.process_state.background_tasks:
        # Finish closing every transport even when shutdown itself is cancelled.
        cleanup = asyncio.create_task(_finish_cleanup())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise


async def startup_sync(runtime_context, client) -> None:
    await _reset_owner()
    container, token = managed_credentials()
    # SDK bootstrap skips blank values, so explicitly discard stale credentials.
    if not container or not token:
        runtime_context.auth.container_id = runtime_context.auth.internal_token = ""
        return
    runtime_context.auth.update(container_id=container, internal_token=token)
    try:
        snapshot = await fetch_authorized_snapshot(client, container, token)
        if snapshot is None:
            return
        await config_sync.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=registry.ids(),
            apply_config=apply_config,
            remove_config=remove_config,
            get_active_config_ids=registry.ids,
        )
    except Exception:
        logging.getLogger(__name__).warning("Core configuration restore failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        async with runtime_lifespan(runtime, on_startup=startup_sync):
            owner = (runtime.auth.container_id, runtime.auth.internal_token)
            _app.state.owner = owner
            active = all(owner) and owner == managed_credentials()
            task = asyncio.create_task(poll_devices()) if active else None
            try:
                yield
            finally:
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    finally:
        _app.state.owner = ("", "")
        await _reset_owner()
