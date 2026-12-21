from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .restore import rehydrate_runtime_configs
from .runtime_auth import provisioned_identity
from .state import apply_config_snapshot, coordinators, restore_runtime_state, runtime


async def startup_sync(runtime_context, client) -> None:
    if not provisioned_identity():
        return
    await restore_runtime_state()

    async def apply_snapshot(snapshot) -> None:
        await apply_config_snapshot(snapshot, restored=True)

    await rehydrate_runtime_configs(
        runtime_context=runtime_context,
        client=client,
        apply_snapshot=apply_snapshot,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            for coordinator in list(coordinators.values()):
                await coordinator.stop()
