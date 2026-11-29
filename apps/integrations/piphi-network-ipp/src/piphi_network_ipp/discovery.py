from __future__ import annotations

import asyncio
import threading
from typing import Any

from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

SERVICE_TYPES = ("_ipp._tcp.local.", "_ipps._tcp.local.")


class _Collector(ServiceListener):
    def __init__(self, zeroconf: Zeroconf) -> None:
        self.zeroconf = zeroconf
        self.items: dict[str, dict[str, Any]] = {}

    def add_service(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        info = zeroconf.get_service_info(service_type, name)
        if info is None or info.server is None:
            return
        properties = {
            key.decode(errors="replace"): value.decode(errors="replace")
            for key, value in info.properties.items()
        }
        scheme = "ipps" if service_type == "_ipps._tcp.local." else "ipp"
        path = "/" + properties.get("rp", "ipp/print").lstrip("/")
        uri = f"{scheme}://{info.server.rstrip('.')}:{info.port}{path}"
        identity = properties.get("UUID") or uri
        existing = self.items.get(identity)
        if existing and existing["uri"].startswith("ipps://") and scheme == "ipp":
            return
        self.items[identity] = {
            "id": identity, "device_id": identity, "uri": uri,
            "alias": properties.get("ty") or name.removesuffix(f".{service_type}"),
            "uuid": properties.get("UUID"), "service_type": service_type,
            "addresses": info.parsed_addresses(),
        }

    def update_service(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        self.add_service(zeroconf, service_type, name)

    def remove_service(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        return None


def _discover_sync(timeout: float) -> list[dict[str, Any]]:
    zeroconf = Zeroconf()
    collector = _Collector(zeroconf)
    browsers = [ServiceBrowser(zeroconf, service_type, collector) for service_type in SERVICE_TYPES]
    try:
        threading.Event().wait(timeout)
        return sorted(collector.items.values(), key=lambda item: (item["alias"], item["uri"]))
    finally:
        for browser in browsers:
            browser.cancel()
        zeroconf.close()


async def discover_printers(timeout: float = 2.0) -> list[dict[str, Any]]:
    return await asyncio.to_thread(_discover_sync, timeout)
