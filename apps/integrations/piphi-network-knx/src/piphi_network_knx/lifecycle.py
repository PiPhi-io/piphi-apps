from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from piphi_runtime_kit_python import (
    RuntimeConfig,
    rehydrate_runtime_configs,
    runtime_lifespan,
    shutdown_background_tasks,
)

from .runtime_auth import check_snapshot, check_startup, identity, rehydrate_scoped
from .schemas import DeviceConfig
from .state import automation_registry, config_sync, manager, registry, remove_config, runtime


async def _apply_rehydrated_config(config: RuntimeConfig) -> None:
    await manager.apply(DeviceConfig.model_validate(config.model_dump()))


async def startup_sync(runtime_context: Any, client: Any) -> None:
    check_startup()
    automation_registry()
    # Local persistence supports recovery. Core's mounted and live
    # snapshots are then applied in order and remain authoritative.
    await manager.restore()

    async def apply_snapshot(snapshot: Any) -> None:
        check_snapshot(snapshot)
        await config_sync.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=registry.ids(),
            apply_config=_apply_rehydrated_config,
            remove_config=remove_config,
            get_active_config_ids=registry.ids,
        )

    await rehydrate_scoped(
        rehydrate_runtime_configs,
        client,
        runtime_context=runtime_context,
        apply_snapshot=apply_snapshot,
        config_model=DeviceConfig,
    )
    manager.start_staleness_monitor()
    manager.startup_complete = True


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        identity()
        async with runtime_lifespan(runtime, on_startup=startup_sync):
            yield
    finally:
        try:
            await manager.stop_all()
            await shutdown_background_tasks(runtime.process_state, grace_period_seconds=0)
        finally:
            runtime.process_state.background_tasks.clear()
            registry.entries.clear()
            registry.state_snapshots.clear()
            registry.recent_events.clear()
            runtime.process_state.current_generation = None
            runtime.auth.container_id = ""
            runtime.auth.internal_token = ""
