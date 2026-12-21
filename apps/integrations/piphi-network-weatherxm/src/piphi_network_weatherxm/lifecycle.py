from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from httpx import AsyncClient
from piphi_runtime_kit_python import (
    DEFAULT_CORE_CLIENT_TIMEOUT_SECONDS,
    bootstrap_runtime_auth_from_env,
    build_runtime_auth_headers,
    resolve_core_base_url,
    shutdown_background_tasks,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH

from .runtime_auth import managed_scope, scoped_json
from .schemas import DeviceConfig, ScopedSnapshot
from .state import inventory_revision, reconcile_snapshot, runtime, shutdown


def _delivery_generation(delivery: object) -> int | None:
    if not isinstance(delivery, dict):
        raise ValueError("Missing Core delivery metadata")
    generation = delivery.get("desired_generation")
    if generation is not None:
        if type(generation) is not int or generation < 0:
            raise ValueError("Invalid Core generation")
        return generation
    # Core excludes nulls from JSON. A legacy record still carries its
    # delivery status and message, without evidence of a versioned inventory.
    message = delivery.get("message")
    if (delivery.get("status") not in ("pending", "unknown", "failed")
            or not isinstance(message, str) or not message.strip()
            or delivery.get("requires_runtime_ack", False) is not False
            or any(delivery.get(key) is not None for key in (
                "applied_generation", "runtime_reported_generation", "desired_config_hash",
                "desired_config_updated_at",
            ))):
        raise ValueError("Ambiguous legacy Core delivery")
    return None


def _inventory(rows: object, container: str, installed: str) -> ScopedSnapshot:
    if not isinstance(rows, list):
        raise ValueError("Expected Core inventory")
    configs = []
    generations = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("active") is not True:
            raise ValueError("Invalid Core row")
        data = row.get("config_data")
        if not isinstance(data, dict) or not installed:
            raise ValueError("Invalid Core configuration")
        generations.add(_delivery_generation(row.get("runtime_delivery")))
        config = DeviceConfig.model_validate(data)
        # Core stamps canonical identities on both the row and its payload.
        for source in (row, data):
            if (source.get("config_id") != config.id or source.get("configId", config.id) != config.id
                    or source.get("container_id") != container or source.get("integration_id") != installed):
                raise ValueError("Incomplete or conflicting Core identity")
        configs.append(config)
    if len(generations) > 1:
        raise ValueError("Mixed Core generations")
    return ScopedSnapshot(container_id=container, configs=configs, generation=next(iter(generations), None),
                          reason="startup_rehydrate")


async def startup_sync(_runtime, client) -> None:
    scope = managed_scope()
    container, token, installed = scope
    if not container or not token or client is None:
        return
    baseline = inventory_revision()
    try:
        base = resolve_core_base_url("http://127.0.0.1:31419")
        response = await client.get(
            f"{base}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(container_id=container, internal_token=token),
            timeout=10.0, follow_redirects=False,
        )
        if response.status_code != 200 or scope != managed_scope():
            return
        snapshot = _inventory(scoped_json(response.content, container, installed), container, installed)
        await reconcile_snapshot(snapshot, baseline=baseline)
    except Exception:
        # Neither a failed request nor malformed rows authorize clearing inventory.
        logging.getLogger(__name__).warning("WeatherXM Core startup restore failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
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
