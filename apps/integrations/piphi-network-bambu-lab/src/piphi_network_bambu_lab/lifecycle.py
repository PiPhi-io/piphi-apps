from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from piphi_runtime_kit_python import (
    RuntimeConfig,
    RuntimeConfigSnapshot,
    build_runtime_auth_headers,
    resolve_core_base_url,
    runtime_lifespan,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .runtime_auth import provisioned_identity, scoped_json
from .schemas import DeviceConfig, check_legacy_selection
from .state import (
    MASKED_SECRETS,
    apply_config,
    close_sessions,
    config_sync,
    registry,
    remove_config,
    runtime,
)


async def _apply_rehydrated_config(config: RuntimeConfig) -> None:
    await apply_config(DeviceConfig.model_validate(config.model_dump()))


def _validated_snapshot(
    rows: object, container_id: str, integration_id: str
) -> RuntimeConfigSnapshot | None:
    # The Kit's row converter discards outer ownership, skips malformed rows and
    # fills missing container IDs. Check the complete Core response before applying it.
    if not isinstance(rows, list) or not rows:
        return None
    configs: list[RuntimeConfig] = []
    scope = {"container_id": container_id, "integration_id": integration_id}
    seen_ids: set[str] = set()
    seen_serials: set[str | None] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("active") is not True:
            return None
        check_legacy_selection(row)
        key = row.get("config_id")
        data = row.get("config_data")
        if not isinstance(key, str) or not key.strip() or key.strip() != key or key in seen_ids:
            return None
        if not isinstance(data, dict):
            return None
        # Core stores scope on the row. Nested scope is optional, but every
        # supplied spelling must agree with the managed identity.
        if any(row.get(name) != expected for name, expected in scope.items()):
            return None
        identity = {**scope, "id": key, "config_id": key}
        claims = {
            **identity,
            "containerId": container_id,
            "integrationId": integration_id,
            "configId": key,
        }
        if any(
            name in source and source[name] != expected
            for source in (row, data)
            for name, expected in claims.items()
        ):
            return None
        config = DeviceConfig.model_validate({**data, **identity})
        if config.serial in seen_serials:
            return None
        if config.access_code and config.access_code.get_secret_value() in MASKED_SECRETS:
            return None
        seen_ids.add(key)
        seen_serials.add(config.serial)
        configs.append(config)
    return RuntimeConfigSnapshot(
        container_id=container_id,
        integration_id=integration_id,
        reason="startup_rehydrate",
        configs=configs,
    )


async def startup_sync(runtime_context, client) -> None:
    container_id, token = runtime_context.auth.resolve()
    integration_id = os.getenv("PIPHI_INTEGRATION_ID", "")
    if (
        provisioned_identity(runtime_context.auth) != (container_id, token)
        or not integration_id.strip()
        or integration_id != integration_id.strip()
    ):
        return
    base_url = resolve_core_base_url("http://127.0.0.1:31419")
    try:
        response = await client.get(
            f"{base_url}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container_id},
            headers=build_runtime_auth_headers(container_id=container_id, internal_token=token),
            follow_redirects=False,
        )
        if (
            response.status_code != 200
            or provisioned_identity(runtime_context.auth) != (container_id, token)
            or os.getenv("PIPHI_INTEGRATION_ID") != integration_id
        ):
            return
        rows = scoped_json(response.content, container_id)
        snapshot = _validated_snapshot(rows, container_id, integration_id)
    except (httpx.HTTPError, ValueError, TypeError, RecursionError):
        # Remain available for a later authenticated config sync.
        return
    if snapshot is None:
        return

    await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=registry.ids(),
        apply_config=_apply_rehydrated_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        if provisioned_identity(runtime.auth) is None:
            yield
            return
        async with runtime_lifespan(
            runtime, on_startup=startup_sync, background_task_grace_period_seconds=0
        ):
            yield
    finally:
        await close_sessions()
