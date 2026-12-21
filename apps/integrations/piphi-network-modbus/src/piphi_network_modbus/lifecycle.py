from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from httpx import HTTPError
from piphi_runtime_kit_python import (
    build_runtime_auth_headers,
    build_runtime_config_snapshot_from_core_rows,
    resolve_core_base_url,
    runtime_lifespan,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .runtime_auth import managed_credentials, scoped_json
from .schemas import DeviceConfig
from .state import (
    poll_registers, reconcile_locked, runtime, snapshot_baseline, snapshot_lock, verify_config_profile,
)

logger = logging.getLogger(__name__)


async def startup_sync(_runtime_context, client) -> None:
    # Include the fetch: a delayed Core response must not overtake live sync.
    async with snapshot_lock():
        await _restore_inventory(client)


async def _restore_inventory(client) -> None:
    container, token = managed_credentials()
    if not container or not token or client is None:
        return
    # A mounted snapshot proves neither current ownership nor current intent.
    try:
        baseline = snapshot_baseline()
        base = resolve_core_base_url("http://127.0.0.1:31419")
        response = await client.get(
            f"{base}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=token),
            timeout=10.0,
        )
        if response.status_code != 200:
            return
        rows = scoped_json(response.content, container)
        if not isinstance(rows, list) or managed_credentials() != (container, token):
            return
        for row in rows:
            if (not isinstance(row, dict) or row.get("active", True) is not True
                    or not isinstance(row.get("config_data"), dict)):
                raise ValueError("invalid Core config row")
            data = row["config_data"]
            key = data.get("id")
            if (not isinstance(key, str) or not key.strip() or key != key.strip()
                    or any(obj.get(field, key) != key for obj in (data, row)
                           for field in ("config_id", "configId"))):
                raise ValueError("ambiguous Core config ID")
        snapshot = build_runtime_config_snapshot_from_core_rows(
            rows, container_id=container, config_model=DeviceConfig,
        )
        # Validate the whole inventory before treating any omission as removal.
        for config in snapshot.configs:
            verify_config_profile(config)
        await reconcile_locked(snapshot, startup=baseline)
    except (HTTPError, OSError, sqlite3.Error, ValueError, HTTPException, RuntimeError):
        logger.warning("modbus_startup_core_rehydrate_failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        task = asyncio.create_task(poll_registers())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
