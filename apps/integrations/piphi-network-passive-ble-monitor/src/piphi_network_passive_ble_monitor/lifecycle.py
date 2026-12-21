from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .restore import rehydrate_runtime_configs
from .runtime_auth import provisioned_identity
from .state import apply_config_snapshot, restore_runtime_state, runtime, scan_poll_loop


async def startup_sync(runtime_context, client) -> bool:
    if not provisioned_identity():
        return False
    await restore_runtime_state()

    async def apply_snapshot(snapshot) -> None:
        await apply_config_snapshot(snapshot, restored=True)

    return await rehydrate_runtime_configs(
        runtime_context=runtime_context,
        client=client,
        apply_snapshot=apply_snapshot,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime) as context:
        ready = asyncio.Event()
        if await startup_sync(context, context.process_state.core_http_client):
            ready.set()

        async def poll_when_configured() -> None:
            await ready.wait()
            await scan_poll_loop()

        app.state.polling_ready = ready
        task = asyncio.create_task(poll_when_configured())
        try:
            yield
        finally:
            del app.state.polling_ready
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
