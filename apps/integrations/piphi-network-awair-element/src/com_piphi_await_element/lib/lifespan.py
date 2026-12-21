import asyncio
import contextlib
import os
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from piphi_runtime_kit_python import (
    build_runtime_auth_headers,
    build_runtime_config_snapshot_from_core_rows,
    resolve_core_base_url,
    runtime_lifespan,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH
from zeroconf import ServiceListener, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from com_piphi_await_element.contract.config.routes import (
    remove_device_config,
    restore_runtime_config_snapshot,
)
from com_piphi_await_element.lib.logging import log_event
from com_piphi_await_element.lib.schemas import AwairElement, RuntimeConfigSnapshot, canonical_config
from com_piphi_await_element.lib.scope import provisioned_container, scoped_json
from com_piphi_await_element.lib.store import get_runtime_context, registry

DISCOVERY_SERVICE_TYPES = ["_http._tcp.local.", "_awair._tcp.local.", "_hap._tcp.local."]
CORE_BASE_URL = resolve_core_base_url("http://127.0.0.1:31419")
CORE_REQUEST_TIMEOUT_SECONDS = 10.0

config: dict[str, dict[str, Any]] = {}
runtime_context = get_runtime_context()


class ZeroConfGlobalListener(ServiceListener):
    def __init__(self, aiozc: AsyncZeroconf):
        self.aiozc = aiozc
        self.tasks: set[asyncio.Task[None]] = set()

    def _schedule(self, type_: str, name: str) -> None:
        task = asyncio.create_task(self._handle_service(type_, name))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        config.clear()

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        log_event("service_updated", type=type_)
        self._schedule(type_, name)

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        log_event("service_removed", type=type_)
        config.pop(name, None)

    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        log_event("service_discovered", type=type_)
        self._schedule(type_, name)

    async def _handle_service(self, type_: str, name: str) -> None:
        info = AsyncServiceInfo(type_, name)
        await info.async_request(self.aiozc.zeroconf, 3000)

        if info and info.addresses:
            addresses = list(info.parsed_addresses())
            config[name] = {
                "name": name,
                "type": type_,
                "addresses": addresses,
                "port": info.port,
                "meta": {
                    key.decode("utf-8", errors="ignore"): value.decode("utf-8", errors="ignore")
                    for key, value in info.properties.items() if value is not None
                },
            }
            if "awair" in name.lower():
                log_event("awair_discovered", type=type_)


async def query_specific_awair(
    service_name: str,
    service_type: str = "_http._tcp.local.",
) -> dict[str, Any] | None:
    """Query for one specific Awair service name."""
    aiozc = AsyncZeroconf()

    full_name = (
        f"{service_name}.{service_type}"
        if not service_name.endswith(service_type)
        else service_name
    )

    info = AsyncServiceInfo(service_type, full_name)
    log_event("query_specific_device", type=service_type)
    success = await info.async_request(aiozc.zeroconf, 3000)

    result: dict[str, Any] | None = None
    if success and info.addresses:
        addresses = list(info.parsed_addresses())
        result = {
            "name": full_name,
            "type": service_type,
            "addresses": addresses,
            "port": info.port,
            "meta": {
                key.decode("utf-8", errors="ignore"): value.decode("utf-8", errors="ignore")
                for key, value in info.properties.items() if value is not None
            },
        }
        log_event("query_specific_device_found", type=service_type)
    else:
        log_event("query_specific_device_not_found", level="warning", type=service_type)

    await aiozc.async_close()
    return result


async def discover_awair_actively(timeout: int = 10) -> dict[str, dict[str, Any]]:
    """Active discovery of Awair devices via PTR queries."""
    aiozc = AsyncZeroconf()
    listener = ZeroConfGlobalListener(aiozc)

    browsers = [
        AsyncServiceBrowser(aiozc.zeroconf, service_type, listener)
        for service_type in DISCOVERY_SERVICE_TYPES
    ]

    log_event("awair_discovery_start")
    await asyncio.sleep(timeout)

    awair_devices = {
        name: info for name, info in config.items() if "awair" in name.lower()
    }
    for _name in awair_devices:
        log_event("awair_discovery_result")

    for browser in browsers:
        await browser.async_cancel()
    await aiozc.async_close()

    log_event("awair_discovery_complete", count=len(awair_devices))
    return awair_devices


async def find_awair_with_retry(
    max_attempts: int = 3,
    timeout: int = 8,
) -> dict[str, dict[str, Any]]:
    for attempt in range(1, max_attempts + 1):
        log_event("awair_discovery_attempt", current=attempt, total=max_attempts)

        config.clear()
        discovered = await discover_awair_actively(timeout)

        if discovered:
            return discovered

        if attempt < max_attempts:
            await asyncio.sleep(2)

    return {}


async def startup_sync(runtime, client) -> None:
    container = provisioned_container()
    if not container or os.getenv("PIPHI_AWAIR_NATIVE_PULL_ONLY") == "true":
        return
    # Only Core can authorize polling. Mounted snapshots may contain revoked devices.
    try:
        response = await client.get(
            f"{CORE_BASE_URL}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
            params={"container_id": container},
            headers=build_runtime_auth_headers(
                container_id=container,
                internal_token=os.environ["PIPHI_INTEGRATION_INTERNAL_TOKEN"].strip(),
            ),
            timeout=CORE_REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        rows = scoped_json(response.content)
        if not isinstance(rows, list):
            raise ValueError("invalid Core rows")
        # The SDK projects only config_data, discarding the database row's ID.
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("config_data"), dict):
                raise ValueError("invalid Core row")
            outer = canonical_config(row)
            data = canonical_config(row["config_data"])
            if "config_id" in outer and outer["config_id"] != data.get("id"):
                raise ValueError("conflicting Core row identity")
            row["config_data"] = data
        snapshot = build_runtime_config_snapshot_from_core_rows(
            rows, container_id=container, config_model=AwairElement,
            snapshot_model=RuntimeConfigSnapshot,
        )
        await restore_runtime_config_snapshot(snapshot)
    except (httpx.HTTPError, ValueError, HTTPException, RecursionError):
        log_event("awair_startup_core_rehydrate_failed", level="warning")


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    if not provisioned_container():
        yield
        return
    async with contextlib.AsyncExitStack() as stack:
        native = os.getenv("PIPHI_AWAIR_NATIVE_PULL_ONLY") == "true"
        if not native:
            await stack.enter_async_context(runtime_lifespan(
                runtime_context, core_client_timeout_seconds=CORE_REQUEST_TIMEOUT_SECONDS,
            ))
        # Register cleanup before startup can install the first device.
        stack.push_async_callback(_shutdown_devices)
        if not native:
            await startup_sync(runtime_context, runtime_context.process_state.core_http_client)
            aiozc = AsyncZeroconf()
            stack.push_async_callback(aiozc.async_close)
            listener = ZeroConfGlobalListener(aiozc)
            stack.push_async_callback(listener.close)
            for service_type in DISCOVERY_SERVICE_TYPES:
                browser = AsyncServiceBrowser(aiozc.zeroconf, service_type, listener)
                stack.push_async_callback(browser.async_cancel)
        yield


async def _shutdown_devices() -> None:
    async with contextlib.AsyncExitStack() as devices:
        for config_id in list(registry.ids()):
            devices.push_async_callback(remove_device_config, config_id)
