from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .auth import fetch_core_configs, managed, pin_auth
from .schemas import DeviceConfig
from .state import (
    apply_config,
    close_clients,
    poll_devices,
    registry,
    remove_config,
    runtime,
)


logger = logging.getLogger(__name__)


async def startup_sync(runtime_context, client) -> None:
    if not pin_auth(runtime_context):
        return

    configs = await fetch_core_configs(client)
    if configs is None:
        return
    # A partial batch can restore valid siblings but cannot authorize removals.
    valid = []
    for data in configs.values():
        try:
            valid.append(DeviceConfig.model_validate(data))
        except ValueError:
            logger.warning("Invalid Midea startup configuration")
    for config_id in registry.ids() if len(valid) == len(configs) else ():
        if config_id not in configs:
            try:
                await remove_config(config_id)
            except Exception as exc:
                logger.warning("Midea startup removal failed: %s", type(exc).__name__)
    for config in valid:
        try:
            await apply_config(config.model_copy(update={"container_id": runtime_context.auth.container_id}))
        except Exception as exc:
            logger.warning("Midea startup configuration failed: %s", type(exc).__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if not pin_auth(runtime) and (managed() or not runtime.auth.internal_token):
        yield
        return
    # The SDK's on_startup hook runs before its cleanup block is active.
    async with runtime_lifespan(runtime):
        task = None
        try:
            await startup_sync(runtime, runtime.process_state.core_http_client)
            task = asyncio.create_task(poll_devices())
            yield
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await close_clients()
