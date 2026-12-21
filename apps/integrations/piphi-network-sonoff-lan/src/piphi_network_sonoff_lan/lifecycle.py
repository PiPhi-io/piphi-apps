from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .runtime_auth import fetch_authorized_snapshot, managed_credentials
from .state import (
    apply_config,
    config_sync,
    poll_diy_devices,
    registry,
    remove_config,
    reset_runtime_state,
    runtime,
)


async def startup_sync(runtime_context, client) -> None:
    container, token = managed_credentials()
    if not container or not token:
        runtime_context.auth.container_id = runtime_context.auth.internal_token = ""
        return
    runtime_context.auth.update(container_id=container, internal_token=token)
    try:
        snapshot = await fetch_authorized_snapshot(client, container, token)
        if snapshot is None:
            return
        await config_sync.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=registry.ids(),
            apply_config=apply_config,
            remove_config=remove_config,
            get_active_config_ids=registry.ids,
        )

    except Exception:
        logging.getLogger(__name__).warning("Core configuration restore failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    reset_runtime_state()
    try:
        async with runtime_lifespan(runtime) as context:
            await startup_sync(context, context.process_state.core_http_client)
            task = asyncio.create_task(poll_diy_devices()) if all(managed_credentials()) else None
            try:
                yield
            finally:
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    finally:
        reset_runtime_state()
