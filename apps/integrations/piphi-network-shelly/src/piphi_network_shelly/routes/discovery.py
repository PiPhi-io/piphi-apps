from __future__ import annotations

import asyncio

from aioshelly.zeroconf import SHELLY_TYPES, async_discover_devices
from fastapi import APIRouter
from piphi_runtime_kit_python import (
    IntegrationDiscoveryRequest,
    build_discovery_response,
    normalize_discovery_inputs,
)
from zeroconf import IPVersion
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

from ..contract import CONFIG_SCHEMA

router = APIRouter(tags=["discovery"])


async def mdns_discover(timeout: float = 2.0) -> list[dict[str, object]]:
    aiozc = AsyncZeroconf(ip_version=IPVersion.All)
    browsers = [AsyncServiceBrowser(aiozc.zeroconf, service_type) for service_type in SHELLY_TYPES]
    try:
        await asyncio.sleep(min(timeout, 2.0))
        services = await async_discover_devices(aiozc, timeout=timeout)
        devices: dict[str, dict[str, object]] = {}
        for service in services:
            addresses = service.parsed_addresses(IPVersion.All)
            if not addresses or not service.port:
                continue
            name = service.name.partition(".")[0]
            devices[name.lower()] = {
                "id": name.lower(),
                "device_id": name.lower(),
                "host": addresses[0],
                "port": service.port,
                "scheme": "https" if service.port == 443 else "http",
                "alias": name,
                "discovery_source": "mdns",
            }
        return list(devices.values())
    finally:
        for browser in browsers:
            await browser.async_cancel()
        await aiozc.async_close()


@router.post("/discover")
async def discover(payload: IntegrationDiscoveryRequest | None = None):
    inputs = normalize_discovery_inputs(payload.inputs if payload else None)
    if host := str(inputs.get("host") or "").strip():
        return build_discovery_response(
            [
                {
                    "id": f"manual-{host}",
                    "device_id": f"manual-{host}",
                    "host": host,
                    "port": int(inputs.get("port") or 80),
                    "scheme": inputs.get("scheme") or "http",
                    "alias": inputs.get("alias") or "Shelly device",
                    "discovery_source": "manual",
                }
            ]
        )
    return build_discovery_response(await mdns_discover())


@router.get("/ui-config")
async def ui_config():
    return CONFIG_SCHEMA
