from __future__ import annotations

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

from . import runtime as runtime_module
from .runtime_auth import ScopedSnapshot, managed_credentials, scoped_json

CORE_REQUEST_TIMEOUT_SECONDS = 10.0


class StartupSnapshot(ScopedSnapshot):
    configs: list[runtime_module.AirthingsCloudConfig]


def _desired_generation(rows: list[dict]) -> int | None:
    # Core repeats one container-wide delivery record on every active row.
    generations = set()
    for row in rows:
        delivery = row.get("runtime_delivery", {})
        if not isinstance(delivery, dict):
            raise ValueError("Invalid Core delivery metadata")
        value = delivery.get("desired_generation")
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("Invalid Core generation")
        generations.add(value)
    if len(generations) != 1:
        raise ValueError("Inconsistent Core generation")
    return generations.pop()


async def startup_sync(_runtime_context, core_http_client) -> None:
    container, token = managed_credentials()
    if not container or not token:
        runtime_module.logger.warning("airthings_startup_missing_runtime_credentials")
        return

    try:
        response = await core_http_client.get(
            f"{resolve_core_base_url('http://127.0.0.1:31419')}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=token),
            timeout=CORE_REQUEST_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            runtime_module.logger.warning("airthings_startup_core_restore_not_authorized")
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
            rows, container_id=container, config_model=runtime_module.AirthingsCloudConfig,
            snapshot_model=StartupSnapshot,
        )
        ids = {cfg.config_id or cfg.id for cfg in snapshot.configs}
        if len(ids) != len(rows) or any(not key.strip() for key in ids):
            raise ValueError("Invalid Core configuration identity")
        snapshot.generation = _desired_generation(rows)
    except (HTTPError, ValueError, HTTPException):
        runtime_module.logger.warning("airthings_startup_core_rehydrate_failed")
        return
    if managed_credentials() != (container, token):
        return
    try:
        await runtime_module.apply_runtime_config_snapshot(snapshot)
    except Exception:
        # Never render provider/validation exceptions or retry a partially applied batch.
        runtime_module.logger.warning("airthings_startup_config_apply_failed")


async def shutdown_sync(_runtime_context) -> None:
    try:
        await runtime_module.cloud_client.aclose()
    finally:
        await runtime_module.reset_runtime_state()


@asynccontextmanager
async def lifespan(app: FastAPI):
    del app
    async with runtime_lifespan(
        runtime_module.runtime,
        on_shutdown=shutdown_sync,
        core_client_timeout_seconds=CORE_REQUEST_TIMEOUT_SECONDS,
    ) as context:
        # SDK startup hooks run before its shutdown guard. Restore inside it so
        # cancellation of a later device also cleans up earlier pollers.
        try:
            await startup_sync(context, context.process_state.core_http_client)
            yield
        finally:
            # Only finite deliveries should consume the SDK's drain period.
            for task in runtime_module.poll_tasks.values():
                task.cancel()
