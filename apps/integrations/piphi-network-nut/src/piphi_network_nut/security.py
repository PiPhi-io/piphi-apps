from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from typing import Any

Resolver = Callable[[str, int], Awaitable[list[str]]]
SECRET_KEYS = frozenset({"username", "password", "custom_ca_path", "authorization", "token"})
SECRET_TEXT = re.compile(r"(?i)(password|username|authorization|token)\s*[:=]\s*([^\s,&]+)")


class UnsafeAddressError(ValueError):
    pass


async def resolve_local_addresses(host: str, port: int) -> list[str]:
    loop = __import__("asyncio").get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def validate_local_addresses(addresses: list[str]) -> tuple[str, ...]:
    if not addresses:
        raise UnsafeAddressError("host did not resolve")
    normalized: list[str] = []
    for raw in addresses:
        address = ipaddress.ip_address(raw)
        if address.is_unspecified or address.is_multicast or address.is_reserved or address.is_link_local or address.is_global:
            raise UnsafeAddressError("upsd must resolve only to local/private addresses")
        normalized.append(address.compressed)
    return tuple(sorted(set(normalized)))


async def resolve_and_validate(host: str, port: int, resolver: Resolver = resolve_local_addresses) -> tuple[str, ...]:
    return validate_local_addresses(await resolver(host, port))


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): "[redacted]" if str(key).lower() in SECRET_KEYS else redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return SECRET_TEXT.sub(lambda match: f"{match.group(1)}=[redacted]", value)
    return value
