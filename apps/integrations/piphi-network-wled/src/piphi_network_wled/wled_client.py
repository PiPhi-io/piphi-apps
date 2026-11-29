from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from wled import WLED, Device

LOCAL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,251}\Z")
DENIED = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("fd00:ec2::254"),
}
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "fc00::/7",
        "fe80::/10",
    )
)
Resolver = Callable[[str], Awaitable[set[str]]]


def normalize_mac(value: str) -> str:
    normalized = re.sub(r"[^0-9a-f]", "", value.lower())
    if not re.fullmatch(r"[0-9a-f]{12}", normalized):
        raise ValueError("WLED returned an invalid hardware MAC address")
    return normalized


def _allowed(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address not in DENIED and any(address in network for network in PRIVATE_NETWORKS)


def local_endpoint(value: str) -> str:
    host = value.strip().lower().rstrip(".")
    if not host or any(char in host for char in "/?#@\\:"):
        raise ValueError("WLED host must be a local hostname or IP address without a URL or port")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not LOCAL_NAME.fullmatch(host) or ".." in host or not host.endswith((".local", ".lan")):
            raise ValueError("WLED hostname must end in .local or .lan") from None
    else:
        if not _allowed(str(address)):
            raise ValueError("WLED must use a private or link-local address")
    return host


async def resolve_local(host: str) -> set[str]:
    try:
        return {str(ipaddress.ip_address(host))}
    except ValueError:
        loop = asyncio.get_running_loop()
        records = await asyncio.wait_for(
            loop.getaddrinfo(host, 80, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM),
            timeout=3,
        )
        return {str(record[4][0]) for record in records}


@dataclass(slots=True)
class SafeWLEDClient:
    host: str
    resolver: Resolver = resolve_local
    request_timeout: float = 8.0
    client: WLED | None = None
    resolved_address: str | None = None

    async def _get_client(self) -> WLED:
        addresses = await self.resolver(self.host)
        if not addresses or any(not _allowed(value) for value in addresses):
            raise ValueError("WLED host resolved outside the private local network")
        address = min(addresses)
        if self.client is None or address != self.resolved_address:
            if self.client is not None:
                await self.client.disconnect()
            self.client = WLED(address, request_timeout=self.request_timeout)
            self.resolved_address = address
        return self.client

    async def update(self) -> Device:
        return await (await self._get_client()).update()

    async def connect(self) -> None:
        await (await self._get_client()).connect()

    async def listen(self, callback: Callable[[Device], None]) -> None:
        await (await self._get_client()).listen(callback)

    async def disconnect(self) -> None:
        if self.client is not None:
            await self.client.disconnect()

    async def master(self, **kwargs: Any) -> None:
        await (await self._get_client()).master(**kwargs)

    async def segment(self, segment_id: int, **kwargs: Any) -> None:
        await (await self._get_client()).segment(segment_id=segment_id, **kwargs)

    async def preset(self, preset: int | str) -> None:
        await (await self._get_client()).preset(preset)
