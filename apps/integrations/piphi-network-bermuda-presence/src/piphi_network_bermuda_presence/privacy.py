from __future__ import annotations

import re
from typing import Any

SENSITIVE_PARTS = (
    "authorization",
    "credential",
    "gateway_url",
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "manufacturer_data",
    "service_data",
    "payload",
    "room_history",
)
MAC_PATTERN = re.compile(r"(?i)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}")


def redact(value: Any) -> Any:
    """Recursively redact credentials, packet bodies, histories, and MAC addresses."""
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]"
            if any(part in str(key).lower() for part in SENSITIVE_PARTS)
            else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return MAC_PATTERN.sub("[REDACTED-MAC]", value)
    if isinstance(value, bytes):
        return "[REDACTED-BYTES]"
    return value
