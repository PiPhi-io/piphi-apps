from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from httpx import HTTPError
from piphi_runtime_kit_python import (
    build_runtime_auth_headers,
    resolve_core_base_url,
    runtime_lifespan,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .restore import parse_core_rows, restore_identity
from .state import apply_snapshot, runtime, shutdown_controllers, snapshot_fence


logger = logging.getLogger(__name__)


async def startup_sync(runtime_context, client) -> None:
    identity = restore_identity(runtime_context)
    if identity is None or client is None:
        return
    container, internal = identity

    # Mounted snapshots can outlive a removal. Only a fresh response scoped
    # to this sidecar can reconcile its own buses; the parent configures its
    # separate registrations via the authenticated service API.
    revision = snapshot_fence.revision
    try:
        base = resolve_core_base_url("http://127.0.0.1:31419")
        response = await client.get(
            f"{base}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=internal),
            follow_redirects=False,
            timeout=10.0,
        )
        response.raise_for_status()
        snapshot = parse_core_rows(response.content, container)
    except (HTTPError, ValueError, RecursionError):
        logger.warning("modbus_core_restore_failed")
        return
    if restore_identity(runtime_context) == identity:
        await apply_snapshot(snapshot, revision=revision)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            await shutdown_controllers()
