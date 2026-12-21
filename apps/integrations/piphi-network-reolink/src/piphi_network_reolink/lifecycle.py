from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan, shutdown_background_tasks

from .runtime_auth import managed_credentials
from .state import (
    close_clients,
    poll_devices,
    process_push_signal,
    registry,
    restore_inventory,
    runtime,
    runtime_data,
)


async def _reset_owner() -> None:
    try:
        await close_clients()
        await shutdown_background_tasks(runtime.process_state, grace_period_seconds=0)
        runtime.process_state.background_tasks.clear()
    finally:
        registry.entries.clear()
        registry.state_snapshots.clear()
        registry.recent_events.clear()
        runtime.set_current_generation(None)
        runtime.auth.container_id = runtime.auth.internal_token = ""
        runtime_data.configs.clear()
        runtime_data.locks.clear()
        runtime_data.config_lock = asyncio.Lock()
        runtime_data.subscriptions.clear()
        runtime_data.push_sequence = 0
        runtime_data.push_queue = runtime_data.push_queue.fresh()


async def startup_sync(_runtime, _client) -> None:
    if managed_credentials()[0]:
        restore_inventory()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _app.state.identity = ("", "", "")
    try:
        await _reset_owner()
        _app.state.identity = managed_credentials()
        if not _app.state.identity[0]:
            yield
            return
        async with runtime_lifespan(runtime, on_startup=startup_sync):
            poll_task = asyncio.create_task(poll_devices())
            push_task = asyncio.create_task(runtime_data.push_queue.run(process_push_signal))
            try:
                yield
            finally:
                poll_task.cancel()
                push_task.cancel()
                await asyncio.gather(poll_task, push_task, return_exceptions=True)
    finally:
        _app.state.identity = ("", "", "")
        cleanup = asyncio.create_task(_reset_owner())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise
