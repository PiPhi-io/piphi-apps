from __future__ import annotations

import ipaddress
import json
import re
import socket
from collections.abc import Callable
from typing import Any

_SENSITIVE_KEY = re.compile(
    r"(?:pass(?:word)?|token|secret|authorization|cookie|credential|host|user(?:name)?|uid|mac|url|address|ip)",
    re.IGNORECASE,
)
_URL_CREDENTIAL = re.compile(r"(?i)(https?://)([^/@\s:]+):([^/@\s]+)@")


class SecurityPolicyError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _is_permitted_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return bool(address.is_private and not (address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast))


def validate_local_host(
    host: str,
    *,
    resolver: Callable[..., list[tuple[Any, ...]]] = socket.getaddrinfo,
) -> tuple[str, ...]:
    """Reject URL-shaped and non-LAN targets before any camera transport is created."""
    candidate = host.strip().rstrip(".")
    if not candidate or any(char in candidate for char in ("/", "@", "#", "?", "\\")) or "://" in candidate:
        raise SecurityPolicyError("invalid_host")
    try:
        addresses = (str(ipaddress.ip_address(candidate)),)
    except ValueError:
        try:
            records = resolver(candidate, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise SecurityPolicyError("cannot_resolve_host") from exc
        addresses = tuple(sorted({record[4][0] for record in records}))
    if not addresses or any(not _is_permitted_address(address) for address in addresses):
        raise SecurityPolicyError("ssrf_target_denied")
    return addresses


def tls_policy(use_https: bool | None) -> str:
    """Document the effective policy; aiohttp verification remains enabled for HTTPS."""
    return "verify_required" if use_https is not False else "local_http_explicit"


def redact(value: Any) -> Any:
    """Recursively create a shareable copy of untrusted diagnostic data."""
    if isinstance(value, dict):
        return {
            str(key): "[redacted]" if _SENSITIVE_KEY.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    if isinstance(value, bytes):
        return "[binary redacted]"
    if isinstance(value, str):
        text = _URL_CREDENTIAL.sub(r"\1[redacted]@", value)
        if "authorization:" in text.casefold() or "cookie:" in text.casefold():
            return "[redacted]"
        return text[:512]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(json.loads(json.dumps(value, default=lambda _item: "[redacted]")))
