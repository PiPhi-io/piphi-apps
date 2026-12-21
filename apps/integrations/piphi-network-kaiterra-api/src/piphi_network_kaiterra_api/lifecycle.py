from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, HTTPException
from httpx import AsyncClient, HTTPError
from piphi_runtime_kit_python import (
    DEFAULT_CORE_CLIENT_TIMEOUT_SECONDS,
    bootstrap_runtime_auth_from_env,
    build_runtime_auth_headers,
    build_runtime_config_snapshot_from_core_rows,
    resolve_core_base_url,
    shutdown_background_tasks,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .routes.config import sync_config
from .runtime_auth import ScopedSnapshot, managed_credentials, scoped_json
from .schemas import DeviceConfig
from .state import runtime, shutdown

logger = logging.getLogger(__name__)


class StartupSnapshot(ScopedSnapshot):
    configs: list[DeviceConfig]


def _desired_generation(rows: list[dict]) -> int | None:
    # Core repeats one container-wide delivery record on every active row.
    generations = set()
    for row in rows:
        delivery = row.get("runtime_delivery", {})
        if not isinstance(delivery, dict):
            raise TypeError("Invalid Core delivery metadata")
        value = delivery.get("desired_generation")
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("Invalid Core generation")
        generations.add(value)
    if len(generations) != 1:
        raise ValueError("Inconsistent Core generation")
    return generations.pop()


async def startup_sync(_runtime_context, client) -> None:
    container, token = managed_credentials()
    if not container or not token:
        logger.warning("kaiterra_startup_missing_runtime_credentials")
        return

    try:
        response = await client.get(
            f"{resolve_core_base_url('http://127.0.0.1:31419')}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=token),
            timeout=10.0,
            follow_redirects=False,
        )
        if response.status_code != 200:
            logger.warning("kaiterra_startup_core_restore_not_authorized")
            return
        rows = scoped_json(response.content, container)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("config_data"), dict)
            or row.get("active", True) is not True for row in rows
        ):
            raise ValueError("Invalid Core configuration batch")
        if not rows:
            return
        snapshot = build_runtime_config_snapshot_from_core_rows(
            rows, container_id=container, config_model=DeviceConfig, snapshot_model=StartupSnapshot,
        )
        ids = {cfg.config_id or cfg.id for cfg in snapshot.configs}
        if len(ids) != len(rows) or any(not key.strip() for key in ids):
            raise ValueError("Invalid Core configuration identity")
        snapshot.generation = _desired_generation(rows)
    except (HTTPError, TypeError, ValueError, HTTPException):
        logger.warning("kaiterra_startup_core_rehydrate_failed")
        return
    if managed_credentials() != (container, token):
        return
    try:
        await sync_config(snapshot)
    except Exception:  # noqa: BLE001 - startup isolates all provider failures
        # Never render provider/validation exceptions or retry a partially applied batch.
        logger.warning("kaiterra_startup_config_apply_failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # The kit's default shared client inherits environment proxies. Bind our
    # own for both authenticated restore and subsequent telemetry deliveries.
    bootstrap_runtime_auth_from_env(runtime)
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(AsyncClient(
            timeout=DEFAULT_CORE_CLIENT_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False,
        ))
        runtime.set_core_http_client(client)
        stack.callback(runtime.set_core_http_client, None)
        stack.push_async_callback(shutdown_background_tasks, runtime.process_state)
        stack.push_async_callback(shutdown)
        await startup_sync(runtime, client)
        yield
