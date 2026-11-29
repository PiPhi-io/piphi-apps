from __future__ import annotations

import ipaddress
import json
import re
import socket
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit, urlunsplit

REDACTED = "[redacted]"
SENSITIVE = re.compile(r"(?:pass|secret|token|authorization|cookie|credential|username|ca_cert)", re.I)
INLINE = re.compile(r"(?i)(password|token|authorization)(\s*[:=]\s*)[^\s,;]+")


class SecurityPolicyError(ValueError):
    pass


def parse_printer_uri(uri: str) -> tuple[str, str, int, str]:
    parsed = urlsplit(uri)
    if parsed.scheme not in {"ipp", "ipps"} or not parsed.hostname:
        raise SecurityPolicyError("Printer URI must use ipp:// or ipps://")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise SecurityPolicyError("Printer URI cannot contain credentials, query, or fragment")
    try:
        port = parsed.port or 631
    except ValueError as exc:
        raise SecurityPolicyError("Printer URI has an invalid port") from exc
    if not 1 <= port <= 65535 or not parsed.path.startswith("/"):
        raise SecurityPolicyError("Printer URI has an invalid port or path")
    uri_host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    normalized = urlunsplit((parsed.scheme, f"{uri_host}:{port}", parsed.path or "/ipp/print", "", ""))
    return normalized, parsed.hostname, port, parsed.path or "/ipp/print"


def validate_local_target(
    host: str,
    *,
    resolver: Callable[..., list[tuple[Any, ...]]] | None = None,
    allow_loopback: bool = False,
) -> tuple[str, ...]:
    resolver = resolver or socket.getaddrinfo
    try:
        addresses = (str(ipaddress.ip_address(host.rstrip("."))),)
    except ValueError:
        try:
            addresses = tuple(sorted({row[4][0] for row in resolver(host, None, type=socket.SOCK_STREAM)}))
        except OSError as exc:
            raise SecurityPolicyError("Printer host cannot be resolved") from exc
    if not addresses:
        raise SecurityPolicyError("Printer host cannot be resolved")
    for raw in addresses:
        address = ipaddress.ip_address(raw)
        permitted = address.is_private and not (
            address.is_unspecified or address.is_multicast or address.is_link_local
        )
        if address.is_loopback:
            permitted = allow_loopback
        if not permitted:
            raise SecurityPolicyError("Printer URI target is outside the local-network policy")
    return addresses


def redact(value: Any, *, secrets: Sequence[str] = ()) -> Any:
    known = tuple(secret for secret in secrets if secret)
    if isinstance(value, dict):
        return {
            str(key): REDACTED if SENSITIVE.search(str(key)) else redact(item, secrets=known)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item, secrets=known) for item in value]
    if isinstance(value, bytes):
        return "[binary redacted]"
    if isinstance(value, str):
        result = INLINE.sub(r"\1\2[redacted]", value)
        for secret in known:
            result = result.replace(secret, REDACTED)
        return result[:1024]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(json.loads(json.dumps(value, default=lambda _item: REDACTED)), secrets=known)
