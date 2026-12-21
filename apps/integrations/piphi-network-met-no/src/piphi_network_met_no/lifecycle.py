from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

import asyncio

from .state import cancel_background_tasks, poll_forecasts, restore_persisted_state, runtime
from .scope import provisioned_container


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if not provisioned_container(runtime.auth):
        yield
        return
    async with runtime_lifespan(runtime):
        restore_persisted_state()
        poller = asyncio.create_task(poll_forecasts())
        try:
            yield
        finally:
            poller.cancel()
            await asyncio.gather(poller, return_exceptions=True)
            await cancel_background_tasks()
