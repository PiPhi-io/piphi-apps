from __future__ import annotations

import re
from typing import Any

SECRET_KEYS = frozenset({
    "access_token", "refresh_token", "client_secret", "authorization", "code", "state",
})
SECRET_TEXT = re.compile(
    r"(?i)(access_token|refresh_token|client_secret|authorization|code|state)\s*[:=]\s*([^\s,&]+)"
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[redacted]" if str(key).lower() in SECRET_KEYS else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, str):
        return SECRET_TEXT.sub(lambda match: f"{match.group(1)}=[redacted]", value)
    return value
