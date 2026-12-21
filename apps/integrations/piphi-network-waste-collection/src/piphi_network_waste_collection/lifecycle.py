from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import resolve_config_id, runtime_lifespan

from .auth import container_credentials, decode_scoped_json
from .native import pull_only
from .schemas import DeviceConfig
from .state import apply_config, poll_manual_schedules, runtime, schedule_store


async def restore_configs() -> None:
    # A reused volume is not proof of ownership. Leave foreign and legacy
    # unscoped rows on disk for explicit reconfiguration, never poll them.
    owner = runtime.auth.container_id
    store = schedule_store()
    store.migrate()
    for row_id, raw in store.load_rows():
        if not isinstance(row_id, str) or not row_id.strip() or not isinstance(raw, str):
            continue
        try:
            payload = decode_scoped_json(raw, owner, row_id=row_id)
            config = DeviceConfig.model_validate(payload)
        except (ValueError, RecursionError):
            # Quarantine this row in place without blocking other schedules.
            continue
        if config.container_id != owner or resolve_config_id(config) != row_id:
            continue
        await apply_config(config, persist=False, emit_event=False)


async def startup_sync(_runtime, _client) -> None:
    await restore_configs()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if pull_only():
        # Chief's launch token is inbound-only. Do not enter SDK bootstrap,
        # restore a local schedule, or request Core configuration automatically.
        task = asyncio.create_task(poll_manual_schedules())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return
    if container_credentials() is None:
        # Keep liveness available without binding an SDK client, restoring
        # persisted schedules or starting a background telemetry producer.
        yield
        return
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        task = asyncio.create_task(poll_manual_schedules())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
