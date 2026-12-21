from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from httpx import HTTPError
from piphi_runtime_kit_python import (
    build_runtime_auth_headers,
    resolve_core_base_url,
    runtime_lifespan,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .runtime_auth import ScopedSnapshot, managed_auth, scope, scoped_json
from .schemas import DeviceConfig
from .state import apply_config, config_sync, poll_inverters, registry, remove_config, reset_runtime_state, runtime


logger = logging.getLogger(__name__)


def _inventory(raw: bytes, container: str) -> ScopedSnapshot:
    rows = scoped_json(raw, container)
    if not isinstance(rows, list):
        raise ValueError("Invalid Core inventory")
    configs = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("config_data"), dict):
            raise ValueError("Invalid Core row")
        key = row.get("config_id")
        if (
            not isinstance(key, str) or not key.strip() or key in seen
            or row.get("container_id") != container or row.get("active") is not True
            or not row.get("integration_id")
            or (scope.integration_id and row["integration_id"] != scope.integration_id)
        ):
            raise ValueError("Invalid Core configuration identity")
        seen.add(key)
        # Core owns the saved ID; the draft in config_data may have been reused.
        data = dict(row["config_data"])
        for alias in ("configId", "containerId", "integrationId"):
            data.pop(alias, None)
        data.update(id=key, config_id=key, container_id=container, integration_id=row["integration_id"])
        configs.append(DeviceConfig.model_validate(data))
    return ScopedSnapshot(container_id=container, configs=configs, reason="startup_rehydrate")


async def startup_sync(runtime_context, client) -> None:
    auth = managed_auth()
    if client is None or auth is None or not scope.owns(registry):
        return
    container = auth.container_id
    # The mounted snapshot is not evidence that access is still granted.
    # Only Core's authenticated active inventory can authorize a startup read.
    try:
        base = resolve_core_base_url("http://127.0.0.1:31419")
        response = await client.get(
            f"{base}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=auth.internal_token),
            timeout=10.0,
        )
        response.raise_for_status()
        if response.status_code != 200 or managed_auth() is not auth:
            return
        snapshot = _inventory(response.content, container)
    except (HTTPError, ValueError, HTTPException, RecursionError):
        logger.warning("huawei_core_rehydrate_failed")
        return
    # A verified empty list is an authoritative replacement, not a fetch error.
    await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await reset_runtime_state()
    try:
        async with runtime_lifespan(runtime, on_startup=startup_sync, background_task_grace_period_seconds=0):
            if managed_auth() is None:
                yield
                return
            task = asyncio.create_task(poll_inverters())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        await reset_runtime_state()
