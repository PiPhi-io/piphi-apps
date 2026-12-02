from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .native import pull_only
from .state import poll_manual_schedules, restore_configs, runtime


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
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        task = asyncio.create_task(poll_manual_schedules())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
