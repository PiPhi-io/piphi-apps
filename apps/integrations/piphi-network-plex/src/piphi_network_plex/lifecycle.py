from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import (
    build_runtime_auth_headers,
    resolve_core_base_url,
    runtime_lifespan,
    shutdown_background_tasks,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .runtime_auth import ScopedSnapshot, check_config_identity, managed_credentials, scoped_json
from .schemas import DeviceConfig
from .state import apply_runtime_config_snapshot, plex_service, registry, runtime


async def _reset_owner() -> None:
    try:
        await plex_service.close()
        await shutdown_background_tasks(runtime.process_state, grace_period_seconds=0)
        runtime.process_state.background_tasks.clear()
    finally:
        registry.entries.clear()
        registry.state_snapshots.clear()
        registry.recent_events.clear()
        runtime.set_current_generation(None)
        runtime.auth.container_id = runtime.auth.internal_token = ""


async def startup_sync(_runtime, client) -> None:
    container, token, integration = managed_credentials()
    if not container:
        return
    # Mounted snapshots cannot authorize Plex access. Validate the whole Core batch first.
    try:
        response = await client.get(
            f"{resolve_core_base_url('http://127.0.0.1:31419')}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=token),
            timeout=10.0,
            follow_redirects=False,
        )
        if response.status_code != 200 or managed_credentials() != (container, token, integration):
            return
        rows = scoped_json(response.content, container, integration)
        if not isinstance(rows, list) or not rows:
            return
        configs = []
        generations = set()
        for row in rows:
            if not isinstance(row, dict) or row.get("active", True) is not True:
                return
            key, data = row.get("config_id"), row.get("config_data")
            if not isinstance(key, str) or not isinstance(data, dict):
                return
            check_config_identity(row, key)
            check_config_identity(data, key)
            delivery = row.get("runtime_delivery", {})
            if not isinstance(delivery, dict):
                return
            generation = delivery.get("desired_generation")
            if generation is not None and (type(generation) is not int or generation < 0):
                return
            generations.add(generation)
            configs.append(DeviceConfig.model_validate({**data, "id": key, "config_id": key}))
        if len(generations) != 1:
            return
        snapshot = ScopedSnapshot(
            container_id=container, configs=configs, generation=generations.pop(), reason="startup_rehydrate"
        )
        await apply_runtime_config_snapshot(snapshot.bind_configs(integration))
    except Exception:  # noqa: BLE001 - keep health and authenticated sync available for recovery
        # Upstream and validation errors can contain Plex credentials.
        logging.getLogger(__name__).warning("plex_startup_restore_failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _app.state.identity = ("", "", "")
    try:
        await _reset_owner()
        _app.state.identity = managed_credentials()
        if not _app.state.identity[0]:
            yield
            return
        async with runtime_lifespan(runtime, on_startup=startup_sync):
            yield
    finally:
        # A cancelled startup never reaches the SDK's post-yield cleanup.
        _app.state.identity = ("", "", "")
        cleanup = asyncio.create_task(_reset_owner())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise
