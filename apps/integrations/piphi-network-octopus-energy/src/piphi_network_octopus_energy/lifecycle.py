from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .settings import reject_legacy_provider
from .state import poll_tariffs, restore_persisted_state, runtime


async def startup_sync(_runtime, _client) -> None:
    restore_persisted_state()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    reject_legacy_provider()
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        task = asyncio.create_task(poll_tariffs())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
