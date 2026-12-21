from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import (
    rehydrate_runtime_configs,
    runtime_lifespan,
)

from .schemas import DeviceConfig
from .state import (
    apply_snapshot,
    config_sync,
    runtime,
    shutdown_controllers,
)


async def startup_sync(runtime_context, client) -> None:
    async def restore(snapshot) -> None:
        await apply_snapshot(snapshot, config_sync)

    await rehydrate_runtime_configs(
        runtime_context=runtime_context,
        client=client,
        apply_snapshot=restore,
        config_model=DeviceConfig,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            await shutdown_controllers()
