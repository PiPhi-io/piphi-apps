from __future__ import annotations

from collections.abc import AsyncIterator
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from piphi_runtime_kit_python import rehydrate_runtime_configs, runtime_lifespan

from .gateway import gateway
from .runtime_auth import provisioned_pair, scoped_snapshot
from .schemas import DeviceConfig
from .state import apply_config, remove_config, registry, runtime


async def startup_sync(runtime_context, client) -> None:
    provisioned_pair()

    async def apply_snapshot(snapshot) -> None:
        snapshot = scoped_snapshot(snapshot)
        incoming = {str(config.config_id or config.id): config for config in snapshot.configs}
        for config_id in list(registry.ids()):
            if config_id not in incoming:
                await remove_config(config_id)
        for config in incoming.values():
            await apply_config(config)
        runtime.process_state.current_generation = snapshot.generation

    await rehydrate_runtime_configs(
        runtime_context=runtime_context,
        client=client,
        apply_snapshot=apply_snapshot,
        config_model=DeviceConfig,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        provisioned_pair()
    except HTTPException:
        # Health remains available, but no restore, radio or supervisor.
        yield
        return
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        await gateway.start()
        supervisor = asyncio.create_task(gateway.supervise(), name="ble-adapter-supervisor")
        try:
            yield
        finally:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)
            await gateway.stop()
