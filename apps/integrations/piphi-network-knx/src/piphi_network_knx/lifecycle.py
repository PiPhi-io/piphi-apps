from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from piphi_runtime_kit_python import RuntimeConfig, rehydrate_runtime_configs, runtime_lifespan

from .schemas import DeviceConfig
from .state import config_sync, manager, registry, remove_config, runtime


async def _apply_rehydrated_config(config: RuntimeConfig) -> None:
    await manager.apply(DeviceConfig.model_validate(config.model_dump()))


async def startup_sync(runtime_context: Any, client: Any) -> None:
    # Local persistence supports standalone recovery. Core's mounted and live
    # snapshots are then applied in order and remain authoritative.
    await manager.restore()

    async def apply_snapshot(snapshot: Any) -> None:
        await config_sync.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=registry.ids(),
            apply_config=_apply_rehydrated_config,
            remove_config=remove_config,
            get_active_config_ids=registry.ids,
        )

    await rehydrate_runtime_configs(
        runtime_context=runtime_context,
        client=client,
        apply_snapshot=apply_snapshot,
        config_model=DeviceConfig,
    )
    manager.start_staleness_monitor()
    manager.startup_complete = True


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            await manager.stop_all()
