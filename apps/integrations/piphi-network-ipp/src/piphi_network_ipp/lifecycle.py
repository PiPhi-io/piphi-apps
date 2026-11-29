from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .state import (
    mark_polling_task_dead,
    poll_printers,
    restore_persisted_state,
    runtime,
    shutdown,
)


async def startup_sync(_runtime, _client) -> None:
    restore_persisted_state()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        task = asyncio.create_task(poll_printers())

        def expose_task_death(done: asyncio.Task[None]) -> None:
            if not done.cancelled():
                mark_polling_task_dead()

        task.add_done_callback(expose_task_death)
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await shutdown()
