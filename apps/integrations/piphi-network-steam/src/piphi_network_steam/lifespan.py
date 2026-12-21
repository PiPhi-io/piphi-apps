from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from . import runtime as runtime_module
from .runtime_auth import bind_identity, check_startup, rehydrate_scoped


async def startup_sync(_runtime_context, core_http_client) -> None:
    check_startup()
    await rehydrate_scoped(
        runtime_module.starter.rehydrate_configs,
        core_http_client,
        apply_snapshot=runtime_module.apply_runtime_config_snapshot,
        config_model=runtime_module.SteamConfig,
        snapshot_model=runtime_module.RuntimeConfigSnapshot,
        timeout_seconds=10.0,
    )


async def shutdown_sync(_runtime_context) -> None:
    try:
        await runtime_module.reset_runtime_state()
    finally:
        await runtime_module.steam_client.aclose()


@asynccontextmanager
async def lifespan(app: FastAPI):
    del app
    try:
        bind_identity()
        async with runtime_lifespan(
            runtime_module.runtime,
            on_startup=startup_sync,
            core_client_timeout_seconds=10.0,
            background_task_grace_period_seconds=0,
        ):
            yield
    finally:
        await shutdown_sync(runtime_module.runtime)
