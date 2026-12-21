from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .auth import fetch_core_configs, managed, pin_auth
from .persistence import StorageUnavailable, check_standalone_storage, transaction
from .schemas import DeviceConfig
from .state import apply_config, registry, remove_config, restore_runtime_state, retain_cached_state, runtime

logger = logging.getLogger(__name__)


async def startup_sync(runtime_context: Any, client: Any) -> None:
    if not pin_auth(runtime_context):
        if not managed() and runtime_context.auth.internal_token:
            # Standalone has no Core inventory or authority to restore devices.
            try:
                await transaction(check_standalone_storage)
            except StorageUnavailable:
                logger.warning("WLED storage unavailable at startup")
        return
    # Disk supplies identity checks for later requests, never authority to start devices.
    await restore_runtime_state()
    configs = await fetch_core_configs(client)
    if configs is None:
        return
    # A partial batch can restore valid siblings but cannot authorize removals.
    valid = {}
    for config_id, data in configs.items():
        try:
            valid[config_id] = DeviceConfig.model_validate(data)
        except ValueError:
            logger.warning("Invalid WLED startup configuration")
    complete = len(valid) == len(configs)
    if complete:
        try:
            await retain_cached_state(configs)
        except StorageUnavailable:
            logger.warning("WLED storage unavailable during startup reconciliation")
            return
    for config_id in registry.ids() if complete else ():
        if config_id not in configs:
            try:
                await remove_config(config_id)
            except Exception as exc:  # noqa: BLE001 - isolate each removal; cancellation propagates
                logger.warning("WLED startup removal failed: %s", type(exc).__name__)
    for config in valid.values():
        try:
            await apply_config(
                config.model_copy(update={"container_id": runtime_context.auth.container_id}),
                restored=True,
                allow_unavailable=True,
            )
        except Exception as exc:  # noqa: BLE001 - one unavailable device must not block its siblings
            logger.warning("WLED startup configuration failed: %s", type(exc).__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    if not pin_auth(runtime) and (managed() or not runtime.auth.internal_token):
        yield
        return
    # The SDK's on_startup hook runs before its cleanup block is active.
    async with runtime_lifespan(runtime):
        try:
            await startup_sync(runtime, runtime.process_state.core_http_client)
            yield
        finally:
            from .state import _stop_tasks

            await asyncio.gather(
                *(_stop_tasks(entry) for entry in list(registry.entries.values())), return_exceptions=True
            )
