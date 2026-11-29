from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

import asyncio

from .state import cancel_background_tasks, poll_forecasts, restore_persisted_state, runtime


async def startup_sync(_runtime, _client) -> None:
    # Real integrations can fetch an existing config snapshot from Core here.
    return None


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    restore_persisted_state()
    poller = asyncio.create_task(poll_forecasts())
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            poller.cancel()
            await asyncio.gather(poller, return_exceptions=True)
            await cancel_background_tasks()
