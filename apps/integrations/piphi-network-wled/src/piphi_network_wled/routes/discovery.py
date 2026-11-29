from __future__ import annotations

import asyncio
import socket
from typing import Any

from fastapi import APIRouter
from piphi_runtime_kit_python import (
    IntegrationDiscoveryRequest,
    build_discovery_response,
    normalize_discovery_inputs,
)
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

from ..contract import CONFIG_SCHEMA
from ..wled_client import SafeWLEDClient, local_endpoint, normalize_mac

router = APIRouter(tags=["discovery"])
SERVICE = "_wled._tcp.local."


class _Listener(ServiceListener):
    def __init__(self) -> None:
        self.hosts: set[str] = set()

    def add_service(self, zc: Zeroconf, service_type: str, name: str) -> None:
        info = zc.get_service_info(service_type, name, timeout=1000)
        if info is not None:
            self.hosts.update(info.parsed_scoped_addresses())

    def update_service(self, zc: Zeroconf, service_type: str, name: str) -> None:
        self.add_service(zc, service_type, name)

    def remove_service(self, zc: Zeroconf, service_type: str, name: str) -> None:
        return None


def _browse() -> set[str]:
    listener = _Listener()
    zc = Zeroconf()
    browser = ServiceBrowser(zc, SERVICE, listener)
    try:
        import time

        time.sleep(2)
        return set(list(listener.hosts)[:32])
    finally:
        browser.cancel()
        zc.close()


async def _probe(host: str) -> dict[str, Any] | None:
    try:
        device = await asyncio.wait_for(SafeWLEDClient(local_endpoint(host)).update(), timeout=12)
        mac = normalize_mac(device.info.mac_address)
    except (OSError, TimeoutError, ValueError, socket.gaierror):
        return None
    return {
        "id": f"wled-{mac}",
        "device_id": f"wled-{mac}",
        "host": host,
        "alias": device.info.name,
        "identity": {"mac": mac},
        "firmware_version": str(device.info.version or "unknown"),
    }


@router.post("/discover")
async def discover(payload: IntegrationDiscoveryRequest | None = None) -> Any:
    inputs = normalize_discovery_inputs(payload.inputs if payload else None)
    hosts = {local_endpoint(str(inputs["host"]))} if inputs.get("host") else await asyncio.to_thread(_browse)
    results = await asyncio.gather(*(_probe(host) for host in sorted(hosts)))
    return build_discovery_response([item for item in results if item is not None])


@router.get("/ui-config")
async def ui_config() -> dict[str, Any]:
    return CONFIG_SCHEMA
