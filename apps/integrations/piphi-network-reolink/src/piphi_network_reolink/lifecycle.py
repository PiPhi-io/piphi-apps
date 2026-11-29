from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .state import (
    close_clients,
    poll_devices,
    process_push_signal,
    restore_inventory,
    runtime,
    runtime_data,
)


async def startup_sync(_runtime, _client) -> None:
    restore_inventory()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        poll_task = asyncio.create_task(poll_devices())
        push_task = asyncio.create_task(runtime_data.push_queue.run(process_push_signal))
        try:
            yield
        finally:
            poll_task.cancel()
            push_task.cancel()
            await asyncio.gather(poll_task, push_task, return_exceptions=True)
            await close_clients()
