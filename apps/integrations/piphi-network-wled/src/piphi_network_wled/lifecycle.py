from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from piphi_runtime_kit_python import rehydrate_runtime_configs, runtime_lifespan

from .schemas import DeviceConfig
from .state import apply_config, registry, restore_runtime_state, runtime


async def startup_sync(runtime_context: Any, client: Any) -> None:
    await restore_runtime_state()

    async def restore(snapshot: Any) -> None:
        for config in snapshot.configs:
            await apply_config(DeviceConfig.model_validate(config), restored=True, allow_unavailable=True)

    await rehydrate_runtime_configs(
        runtime_context=runtime_context, client=client, apply_snapshot=restore, config_model=DeviceConfig
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            from .state import _stop_tasks

            await asyncio.gather(
                *(_stop_tasks(entry) for entry in list(registry.entries.values())), return_exceptions=True
            )
