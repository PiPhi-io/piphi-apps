from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .runtime_auth import provisioned_identity
from .state import (
    mark_polling_task_dead,
    poll_printers,
    restore_persisted_state,
    runtime,
    shutdown,
)


async def startup_sync(runtime_context, _client) -> None:
    if provisioned_identity(runtime_context.auth) is not None:
        restore_persisted_state()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        if provisioned_identity(runtime.auth) is None:
            yield
            return
        async with runtime_lifespan(
            runtime, on_startup=startup_sync, background_task_grace_period_seconds=0
        ):
            task = asyncio.create_task(poll_printers())

            def expose_task_death(done: asyncio.Task[None]) -> None:
                if not done.cancelled():
                    mark_polling_task_dead()

            task.add_done_callback(expose_task_death)
            try:
                yield
            finally:
                task.cancel()
                results = await asyncio.gather(task, return_exceptions=True)
                if isinstance(results[0], Exception):
                    raise results[0]
    finally:
        await shutdown()
